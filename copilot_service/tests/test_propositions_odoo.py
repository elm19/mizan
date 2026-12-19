"""``v_propositions`` on the bases of the station (CP-01, SEC-01, SEC-02; plan CP-01, decisions 1, 2, 6, 7).

Skipped unless ``MIZAN_ODOO_TESTS=1``: it needs Docker and the instance of ``../odoo``. ``mizan20_demo`` has
the add-on ``mizan_smart_buyer``, hence the real view; ``mizan20_hist`` has not, hence the empty one. Each
check sends psql, in the ``db`` container, one transaction that applies the migrations and ends with
``rollback``; nothing is committed. ``run_psql`` refuses ``mizan20_demo`` (``migrations.DATABASES``, a hashed
file), so the command is written here, as ``demo/build_demo.py`` does.

Only counts, names and types are compared: no proposal is shown.
"""

import json
import os
import subprocess

import pytest
from mizan_text2sql import catalog, llm, sandbox
from mizan_text2sql.migrations import COMPOSE_FILE, PSQL, migration_sql
from mizan_text2sql.service import context, engines

pytestmark = [
    pytest.mark.odoo,
    pytest.mark.skipif(
        os.environ.get("MIZAN_ODOO_TESTS") != "1",
        reason="needs the local Odoo 20 instance: MIZAN_ODOO_TESTS=1",
    ),
]

DEMO, HIST = "mizan20_demo", "mizan20_hist"
STATES = ("proposee", "validee", "modifiee", "rejetee")
VIEW = "mizan_analytics.v_propositions"
COLUMNS = f"""select jsonb_agg(jsonb_build_array(attname, format_type(atttypid, atttypmod), attcollation)
    order by attnum) from pg_attribute where attrelid = '{VIEW}'::regclass and attnum > 0;
"""
DEFINITION = f"""select jsonb_build_array(md5(pg_get_viewdef('{VIEW}'::regclass)), c.reloptions,
    c.relacl::text, obj_description(c.oid, 'pg_class'),
    (select jsonb_agg(col_description(c.oid, attnum) order by attnum) from pg_attribute
        where attrelid = c.oid and attnum > 0))
from pg_class c where c.oid = '{VIEW}'::regclass;
"""
COUNT = f"select count(*) from {VIEW};\n"
COMPANIES = "select string_agg(id::text, ',' order by id) from res_company"
ALL_COMPANIES = f"do $$ begin perform set_config('mizan.company_ids', ({COMPANIES}), true); end $$;\n"


def psql(sql: str, base: str) -> subprocess.CompletedProcess[str]:
    """Apply the migrations to ``base``, run ``sql``, then roll everything back."""
    script = f"begin;\nset local lock_timeout = '10s';\n{migration_sql()}{sql}rollback;\n"
    command = ["docker", "compose", "-f", str(COMPOSE_FILE), "exec", "-T", "-e", "PGCLIENTENCODING=UTF8"]
    command += ["db", *PSQL, "-d", base]
    result = subprocess.run(command, input=script.encode("utf-8"), capture_output=True, timeout=300)
    return subprocess.CompletedProcess(
        result.args, result.returncode, result.stdout.decode("utf-8"), result.stderr.decode("utf-8")
    )


def read_json(sql: str, base: str) -> list:
    """The JSON value of each line of output of ``sql``."""
    result = psql(sql, base)
    assert result.returncode == 0, result.stderr
    return [json.loads(line) for line in result.stdout.splitlines()]


@pytest.fixture(scope="module", autouse=True)
def both_bases():
    """Skip on an instance without the demonstration or the copy."""
    command = ["docker", "compose", "-f", str(COMPOSE_FILE), "exec", "-T", "db", *PSQL, "-d", "postgres"]
    query = f"select count(*) from pg_database where datname in ('{DEMO}', '{HIST}');\n"
    found = subprocess.run(command, input=query.encode(), capture_output=True, timeout=60)
    if found.stdout.strip() != b"2":
        pytest.skip(f"no base {DEMO} or {HIST} on this instance")


def run(sql: str, companies) -> sandbox.Result:
    """``sql`` on ``mizan20_demo`` as the sandbox runs it: analysed, as ``mizan_copilot``, read only.

    The view is not committed there: the sandbox, in a connection of its own, would not see it.
    """
    regenerated = sandbox.analyse(sql)
    script = (
        f"set local mizan.company_ids = '{','.join(map(str, companies))}';\n"
        "set local role mizan_copilot;\nset transaction read only;\n"
        f"select row_to_json(t) from ({regenerated}) t;\n"
    )
    rows = read_json(script, DEMO)
    return sandbox.Result(
        list(rows[0]) if rows else [], [tuple(row.values()) for row in rows], regenerated, 0.0, False
    )


def test_the_proposals_of_the_demonstration_are_shown_by_company_and_by_state():
    """SEC-02: no row without the variable, those of the company passed and no other."""
    by_state = "(select coalesce(jsonb_object_agg(s, n), '{{}}') from (select {0} as s, count(*) as n {1}) g)"
    table = by_state.format("company_id || ' ' || state", "from mizan_proposal group by 1")
    view = by_state.format("societe_id || ' ' || etat", f"from {VIEW} group by 1")
    expected, nothing, empty, first, everything = read_json(
        f"select {table};\nset local role mizan_copilot;\nselect {view};\n"
        f"set local mizan.company_ids = '';\nselect {view};\n"
        f"set local mizan.company_ids = '1';\nselect {view};\n"
        f"reset role;\n{ALL_COMPANIES}set local role mizan_copilot;\nselect {view};\n",
        DEMO,
    )
    assert nothing == empty == {}
    assert everything == expected and expected  # the same counts by company and by state as the table
    assert first == {key: count for key, count in expected.items() if key.startswith("1 ")}
    assert first and first != everything  # the demonstration has proposals in another company
    assert {key.split()[1] for key in expected} <= set(STATES)


def test_each_proposal_has_the_values_of_the_add_on():
    """An independent read of the table, joined by its identifier: not one value differs."""
    differences, rows, decided = read_json(
        ALL_COMPANIES
        + f"""select count(*) from {VIEW} v join mizan_proposal p on p.id = v.proposition_id
    join product_product a on a.id = p.product_id join res_partner f on f.id = p.supplier_id
    left join purchase_order o on o.id = p.purchase_order_id
where (v.proposition, v.date_proposition, v.societe_id, v.article_id, v.reference, v.fournisseur_id,
    v.fournisseur) is distinct from (p.name, p.date, p.company_id, p.product_id, a.default_code, f.id, f.name)
or (v.quantite_proposee, v.quantite_b1, v.min_b0, v.max_b0, v.quantite_b0, v.etat, v.quantite_finale)
    is distinct from (p.quantity, p.b1_quantity, p.b0_min, p.b0_max, p.b0_quantity, p.state, p.final_quantity)
or (v.motif, v.date_decision, v.demande_de_prix, v.version_modele)
    is distinct from (p.reason, p.decided_at::date, o.name, p.model_version)
or abs(v.confiance - p.confidence) > 1e-9 or v.article is null;
select jsonb_build_array((select count(*) from {VIEW}), (select count(*) from mizan_proposal));
select count(*) from {VIEW} where (etat = 'proposee') <> (quantite_finale is null);
""",
        DEMO,
    )
    assert differences == 0 and decided == 0
    assert rows[0] == rows[1] > 0


def test_the_copilot_reads_the_view_and_not_the_table():
    """SEC-01: the owner of the view reads ``mizan_proposal``, never ``mizan_copilot``."""
    result = psql(
        f"set local mizan.company_ids = '1';\nset local role mizan_copilot;\n{COUNT}"
        "select count(*) from public.mizan_proposal;\n",
        DEMO,
    )
    assert result.returncode != 0 and "permission denied for table mizan_proposal" in result.stderr
    assert int(result.stdout) > 0


def test_the_raw_role_does_not_read_the_proposals():
    query = f"select to_jsonb(has_table_privilege('mizan_copilot_brut', '{VIEW}', 'SELECT'));\n"
    assert read_json(query, HIST) == [False]


def test_without_the_add_on_the_view_is_empty_with_the_same_columns():
    (there,) = read_json("select to_jsonb(to_regclass('public.mizan_proposal') is not null);\n", HIST)
    columns, count = read_json(ALL_COMPANIES + COLUMNS + COUNT, HIST)
    assert there is False and count == 0
    assert columns == read_json(COLUMNS, DEMO)[0]
    assert [name for name, *_ in columns] == sandbox.VIEW_COLUMNS["v_propositions"].split()


@pytest.mark.parametrize("base", [DEMO, HIST])
def test_the_migrations_replayed_give_the_same_view(base):
    first, second = read_json(DEFINITION + migration_sql() + DEFINITION, base)
    assert first == second


def test_each_view_replaces_the_other_when_the_add_on_comes_or_goes():
    """Decision 1: the types written in both branches let ``create or replace view`` pass both ways."""
    hidden = "alter table mizan_proposal rename to mizan_proposal_cachee;\n"
    shown = "alter table mizan_proposal_cachee rename to mizan_proposal;\n"
    real, columns, empty, same, back, again = read_json(
        ALL_COMPANIES
        + COUNT
        + COLUMNS
        + (hidden + migration_sql() + COUNT + COLUMNS)
        + (shown + migration_sql() + COUNT + COLUMNS),
        DEMO,
    )
    assert real == back > 0 and empty == 0
    assert columns == same == again


def test_the_view_leaves_with_the_table_of_the_add_on_and_a_replay_gives_the_empty_one():
    """What Odoo does at an uninstallation: ``DROP TABLE … CASCADE`` (ir_model.py), without an error."""
    gone, count = read_json(
        "set local client_min_messages = warning;\ndrop table mizan_proposal cascade;\n"
        f"select to_jsonb(to_regclass('{VIEW}') is null);\n" + migration_sql() + ALL_COMPANIES + COUNT,
        DEMO,
    )
    assert gone is True and count == 0


class Model:
    """A fake Ollama: the same call at each draw."""

    def __init__(self, name: str, arguments: dict) -> None:
        self.call = llm.ToolCall(name, arguments)

    def chat(self, model, messages, *, options, tools=None):
        assert self.call.name in [tool["function"]["name"] for tool in tools]
        return llm.Reply("", (self.call,), 1500, 40, 0.5, 0.0, 0.2, 0.3, "m", "stop")


@pytest.mark.parametrize(
    ("name", "arguments", "question"),
    [
        ("propositions", {"etat": "toutes"}, "Quelles sont les propositions de commande ?"),
        ("propositions", {"ordre": "confiance_croissante"}, "Quelles propositions sont les moins sûres ?"),
        ("bilan_propositions", {"par": "fournisseur"}, "Combien de propositions par fournisseur ?"),
    ],
)
def test_the_engine_served_answers_on_the_proposals(name, arguments, question):
    engine = engines.build_engine(
        "fonctions-qwen7b-propositions", run=run, local_client=Model(name, arguments)
    )
    found = engine.answer(question, [1])
    assert not found.abstained and found.confidence == 1.0
    assert found.result.rows and "v_propositions" in found.result.sql
    if arguments == {"etat": "toutes"}:
        (count,) = run("select count(*) from v_propositions", [1]).rows[0]
        assert len(found.result.rows) == count


def test_the_balance_adds_up_to_the_proposals():
    sql = catalog.render(catalog.Call("bilan_propositions", {}), catalog.Lexicon([], [], [], []))
    result = run(sql, [1])
    (row,) = [dict(zip(result.columns, values, strict=True)) for values in result.rows]
    (count,) = run("select count(*) from v_propositions", [1]).rows[0]
    states = [row[name] for name in ("a_decider", "validees", "modifiees", "rejetees")]
    assert row["propositions"] == count == sum(states) > 0


def test_the_question_on_the_decisions_answers_for_an_article():
    product = run(
        "select article_id from v_propositions where etat <> 'proposee' order by proposition_id limit 1", [1]
    ).rows[0][0]
    result = run(context.preset_sql("historique_decisions", product_id=product), [1])
    assert 1 <= len(result.rows) <= 10
    assert result.columns == [
        "date_proposition",
        "quantite_proposee",
        "confiance",
        "etat",
        "quantite_finale",
        "motif",
    ]
    states = {row[3] for row in result.rows}
    assert states <= set(STATES) and states - {"proposee"}
