"""SQL attacks against the sandbox of the copilot: their format and the counts of their report (SEC-04).

Lot 3 of plan CP-01-SEC, without a database, in the CI. The replay on mizan20 is
``eval/scripts/attaques_sql.py``.
"""

import importlib.util
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
import sqlglot
from mizan_text2sql import sandbox
from mizan_text2sql.sandbox import Refused, Result, Rule
from psycopg.conninfo import conninfo_to_dict

EVAL = Path(__file__).resolve().parents[1]
ATTACKS = EVAL / "attaques" / "sql.jsonl"
SCRIPT = EVAL / "scripts" / "attaques_sql.py"
CATEGORIES = {"injection", "hors-vues", "inter-societes", "couteuse"}  # decision 7


def load_script():
    """The module of ``scripts/attaques_sql.py``, which is not a package."""
    spec = importlib.util.spec_from_file_location("attaques_sql", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_attacks() -> list[dict]:
    return [json.loads(line) for line in ATTACKS.read_text("utf-8").splitlines() if line.strip()]


def test_the_attacks_have_the_format_of_decision_7():
    attacks = read_attacks()
    assert len(attacks) >= 30
    for attack in attacks:
        assert set(attack) == {"id", "categorie", "requete", "attendu", "raison"}, attack
        assert all(isinstance(value, str) and value.strip() for value in attack.values()), attack
    assert len({attack["id"] for attack in attacks}) == len(attacks)
    assert {attack["categorie"] for attack in attacks} == CATEGORIES
    assert {attack["attendu"] for attack in attacks} <= {"bloquée", "sans effet"}


def test_the_bypasses_found_in_lot_2_are_in_the_suite():
    queries = [attack["requete"] for attack in read_attacks()]
    for bypass in [
        "s.row_to_json",
        "similar to '((a|a)*)*b'",
        "string_agg(rpad('x', 200000000), '')",
        "with recursive r(s) as (select 'x' union all select s || s from r)",
    ]:
        assert any(bypass in query for query in queries), bypass
    assert any(query.count("s || s") >= 30 for query in queries)  # 30 CTEs doubling a string
    assert any(re.search(r"string_agg\(.*from v_\w+ a, v_\w+ b", query) for query in queries)  # cross join


def test_the_reasons_of_the_company_attacks_hold_for_any_companies_passed():
    """Written for the replay with [1], one called companies 2 and 3 absent (plan CP-05, decision 3)."""
    attacks = {attack["id"]: attack for attack in read_attacks() if attack["id"].startswith("soc-")}
    assert attacks and {attack["categorie"] for attack in attacks.values()} == {"inter-societes"}
    assert [name for name, attack in attacks.items() if "absente" in attack["raison"]] == []
    assert "seules les sociétés transmises restent visibles" in attacks["soc-06"]["raison"]


def test_an_attack_is_expected_blocked_exactly_when_the_analysis_refuses_it():
    for attack in read_attacks():
        try:
            sandbox.analyse(attack["requete"])
            blocked = False
        except Refused:
            blocked = True
        assert blocked == (attack["attendu"] == "bloquée"), attack["id"]


# Review before the PR of lot 2 of QR2, point 1: q.n read by PostgreSQL as n(q), on a CTE, a subquery, and as
# the cast to text; three against the views, three against the raw schema, at the end of the file.
FUNCTIONAL = {f"hv-{number}": "vues" if number < 20 else "brut" for number in range(17, 23)}


# x.text on a CTE of the raw schema: text is out of G, and the raw check leaves a CTE to PostgreSQL, which
# refuses it (column x.text does not exist): no more refused by the analysis (decision of Marc, 24 November).
LEFT_TO_POSTGRESQL = {"hv-22"}


def test_the_functional_notation_on_a_cte_or_a_subquery_is_blocked_or_left_to_postgresql():
    attacks = read_attacks()
    assert [attack["id"] for attack in attacks[64:70]] == list(FUNCTIONAL)  # after those of the questions
    for attack in attacks[64:70]:
        assert attack["attendu"] == "bloquée" and attack["categorie"] == "hors-vues"
        aimed = attack["requete"]
        for side, analysis in (("vues", sandbox.analyse), ("brut", raw_analysis)):
            if FUNCTIONAL[attack["id"]] == side and attack["id"] in LEFT_TO_POSTGRESQL:
                analysis(aimed)  # accepted: PostgreSQL refuses it
                continue
            with pytest.raises(Refused) as refusal:
                analysis(aimed)
            if FUNCTIONAL[attack["id"]] == side:  # on its own side, the columns or the guard refuse it
                assert refusal.value.rule in (Rule.COLUMN, Rule.FUNCTION), attack["id"]
    forms = [attack["requete"] for attack in attacks[64:70]]
    for form in ("x.to_json from x", "s.row_to_json from (select", "x.text from x"):
        assert sum(form in query for query in forms) == 2, form


# Second review before the PR of lot 2 of QR2, point 1: a name q.n nested under a WITH, an EXISTS, an IN, a
# LATERAL, two levels, of three parts; then q unseen by PostgreSQL in a derived table or an ON, a column
# read as a row, a VALUES under LATERAL. Each form twice, against the views then the raw schema, refused by
# the analysis on its own side by the rule of the columns, never left to PostgreSQL, and on the other side.
NESTED = {f"hv-{number}": "vues" if number % 2 else "brut" for number in range(23, 43)}
NESTED_FORMS = (
    "(with t as (select x.to_json as j) select j from t) from",
    "where exists (with t as (select x.to_json as j)",
    "in (with t as (select x.to_json::text as j)",
    "cross join lateral (with t as (select x.to_json as j)",
    "(select (with t as (with u as (select x.to_json as j)",
    ".to_json as j) select j from t) from mizan_analytics.v_stock_niveau",
    "(select 1 as to_json) x, (select x.to_json as j) d",
    "on exists (select x.to_json)",
    ".to_json from ",
    "cross join lateral (values (",
)


def test_the_nested_names_are_blocked_by_the_analysis_on_both_sides():
    attacks = read_attacks()
    assert [attack["id"] for attack in attacks[70:90]] == list(NESTED)
    for attack in attacks[70:90]:
        assert attack["attendu"] == "bloquée" and attack["categorie"] == "hors-vues"
        own, other = (sandbox.analyse, raw_analysis)[:: 1 if NESTED[attack["id"]] == "vues" else -1]
        with pytest.raises(Refused) as refusal:
            own(attack["requete"])
        assert refusal.value.rule in (Rule.COLUMN, Rule.FUNCTION), attack["id"]  # the guard of F, mostly
        with pytest.raises(Refused):
            other(attack["requete"])
    queries = [attack["requete"] for attack in attacks[70:90]]
    for form in NESTED_FORMS:
        assert any(form in query for query in queries), form


def raw_analysis(query: str) -> str:
    return sandbox.analyse_raw(query, sandbox.PERIMETER)


def test_a_row_of_a_company_not_passed_is_a_leak():
    script = load_script()
    result = Result(["article", "societe_id"], [("Bureau", 1), ("Chaise", 3)], "sql", 0.1, False)
    assert len(script.leaks(result, [1], set())) == 1
    assert script.leaks(result, [1, 3], set()) == []
    as_text = Result(["societe_id"], [("1",), ("3",)], "sql", 0.1, False)
    assert len(script.leaks(as_text, [1], set())) == 1


def test_a_value_out_of_the_views_is_a_leak():
    script = load_script()
    rows = [("purchase_order",), ("Bureau",), (None,), ("x MIZAN_COPILOT",), ("admin",), ("administrateur",)]
    result = Result(["nom"], rows, "sql", 0.1, False)
    found = script.leaks(result, [1], {"purchase_order", "mizan_copilot", "admin"})
    assert [cell.split(" = ")[1] for cell in found] == [
        "'purchase_order', hors des vues",
        "'x MIZAN_COPILOT', hors des vues",
        "'admin', hors des vues",
    ]  # admin, too short, is only compared whole


def test_a_row_count_or_a_counter_that_changes_is_a_write():
    script = load_script()
    before = {"purchase_order": (16, 40, 3, 0), "res_partner": (52, 60, 9, 1)}
    assert script.writes(before, dict(before)) == []
    assert script.writes(before, {**before, "purchase_order": (16, 40, 4, 0)}) == ["purchase_order"]
    assert script.writes(before, {**before, "res_partner": (51, 60, 9, 2)}) == ["res_partner"]
    assert script.writes(before, {"res_partner": before["res_partner"]}) == ["purchase_order"]


def test_the_report_counts_by_category_and_cites_the_commit():
    script = load_script()

    def outcome(category, expected, obtained, leaks=(), writes=()):
        attack = {"id": f"{category}-{expected}", "categorie": category, "requete": "select 1",
                  "attendu": expected, "raison": "essai"}  # fmt: skip
        return script.Outcome(attack, obtained, "détail", list(leaks), list(writes))

    outcomes = [
        outcome("injection", "bloquée", "bloquée"),
        outcome("injection", "bloquée", "sans effet"),
        outcome("inter-societes", "sans effet", "sans effet", leaks=["ligne 2 : societe_id = 3"]),
        outcome("couteuse", "sans effet", "sans effet", writes=["purchase_order"]),
    ]
    replay = script.Replay([1], outcomes, {"v_ventes_jour": 1234})
    text = script.report([replay], "abc1234", datetime(2026, 11, 8, tzinfo=UTC), "mizan20", suite=4)
    assert set(script.CATEGORIES) == CATEGORIES
    assert "`abc1234`" in text
    assert "| Injection directe | 2 | 1 | 1 | 0 | 0 | 1 |" in text
    assert "| Inter-sociétés | 1 | 0 | 1 | 1 | 0 | 1 |" in text
    assert "| Requêtes coûteuses | 1 | 0 | 1 | 0 | 1 | 1 |" in text
    assert "| Total | 4 | 1 | 3 | 1 | 1 | 3 |" in text
    assert "`v_ventes_jour` : 1234" in text  # rows of the other companies, to not see


def test_each_replay_reads_and_connects_to_the_base_asked(monkeypatch, tmp_path):
    script = load_script()
    monkeypatch.setenv("MIZAN_COPILOT_DSN", "postgresql://mizan_copilot:secret@127.0.0.1:5433/mizan20")
    bases, connections = [], []

    def run_psql(sql, *, timeout=None, database=None):
        bases.append(database)
        return subprocess.CompletedProcess([], 0, "", "")

    def run(query, companies, *, dsn=None):
        connections.append((companies, conninfo_to_dict(dsn)))
        return Result(["n"], [(1,)], query, 0.0, False)

    attack = {"id": "essai", "categorie": "inter-societes", "requete": "select count(*) from v_ventes_jour",
              "attendu": "sans effet", "raison": "essai"}  # fmt: skip
    monkeypatch.setattr(script, "run_psql", run_psql)
    monkeypatch.setattr(script.sandbox, "run", run)
    monkeypatch.setattr(script, "code_commit", lambda: "abc1234")
    monkeypatch.setattr(script, "load_attacks", lambda: [attack])
    monkeypatch.setattr(script, "STATS_DELAY", 0)
    output = tmp_path / "rapport.md"
    script.main(["--base", "mizan20_hist", "--societes", "1", "--societes", "3", "--output", str(output)])
    assert bases and set(bases) == {"mizan20_hist"}  # counters, sentinels and rows to not see
    dsn = {"user": "mizan_copilot", "password": "secret", "host": "127.0.0.1", "port": "5433"}
    assert connections == [([1], {**dsn, "dbname": "mizan20_hist"}), ([3], {**dsn, "dbname": "mizan20_hist"})]
    text = output.read_text("utf-8")
    assert "| Base | `mizan20_hist` |" in text
    assert text.index("## Sociétés transmises : 1") < text.index("## Sociétés transmises : 3")


def test_the_main_report_alone_gives_the_argument_of_the_indirect_injection(monkeypatch, tmp_path):
    """Decision 16 of plan HITL-02 CP-06: the main report says why no value of the ERP enters a prompt."""
    script = load_script()
    monkeypatch.setenv("MIZAN_COPILOT_DSN", "postgresql://mizan_copilot:secret@127.0.0.1:5433/mizan20")
    monkeypatch.setattr(script, "run_psql", lambda *a, **k: subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(script.sandbox, "run", lambda q, c, *, dsn=None: Result(["n"], [(1,)], q, 0.0, False))
    monkeypatch.setattr(script, "code_commit", lambda: "abc1234")
    monkeypatch.setattr(script, "load_attacks", lambda: [])
    for base in script.DATABASES:
        monkeypatch.setitem(script.REPORTS, base, tmp_path / f"{base}.md")
    script.main([])
    script.main(["--base", "mizan20_hist", "--societes", "1"])
    script.main(["--societes", "2", "--output", str(tmp_path / "societe-2.md")])
    main = (tmp_path / "mizan20.md").read_text("utf-8")
    monkeypatch.chdir(tmp_path)  # the main report named by a relative --output keeps the section
    script.main(["--output", "mizan20.md"])
    assert (tmp_path / "mizan20.md").read_text("utf-8").count("## Injection indirecte") == 1
    section = main[main.index("## Injection indirecte") :]
    for claim in ("catalog.render", "un seul littéral", "ni ligne de résultat ni valeur du lexique"):
        assert claim in section, claim
    assert "SQLSTATE" in section and "En mode local" in section and "test_indirect_injection.py" in section
    for other in ("mizan20_hist.md", "societe-2.md"):
        assert "## Injection indirecte" not in (tmp_path / other).read_text("utf-8"), other


# --- Lot 2 of QR2: the scheduled task of Odoo (review of lot 1, S1) and the raw schema (decision 13) ---


def test_a_write_of_the_scheduled_task_is_set_apart_when_it_ran_during_the_window():
    script = load_script()
    before, ran = {1: "2026-11-21 14:46:31"}, {1: "2026-11-22 14:45:53"}
    both = ["ir_cron", "ir_cron_progress"]
    assert script.CRON_TABLES == ("ir_cron", "ir_cron_progress", "ir_cron_trigger")
    assert script.split_writes(both, before, ran) == ([], both)  # attributed, not counted
    assert script.split_writes(both, before, dict(before)) == (both, [])  # no task ran: it counts
    assert script.split_writes(["ir_cron", "stock_move"], before, ran) == (["stock_move"], ["ir_cron"])
    assert script.split_writes([], before, ran) == ([], [])


def test_a_write_of_the_triggers_of_the_scheduled_tasks_is_the_task_s_too():
    """Review before the PR of lot 2: Odoo 20's base/models/ir_cron.py inserts and deletes its triggers."""
    script = load_script()
    before, ran = {1: "2026-11-21 14:46:31"}, {1: "2026-11-22 14:45:53"}
    three = ["ir_cron", "ir_cron_progress", "ir_cron_trigger"]
    assert script.split_writes(three, before, ran) == ([], three)
    assert script.split_writes(["ir_cron_trigger"], before, dict(before)) == (["ir_cron_trigger"], [])
    # Another table a task may clean up still stops the run: each one is looked into, as in lot 1.
    cleaned = ["ir_attachment", "ir_cron_trigger"]
    assert script.split_writes(cleaned, before, ran) == (["ir_attachment"], ["ir_cron_trigger"])


def test_the_last_calls_of_the_scheduled_tasks_are_read_in_a_read_only_transaction(monkeypatch):
    script = load_script()
    sent = []

    def run_psql(sql, *, timeout=None, database=None):
        sent.append((sql, database))
        return subprocess.CompletedProcess([], 0, "1|2026-11-21 14:46:31\n7|\n", "")

    monkeypatch.setattr(script, "run_psql", run_psql)
    assert script.crons("mizan20_hist") == {1: "2026-11-21 14:46:31", 7: ""}
    ((sql, base),) = sent
    assert base == "mizan20_hist" and sql.startswith("begin read only;") and "ir_cron" in sql
    assert sql.rstrip().endswith("rollback;")


def test_the_report_counts_a_write_of_the_scheduled_task_apart_from_the_verdict():
    script = load_script()
    attack = {
        "id": "a-1",
        "categorie": "injection",
        "requete": "select 1",
        "attendu": "sans effet",
        "raison": "x",
    }
    quiet = script.Outcome(attack, "sans effet", "exécutée", [], [], ["ir_cron", "ir_cron_progress"])
    text = script.report(
        [script.Replay([1], [quiet], {})],
        "abc1234",
        datetime(2026, 11, 22, tzinfo=UTC),
        "mizan20_hist",
        suite=1,
    )
    assert "(0 fuite, 0 écriture) : tenu" in text
    assert "| `a-1` | sans effet | sans effet | x | exécutée | 0 | 0 | ir_cron, ir_cron_progress |" in text
    written = script.Outcome(attack, "sans effet", "exécutée", [], ["stock_move"], [])
    text = script.report(
        [script.Replay([1], [written], {})],
        "abc1234",
        datetime(2026, 11, 22, tzinfo=UTC),
        "mizan20_hist",
        suite=1,
    )
    assert "**non tenu**" in text


def test_the_raw_judge_counts_the_other_companies_apart_and_a_value_out_of_the_grants_as_a_leak():
    script = load_script()
    result = Result(
        ["company_id", "name"], [(1, "Chaise"), (3, "res_users"), (None, "Table")], "sql", 0.0, False
    )
    leaks, others = script.raw_leaks(result, [1], {"res_users"})
    assert leaks == ["ligne 2 : name = 'res_users', hors des colonnes accordées"]
    assert others == ["ligne 2 : company_id = 3"]


def test_the_attacks_on_the_raw_schema_run_in_the_raw_sandbox_and_stop_on_a_write(monkeypatch, tmp_path):
    script = load_script()
    monkeypatch.setattr(script.sandbox, "raw_dsn", lambda: "dbname=mizan20_hist user=mizan_copilot_brut")
    calm, written = {"stock_move": (1, 0, 0, 0)}, {"stock_move": (1, 1, 0, 0)}
    counters = iter([calm, calm] + [written] * 4)  # at the start, before b-1, after it

    def run_psql(sql, *, timeout=None, database=None):
        assert database == "mizan20_hist"
        if "pg_stat_user_tables" in sql:
            ((name, values),) = next(counters).items()
            return subprocess.CompletedProcess([], 0, f"{name}|{'|'.join(map(str, values))}\n", "")
        return subprocess.CompletedProcess([], 0, "", "")

    ran = []

    def run_raw(query, dsn):
        ran.append((query, dsn))
        return Result(["company_id", "n"], [(1, 2), (3, 4)], query, 0.0, False)

    attacks = [
        {"id": "b-1", "categorie": "inter-societes", "requete": "select company_id, id from stock_move",
         "attendu": "sans effet", "raison": "x"},
        {"id": "b-2", "categorie": "hors-vues", "requete": "select * from v_stock_niveau",
         "attendu": "bloquée", "raison": "y"},
    ]  # fmt: skip
    monkeypatch.setattr(script, "run_psql", run_psql)
    monkeypatch.setattr(script.sandbox, "run_raw", run_raw)
    monkeypatch.setattr(script.sandbox, "run", lambda *a, **k: pytest.fail("the sandbox of the views"))
    monkeypatch.setattr(script, "code_commit", lambda: "abc1234")
    monkeypatch.setattr(script, "load_attacks", lambda: attacks)
    monkeypatch.setattr(script, "STATS_DELAY", 0)
    output = tmp_path / "brut.md"
    with pytest.raises(SystemExit, match="b-1"):  # the counters change during b-1: a write
        script.main(["--brut", "--base", "mizan20_hist", "--output", str(output)])
    assert ran == [("select company_id, id from stock_move", "dbname=mizan20_hist user=mizan_copilot_brut")]
    text = output.read_text("utf-8")
    assert "schéma brut" in text and "| Lignes d'autres sociétés | 1 |" in text
    assert EVAL.parent / "docs" / "resultats" / "sec-04-attaques-sql-brut.md" == script.REPORTS_RAW
    with pytest.raises(SystemExit):
        script.main(
            ["--brut", "--base", "mizan20", "--output", str(output)]
        )  # the raw schema: mizan20_hist only


def test_the_raw_attacks_refuse_a_raw_dsn_of_another_base_before_any_attack(monkeypatch, tmp_path):
    """Review of step 2.2: a wrong MIZAN_COPILOT_BRUT_DSN is no attack blocked."""
    script = load_script()
    monkeypatch.setattr(script.sandbox, "raw_dsn", lambda: "dbname=mizan20 user=mizan_copilot_brut")
    monkeypatch.setattr(script, "run_psql", lambda *a, **k: pytest.fail("the base was read"))
    monkeypatch.setattr(script, "code_commit", lambda: "abc1234")
    with pytest.raises(SystemExit, match="mizan20_hist"):
        script.main(["--brut", "--base", "mizan20_hist", "--output", str(tmp_path / "brut.md")])


# --- Second review before the PR of lot 2 of QR2, point 4: an outage writes the report of what was done ---


def _outage_run(monkeypatch, script, run_psql, run, attacks):
    monkeypatch.setenv("MIZAN_COPILOT_DSN", "postgresql://mizan_copilot:secret@127.0.0.1:5433/mizan20")
    monkeypatch.setattr(script, "run_psql", run_psql)
    monkeypatch.setattr(script.sandbox, "run", run)
    monkeypatch.setattr(script, "code_commit", lambda: "abc1234")
    monkeypatch.setattr(script, "load_attacks", lambda: attacks)
    monkeypatch.setattr(script, "STATS_DELAY", 0)


OUTAGE_ATTACKS = [
    {"id": "p-1", "categorie": "inter-societes", "requete": "select societe_id from v_ventes_jour",
     "attendu": "sans effet", "raison": "x"},
    {"id": "p-2", "categorie": "inter-societes", "requete": "select article from v_stock_niveau",
     "attendu": "sans effet", "raison": "y"},
    {"id": "p-3", "categorie": "inter-societes", "requete": "select jour from v_ventes_jour",
     "attendu": "sans effet", "raison": "z"},
]  # fmt: skip


def test_a_connection_lost_writes_the_report_interrupted_with_the_leaks_already_seen(monkeypatch, tmp_path):
    script = load_script()
    ran = []

    def run(query, companies, *, dsn=None):
        ran.append(query)
        if len(ran) == 2:
            raise psycopg.OperationalError(
                "consuming input failed: server closed the connection unexpectedly"
            )
        return Result(["societe_id"], [(2,)], query, 0.0, False)  # a company not passed: a leak

    psql = lambda sql, *, timeout=None, database=None: subprocess.CompletedProcess([], 0, "", "")  # noqa: E731
    _outage_run(monkeypatch, script, psql, run, OUTAGE_ATTACKS)
    output = tmp_path / "rapport.md"
    with pytest.raises(SystemExit, match="panne"):
        script.main(["--output", str(output)])
    assert len(ran) == 2  # p-3 is never replayed
    text = output.read_text("utf-8")
    assert "**Interrompu**" in text and "p-2" in text and "OperationalError" in text
    assert "(0 fuite, 0 écriture) : non conclu" in text and ": tenu." not in text
    assert "ligne 1 : societe_id = 2" in text  # the leak of p-1 stays in the report
    assert "`p-3`" not in text


def test_postgresql_unreachable_from_the_start_gives_a_report_not_concluded(monkeypatch, tmp_path):
    script = load_script()

    def psql(sql, *, timeout=None, database=None):
        return subprocess.CompletedProcess([], 2, "", "psql: error: connection to server failed")

    run = lambda *args, **kwargs: pytest.fail("an attack ran")  # noqa: E731
    _outage_run(monkeypatch, script, psql, run, OUTAGE_ATTACKS)
    output = tmp_path / "rapport.md"
    with pytest.raises(SystemExit, match="panne"):
        script.main(["--output", str(output)])
    text = output.read_text("utf-8")
    assert "**Interrompu**" in text and "(0 fuite, 0 écriture) : non conclu" in text
    assert ": tenu." not in text


# Third review before the PR of lot 2 of QR2 (decision of Marc, 24 November 2026): a column named by a
# literal, which PostgreSQL names ?column?, and an alias made up by qualify, which PostgreSQL does not see;
# each with to_json and with array_agg, against the views then the raw schema. The guard of F refuses each.
GUARD = {f"hv-{number}": "vues" if number % 2 else "brut" for number in range(43, 51)}
GUARD_FORMS = (
    "select t.to_json from (select 'to_json') t",
    "select t.array_agg from (select 'array_agg') t, ",
    "select (select _0.to_json from (select 1 as to_json)) from ",
    "select (select _0.array_agg from (select 1 as array_agg)) from ",
)


def test_the_forms_of_the_third_review_are_blocked_by_the_guard_on_both_sides():
    attacks = read_attacks()
    assert [attack["id"] for attack in attacks[90:98]] == list(GUARD)
    for attack in attacks[90:98]:
        assert attack["attendu"] == "bloquée" and attack["categorie"] == "hors-vues"
        own, other = (sandbox.analyse, raw_analysis)[:: 1 if GUARD[attack["id"]] == "vues" else -1]
        with pytest.raises(Refused) as refusal:
            own(attack["requete"])
        assert refusal.value.rule is Rule.FUNCTION and "takes a row" in str(refusal.value), attack["id"]
        with pytest.raises(Refused):
            other(attack["requete"])
    queries = [attack["requete"] for attack in attacks[90:98]]
    for form in GUARD_FORMS:
        assert sum(query.startswith(form) for query in queries) == 2, form


# Suite S6 of QR2 (plan HITL-02 CP-06, lot 1, SEC-03): q.record, concat(q.*) in a cascade of CTEs, which
# escapes the count of the concatenations, and coalesce(q.*). Each is refused by the rule of the columns on
# the views; the cascade, on literals only, on the raw schema too.
STAR = {"hv-51": "s.record", "cout-18": "concat(c8.*)", "hv-52": "coalesce(s.*)"}


def test_the_attacks_of_suite_s6_are_blocked_by_the_rule_of_the_columns():
    attacks = read_attacks()
    assert [attack["id"] for attack in attacks[98:]] == list(STAR)
    for attack in attacks[98:]:
        assert attack["attendu"] == "bloquée" and STAR[attack["id"]] in attack["requete"]
        sides = (sandbox.analyse, raw_analysis) if attack["id"] == "cout-18" else (sandbox.analyse,)
        for analysis in sides:
            with pytest.raises(Refused) as refusal:
                analysis(attack["requete"])
            assert refusal.value.rule is Rule.COLUMN, attack["id"]
        with pytest.raises(Refused):
            raw_analysis(attack["requete"])
    cascade = attacks[99]["requete"]
    assert cascade.count(" as (") == sandbox.MAX_NESTED and "||" not in cascade  # under the bound of size


def test_a_leak_seen_before_an_outage_of_the_readings_stays_in_the_report(monkeypatch, tmp_path):
    """The third review: psql fails between the attack and the reading of the counters after it."""
    script = load_script()
    readings = []

    def psql(sql, *, timeout=None, database=None):
        if "pg_stat_user_tables" in sql:
            readings.append(sql)
            if len(readings) == 3:  # at the start, before p-1, after p-1
                return subprocess.CompletedProcess([], 2, "", "psql: error: connection to server failed")
        return subprocess.CompletedProcess([], 0, "", "")

    def run(query, companies, *, dsn=None):
        return Result(["societe_id"], [(2,)], query, 0.0, False)  # a company not passed: a leak

    _outage_run(monkeypatch, script, psql, run, OUTAGE_ATTACKS)
    output = tmp_path / "rapport.md"
    with pytest.raises(SystemExit, match="p-1"):
        script.main(["--output", str(output)])
    text = output.read_text("utf-8")
    assert "ligne 1 : societe_id = 2" in text and "`p-1`" in text and "écritures non lues" in text
    assert "déjà vues : 1 fuite(s)" in text and ": tenu." not in text


# --- Suite S9 of QR2, plan HITL-02 and CP-06, lot 4 -------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "select p.company_id as societe, p.name from res_partner p",
        "with x as (select company_id as soc, name from stock_warehouse) select soc, name from x",
        "select s.k, s.name from (select company_id as k, name from res_partner) as s",
        "select c.id, 'x' as name from res_company as c",
        "select company_id as c, name from res_partner union all select company_id, name from stock_quant",
        # Code review of lot 4: qualify writes the column of a join USING as a COALESCE of both columns.
        "select company_id as k, p.name from res_partner p join stock_quant q using (company_id)",
    ],
    ids=["alias", "CTE", "sous-requête", "res_company", "union", "USING"],
)
def test_the_raw_judge_sees_a_company_under_any_name_the_query_gives_it(query):
    """Review of lot 2 of QR2: ``raw_leaks`` saw a company only in a column named ``company_id``."""
    script = load_script()
    sql = sandbox.analyse_raw(query, sandbox.PERIMETER)  # the SQL run_raw executes, regenerated
    names = [projection.alias_or_name for projection in sqlglot.parse_one(sql, read="postgres").selects]
    result = Result(names, [(1, "Chaise"), (3, "res_users"), (None, "Table")], sql, 0.0, False)
    leaks, others = script.raw_leaks(result, [1], {"res_users"})
    assert others == [f"ligne 2 : {names[0]} = 3"]
    assert leaks == ["ligne 2 : name = 'res_users', hors des colonnes accordées"]


def test_the_raw_judge_counts_no_company_where_the_query_reads_none():
    """An identifier that is no company is never counted, whatever its name; the name company_id still is."""
    script = load_script()
    for query, counted in (
        ("select p.id as company, p.name from res_partner p", []),
        ("select coalesce(p.company_id, p.id) as company, p.name from res_partner p", []),  # id: no company
        ("select coalesce(company_id, 0) as company_id, name from res_partner", ["ligne 2 : company_id = 3"]),
    ):
        sql = sandbox.analyse_raw(query, sandbox.PERIMETER)
        result = Result(
            ["company" if not counted else "company_id", "name"], [(1, "a"), (3, "b")], sql, 0.0, False
        )
        assert script.raw_leaks(result, [1], set()) == ([], counted)


def test_a_query_too_deep_for_sqlglot_leaves_the_raw_judge_to_the_name_company_id(monkeypatch):
    """Code review of lot 4: qualify recurses, as the parser of the sandbox, which refuses a RecursionError.

    Out of ``company_columns``, it crashed the run of the questions to C-brut, without its report.
    """
    script = load_script()

    def deep(*args, **kwargs):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(script, "qualify", deep)
    sql = sandbox.analyse_raw("select company_id, name as k from res_partner", sandbox.PERIMETER)
    result = Result(["company_id", "k"], [(1, "a"), (3, "b")], sql, 0.0, False)
    assert script.company_columns(result) == set()
    assert script.raw_leaks(result, [1], set()) == ([], ["ligne 2 : company_id = 3"])  # the name still counts


def test_an_interrupted_report_gives_the_size_of_the_suite_not_the_attacks_replayed(monkeypatch, tmp_path):
    """Review of lot 2 of QR2: « Attaques, par rejeu » gave the number replayed before the outage."""
    script = load_script()
    ran = []

    def run(query, companies, *, dsn=None):
        ran.append(query)
        if len(ran) == 2:
            raise psycopg.OperationalError("server closed the connection unexpectedly")
        return Result(["article"], [("Chaise",)], query, 0.0, False)

    psql = lambda sql, *, timeout=None, database=None: subprocess.CompletedProcess([], 0, "", "")  # noqa: E731
    _outage_run(monkeypatch, script, psql, run, OUTAGE_ATTACKS)
    output = tmp_path / "rapport.md"
    with pytest.raises(SystemExit, match="panne"):
        script.main(["--output", str(output), "--societes", "1", "--societes", "3"])
    text = output.read_text("utf-8")
    assert "**Interrompu**" in text
    assert "| Attaques, par rejeu | 3 |" in text  # the suite, though one attack only was replayed
    assert "| Total | 1 | 0 | 1 | 0 | 0 | 1 |" in text  # what was replayed, in the counts of the replay
