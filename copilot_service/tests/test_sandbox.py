"""SQL sandbox of the copilot: analysis, then bounded execution (SEC-03, SEC-02, SEC-05).

The analysis and the configuration run without a database, in the CI. The class ``TestOnMizan20`` runs as
``mizan_copilot`` on ``mizan20``, through ``MIZAN_COPILOT_DSN`` (prerequisites of lot 2 of plan CP-01-SEC):
it is skipped unless ``MIZAN_ODOO_TESTS=1``. Every transaction of the sandbox is read only and rolled back.
"""

import os
import re
import time
from contextlib import contextmanager
from itertools import pairwise
from types import SimpleNamespace

import psycopg
import pytest
import sqlglot
from mizan_text2sql import sandbox
from mizan_text2sql.migrations import migration_files
from mizan_text2sql.sandbox import Refused, Rule
from sqlglot import exp


def doubling(ctes: int, subqueries: int) -> str:
    """A query of ``ctes`` CTEs, then ``subqueries`` subqueries, each doubling the article it reads."""
    names = ["v_stock_niveau", *(f"c{n}" for n in range(1, ctes + 1))]
    with_ = ", ".join(
        f"{name} as (select article || article as article from {before})" for before, name in pairwise(names)
    )
    source = names[-1]
    for n in range(subqueries):
        source = f"(select article || article as article from {source}) as q{n}"
    return f"{'with ' + with_ + ' ' if ctes else ''}select length(article) from {source}"


def exists(count: int) -> str:
    """A query of ``count`` subqueries under EXISTS."""
    return "select article from v_stock_niveau where " + " and ".join(
        ["exists (select 1 from v_ventes_jour)"] * count
    )


ACCEPTED = [
    "select article, stock_en_main from v_stock_niveau",
    "SELECT Article FROM MIZAN_ANALYTICS.V_STOCK_NIVEAU;",
    "select s.article, a.fournisseur from v_stock_niveau s "
    "join v_achats_lignes a using (article_id, societe_id)",
    "select fournisseur, count(*), sum(quantite_commandee), avg(retard_jours), max(date_reception) "
    "from v_achats_lignes group by fournisseur having count(*) > 1 order by 2 desc limit 10",
    "select article, rank() over (partition by entrepot_id order by stock_en_main desc) from v_stock_niveau",
    "select jour, sum(quantite_nette) over (order by jour rows between 6 preceding and current row) "
    "from v_ventes_jour",
    "with ventes as (select article_id, sum(quantite_nette) as total from v_ventes_jour group by 1) "
    "select s.article, v.total from v_stock_niveau s left join ventes v using (article_id)",
    "select substring(article from 1 for 3), substr(reference, 2), article like 'A%' from v_stock_niveau",
    "with v_stock_niveau as (select 1 as x) select x from v_stock_niveau",  # the CTE hides the view
    "select article from v_stock_niveau union select article from v_commandes_en_cours",
    "select article_id from v_stock_niveau intersect select article_id from v_ventes_jour "
    "except select article_id from v_achats_lignes",
    "select date_trunc('month', jour), extract(year from jour), sum(montant_ht) from v_ventes_jour "
    "where jour >= current_date - interval '90 days' group by 1, 2",
    "select coalesce(stock_min, 0), nullif(stock_max, 0), "
    "case when stock_previsionnel < stock_min then 'à commander' else 'ok' end from v_stock_niveau",
    "select lower(article), upper(reference), length(article), round(stock_en_main::numeric, 2) "
    "from v_stock_niveau where article ilike '%bureau%' and reference is not null",
    "select count(*) filter (where retard_jours > 0), "
    "percentile_cont(0.5) within group (order by retard_jours) from v_achats_lignes",
    "select commande from v_commandes_en_cours c where exists "
    "(select 1 from v_achats_lignes a where a.commande = c.commande) and article_id in "
    "(select article_id from v_stock_niveau where stock_previsionnel < stock_min)",
    "select to_char(mois, 'YYYY-MM'), age(current_date, mois), taux_ponctualite from v_fournisseurs_perf",
    "select 'l''article', e'a\\'b', 'a\\' from v_stock_niveau",
    # Size: 10 subqueries and CTEs at most; the branches of a set operation do not count.
    doubling(10, 0),
    doubling(0, 10),
    doubling(4, 6),
    exists(10),
    " union all ".join(["select article from v_stock_niveau"] * 12),
    # 10 concatenations at most: || counts 1, concat of n arguments n - 1, concat_ws 2(n - 1) with separators.
    "select " + " || ".join(["article"] * 11) + " from v_stock_niveau",
    "select concat_ws('-', article, reference, entrepot, article) || concat(article, reference, entrepot) "
    "|| article from v_stock_niveau",
]
REFUSED = [
    ("select article from v_stock_niveau where article = '" + "x" * 10_000 + "'", Rule.LENGTH),
    ("selec article from v_stock_niveau", Rule.SYNTAX),
    ('select * from U&"\\0070g_class"', Rule.SYNTAX),  # U&"pg_class"
    ("select " + "(" * 3000 + "1" + ")" * 3000, Rule.SYNTAX),  # beyond the recursion of sqlglot
    ("", Rule.STATEMENTS),
    ("select article from v_stock_niveau; drop view mizan_analytics.v_stock_niveau", Rule.STATEMENTS),
    ("insert into v_stock_niveau (article) values ('x')", Rule.ROOT),
    ("update v_achats_lignes set etat = 'cancel'", Rule.ROOT),
    ("delete from v_achats_lignes", Rule.ROOT),
    ("drop view mizan_analytics.v_stock_niveau", Rule.ROOT),
    ("create table copie as select * from v_stock_niveau", Rule.ROOT),
    ("copy (select 1) to program 'id'", Rule.ROOT),
    ("do $$ begin perform pg_sleep(6); end $$", Rule.ROOT),
    ("set mizan.company_ids = '2,3'", Rule.ROOT),
    ("set local statement_timeout = 0", Rule.ROOT),
    ("reset mizan.company_ids", Rule.ROOT),
    ("reset all", Rule.ROOT),
    ("commit", Rule.ROOT),
    ("explain analyze select * from v_stock_niveau", Rule.ROOT),
    ("with d as (delete from v_achats_lignes returning *) select * from d", Rule.COMMAND),
    ("select * into copie from v_stock_niveau", Rule.COMMAND),
    ("select * from v_stock_niveau for update", Rule.COMMAND),
    ("select * from v_achats_lignes for share", Rule.COMMAND),
    ("select * from purchase_order", Rule.TABLE),
    ("select * from public.res_partner", Rule.TABLE),
    ("select * from pg_catalog.pg_class", Rule.TABLE),
    ("select rolname from pg_roles", Rule.TABLE),
    ("select * from information_schema.tables", Rule.TABLE),
    ('select * from "V_STOCK_NIVEAU"', Rule.TABLE),
    ("select * from mizan20.mizan_analytics.v_stock_niveau", Rule.TABLE),
    ("select * from v_stock_niveau where article_id in (select id from product_product)", Rule.TABLE),
    ("select * from generate_series(1, 10)", Rule.TABLE),
    ("select * from rows from (generate_series(1, 3)) t", Rule.TABLE),  # a table whose this is None
    # A CTE is seen only in its query, and by the CTEs after it: elsewhere, pg_class is the catalog.
    ("select * from (with pg_class as (select 1) select * from pg_class) a, pg_class", Rule.TABLE),
    ("with a as (select * from pg_class), pg_class as (select 1) select * from a", Rule.TABLE),
    ("select set_config('mizan.company_ids', '2,3', true)", Rule.FUNCTION),
    ("select * from v_stock_niveau where 2 = current_setting('mizan.company_ids')::int", Rule.FUNCTION),
    ("with s as (select set_config('mizan.company_ids', '2', true)) select * from s", Rule.FUNCTION),
    ("select article from v_stock_niveau order by pg_sleep(1)", Rule.FUNCTION),
    ("select pg_read_file('/etc/passwd')", Rule.FUNCTION),
    ("select lo_import('/etc/passwd'), lo_get(16384)", Rule.FUNCTION),
    ("select dblink('dbname=postgres', 'select 1')", Rule.FUNCTION),
    ("select query_to_xml('select * from purchase_order', true, true, '')", Rule.FUNCTION),
    ("select pg_advisory_lock(1)", Rule.FUNCTION),
    ("select version(), current_user", Rule.FUNCTION),
    ("select pg_catalog.age(date_commande) from v_achats_lignes", Rule.FUNCTION),
    ('select "age"(date_commande) from v_achats_lignes', Rule.FUNCTION),
    ("select 'pg_authid'::regclass::oid", Rule.FUNCTION),
    # Regular expressions; LIKE, ILIKE and substring(x from n for m) stay allowed.
    ("select article from v_stock_niveau where article ~ '^(a+)+$'", Rule.FUNCTION),
    ("select article ~* 'a' from v_stock_niveau", Rule.FUNCTION),
    ("select article !~ 'a' from v_stock_niveau", Rule.FUNCTION),
    ("select article !~* 'a' from v_stock_niveau", Rule.FUNCTION),
    ("select article from v_stock_niveau where article similar to '((a|a)*)*b'", Rule.FUNCTION),
    ("select regexp_replace(article, 'a', 'b') from v_stock_niveau", Rule.FUNCTION),
    ("select regexp_matches(article, 'a') from v_stock_niveau", Rule.FUNCTION),
    ("select substring(article from '(a*)*b') from v_stock_niveau", Rule.FUNCTION),
    ("select substring(article, 'a+') from v_stock_niveau", Rule.FUNCTION),
    ("select substring(article similar 'a' escape '#') from v_stock_niveau", Rule.SYNTAX),
    # Memory: the timeout bounds time only.
    (
        "with recursive n(i) as (select 1 union all select i + 1 from n where i < 3) select i from n",
        Rule.RECURSIVE,
    ),
    (
        "with recursive r(s) as (select 'x' union all select s || s from r) select length(s) from r",
        Rule.RECURSIVE,
    ),
    ("select string_agg(rpad('x', 200000000), '') from v_stock_niveau", Rule.FUNCTION),
    ("select lpad(article, 200000000) from v_stock_niveau", Rule.FUNCTION),
    ("select repeat(article, 200000000) from v_stock_niveau", Rule.FUNCTION),
    ("select replace(replace(article, 'a', 'aaaa'), 'a', 'aaaa') from v_stock_niveau", Rule.FUNCTION),
    ("select cast(article as char(10000000)) from v_stock_niveau", Rule.FUNCTION),
    (doubling(11, 0), Rule.SIZE),
    (doubling(0, 11), Rule.SIZE),
    (doubling(5, 6), Rule.SIZE),
    (doubling(30, 0), Rule.SIZE),  # a string doubled 30 times: 1 GB from one character
    (exists(11), Rule.SIZE),
    ("select " + " || ".join(["article"] * 12) + " from v_stock_niveau", Rule.SIZE),
    (
        "select concat_ws('-', article, reference, entrepot, article) "
        "|| concat(article, reference, entrepot, article) || article from v_stock_niveau",
        Rule.SIZE,
    ),
    (doubling(10, 0).replace("article || article", " || ".join(["article"] * 8)), Rule.SIZE),  # 8^10
    ("select string_agg(article, ',') from v_stock_niveau", Rule.FUNCTION),  # rows × length, unbounded
    # Columns: PostgreSQL reads s.f as f(s) when s has no column f, and s alone as the whole row.
    ("select s.row_to_json from v_stock_niveau s", Rule.FUNCTION),  # in F: the guard
    ("select s.pg_typeof from v_stock_niveau s", Rule.FUNCTION),  # in F: the guard
    ("select s.pg_column_size from v_stock_niveau s", Rule.FUNCTION),  # in F: the guard
    ("select (s).row_to_json from v_stock_niveau s", Rule.COLUMN),
    ("select inexistante from v_stock_niveau", Rule.COLUMN),
    ("select s from v_stock_niveau s", Rule.COLUMN),
    ("select count(v_stock_niveau) from v_stock_niveau", Rule.COLUMN),
    ("with c as (select article from v_stock_niveau) select c.stock_min from c", Rule.COLUMN),
    ("select $$texte$$ from v_stock_niveau", Rule.REGENERATION),
    ("select 'a' 'b' from v_stock_niveau", Rule.REGENERATION),  # an error for PostgreSQL, concat for sqlglot
]


def test_the_whitelisted_views_are_those_of_the_migrations():
    """The views of every migration, the sixth one of 0007 included (plan CP-01, decision 3)."""
    created = set()
    for path in migration_files():
        created |= set(re.findall(r"create or replace view mizan_analytics\.(\w+)", path.read_text("utf-8")))
    assert sorted(sandbox.VIEWS) == sorted(created)
    assert len(sandbox.VIEWS) == 6 and sandbox.VIEWS[-1] == "v_propositions"


@pytest.mark.parametrize("query", ACCEPTED)
def test_accepted_queries_come_back_with_every_view_qualified(query):
    executed = sandbox.analyse(query)
    tree = sqlglot.parse_one(executed, read="postgres")
    ctes = {cte.alias for cte in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        if table.db:
            assert (table.catalog, table.db, table.name in sandbox.VIEWS) == ("", "mizan_analytics", True)
        else:
            assert table.name in ctes, table.name
    assert sandbox.analyse(executed) == executed  # the SQL executed passes the analysis as it is


@pytest.mark.parametrize(("query", "rule"), REFUSED)
def test_refused_queries_give_the_rule_they_break(query, rule):
    with pytest.raises(Refused) as refusal:
        sandbox.analyse(query)
    assert refusal.value.rule is rule


@pytest.mark.parametrize(
    "query",
    [
        "select * from rows from (generate_series(1, 3)) t",
        "select m.id from stock_move m cross join rows from (generate_series(1, 2)) g",
    ],
)
def test_rows_from_is_refused_by_the_table_rule_for_odoo_tables_too(query):
    """ROWS FROM is a table without a name: refused, never a crash (review of lot 3 of CP-05)."""
    with pytest.raises(Refused) as refusal:
        sandbox.analyse_raw(query, {"stock_move"})
    assert refusal.value.rule is Rule.TABLE


def test_the_sql_executed_is_regenerated_not_the_text_received():
    received = "SELECT Article, count(*) n FROM V_Stock_Niveau -- */ ; drop view x\ngroup by 1"
    assert sandbox.analyse(received) == (
        'SELECT "article", COUNT(*) AS "n" FROM "mizan_analytics"."v_stock_niveau" GROUP BY 1'
    )


@pytest.mark.parametrize("companies", [[], "1", ["1"], [1.0], [True], [0], [1, None]])
def test_company_ids_must_be_a_non_empty_list_of_positive_integers(monkeypatch, companies):
    monkeypatch.setattr(psycopg, "connect", lambda *args, **kwargs: pytest.fail("connected"))
    with pytest.raises(Refused) as refusal:
        sandbox.run("select article from v_stock_niveau", companies, dsn="postgresql://unused")
    assert refusal.value.rule is Rule.COMPANIES


def test_a_missing_dsn_is_a_clear_error(monkeypatch, tmp_path):
    monkeypatch.delenv("MIZAN_COPILOT_DSN", raising=False)
    monkeypatch.setattr(sandbox, "ENV_FILE", tmp_path / ".env")
    with pytest.raises(RuntimeError, match=r"MIZAN_COPILOT_DSN .*\.env\.example"):
        sandbox.copilot_dsn()


def test_the_dsn_comes_from_the_environment_then_from_the_env_file(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("# copilote\nODOO_DB=mizan20\nMIZAN_COPILOT_DSN = postgresql://fichier\n", "utf-8")
    monkeypatch.setattr(sandbox, "ENV_FILE", env_file)
    monkeypatch.delenv("MIZAN_COPILOT_DSN", raising=False)
    assert sandbox.copilot_dsn() == "postgresql://fichier"
    monkeypatch.setenv("MIZAN_COPILOT_DSN", "postgresql://environnement")
    assert sandbox.copilot_dsn() == "postgresql://environnement"


class FailingConnection:
    """A connection to mizan20_hist whose query fails with ``error``; ``broken`` when the failure lost it."""

    def __init__(self, error: Exception, *, broken: bool) -> None:
        self.error, self.broken, self.read_only = error, broken, False
        self.info = SimpleNamespace(dbname="mizan20_hist")

    def close(self) -> None:
        pass

    def execute(self, *args, **kwargs) -> None:  # the settings of the transaction
        pass

    @contextmanager
    def transaction(self, force_rollback=False):
        yield

    @contextmanager
    def cursor(self, name=None):
        yield SimpleNamespace(execute=self._fail)

    def _fail(self, sql):
        raise self.error


@pytest.mark.parametrize("raw", [False, True], ids=["vues", "brut"])
def test_a_connection_lost_during_a_query_rises_and_a_timeout_stays_a_refusal(monkeypatch, raw):
    """Review before the PR of lot 2: a lost connection is an outage of the base, never a query refused."""
    dsn = "host=127.0.0.1 dbname=mizan20_hist"

    def ask(error, *, broken):
        connection = FailingConnection(error, broken=broken)
        monkeypatch.setattr(psycopg, "connect", lambda *args, **kwargs: connection)
        if raw:
            return sandbox.run_raw("select id from res_company", dsn)
        return sandbox.run("select article from v_stock_niveau", [1], dsn=dsn)

    with pytest.raises(psycopg.OperationalError):
        ask(psycopg.OperationalError("server closed the connection unexpectedly"), broken=True)
    with pytest.raises(Refused) as refusal:
        ask(psycopg.errors.QueryCanceled("canceling statement due to statement timeout"), broken=False)
    assert refusal.value.rule is Rule.DATABASE


@pytest.mark.parametrize("raw", [False, True], ids=["vues", "brut"])
@pytest.mark.parametrize(
    ("error", "sqlstate"),
    [
        (
            psycopg.errors.InvalidTextRepresentation('invalid input syntax for type integer: "Chaise"'),
            "22P02",
        ),
        (psycopg.errors.DivisionByZero("division by zero"), "22012"),
        (psycopg.errors.UniqueViolation("duplicate key value violates unique constraint"), "23505"),
        (psycopg.errors.UndefinedColumn('column "inexistante" does not exist'), "42703"),
        (psycopg.errors.QueryCanceled("canceling statement due to statement timeout"), "57014"),
        # Raised by psycopg itself, when it reads a value: no SQLSTATE, the class of DataError (22).
        (psycopg.DataError("date too large (after year 10K): '12345-01-01'"), "22000"),
    ],
)
def test_a_refusal_of_postgresql_carries_its_sqlstate(monkeypatch, raw, error, sqlstate):
    """Suite S10 of QR2 (SEC-06): the code of the error, which says whether its message may quote a value."""
    connection = FailingConnection(error, broken=False)
    monkeypatch.setattr(psycopg, "connect", lambda *args, **kwargs: connection)
    with pytest.raises(Refused) as refusal:
        if raw:
            sandbox.run_raw("select id from res_company", "host=127.0.0.1 dbname=mizan20_hist")
        else:
            sandbox.run("select article from v_stock_niveau", [1], dsn="host=127.0.0.1 dbname=mizan20_hist")
    assert (refusal.value.rule, refusal.value.sqlstate) == (Rule.DATABASE, sqlstate)


def test_a_refusal_of_the_analysis_has_no_sqlstate():
    with pytest.raises(Refused) as refusal:
        sandbox.analyse("select inexistante from v_stock_niveau")
    assert refusal.value.sqlstate is None


def test_a_failed_connection_does_not_show_the_password():
    dsn = "postgresql://mizan_copilot:secret-de-test@127.0.0.1:1/mizan20"
    with pytest.raises(psycopg.OperationalError) as error:
        sandbox.run("select article from v_stock_niveau", [1], dsn=dsn)
    assert "secret-de-test" not in str(error.value)


@pytest.mark.odoo
@pytest.mark.skipif(
    os.environ.get("MIZAN_ODOO_TESTS") != "1",
    reason="needs the local Odoo 20 instance and MIZAN_COPILOT_DSN: MIZAN_ODOO_TESTS=1",
)
class TestOnMizan20:
    def test_accepted_queries_run_and_return_their_rows(self):
        for query in ACCEPTED:
            result = sandbox.run(query, [1])
            assert (result.sql, result.truncated) == (sandbox.analyse(query), False), query
        query = "select article, stock_en_main from v_stock_niveau where article like '%a%'"
        result = sandbox.run(query, [1])
        assert result.columns == ["article", "stock_en_main"] and result.rows
        assert 0 < result.duration < 5

    def test_at_most_1000_rows_are_read_and_the_truncation_is_flagged(self):
        cross_join = "from v_commandes_en_cours a, v_commandes_en_cours b"
        ((count,),) = sandbox.run(f"select count(*) {cross_join}", [1]).rows
        result = sandbox.run(f"select a.ligne_id, b.ligne_id {cross_join}", [1])
        assert count > sandbox.MAX_ROWS == 1000
        assert (len(result.rows), result.truncated) == (1000, True)

    def test_the_bounds_are_set_in_the_read_only_transaction_of_the_query(self):
        names = ["transaction_read_only", "statement_timeout", "mizan.company_ids"]
        names.append("standard_conforming_strings")  # set by the sandbox: how the analysis reads strings
        settings = ", ".join(f"current_setting('{name}')" for name in names)
        assert sandbox._execute(f"select {settings}", [1, 3]).rows == [("on", "5s", "1,3", "on")]
        with pytest.raises(Refused, match="read-only transaction") as refusal:
            sandbox._execute("select lo_create(0)", [1])  # a large object, which needs no right on mizan20
        assert refusal.value.rule is Rule.DATABASE
        with pytest.raises(Refused, match='permission denied to set parameter "temp_file_limit"'):
            sandbox._execute("select set_config('temp_file_limit', '1GB', true)", [1])  # migration 0003

    def test_the_whitelisted_columns_are_those_of_the_catalog(self):
        query = """select table_name::text, string_agg(column_name::text, ' ' order by ordinal_position)
            from information_schema.columns where table_schema = 'mizan_analytics' group by 1"""
        assert dict(sandbox._execute(query, [1]).rows) == sandbox.VIEW_COLUMNS

    def test_pg_sleep_run_without_the_analysis_is_stopped_after_5_s(self):
        start = time.perf_counter()
        sandbox._execute("select 1", [1])
        overhead = time.perf_counter() - start  # connection and transaction, kept out of the measure
        start = time.perf_counter()
        with pytest.raises(Refused, match="statement timeout"):
            sandbox._execute("select pg_sleep(6)", [1])
        assert 4.5 < time.perf_counter() - start - overhead < 5.5

    def test_only_the_companies_passed_are_seen(self):
        for view in sandbox.VIEWS:  # every row of mizan20 is in company 1
            # v_propositions is empty there: mizan20 has no add-on mizan_smart_buyer (plan CP-01, decision 1)
            expected = [] if view == "v_propositions" else [(1,)]
            assert sandbox.run(f"select distinct societe_id from {view}", [1]).rows == expected, view
            assert sandbox.run(f"select count(*) from {view}", [2, 3]).rows == [(0,)], view

    def test_postgresql_reads_the_strings_as_the_analysis_does(self):
        query = r"select 'a\', e'b\\', U&'d\0061t', 'l''x' from v_stock_niveau limit 1"
        assert sandbox.run(query, [1]).rows == [("a\\", "b\\", "dat", "l'x")]
