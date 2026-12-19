"""Raw sandbox of CP-09: Odoo's tables of the perimeter, as ``mizan_copilot_brut`` (QR2, lot 2, decision 3).

The analysis and the choice of the base run without a database, in the CI: nothing connects before both
pass. The class ``TestOnMizan20Hist`` runs as ``mizan_copilot_brut`` on ``mizan20_hist``, through
``MIZAN_COPILOT_BRUT_DSN`` (prerequisite of Marc, step 2.2), read from the environment or else from ``.env``
as ``sandbox.raw_dsn`` does: it is skipped unless ``MIZAN_ODOO_TESTS=1``. Every transaction is read only and
rolled back.
"""

import os
import re
import time

import psycopg
import pytest
from mizan_text2sql import evaluation, sandbox
from mizan_text2sql.sandbox import Refused, Rule
from psycopg.conninfo import make_conninfo

DSN = "host=127.0.0.1 port=5433 dbname=mizan20_hist user=mizan_copilot_brut password=secret-de-test"

REFUSED = [
    ("select name from res_users", Rule.TABLE),  # a table of Odoo out of the perimeter
    ("select * from public.ir_config_parameter", Rule.TABLE),
    ("select article from mizan_analytics.v_stock_niveau", Rule.TABLE),  # the views are not the raw schema
    ("select article from v_stock_niveau", Rule.TABLE),
    ("select * from pg_catalog.pg_class", Rule.TABLE),  # the catalog
    ("select rolname from pg_roles", Rule.TABLE),
    ("select * from information_schema.columns", Rule.TABLE),
    ("select set_config('mizan.company_ids', '2', true)", Rule.FUNCTION),  # a function out of the list
    ("select id from stock_move order by pg_sleep(1)", Rule.FUNCTION),
    ("select pg_read_file('/etc/passwd')", Rule.FUNCTION),
    ("select current_user", Rule.FUNCTION),
    ("delete from stock_move", Rule.ROOT),  # a write
    ("update purchase_order set state = 'cancel'", Rule.ROOT),
    ("with d as (delete from stock_move returning id) select id from d", Rule.COMMAND),
    ("select id into copie from stock_move", Rule.COMMAND),
    ("select id from stock_move for update", Rule.COMMAND),
    ("select m from stock_move m", Rule.COLUMN),  # a whole row
    ("select id from stock_move; select id from stock_quant", Rule.STATEMENTS),
]


@pytest.fixture
def no_connection(monkeypatch):
    """Fail the test if anything connects: the refusals come before."""
    monkeypatch.setattr(psycopg, "connect", lambda *args, **kwargs: pytest.fail("connected"))


@pytest.mark.parametrize(("query", "rule"), REFUSED)
def test_the_raw_sandbox_refuses_before_connecting(no_connection, query, rule):
    with pytest.raises(Refused) as refusal:
        sandbox.run_raw(query, DSN)
    assert refusal.value.rule is rule


# Raw side (decisions of Marc, 24 November 2026): the safety rests on the guard G, the whitelist and the
# grants by column of PostgreSQL; the check of the columns only gives the message of a column not granted. It
# refuses q.n only when every source named q, in the whole query, is a table of RAW_COLUMNS not granting n.
NOT_GRANTED = [
    ("select p.default_code from product_template p", "p", "default_code"),  # a table: the columns granted
    ("select stock_quant.name from stock_quant", "stock_quant", "name"),
    ("select m.sale_line_id from stock_move_line m", "m", "sale_line_id"),
    ("select (with t as (select x.name as j) select j from t) from res_company x", "x", "name"),  # nested
    (
        "select 1 from res_company x where exists (with t as (select x.name as j) select j from t)",
        "x",
        "name",
    ),
    ("select l.j from res_company x cross join lateral (select x.name as j) l", "x", "name"),
    (
        "select 1 from res_company x where 'a' in (with t as (select x.name as j) select j from t)",
        "x",
        "name",
    ),
    (
        "select l.j from res_company x cross join lateral (with t as (select x.name as j) select j from t) l",
        "x",
        "name",
    ),
    (
        "select (with t as (with u as (select x.name as j) select j from u) select j from t) "
        "from res_company x",
        "x",
        "name",
    ),
    (
        "select (select (with t as (select x.name as j) select j from t)) from res_company x",
        "x",
        "name",
    ),  # two levels
    ("select (select x.name from res_company x) from res_company x", "x", "name"),  # two tables named x
]


@pytest.mark.parametrize(("query", "source", "name"), NOT_GRANTED)
def test_a_column_not_granted_on_every_table_named_q_is_refused(no_connection, query, source, name):
    with pytest.raises(Refused) as refusal:
        sandbox.run_raw(query, DSN)
    assert refusal.value.rule is Rule.COLUMN  # the message PostgreSQL would replace by « permission denied »
    assert str(refusal.value) == f"column: {name} is not a column of the schema of {source}"


# In doubt, the check lets the name pass and PostgreSQL decides: a CTE, a subquery or a VALUES named q, a q
# that names no source, a q that names a table and something else. PostgreSQL gives its own message.
LEFT_TO_POSTGRESQL = [
    "with x as (select id from res_company) select x.name from x",
    "select s.factor from (select id from res_company) s",
    "with x as (select id from res_company) select x.text from x",
    "select s.name from (values (1)) as s(a)",
    "select (select x.name) from (select id from res_company) x",
    "select z.id from res_company x",  # z names no source
    "select (with t as (select z.id as j) select j from t) from res_company x",
    "select x.name from (select id as x from res_company) z",
    "select (select d.j from (select 1 as name) x, (select x.name as j) d) from res_company x",  # two x
    "select x.name from res_company y cross join lateral (values (1)) x",
    "select (select 1 from (select 1 as name) x, res_company r join res_company s "
    "on exists (select x.name)) from res_company x",
    "with tot as (select m.product_id, sum(m.product_qty) from stock_move m group by m.product_id) "
    "select tot.product_id, tot.sum from tot",  # sum: the name PostgreSQL gives the column
    "select v.column1 from (values (7)) v",
    "select x.id from ((select id from res_company)) x",  # a derived table in double parentheses
    "select x.a from res_company x(a)",  # the columns renamed by the alias: a is id
    "select x.name from res_company x(name)",
    "select x.n from res_partner x(i, c, n)",
]


@pytest.mark.parametrize("query", LEFT_TO_POSTGRESQL)
def test_a_name_the_check_cannot_settle_is_left_to_postgresql(query):
    sandbox.analyse_raw(query, sandbox.PERIMETER)


@pytest.mark.parametrize(
    "query",
    [
        "select x.id from (select id from res_company) x",
        "with x as (select id as societe from res_company) select x.societe from x",
        "with x as (select * from uom_uom) select x.factor from x",
        "select p.name::text, u.factor from product_template p join uom_uom u on u.id = p.uom_id",
        "select so.id from sale_order so where exists "
        "(select 1 from sale_order_line sol where sol.order_id = so.id)",
        "select sale_line_id from stock_move_line",  # not qualified: left to PostgreSQL and its grants
    ],
)
def test_a_qualified_name_that_is_a_column_of_its_source_is_accepted(query):
    sandbox.analyse_raw(query, sandbox.PERIMETER)


# Decision of Marc, 24 November 2026: a guard that does not imitate PostgreSQL. A name q.n whose n is in F
# (sandbox.ROW_FUNCTIONS: the functions one argument calls, whose first argument takes a row, out of the
# whitelist) is refused before any resolution, whatever q, on both sides. A resolution that differs from
# PostgreSQL's then gives at worst an error of PostgreSQL, never a call out of the whitelist.
# {t}, {s} and {c}: a view, its schema and a column of it, or a table of the perimeter, public and id.
SIDES = {
    "vues": (sandbox.analyse, {"t": "v_stock_niveau", "s": "mizan_analytics", "c": "article_id"}),
    "brut": (
        lambda query: sandbox.analyse_raw(query, sandbox.PERIMETER),
        {"t": "res_company", "s": "public", "c": "id"},
    ),
}
GUARDED = [
    # The third review: a column named by a literal (?column? for PostgreSQL), an alias made up by qualify.
    ("select t.to_json from (select 'to_json') t", "t", "to_json"),
    ("select t.array_agg from (select 'array_agg') t, {t} a, {t} b", "t", "array_agg"),
    ("with t as (select 'to_json') select t.to_json from t", "t", "to_json"),
    ("select (select _0.to_json from (select 1 as to_json)) from {t} as _0", "_0", "to_json"),
    ("select (select _0.array_agg from (select 1 as array_agg)) from {t} as _0", "_0", "array_agg"),
    # The second review: a name nested under a WITH, an EXISTS, an IN, a LATERAL, two levels.
    ("select (with t as (select x.to_json as j) select j from t) from {t} x", "x", "to_json"),
    ("select 1 from {t} x where exists (with t as (select x.to_json as j) select j from t)", "x", "to_json"),
    ("select 1 from {t} x where 1 in (with t as (select x.to_json as j) select 1 from t)", "x", "to_json"),
    (
        "select l.j from {t} x cross join lateral (with t as (select x.to_json as j) select j from t) l",
        "x",
        "to_json",
    ),
    ("select (select (with t as (select x.to_json as j) select j from t)) from {t} x", "x", "to_json"),
    # A q PostgreSQL does not see, a VALUES under LATERAL, no source named q, three parts, a source in scope.
    (
        "select (select d.j from (select 1 as to_json) x, (select x.to_json as j) d) from {t} x",
        "x",
        "to_json",
    ),
    ("select x.to_json from {t} y cross join lateral (values (1)) x", "x", "to_json"),
    ("select {c}.to_json from {t}", "{c}", "to_json"),  # PostgreSQL: missing FROM-clause entry
    ("select {s}.{t}.to_json from {s}.{t}", "{t}", "to_json"),
    ("select x.row_to_json from {t} x", "x", "row_to_json"),
    ("select x.pg_typeof from {t} x", "x", "pg_typeof"),
    ("select x.to_json from {t} x(a)", "x", "to_json"),  # a table renamed: the guard comes first
]


@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize(("form", "source", "name"), GUARDED)
def test_a_name_of_f_is_refused_by_the_guard_whatever_its_source(no_connection, side, form, source, name):
    analyse, names = SIDES[side]
    with pytest.raises(Refused) as refusal:
        analyse(form.format(**names))
    source = source.format(**names)
    assert refusal.value.rule is Rule.FUNCTION
    assert str(refusal.value) == (
        f"function: {name} takes a row: {source}.{name} may call {name}({source}), out of the whitelist"
    )


# G (decision of Marc, 24 November 2026): F, record, and the names of the types a row of the query may have,
# the five views and the tables of RAW_COLUMNS. PostgreSQL reads q.record, or q.v_stock_niveau, as a
# conversion of the row q, without a call: a whole row (journal of lot 2, t.record gives the row).
WHOLE_ROWS = [
    ("select t.record from (select 1 as a) t", "t", "record"),
    ("select t.record from (select 'record', {c} from {t}) t", "t", "record"),  # a column named by a literal
    ("select _0.record from (select 1 as a, 2 as b) _0, (select 1)", "_0", "record"),
    (
        "select (select l.v from (select 1 as id) r cross join lateral (select x.record as v) l, "
        "(select 1 as record) x) from (select 1 as id, 2 as b) x",
        "x",
        "record",
    ),
    ("select x.{t} from {t} x", "x", "{t}"),  # the type of its own row
    ("select x.v_ventes_jour from {t} x", "x", "v_ventes_jour"),
    ("select x.res_partner from {t} x", "x", "res_partner"),
    ("select x.record from {t} x(a)", "x", "record"),  # a table renamed: the guard comes first
    ("select x.{t} from {t} x(a)", "x", "{t}"),
]


@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize(("form", "source", "name"), WHOLE_ROWS)
def test_record_and_the_types_of_the_rows_are_refused_by_the_guard(no_connection, side, form, source, name):
    analyse, names = SIDES[side]
    with pytest.raises(Refused) as refusal:
        analyse(form.format(**names))
    name = name.format(**names)
    assert refusal.value.rule is Rule.COLUMN
    assert str(refusal.value) == (
        f"column: {source}.{name} may turn the row {source} into {name}: a whole row, not a column"
    )


def test_g_is_f_record_the_types_of_the_rows_and_concat():
    types = set(sandbox.VIEW_COLUMNS) | set(sandbox.RAW_COLUMNS)
    assert sandbox.ROW_FUNCTIONS | {"record"} | types | {"concat"} == sandbox.GUARD


# Suite S6 of QR2 (plan HITL-02 CP-06, lot 1, SEC-03): concat is in the whitelist, so out of F, but PostgreSQL
# reads q.concat as concat(q), the whole row q written as a text. G holds it.
CONCAT_CALLS = [
    ("select x.concat from {t} x", "x"),
    ("with c as (select 1 as a, 2 as b) select c.concat from c", "c"),
    ("select t.concat from (select 'concat') t", "t"),
]


@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize(("form", "source"), CONCAT_CALLS)
def test_q_concat_is_refused_by_the_guard_whatever_its_source(no_connection, side, form, source):
    analyse, names = SIDES[side]
    with pytest.raises(Refused) as refusal:
        analyse(form.format(**names))
    assert refusal.value.rule is Rule.COLUMN
    assert str(refusal.value) == (
        f"column: {source}.concat may call concat({source}): the whole row {source}, not a column"
    )


# Suite S6 of QR2: a star q.* used as a value is the whole row q (coalesce, a cast, a CASE, concat…), and
# concat(q.*) escapes the count of the concatenations (memory). The star stays allowed at the head of a select
# list, where PostgreSQL expands it into the columns of q, and in count(q.*), which counts rows.
STAR_AS_A_VALUE = [
    ("select coalesce(x.*) from {t} x", "x"),
    ("select coalesce(x.*, null) from {t} x", "x"),
    ("select cast(x.* as text) from {t} x", "x"),
    ("select x.*::text from {t} x", "x"),
    ("select case when true then x.* end from {t} x", "x"),
    ("select concat(x.*) from {t} x", "x"),
    ("select length(concat(x.*)) from {t} x", "x"),
    ("with c as (select 1 as a, 2 as b) select concat(c.*) from c", "c"),
    ("select (x.*) from {t} x", "x"),
    ("select x.* as r from {t} x", "x"),
    ("select count(distinct x.*) from {t} x", "x"),
    ("select (select coalesce(x.*)) from {t} x", "x"),
    ("select 1 from {t} x group by x.*", "x"),
    ("select 1 from {t} x order by x.*", "x"),
    ("select x.{c} from {t} x where x.* is not null", "x"),
]
STAR_IN_ITS_PLACE = [
    "select x.* from {t} x",
    "select x.{c}, x.* from {t} x",
    "select x.*, x.{c} from {t} x",
    "select * from {t}",
    "select count(*) from {t}",
    "select count(x.*) from {t} x",
    "select count(x.*) over () from {t} x",
    "select y.* from (select x.* from {t} x) y",
    "with c as (select x.* from {t} x) select count(c.*) from c",
    "select 1 from {t} x where exists (select x.* from {t} y)",
    "select x.* from {t} x union all select x.* from {t} x",
]


@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize(("form", "source"), STAR_AS_A_VALUE)
def test_a_star_used_as_a_value_is_refused(no_connection, side, form, source):
    analyse, names = SIDES[side]
    with pytest.raises(Refused) as refusal:
        analyse(form.format(**names))
    assert refusal.value.rule is Rule.COLUMN
    assert str(refusal.value) == (
        f"column: {source}.* used as a value is the whole row {source}: "
        f"it is allowed alone in a select list, or in count({source}.*)"
    )


@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize("form", STAR_IN_ITS_PLACE)
def test_a_star_at_the_head_of_a_select_list_or_counted_is_accepted(side, form):
    analyse, names = SIDES[side]
    analyse(form.format(**names))


def test_g_holds_no_column_of_the_views_nor_of_the_raw_schema():
    columns = {name for names in sandbox.VIEW_COLUMNS.values() for name in names.split()}
    columns |= {name for names in sandbox.RAW_COLUMNS.values() for name in names.split()}
    assert sandbox.ROW_FUNCTIONS and not columns & sandbox.GUARD


@pytest.mark.parametrize("name", sorted(sandbox.ROW_FUNCTIONS))
def test_no_name_of_f_is_a_call_of_the_whitelist(name):
    assert not sandbox._whitelisted(name)
    with pytest.raises(Refused) as refusal:
        sandbox.analyse(f"select {name}(article) from v_stock_niveau")
    assert refusal.value.rule is Rule.FUNCTION


@pytest.mark.parametrize("name", ["count", "concat", "rank", "lag", "first_value"])
def test_a_function_of_the_whitelist_that_takes_a_row_is_out_of_f(name):
    assert sandbox._whitelisted(name) and name not in sandbox.ROW_FUNCTIONS


@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize(
    "form",
    [
        "select (with t as (select {s}.{t}.{c} as j) select j from t) from {s}.{t}",
        "select {s}.{t}.{c} from {s}.{t}",  # PostgreSQL reads s.t.c on a table without alias only
    ],
)
def test_a_name_of_three_parts_is_refused(no_connection, side, form):
    analyse, names = SIDES[side]
    with pytest.raises(Refused) as refusal:
        analyse(form.format(**names))
    assert refusal.value.rule is Rule.COLUMN
    assert "more than two parts" in str(refusal.value)


@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize(
    "form",
    [
        "select (with t as (select x.{c} as j) select j from t) from {t} x",
        "select (select y.{c} from {t} y where y.{c} = x.{c}) from {t} x",
        "select (select x.{c} from {t} x) from {t} x",  # the inner x hides the outer one
        "select l.j from {t} x cross join lateral (select x.{c} as j) l",
        "select 1 from {t} a join {t} b on exists (select 1 where a.{c} = b.{c})",
        "select x.{c} from {t} x where x.{c} in (select y.{c} from {t} y where y.{c} = x.{c})",
        "select a.{c} from ({t} a join {t} b on a.{c} = b.{c})",  # a join in parentheses
    ],
)
def test_a_nested_name_that_is_a_column_of_its_source_is_accepted(side, form):
    analyse, names = SIDES[side]
    analyse(form.format(**names))


@pytest.mark.parametrize(
    ("side", "query"),
    [
        ("vues", "select j.stock_en_main from (v_stock_niveau a join v_ventes_jour b "
                 "on a.article_id = b.article_id) as j"),
        ("brut", "select j.name from (res_company a join res_partner b on a.id = b.company_id) as j"),
    ],
)  # fmt: skip
def test_an_aliased_join_in_parentheses_is_accepted(side, query):
    """The regression of the third review: the ON of a join in parentheses sees its sources."""
    SIDES[side][0](query)


@pytest.mark.parametrize(
    "query",
    [
        "select (select _0.id from (select 1 as x)) from res_company as _0",
        "select (select _0.id from (values (1))) from res_company as _0",
    ],
)
def test_an_alias_made_up_by_qualify_is_no_source(query):
    """PostgreSQL does not see the alias qualify gives a subquery without one (_0): it reads the outer _0."""
    sandbox.analyse_raw(query, sandbox.PERIMETER)


# Queries PostgreSQL accepts (checked on literals, journal of lot 2), that former checks of columns refused.
@pytest.mark.parametrize(
    "query",
    [
        "select 1 from ((select 1 as z) s join res_company a on a.id = s.z) as j",
        "select 1 from ((res_partner a join res_company b on a.company_id = b.id) as j "
        "join res_partner c on c.id = j.company_id) as k",
        "select 1 from ((res_company c join res_partner b on c.id = b.company_id) as j "
        "join res_partner c on c.name = 'x')",  # the inner c is hidden by j
        "select p.name from res_partner p where exists "
        "(select 1 from sale_order p join res_partner c on p.partner_id = c.id)",  # the inner p
        "select (select 1 from (res_partner a join res_partner b on a.name = b.name) j) from res_company a",
        "select _0.id from res_company _0, (select 1 as x)",  # qualify would name the subquery _0 too
    ],
)
def test_a_raw_query_postgresql_accepts_is_accepted(query):
    sandbox.analyse_raw(query, sandbox.PERIMETER)


def test_the_raw_analysis_refuses_a_table_whose_columns_it_does_not_know():
    with pytest.raises(ValueError, match="res_users"):
        sandbox.analyse_raw("select 1", {"res_company", "res_users"})


def test_the_raw_sandbox_reads_the_tables_of_the_perimeter():
    assert sandbox.PERIMETER is evaluation.PERIMETER  # one list, that of the sql_brut (decision 9 of CP-05)
    executed = sandbox.analyse_raw("select p.default_code from product_product p", sandbox.PERIMETER)
    assert executed == 'SELECT "p"."default_code" FROM "public"."product_product" AS "p"'


@pytest.mark.parametrize(
    "dsn",
    [
        "host=127.0.0.1 port=5433 dbname=mizan20 user=mizan_copilot_brut password=x",
        "host=127.0.0.1 port=5433 dbname=postgres user=mizan_copilot_brut password=x",
        "host=127.0.0.1 port=5433 user=mizan_copilot_brut password=x",  # the base left to PGDATABASE
        "postgresql://mizan_copilot_brut:x@127.0.0.1:5433/mizan20",
    ],
)
def test_a_connection_to_another_base_than_mizan20_hist_is_refused(no_connection, dsn):
    with pytest.raises(Refused) as refusal:
        sandbox.run_raw("select id from stock_move", dsn)
    assert refusal.value.rule is Rule.BASE
    assert "x" not in str(refusal.value).split()  # never the password


@pytest.mark.parametrize(
    "dsn",
    [
        "host=127.0.0.1 port=5433 user=mizan_copilot_brut motdepasse-secret-de-test",
        "host='127.0.0.1 dbname=mizan20_hist password=secret-de-test",  # a quote never closed
        "dbname=mizan20_hist password secret-de-test",
    ],
)
def test_a_malformed_raw_dsn_is_refused_without_quoting_any_piece_of_it(no_connection, dsn):
    """Suite S9 of QR2: libpq quotes the piece it cannot read, which may be the password."""
    with pytest.raises(Refused) as refusal:
        sandbox.run_raw("select id from stock_move", dsn)
    assert refusal.value.rule is Rule.BASE
    message = str(refusal.value)
    assert message == "base: the connection of the raw sandbox is malformed: it must name mizan20_hist"
    pieces = {piece for piece in re.split(r"[\s=']+", dsn) if piece and piece != sandbox.RAW_BASE}
    assert not any(piece in message for piece in pieces)


def test_the_raw_dsn_comes_from_the_environment_then_from_the_env_file(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(f"MIZAN_COPILOT_DSN=postgresql://vues\nMIZAN_COPILOT_BRUT_DSN={DSN}\n", "utf-8")
    monkeypatch.setattr(sandbox, "ENV_FILE", env_file)
    monkeypatch.delenv("MIZAN_COPILOT_BRUT_DSN", raising=False)
    assert sandbox.raw_dsn() == DSN
    monkeypatch.setenv("MIZAN_COPILOT_BRUT_DSN", "postgresql://environnement")
    assert sandbox.raw_dsn() == "postgresql://environnement"
    monkeypatch.delenv("MIZAN_COPILOT_BRUT_DSN")
    monkeypatch.setattr(sandbox, "ENV_FILE", tmp_path / "absent.env")
    with pytest.raises(RuntimeError, match=r"MIZAN_COPILOT_BRUT_DSN .*\.env\.example"):
        sandbox.raw_dsn()


def test_the_raw_sandbox_runs_on_its_own_dsn_by_default(monkeypatch):
    monkeypatch.setenv("MIZAN_COPILOT_BRUT_DSN", "host=127.0.0.1 port=5433 dbname=mizan20 user=u password=p")
    monkeypatch.setenv("MIZAN_COPILOT_DSN", DSN)  # never the DSN of the views
    monkeypatch.setattr(psycopg, "connect", lambda *args, **kwargs: pytest.fail("connected"))
    with pytest.raises(Refused) as refusal:
        sandbox.run_raw("select id from stock_move")
    assert refusal.value.rule is Rule.BASE


@pytest.mark.odoo
@pytest.mark.skipif(
    os.environ.get("MIZAN_ODOO_TESTS") != "1",
    reason="needs mizan20_hist and MIZAN_COPILOT_BRUT_DSN (prerequisite of Marc): MIZAN_ODOO_TESTS=1",
)
class TestOnMizan20Hist:
    def test_a_query_of_the_perimeter_runs_as_the_raw_role_without_companies(self):
        result = sandbox.run_raw("select count(*) from stock_move")
        assert result.columns == ["count"] and result.rows[0][0] > 0 and not result.truncated
        settings = "current_user, current_database(), current_setting('transaction_read_only'), "
        settings += "current_setting('statement_timeout'), current_setting('mizan.company_ids', true)"
        rows = sandbox._execute_raw(f"select {settings}", sandbox.raw_dsn()).rows
        assert rows == [("mizan_copilot_brut", "mizan20_hist", "on", "5s", None)]

    def test_a_column_not_granted_is_refused_by_postgresql(self):
        with pytest.raises(Refused, match="permission denied for table stock_move") as refusal:
            sandbox.run_raw("select write_date from stock_move")
        assert refusal.value.rule is Rule.DATABASE

    def test_at_most_1000_rows_are_read_and_the_truncation_is_flagged(self):
        result = sandbox.run_raw("select a.id, b.id from stock_move a, stock_move b")
        assert (len(result.rows), result.truncated) == (1000, True)

    def test_a_write_and_a_long_query_are_stopped_by_postgresql(self):
        with pytest.raises(Refused, match="read-only transaction"):
            sandbox._execute_raw("select lo_create(0)", sandbox.raw_dsn())
        start = time.perf_counter()
        with pytest.raises(Refused, match="statement timeout"):
            sandbox._execute_raw("select pg_sleep(6)", sandbox.raw_dsn())
        assert time.perf_counter() - start < 6


@pytest.mark.odoo
@pytest.mark.skipif(
    os.environ.get("MIZAN_ODOO_TESTS") != "1",
    reason="needs mizan20, mizan20_hist and the DSN of both roles (prerequisite of Marc): MIZAN_ODOO_TESTS=1",
)
@pytest.mark.parametrize("base", ["mizan20", sandbox.RAW_BASE])
def test_f_is_the_list_of_the_catalog_of_each_base(base):
    """F, frozen in sandbox.py, recomputed on the catalog of each base (suite S7 of QR2).

    On mizan20, the base the service reads, as mizan_copilot; on mizan20_hist, as both roles (decision of
    Marc, 24 November 2026). Read only, in a transaction rolled back.
    """
    views = make_conninfo(sandbox.copilot_dsn(), dbname=base)
    found = {row[0] for row in sandbox._execute(sandbox.ROW_FUNCTIONS_SQL, [1], dsn=views).rows}
    if base == sandbox.RAW_BASE:
        found |= {row[0] for row in sandbox._execute_raw(sandbox.ROW_FUNCTIONS_SQL, sandbox.raw_dsn()).rows}
    assert {name for name in found if not sandbox._whitelisted(name)} == sandbox.ROW_FUNCTIONS


# The whitelisted functions that take a row (suite of the review of lot 1 of plan HITL-02-CP-06): concat, in
# G; count, which returns an integer; and eight windows and ordered-set aggregates, which PostgreSQL refuses
# without OVER or WITHIN GROUP. A new function of this kind fails the test below.
WHITELISTED_ROW_FUNCTIONS = frozenset({"concat", "count"})
WINDOWS_AND_ORDERED_SETS = frozenset(
    {"first_value", "last_value", "lag", "lead", "rank", "dense_rank", "percent_rank", "cume_dist"}
)


@pytest.mark.odoo
@pytest.mark.skipif(
    os.environ.get("MIZAN_ODOO_TESTS") != "1",
    reason="needs mizan20, mizan20_hist and the DSN of both roles (prerequisite of Marc): MIZAN_ODOO_TESTS=1",
)
@pytest.mark.parametrize("base", ["mizan20", sandbox.RAW_BASE])
def test_the_whitelisted_functions_that_take_a_row_are_named(base):
    """The functions of the catalog that take a row and that the analysis accepts, on each base.

    Read only, in a transaction rolled back. Each one is checked: ``q.concat`` is refused by G, ``count(q.*)``
    returns an integer, and each window or ordered-set aggregate written ``q.n`` is stopped by PostgreSQL.
    """
    views = make_conninfo(sandbox.copilot_dsn(), dbname=base)
    found = {row[0] for row in sandbox._execute(sandbox.ROW_FUNCTIONS_SQL, [1], dsn=views).rows}
    if base == sandbox.RAW_BASE:
        found |= {row[0] for row in sandbox._execute_raw(sandbox.ROW_FUNCTIONS_SQL, sandbox.raw_dsn()).rows}
    whitelisted = {name for name in found if sandbox._whitelisted(name)}
    assert whitelisted == WHITELISTED_ROW_FUNCTIONS | WINDOWS_AND_ORDERED_SETS
    assert "concat" in sandbox.GUARD
    with pytest.raises(Refused) as refusal:
        sandbox.analyse("select q.concat from v_stock_niveau q")
    assert refusal.value.rule is Rule.COLUMN
    counted = sandbox._execute("select count(q.*) from mizan_analytics.v_stock_niveau q", [1], dsn=views)
    assert type(counted.rows[0][0]) is int
    for name in sorted(WINDOWS_AND_ORDERED_SETS):
        with pytest.raises(Refused, match="OVER|WITHIN GROUP") as refusal:
            sandbox._execute(f"select q.{name} from mizan_analytics.v_stock_niveau q", [1], dsn=views)
        assert refusal.value.rule is Rule.DATABASE, name
