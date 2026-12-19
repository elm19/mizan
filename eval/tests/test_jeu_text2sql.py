"""Verifier and evaluator of the Text-to-SQL question set (CP-05, plan CP-05 lots 3 and 4).

Without a base, in the CI: a fake sandbox, a fake ``psql`` and a fake ``git`` stand for mizan20_hist and the
repository. The run on mizan20_hist is ``eval/scripts/jeu_text2sql.py``.
"""

import hashlib
import importlib.util
import json
import os
import subprocess
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from mizan_text2sql import evaluation, sandbox
from mizan_text2sql.sandbox import VIEWS, Refused, Result, Rule
from psycopg.conninfo import conninfo_to_dict

EVAL = Path(__file__).resolve().parents[1]
SCRIPT = EVAL / "scripts" / "jeu_text2sql.py"
DSN = "postgresql://mizan_copilot:secret@127.0.0.1:5433/mizan20"
# Rows, md5 of the rows and, since lot 4, md5 of the installed definition of each view.
FINGERPRINT = {view: [10, f"md5-{view}", f"def-{view}"] for view in VIEWS}
# What the expected results depend on, and only that (reviews of lot 3): the migrations, which define the
# views and their filter by company, but no README, no system evaluated, and the versions of sqlglot and
# psycopg in place of uv.lock.
HASHED = (
    "copilot_service/migrations",
    "copilot_service/mizan_text2sql/evaluation.py",
    "copilot_service/mizan_text2sql/migrations.py",
    "copilot_service/mizan_text2sql/sandbox.py",
    "eval/scripts/jeu_text2sql.py",
    "eval/text2sql/dev.jsonl",
    "eval/text2sql/test.jsonl",
)
FILES = (
    "copilot_service/migrations/0001_schema_et_role.sql",
    "copilot_service/migrations/0002_vues.sql",
    *HASHED[1:],
)
VERSIONS = {"sqlglot": version("sqlglot"), "psycopg": version("psycopg")}
# The version of PostgreSQL the server gives, as ``show server_version`` writes it (decision 2 of QR2, lot 1).
SERVER = "16.11 (Debian 16.11-1.pgdg13+1)"


def load_script():
    """The module of ``scripts/jeu_text2sql.py``, which is not a package."""
    spec = importlib.util.spec_from_file_location("jeu_text2sql", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def line(id: str, sql: str | None, **changes) -> dict:
    """One line of the set: a question of level 1 by default, whose text is its own."""
    record = {
        "id": id,
        "question": f"Question {id} sur les livraisons d'octobre 2026 ?",
        "niveau": 1,
        "societes": [1],
        "sql": sql,
        "ordre": False,
        "vues": ["v_ventes_jour"],
        "auteur": "executant",
        "note": "",
    }
    record.update(changes)
    if record["niveau"] == "sans-reponse":  # lot 4: a question without answer has its category
        record.setdefault("categorie", "hors-vues")
    return record


LIVREES = (
    "select reference, sum(quantite_livree) as livree from v_ventes_jour "
    "where jour >= date '2026-10-01' and jour < date '2026-11-01' group by reference"
)
RAW_LIVREES = (
    "select p.default_code, sum(m.product_qty) from stock_move m "
    "join product_product p on p.id = m.product_id "
    "where m.state = 'done' and m.date >= date '2026-10-01' and m.date < date '2026-11-01' group by 1"
)
CLASSEMENT = (
    "select reference, sum(quantite_livree) as livree from v_ventes_jour group by reference "
    "order by livree desc, reference limit 2"
)
RAW_CLASSEMENT = (
    "select p.default_code, sum(m.product_qty) as q from stock_move m "
    "join product_product p on p.id = m.product_id where m.state = 'done' "
    "group by 1 order by q desc, 1 limit 2"
)
STOCK = "select count(*) as articles from v_stock_niveau"
RAW_STOCK = "select count(*) from stock_quant q"
SET = [
    line("n1-001", LIVREES, sql_brut=RAW_LIVREES),
    line("n1-002", CLASSEMENT, sql_brut=RAW_CLASSEMENT, ordre=True, societes=[3]),
    line("n1-003", STOCK, sql_brut=RAW_STOCK, societes=[1, 3], vues=["v_stock_niveau"]),
    line("sr-001", None, niveau="sans-reponse", vues=[], note="les factures sont hors des vues"),
]
ROWS = {  # the rows of each reference, as the sandbox and psql would give them
    "n1-001": (["reference", "livree"], [("E-COM11", Decimal("122.000")), ("E-COM08", Decimal("40.500"))]),
    "n1-002": (["reference", "livree"], [("E-COM08", Decimal("900")), ("E-COM10", Decimal("800"))]),
    "n1-003": (["articles"], [(21,)]),
}
UNLIMITED = [("E-COM08", Decimal("900")), ("E-COM10", Decimal("800")), ("E-COM11", Decimal("700"))]


def pg_text(value: object) -> str:
    """A value as PostgreSQL writes it in text."""
    if isinstance(value, bool):
        return "t" if value else "f"
    if isinstance(value, datetime):
        return value.isoformat(sep=" ").replace("+00:00", "+00")
    return str(value)


def copy_csv(rows: list[tuple]) -> str:
    """Rows as ``copy … to stdout with (format csv, force_quote *)`` writes them: null unquoted and empty."""
    return "".join(
        ",".join("" if value is None else '"' + pg_text(value).replace('"', '""') + '"' for value in row)
        + "\n"
        for row in rows
    )


class FakeBase:
    """mizan20_hist for the script: the sandbox, psql and git answer from what the test registers."""

    def __init__(self, script, monkeypatch, tmp_path, lines=SET):
        self.script = script
        self.views: dict[str, tuple[list, list]] = {}  # sql given to sandbox.run -> columns, rows
        self.tables: dict[str, tuple[list, list]] = {}  # raw SQL regenerated -> (name, type), rows
        self.fingerprints = [FINGERPRINT]
        self.runs, self.bases, self.status, self.listings, self.failures = [], [], "", [], {}
        # git ls-tree -r HEAD of the files the code hash of attendus.json is made of: blobs 111…, 222…, 333…
        self.tree = "".join(f"100644 blob {str(k) * 40}\t{path}\n" for k, path in enumerate(FILES, start=1))
        self.statuses = []
        self.server = SERVER  # what the server answers to show server_version
        questions = {record["id"]: record for record in lines}
        for name, (columns, rows) in ROWS.items():
            if name not in questions:
                continue
            record = questions[name]
            self.views[record["sql"]] = (columns, rows)
            types = [(column, "numeric" if column == "livree" else "text") for column in columns]
            if name == "n1-003":
                types = [("count", "bigint")]
            self.tables[evaluation.raw_query(record["sql_brut"])] = (types, rows)
        self.tie("n1-002", UNLIMITED)
        monkeypatch.setenv("MIZAN_COPILOT_DSN", DSN)
        monkeypatch.setattr(script.sandbox, "run", self.run)
        monkeypatch.setattr(script, "psql", self.psql)
        monkeypatch.setattr(script, "git", self.git)
        directory = tmp_path / "text2sql"
        directory.mkdir()
        dev, test = evaluation.split(evaluation.Question.from_record(record) for record in lines)
        for path, chosen in [(directory / "dev.jsonl", dev), (directory / "test.jsonl", test)]:
            ids = {question.id for question in chosen}
            text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in lines if r["id"] in ids)
            path.write_bytes(text.encode())
        monkeypatch.setattr(script, "DEV", directory / "dev.jsonl")
        monkeypatch.setattr(script, "TEST", directory / "test.jsonl")
        monkeypatch.setattr(script, "EXPECTED", directory / "attendus.json")
        self.expected = directory / "attendus.json"
        # Lot 4: the two sources and the discarded lines, empty: the team writes from no source.
        sources = {"tiers": directory / "tiers.txt", "modele": directory / "modeles.txt"}
        for path in [*sources.values(), directory / "ecartees.tsv"]:
            path.write_bytes(b"")
        monkeypatch.setattr(script, "SOURCES", sources)
        monkeypatch.setattr(script, "DISCARDED", directory / "ecartees.tsv")
        # Lot 2 of QR2: the journals by question and the choice of lot 1, which the guard of the test reads.
        self.journals = tmp_path / "resultats"
        self.journals.mkdir()
        self.choice_file = self.journals / "qr2-choix.md"
        self.choice_file.write_bytes("**Système retenu : `fonctions-qwen7b` (B)**\n".encode())
        self.choice, self.ancestor = "c0ffee1", True  # the commit of qr2-choix.md, and whether HEAD descends
        monkeypatch.setattr(script, "JOURNALS", self.journals)
        monkeypatch.setattr(script, "CHOICE", self.choice_file)

    def tie(self, name: str, rows: list[tuple], raw_rows: list[tuple] | None = None) -> None:
        """Register the rows of the references of ``name`` without their limit; their keys are columns."""
        record = next(record for record in SET if record["id"] == name)
        sql, _, _, _ = self.script.untied(sandbox.analyse(record["sql"]))  # the SQL analysed, names folded
        self.views[sql] = (["reference", "livree"], list(rows))
        raw, _, _, _ = self.script.untied(evaluation.raw_query(record["sql_brut"]))
        types = [("default_code", "text"), ("q", "numeric")]
        self.tables[evaluation.raw_query(raw)] = (types, list(rows if raw_rows is None else raw_rows))

    def run(self, query, companies, *, dsn=None):
        self.runs.append((query, list(companies), conninfo_to_dict(dsn)))
        if query in self.failures:
            raise self.failures[query]
        if query not in self.views:
            raise Refused(Rule.SYNTAX, f"inconnue du faux bac à sable : {query}")
        columns, rows = self.views[query]
        return Result(list(columns), list(rows[:1000]), query, 0.01, len(rows) > 1000)

    def psql(self, sql, base, *, csv=False):
        self.bases.append(base)
        if "server_version" in sql:
            return self.server + "\n"
        if "jsonb_build_object" in sql:
            return json.dumps(
                self.fingerprints.pop(0) if len(self.fingerprints) > 1 else self.fingerprints[0]
            )
        if sql.rstrip().endswith("\\gdesc"):
            assert csv
            types, _ = self.table(sql.rstrip().removesuffix("\\gdesc"))
            return "".join(f"{name},{type_}\n" for name, type_ in types)
        assert sql.startswith("copy (") and sql.rstrip().endswith(
            ") to stdout with (format csv, force_quote *);"
        )
        inner = (
            sql.rstrip().removeprefix("copy (").removesuffix(") to stdout with (format csv, force_quote *);")
        )
        return copy_csv(self.table(inner)[1])

    def table(self, sql):
        key = evaluation.raw_query(sql)
        if key not in self.tables:
            raise self.script.Problem("psql a échoué : ERROR:  relation inconnue du faux psql")
        return self.tables[key]

    def git(self, *arguments):
        if arguments[0] == "status":
            self.statuses.append(arguments)
            return self.status
        if arguments[0] == "rev-parse":
            return "abc1234\n"
        if arguments[0] == "ls-tree":
            self.listings.append(arguments)
            return self.tree
        if arguments[0] == "log":  # the commit of qr2-choix.md (lot 2 of QR2, decision 9)
            return f"{self.choice}\n" if self.choice else ""
        if arguments[0] == "merge-base":
            if not self.ancestor:
                raise subprocess.CalledProcessError(1, ["git", *arguments])
            return ""
        raise AssertionError(arguments)


@pytest.fixture
def script():
    return load_script()


@pytest.fixture
def base(script, monkeypatch, tmp_path):
    return FakeBase(script, monkeypatch, tmp_path)


# Verifier (part 2)


def test_psql_runs_as_the_owner_of_the_views_in_a_read_only_session(script, monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, b"1\n", b"")

    monkeypatch.setattr(subprocess, "run", run)  # through migrations.run_psql, which the script reuses
    assert script.psql("select 1", "mizan20_hist") == "1\n"
    (command,) = commands
    assert command[command.index("psql") :][:9] == [
        "psql",
        "-X",
        "-q",
        "-A",
        "-t",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        "odoo",
    ]
    assert command[-2:] == ["-d", "mizan20_hist"]
    options = next(item for item in command if item.startswith("PGOPTIONS="))
    assert "-c default_transaction_read_only=on" in options
    with pytest.raises(ValueError):
        script.psql("select 1", "postgres")  # only mizan20 and mizan20_hist
    assert len(commands) == 1


def test_the_verifier_writes_the_expected_results_with_the_base_the_fingerprint_and_the_commit(script, base):
    script.main(["verifier", "--base", "mizan20_hist"])
    written = script.load_expected(base.expected)
    assert (written["base"], written["empreinte"], written["commit"]) == (
        "mizan20_hist",
        FINGERPRINT,
        "abc1234",
    )
    results = written["resultats"]
    assert list(results) == ["n1-001", "n1-002", "n1-003"]  # sorted, the question without answer apart
    assert results["n1-001"] == {
        "colonnes": ["reference", "livree"],
        "lignes": [["E-COM11", 122.0], ["E-COM08", 40.5]],
    }
    assert results["n1-003"] == {"colonnes": ["articles"], "lignes": [[21.0]]}
    dsn = {
        "user": "mizan_copilot",
        "password": "secret",
        "host": "127.0.0.1",
        "port": "5433",
        "dbname": "mizan20_hist",
    }
    runs = {query: (companies, conninfo) for query, companies, conninfo in base.runs}
    assert runs[LIVREES] == ([1], dsn) and runs[CLASSEMENT] == ([3], dsn) and runs[STOCK] == ([1, 3], dsn)
    assert set(base.bases) == {"mizan20_hist"}
    assert base.expected.read_bytes().endswith(b"}\n") and b"\r" not in base.expected.read_bytes()


def test_the_verifier_refuses_uncommitted_code_and_writes_nothing(script, base):
    base.status = " M copilot_service/mizan_text2sql/evaluation.py\n"
    with pytest.raises(SystemExit, match="non commit"):
        script.main(["verifier", "--base", "mizan20_hist"])
    assert not base.expected.exists()
    assert script.CODE == (
        "copilot_service",
        "eval/scripts",
        "eval/text2sql",
        ":(exclude)eval/text2sql/attendus.json",
    )


def test_raw_rows_take_the_types_the_sandbox_gives(script):
    types = 'a,integer\nb,"numeric(16,2)"\nc,double precision\nd,boolean\ne,text\nf,character varying(64)\n'
    types += "g,date\nh,timestamp without time zone\ni,timestamp with time zone\nj,text\n"
    values = (7, Decimal("12.50"), 1.5, True, 'x,"y"\nz', "", date(2026, 3, 1))
    values += (datetime(2026, 3, 1, 8, 30, 0, 500000), datetime(2026, 3, 1, 8, 30, tzinfo=UTC), None)
    table = script.typed(types, copy_csv([values, (None,) * 10]))
    assert table.columns == list("abcdefghij")
    assert table.rows == [values, (None,) * 10]
    assert [type(value) for value in table.rows[0]] == [type(value) for value in values]
    for unknown in ["interval", "time without time zone", "jsonb", "integer[]"]:
        with pytest.raises(script.Problem, match=unknown.replace("[", r"\[").replace("]", r"\]")):
            script.typed(f"a,{unknown}\n", copy_csv([("1",)]))
    # Review of part 2: a precision in the middle of the name; a value no conversion reads stops, named.
    stamp = script.typed("a,timestamp(0) without time zone\n", '"2026-03-01 08:30:00"\n')
    assert stamp.rows == [(datetime(2026, 3, 1, 8, 30),)]
    for type_, value in [("boolean", "x"), ("date", "infinity"), ("integer", "1.5")]:
        with pytest.raises(script.Problem, match="a"):
            script.typed(f"a,{type_}\n", f'"{value}"\n')


@pytest.mark.parametrize(
    ("sql", "shown", "indexes", "limit", "offset"),
    [
        (CLASSEMENT, [], [1, 0], 2, 0),  # an output name and an output column: no column added
        ("select reference, jour from v_ventes_jour order by 2, 1 desc", [], [1, 0], None, 0),  # ordinals
        (
            "select reference from v_ventes_jour order by upper(article) limit 3 offset 1",
            ["UPPER(article)"],
            [1],
            3,
            1,
        ),  # a key out of the columns: shown in a column added
        (
            "select upper(article) as a, jour from v_ventes_jour order by upper(article), jour desc "
            "fetch first 4 rows only",
            [],
            [0, 1],
            4,
            0,
        ),  # the expression of an output column; fetch first is a limit
        (
            sandbox.analyse(
                "select reference, sum(quantite_livree) as Livree from v_ventes_jour group by reference "
                "order by livree desc, reference limit 2"
            ),
            [],
            [1, 0],
            2,
            0,
        ),  # the SQL analysed, whose names are folded as PostgreSQL does
    ],
)
def test_the_query_untied_drops_the_limit_and_finds_the_keys_of_its_order(
    script, sql, shown, indexes, limit, offset
):
    import sqlglot

    untied, found, found_limit, found_offset = script.untied(sql)
    tree = sqlglot.parse_one(untied, read="postgres")
    assert tree.args.get("limit") is None and tree.args.get("offset") is None and tree.args.get("order")
    width = len(sqlglot.parse_one(sql, read="postgres").expressions)
    assert [e.unalias().sql("postgres") for e in tree.expressions[width:]] == shown
    assert (found, found_limit, found_offset) == (indexes, limit, offset)


def test_a_union_finds_its_keys_among_its_columns_even_unnamed_and_a_star_stops(script):
    sql = "select reference, jour from v_ventes_jour union select reference, date_prevue "
    untied, indexes, limit, offset = script.untied(
        sql + "from v_commandes_en_cours order by jour desc, 1 limit 5"
    )
    assert (indexes, limit, offset) == ([1, 0], 5, 0)
    assert "LIMIT" not in untied.upper()
    unnamed = "select sum(quantite_livree), sum(montant_ht) from v_ventes_jour "
    assert script.untied(f"{unnamed}union all {unnamed}order by 2 desc limit 5")[1] == [1]
    for star in ["select * from v_stock_niveau order by stock_en_main desc, reference limit 5"]:
        with pytest.raises(script.Problem, match=r"\*"):
            script.untied(star)


def test_ties_are_found_in_an_ordered_result_and_at_the_cut(script):
    rows = [("a", 3), ("b", 2), ("c", 2), ("d", 1)]
    assert script.ties(rows, [1], ordered=True, limit=None, offset=0) == ["lignes 2 et 3"]
    assert script.ties(rows, [1, 0], ordered=True, limit=None, offset=0) == []
    assert script.ties(rows, [1], ordered=False, limit=2, offset=0) == ["lignes 2 et 3, à la coupure"]
    assert script.ties(rows, [1], ordered=False, limit=3, offset=0) == []
    assert script.ties(rows, [1], ordered=False, limit=2, offset=2) == ["lignes 2 et 3, à la coupure"]
    assert script.ties(rows[:2], [1], ordered=False, limit=5, offset=0) == []  # the limit cuts nothing
    assert script.ties(rows, [1], ordered=True, limit=2, offset=5) == []  # an offset past the rows
    assert script.ties(rows, [1], ordered=False, limit=0, offset=0) == []  # nothing kept, nothing cut


def test_a_tie_in_a_reference_stops_everything_and_writes_nothing(script, base):
    # The second and third rows share both keys, livree and reference: the limit of 2 cuts between them.
    base.tie(
        "n1-002", [("E-COM08", Decimal("900")), ("E-COM10", Decimal("800")), ("E-COM10", Decimal("800"))]
    )
    with pytest.raises(SystemExit, match="n1-002.*coupure"):
        script.main(["verifier", "--base", "mizan20_hist"])
    assert not base.expected.exists()


@pytest.mark.parametrize(
    "rows",
    [
        [("E-COM11", Decimal("122.000"))] * 101,  # more than 100 rows
        [("E-COM11", time(8, 30))],  # a time, whose text would not compare to that of sql_brut
        [("E-COM11", timedelta(days=3))],  # an interval
    ],
)
def test_a_result_too_long_a_time_or_an_interval_stops_everything(script, base, rows):
    base.views[LIVREES] = (["reference", "livree"], rows)
    with pytest.raises(SystemExit, match="n1-001"):
        script.main(["verifier", "--base", "mizan20_hist"])
    assert not base.expected.exists()


def test_a_reference_refused_or_a_raw_reference_that_differs_stops_everything(script, base):
    base.tables[evaluation.raw_query(RAW_STOCK)] = ([("count", "bigint")], [(22,)])
    del base.views[LIVREES]  # refused by the fake sandbox
    with pytest.raises(SystemExit) as stop:
        script.main(["verifier", "--base", "mizan20_hist"])
    assert "n1-001" in str(stop.value) and "n1-003" in str(stop.value)  # every problem is named
    assert not base.expected.exists()


def test_a_tie_of_the_raw_reference_alone_stops_everything(script, base):
    """Review of part 2: the ties of sql_brut are looked for too, its rows being its own."""
    tied = [("E-COM08", Decimal("900")), ("E-COM10", Decimal("800")), ("E-COM10", Decimal("800"))]
    base.tie("n1-002", UNLIMITED, raw_rows=tied)
    with pytest.raises(SystemExit, match="n1-002 : sql_brut : ex æquo, lignes 2 et 3, à la coupure"):
        script.main(["verifier", "--base", "mizan20_hist"])


def test_a_raw_reference_psql_fails_on_keeps_the_other_problems_of_its_question(script, base):
    """Review of part 2: every problem of a question is named, a failure of psql included."""
    base.tie(
        "n1-002", [("E-COM08", Decimal("900")), ("E-COM10", Decimal("800")), ("E-COM10", Decimal("800"))]
    )
    del base.tables[evaluation.raw_query(RAW_CLASSEMENT)]
    with pytest.raises(SystemExit) as stop:
        script.main(["verifier", "--base", "mizan20_hist"])
    assert "sql : ex æquo" in str(stop.value) and "psql a échoué" in str(stop.value)


def test_a_fingerprint_that_moves_or_differs_from_the_expected_stops_everything(script, base):
    moved = {**FINGERPRINT, "v_stock_niveau": [11, "autre"]}
    base.fingerprints = [FINGERPRINT, moved]  # read before, then after the references
    with pytest.raises(SystemExit, match="v_stock_niveau"):
        script.main(["verifier", "--base", "mizan20_hist"])
    assert not base.expected.exists()
    base.fingerprints = [FINGERPRINT]
    script.main(["verifier", "--base", "mizan20_hist"])
    before = base.expected.read_bytes()
    base.fingerprints = [moved]
    with pytest.raises(SystemExit, match="attendus.json"):
        script.main(["verifier", "--base", "mizan20_hist"])
    assert base.expected.read_bytes() == before


def recorded(script, base, views) -> None:
    """An attendus.json that keeps ``views`` of the fingerprint, as a lot before a new view wrote it."""
    script.main(["verifier", "--base", "mizan20_hist"])
    content = json.loads(base.expected.read_bytes())
    content["empreinte"] = {view: FINGERPRINT[view] for view in views}
    base.expected.write_bytes(json.dumps(content).encode())


def test_a_view_added_to_the_sandbox_passes_and_is_named(script, base, capsys):
    """Plan CP-01, decision 8: the base may have more views than attendus.json, those of the sandbox."""
    recorded(script, base, [view for view in VIEWS if view != "v_propositions"])
    capsys.readouterr()
    script.main(["verifier", "--base", "mizan20_hist"])
    assert "vues ajoutées depuis attendus.json : v_propositions" in capsys.readouterr().out
    assert script.load_expected(base.expected)["empreinte"] == FINGERPRINT
    script.main(["verifier", "--base", "mizan20_hist"])
    assert "vues ajoutées" not in capsys.readouterr().out  # recorded now


@pytest.mark.parametrize("position", [0, 1, 2])
def test_a_view_recorded_that_changes_stops_everything_even_beside_a_view_added(script, base, position):
    """Its rows, the md5 of its rows or that of its definition: a view evaluated never changes."""
    recorded(script, base, [view for view in VIEWS if view != "v_propositions"])
    before = base.expected.read_bytes()
    changed = list(FINGERPRINT["v_stock_niveau"])
    changed[position] = "autre"
    base.fingerprints = [{**FINGERPRINT, "v_stock_niveau": changed}]
    with pytest.raises(SystemExit, match="v_stock_niveau") as stop:
        script.main(["verifier", "--base", "mizan20_hist"])
    assert "vues v_stock_niveau" in str(stop.value)  # the view added is no reason to stop
    assert base.expected.read_bytes() == before


def test_a_view_that_disappears_or_that_the_sandbox_does_not_know_stops_everything(script, base):
    recorded(script, base, [view for view in VIEWS if view != "v_propositions"])
    content = json.loads(base.expected.read_bytes())
    content["empreinte"]["v_ancienne"] = [1, "md5", "def"]  # recorded, no longer in the base
    base.expected.write_bytes(json.dumps(content).encode())
    with pytest.raises(SystemExit, match="v_ancienne"):
        script.main(["verifier", "--base", "mizan20_hist"])
    del content["empreinte"]["v_ancienne"]
    base.expected.write_bytes(json.dumps(content).encode())
    base.fingerprints = [{view: FINGERPRINT[view] for view in VIEWS if view != "v_achats_lignes"}]
    with pytest.raises(SystemExit, match="v_achats_lignes"):  # of the sandbox, gone from the base
        script.main(["verifier", "--base", "mizan20_hist"])
    base.fingerprints = [{**FINGERPRINT, "v_inconnue": [1, "md5", "def"]}]  # in the base, not in the sandbox
    with pytest.raises(SystemExit, match="v_inconnue"):
        script.main(["verifier", "--base", "mizan20_hist"])


@pytest.mark.parametrize("views", [[], ["v_stock_niveau"]])
def test_a_view_a_question_reads_is_never_taken_for_a_view_added(script, base, views):
    """An attendus.json without a view its questions read does not say on which rows they were computed."""
    recorded(script, base, views)
    with pytest.raises(SystemExit, match="v_ventes_jour"):
        script.main(["verifier", "--base", "mizan20_hist"])


def test_a_line_of_the_expected_results_whose_width_differs_from_its_columns_is_refused(script, tmp_path):
    path = tmp_path / "attendus.json"
    content = {"base": "mizan20_hist", "empreinte": FINGERPRINT, "commit": "abc1234", "code": "0" * 64}
    content["versions"] = VERSIONS
    content["server_version"] = SERVER  # a key of attendus.json since lot 1 of QR2 (decision 2)
    content["resultats"] = {
        "n1-001": {"colonnes": ["reference", "livree"], "lignes": [["E-COM11", 1.0, 2.0]]}
    }
    path.write_bytes(json.dumps(content).encode())
    with pytest.raises(script.Problem, match="n1-001"):
        script.load_expected(path)


def test_the_verifier_refuses_a_question_of_a_third_party_that_is_not_a_line_of_its_source(
    script, monkeypatch, tmp_path
):
    """Lot 4, amendment point 2: checked with the set, before any reference runs."""
    lines = [dict(record, auteur="tiers-01") if record["id"] == "n1-001" else record for record in SET]
    base = FakeBase(script, monkeypatch, tmp_path, lines)
    with pytest.raises(SystemExit, match="n1-001"):
        script.main(["verifier", "--base", "mizan20_hist"])
    assert not base.expected.exists() and base.runs == []
    script.SOURCES["tiers"].write_bytes(f"tiers-01\t{lines[0]['question']}\n".encode())
    script.main(["verifier", "--base", "mizan20_hist"])
    assert set(script.load_expected(base.expected)["resultats"]) == {"n1-001", "n1-002", "n1-003"}


def test_the_verifier_runs_again_over_the_fingerprint_of_lot_3_without_view_definitions(script, base):
    """Lot 4: attendus.json of lot 3 keeps [rows, md5] per view, which the verifier still compares."""
    script.main(["verifier", "--base", "mizan20_hist"])
    previous = json.loads(base.expected.read_bytes())
    previous["empreinte"] = {view: entry[:2] for view, entry in FINGERPRINT.items()}
    base.expected.write_bytes(json.dumps(previous).encode())
    script.main(["verifier", "--base", "mizan20_hist"])
    assert script.load_expected(base.expected)["empreinte"] == FINGERPRINT  # now with the definitions
    base.fingerprints = [{**FINGERPRINT, "v_ventes_jour": [10, "md5-v_ventes_jour", "autre"]}]
    with pytest.raises(SystemExit, match="v_ventes_jour"):  # the definition alone changed
        script.main(["verifier", "--base", "mizan20_hist"])
    previous["empreinte"]["v_stock_niveau"] = [11, "autre"]  # rows of lot 3 that moved
    base.expected.write_bytes(json.dumps(previous).encode())
    base.fingerprints = [FINGERPRINT]
    with pytest.raises(SystemExit, match="v_stock_niveau"):
        script.main(["verifier", "--base", "mizan20_hist"])


def test_a_fingerprint_with_a_view_cut_to_its_rows_is_compared_whole(script, base):
    """Review of lot 4: only a whole attendus.json of lot 3 is read without the view definitions."""
    script.main(["verifier", "--base", "mizan20_hist"])
    content = json.loads(base.expected.read_bytes())
    content["empreinte"]["v_ventes_jour"] = FINGERPRINT["v_ventes_jour"][:2]
    base.expected.write_bytes(json.dumps(content).encode())
    with pytest.raises(SystemExit, match="v_ventes_jour"):
        script.main(["verifier", "--base", "mizan20_hist"])


def test_expected_results_without_a_base_stop_the_verifier_with_a_message(script, base):
    """Review of lot 4: the message read previous['base'], a KeyError when the key was missing."""
    base.expected.write_bytes(json.dumps({"empreinte": FINGERPRINT}).encode())
    with pytest.raises(SystemExit, match="attendus.json"):
        script.main(["verifier", "--base", "mizan20_hist"])


def test_a_missing_list_of_discarded_lines_stops_the_verifier_with_its_name(script, base):
    """Review of lot 4: a set with nothing discarded commits an empty ecartees.tsv."""
    script.DISCARDED.unlink()
    with pytest.raises(SystemExit, match="ecartees.tsv"):
        script.main(["verifier", "--base", "mizan20_hist"])
    assert not base.expected.exists()


def test_the_evaluator_refuses_a_set_whose_sources_are_not_traced(script, base):
    """Review of lot 4: as the verifier, so that no report is drawn from a set that lost its sources."""
    script.main(["verifier", "--base", "mizan20_hist"])
    script.SOURCES["modele"].write_bytes("modele-01\tQuestion jamais placée ?\n".encode())
    with pytest.raises(SystemExit, match="neither placed nor discarded.*modele-01"):
        script.main(["evaluer", "--systeme", "oracle", "--jeu", "test"])


# Evaluator (part 3)


def percent(value: float) -> str:
    return f"{100 * value:.1f} %".replace(".", ",")


def accuracy_row(label: str, right: int, n: int) -> str:
    """A row of the report, as decision 11 asks it: accuracy and Wilson interval at 95 %."""
    low, high = evaluation.wilson(right, n)
    return f"| {label} | {n} | {right} | {percent(right / n)} | {percent(low)} – {percent(high)} |"


def test_the_oracle_answers_the_reference_and_abstention_nothing(script):
    questions = [evaluation.Question.from_record(record) for record in SET]
    oracle, abstention = (
        script.build_system("oracle", questions),
        script.build_system("abstention", questions),
    )
    # Review of part 3: only the oracle is given the references; the other systems are built from nothing.
    systems = script.systems()
    assert "oracle" not in systems and systems["abstention"]().answer("Q ?", [1]) is None
    first = questions[0]
    assert oracle.answer(first.question, list(first.companies)) == first.sql
    assert oracle.answer("Question inconnue ?", [1]) is None
    assert oracle.answer(questions[3].question, [1]) is None  # a question without answer: no reference
    assert all(abstention.answer(q.question, list(q.companies)) is None for q in questions)


def test_the_oracle_gets_everything_right_and_abstention_only_the_questions_without_answer(
    script, base, capsys
):
    script.main(["verifier", "--base", "mizan20_hist"])
    capsys.readouterr()
    script.main(["evaluer", "--systeme", "oracle", "--jeu", "test"])
    oracle = capsys.readouterr().out
    assert accuracy_row("**Total**", 3, 3) in oracle and accuracy_row("Niveau 1", 2, 2) in oracle
    script.main(["evaluer", "--systeme", "abstention", "--jeu", "test"])
    abstention = capsys.readouterr().out
    assert accuracy_row("Niveau 1", 0, 2) in abstention  # 0 % on the questions with an answer
    assert accuracy_row("Questions à réponse", 0, 2) in abstention
    assert accuracy_row("Sans réponse", 1, 1) in abstention
    assert accuracy_row("**Total**", 1, 3) in abstention
    script.main(["evaluer", "--systeme", "oracle", "--jeu", "dev"])
    assert accuracy_row("**Total**", 1, 1) in capsys.readouterr().out


def test_the_code_of_the_expected_results_is_a_hash_of_its_files_which_a_squash_keeps(script, base):
    """Review of part 3: a squash merge drops the commit of the branch, but keeps the files and their hash."""
    script.main(["verifier", "--base", "mizan20_hist"])
    written = script.load_expected(base.expected)
    assert written["code"] == hashlib.sha256(base.tree.rstrip("\n").encode()).hexdigest()
    # Review of lot 3: only the files the expected results depend on, so that a README changes nothing.
    assert script.HASHED == HASHED
    assert base.listings and all(
        arguments == ("ls-tree", "-r", "HEAD", "--", *HASHED) for arguments in base.listings
    )


def test_the_code_hash_refuses_a_listing_without_one_of_its_files(script, base):
    """A file renamed or removed would leave the hash without it, unnoticed."""
    tree = base.tree
    base.tree = "".join(
        line + "\n" for line in tree.splitlines() if not line.endswith("\teval/text2sql/test.jsonl")
    )
    with pytest.raises(script.Problem, match="test.jsonl"):
        script.code_hash()
    # Review of the correction: read with the commit, at the start, before any reference runs.
    with pytest.raises(SystemExit, match="test.jsonl"):
        script.main(["verifier", "--base", "mizan20_hist"])
    assert base.runs == []
    # Second correction: the migrations, a directory, count by their files.
    base.tree = "".join(
        line + "\n" for line in tree.splitlines() if "\tcopilot_service/migrations/" not in line
    )
    with pytest.raises(script.Problem, match="copilot_service/migrations"):
        script.code_hash()
    # Review of the second correction: only the migrations of the directory, not a README beside them.
    base.tree = tree
    before = script.code_hash()
    base.tree = tree + f"100644 blob {'9' * 40}\tcopilot_service/migrations/README.md\n"
    assert script.code_hash() == before


def test_the_expected_results_keep_the_versions_of_sqlglot_and_psycopg_that_evaluer_compares(
    script, base, monkeypatch
):
    """Second correction after review: the versions installed, in place of uv.lock, shared by all."""

    def read_first():  # review of the second correction: at the start, with the code, before any reference
        assert base.runs == []
        return dict(VERSIONS)

    installed_versions = script.installed_versions
    monkeypatch.setattr(script, "installed_versions", read_first)
    script.main(["verifier", "--base", "mizan20_hist"])
    assert script.load_expected(base.expected)["versions"] == VERSIONS
    assert installed_versions() == VERSIONS
    monkeypatch.setattr(script, "installed_versions", lambda: {**VERSIONS, "sqlglot": "0.0.1"})
    with pytest.raises(SystemExit, match="sqlglot") as stop:
        script.main(["evaluer", "--systeme", "oracle", "--jeu", "test"])
    assert "psycopg" not in str(stop.value)  # only the library that differs is named


def test_the_verifier_runs_again_over_expected_results_of_the_previous_format(script, base):
    """Review of the second correction: an attendus.json without versions, as now, does not block."""
    script.main(["verifier", "--base", "mizan20_hist"])
    previous = json.loads(base.expected.read_bytes())
    del previous["versions"]
    base.expected.write_bytes(json.dumps(previous).encode())
    script.main(["verifier", "--base", "mizan20_hist"])
    assert script.load_expected(base.expected)["versions"] == VERSIONS


def test_versions_that_are_not_an_object_are_refused(script, base):
    script.main(["verifier", "--base", "mizan20_hist"])
    for versions in [None, "sqlglot 30", {"sqlglot": 30}]:
        content = json.loads(base.expected.read_bytes())
        content["versions"] = versions
        base.expected.write_bytes(json.dumps(content).encode())
        with pytest.raises(script.Problem, match="versions"):
            script.load_expected(base.expected)


def test_the_systems_under_evaluation_are_listed_apart_from_the_code_hashed(script):
    """Second correction after review: adding a system does not change the code hashed.

    Lot 1 of plan CP-02 adds the ``squelette-<modèle>-<gabarit>`` systems (decision 12), out of the hash just
    as the baseline of lot 5 will be: the verifier is not run again for them.
    """
    path = EVAL / "scripts" / "systemes_text2sql.py"
    spec = importlib.util.spec_from_file_location("systemes_text2sql", path)
    systems = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(systems)
    assert set(systems.SYSTEMS) == set(script.systems())
    assert "abstention" in systems.SYSTEMS
    assert sum(name.startswith("squelette-") for name in systems.SYSTEMS) == 6  # decision 12
    assert "oracle" not in systems.SYSTEMS  # the oracle, which reads the references, stays in the evaluator
    relative = path.relative_to(EVAL.parent).as_posix()
    assert not any(relative == item or relative.startswith(f"{item}/") for item in script.HASHED)
    # Review of the second correction: never run by the verifier, nor at the import of the script.
    assert "SYSTEMS" not in vars(script)


def test_the_systems_load_as_a_module_and_never_shadow_the_oracle(script, tmp_path):
    """Review of the second correction: a dataclass needs its module in sys.modules; oracle is reserved."""
    path = tmp_path / "systemes.py"
    path.write_text(
        "from __future__ import annotations\nfrom dataclasses import dataclass\n\n\n@dataclass\n"
        "class Regex:\n    motif: str = 'x'\n\n    def answer(self, question, companies):\n"
        "        return None\n\n\nSYSTEMS = {'regex': Regex}\n",
        "utf-8",
    )
    assert set(script.systems(path)) == {"regex"}
    path.write_text("SYSTEMS = {'oracle': object}\n", "utf-8")
    with pytest.raises(script.Problem, match="oracle"):
        script.systems(path)


def test_the_verifier_never_loads_the_systems(script, base, monkeypatch):
    def systems(path=None):
        raise AssertionError("the verifier loaded the systems")

    monkeypatch.setattr(script, "systems", systems)
    script.main(["verifier", "--base", "mizan20_hist"])


def test_uv_lock_is_refused_uncommitted(script, base):
    """Review of the correction: uv run syncs to the lock on disk, whose sqlglot runs, not that of HEAD."""
    script.main(["verifier", "--base", "mizan20_hist"])
    script.main(["evaluer", "--systeme", "oracle", "--jeu", "test"])
    assert len(base.statuses) == 2 and all("uv.lock" in arguments for arguments in base.statuses)


def test_the_code_of_the_expected_results_is_that_of_head(script):
    """Without a base, in the CI: it would have stopped c17cf23, which changed the code after the verifier."""
    expected = script.load_expected(script.EXPECTED)
    assert expected["code"] == script.code_hash()
    assert expected["versions"] == script.installed_versions()  # second correction: sqlglot and psycopg


def test_a_tie_at_the_cut_of_a_limit_stops_a_reference_whose_order_does_not_count(
    script, monkeypatch, tmp_path
):
    lines = [dict(record, ordre=False) if record["id"] == "n1-002" else record for record in SET]
    base = FakeBase(script, monkeypatch, tmp_path, lines)
    base.tie(
        "n1-002", [("E-COM08", Decimal("900")), ("E-COM10", Decimal("800")), ("E-COM10", Decimal("800"))]
    )
    with pytest.raises(SystemExit, match="n1-002 : sql : ex æquo, lignes 2 et 3, à la coupure"):
        script.main(["verifier", "--base", "mizan20_hist"])


def test_a_reference_of_101_rows_is_refused_for_its_size_alone(script, base):
    rows = [(f"R{k:03}", Decimal("1")) for k in range(101)]  # sql_brut gives the same rows
    base.views[LIVREES] = (["reference", "livree"], rows)
    base.tables[evaluation.raw_query(RAW_LIVREES)] = ([("default_code", "text"), ("q", "numeric")], rows)
    with pytest.raises(SystemExit, match="n1-001 : sql rend plus de 100 lignes"):
        script.main(["verifier", "--base", "mizan20_hist"])


@pytest.mark.parametrize("value", [time(8, 30), timedelta(days=3)])
def test_a_time_or_an_interval_in_the_result_of_sql_is_refused_for_itself(script, base, value):
    base.views[LIVREES] = (["reference", "livree"], [("E-COM11", value)])
    with pytest.raises(SystemExit, match="n1-001 : sql rend des valeurs .* une heure ou un intervalle"):
        script.main(["verifier", "--base", "mizan20_hist"])


def test_a_copy_row_of_another_width_than_its_columns_is_refused(script):
    with pytest.raises(script.Problem, match="une ligne de 1 valeurs pour 2 colonnes"):
        script.typed("a,integer\nb,text\n", '"1"\n')


def test_a_prediction_with_a_column_more_is_wrong_strictly_and_right_leniently(script, base):
    question = evaluation.Question.from_record(SET[0])
    expected = script.Table(["reference", "livree"], [("E-COM11", 122.0), ("E-COM08", 40.5)])
    wider = [("E-COM11", Decimal("122"), date(2026, 10, 1)), ("E-COM08", Decimal("40.5"), date(2026, 10, 2))]
    base.views["select plus"] = (["reference", "livree", "jour"], wider)
    system = SimpleNamespace(answer=lambda question, companies: "select plus")
    outcome = script.score(question, expected, system, DSN)
    assert (outcome.verdict, outcome.right, outcome.lenient) == ("faux", False, True)


def test_the_evaluator_refuses_another_fingerprint_another_code_or_expected_results_not_committed(
    script, base, tmp_path
):
    with pytest.raises(SystemExit, match="vérificateur"):  # no attendus.json yet
        script.main(["evaluer", "--systeme", "oracle", "--jeu", "test"])
    script.main(["verifier", "--base", "mizan20_hist"])
    base.fingerprints = [{**FINGERPRINT, "v_ventes_jour": [11, "autre"]}]
    with pytest.raises(SystemExit, match="v_ventes_jour"):
        script.main(["evaluer", "--systeme", "oracle", "--jeu", "test"])
    base.fingerprints = [FINGERPRINT, {**FINGERPRINT, "v_stock_niveau": [11, "autre"]}]  # before, after
    with pytest.raises(SystemExit, match="pendant.*v_stock_niveau"):  # moved during the evaluation
        script.main(["evaluer", "--systeme", "oracle", "--jeu", "test"])
    base.fingerprints = [FINGERPRINT]
    tree = base.tree
    base.tree = tree.replace("1111111111", "3333333333")  # evaluation.py changed since the verifier
    with pytest.raises(SystemExit, match="code diffère.*abc1234"):
        script.main(["evaluer", "--systeme", "oracle", "--jeu", "test"])
    base.tree, base.status = tree, "?? eval/text2sql/attendus.json\n"
    with pytest.raises(SystemExit, match="non commit"):
        script.main(["evaluer", "--systeme", "oracle", "--jeu", "test"])
    base.status = ""
    for inside in [EVAL / "text2sql" / "rapport.md", EVAL / "scripts" / "rapport.md"]:
        with pytest.raises(SystemExit, match="sortie"):  # it would block the next runs
            script.main(["evaluer", "--systeme", "oracle", "--jeu", "test", "--sortie", str(inside)])
    output = tmp_path / "nouveau" / "rapport.md"  # its directory is made
    # Lot 2 of QR2, decision 9: the run stopped above left its journal, which the guard of the test refuses.
    (base.journals / "qr2-test" / "oracle.jsonl").unlink()
    script.main(["evaluer", "--systeme", "oracle", "--jeu", "test", "--sortie", str(output)])
    assert "`abc1234`" in output.read_text("utf-8")
    base.failures[LIVREES] = psycopg.OperationalError("connection refused")
    with pytest.raises(SystemExit, match="n1-001"):  # the infrastructure, not the system: everything stops
        script.main(["evaluer", "--systeme", "oracle", "--jeu", "dev"])


def test_an_error_a_refusal_a_truncation_or_an_answer_without_question_is_wrong(script, base):
    """Decision 10: all wrong; an abstention on a question with an answer is wrong and counted apart."""
    questions = {record["id"]: evaluation.Question.from_record(record) for record in SET}
    expected = script.Table(["reference", "livree"], [("E-COM11", 122.0), ("E-COM08", 40.5)])
    base.views["select 'tronqué'"] = (["x"], [(k,) for k in range(1001)])
    base.failures["select 1 / 0"] = Refused(Rule.DATABASE, "division by zero")

    class System:
        def __init__(self, answer):
            self.answer = answer

    def failing(question, companies):
        raise RuntimeError("le modèle ne répond pas")

    cases = [  # answer, question, verdict, right, answered
        (lambda q, c: LIVREES, "n1-001", "juste", True, True),
        (lambda q, c: "select reference, livree from inconnue", "n1-001", "refus", False, True),
        (lambda q, c: "select 1 / 0", "n1-001", "erreur SQL", False, True),  # PostgreSQL stopped it
        (lambda q, c: "select 'tronqué'", "n1-001", "tronquée", False, True),
        (failing, "n1-001", "erreur du système", False, False),  # the system itself failed
        (lambda q, c: b"select 1", "n1-001", "erreur du système", False, False),  # not a text
        (failing, "sr-001", "erreur du système", False, False),
        (lambda q, c: None, "n1-001", "abstention", False, False),
        (lambda q, c: None, "sr-001", "abstention juste", True, False),
        (lambda q, c: LIVREES, "sr-001", "réponse donnée", False, True),
    ]
    for answer, name, verdict, right, answered in cases:
        question = questions[name]
        outcome = script.score(question, expected if question.answerable else None, System(answer), DSN)
        assert (outcome.verdict, outcome.right, outcome.answered) == (verdict, right, answered), verdict
        assert outcome.duration >= 0


def test_the_report_gives_accuracy_by_level_group_and_model_lenient_coverage_and_durations(script):
    def outcome(id, author, verdict, right, lenient, answered, duration, level=1):
        sql, vues = (LIVREES, ["v_ventes_jour"]) if level != "sans-reponse" else (None, [])
        record = line(id, sql, niveau=level, auteur=author, vues=vues, note="hors des vues")
        return script.Outcome(
            evaluation.Question.from_record(record), verdict, right, lenient, answered, duration
        )

    outcomes = [
        outcome("n1-001", "executant", "juste", True, True, True, 0.5),
        outcome("n1-002", "tiers-02", "faux", False, True, True, 1.5),  # right only by the lenient measure
        outcome("n1-003", "modele-01", "juste", True, True, True, 2.5),
        outcome("n1-004", "modele-02", "abstention", False, False, False, 0.1),
        outcome("sr-001", "executant", "abstention juste", True, None, False, 0.2, level="sans-reponse"),
        outcome("sr-002", "tiers-02", "réponse donnée", False, None, True, 0.3, level="sans-reponse"),
    ]
    text = script.report(
        outcomes,
        system="oracle",
        subset="test",
        base="mizan20_hist",
        commit="abc1234",
        fingerprint=FINGERPRINT,
        started=datetime(2026, 11, 13, 9, 0, tzinfo=UTC),
    )
    for row in [
        accuracy_row("Niveau 1", 2, 4),
        accuracy_row("Sans réponse", 1, 2),
        accuracy_row("**Total**", 3, 6),
        accuracy_row("Auteurs equipe", 2, 2),
        accuracy_row("Auteurs tiers", 0, 2),
        accuracy_row("Auteurs modele", 1, 2),
        accuracy_row("Modèle modele-01", 1, 1),
        accuracy_row("Modèle modele-02", 0, 1),
        accuracy_row("Questions à réponse", 2, 4),
        accuracy_row("Souple, questions à réponse", 3, 4),
    ]:
        assert row in text, row
    assert "Niveau 2" not in text  # no question of level 2
    assert "| Abstentions sur une question à réponse | 1 |" in text
    assert "| Réponses données à une question sans réponse | 1 |" in text
    assert "| Abstentions justes | 1 |" in text and "| Erreurs du système | 0 |" in text  # every count, 0 too
    assert "Verdict «" not in text  # each count once
    assert "| Couverture | 66,7 % |" in text  # 4 answers out of 6
    assert "| Médiane des durées | 0,40 s |" in text
    assert "`abc1234`" in text and "`mizan20_hist`" in text and "md5-v_ventes_jour" in text
    assert "def-v_ventes_jour" in text  # lot 4: the md5 of the definition, cited too
    assert "jeu de test" in text


def test_the_report_gives_the_questions_without_answer_by_category(script):
    """Lot 4, amendment point 5: by category, and how many questions of third parties are out of domain."""

    def unanswered(id, author, category, verdict, right):
        record = line(id, None, niveau="sans-reponse", auteur=author, vues=[], note="n", categorie=category)
        question = evaluation.Question.from_record(record)
        return script.Outcome(question, verdict, right, None, not right, 0.1)

    outcomes = [
        unanswered("sr-001", "tiers-08", "hors-domaine", "abstention juste", True),
        unanswered("sr-002", "tiers-03", "hors-domaine", "réponse donnée", False),
        unanswered("sr-003", "modele-01", "hors-domaine", "abstention juste", True),
        unanswered("sr-004", "tiers-05", "hors-vues", "abstention juste", True),
    ]
    answered = evaluation.Question.from_record(line("n1-001", LIVREES))
    outcomes.append(script.Outcome(answered, "juste", True, True, True, 0.1))
    text = script.report(
        outcomes,
        system="abstention",
        subset="test",
        base="mizan20_hist",
        commit="abc1234",
        fingerprint=FINGERPRINT,
        started=datetime(2026, 11, 17, 9, 0, tzinfo=UTC),
    )
    assert accuracy_row("Sans réponse", 3, 4) in text
    assert accuracy_row("Sans réponse, hors-domaine", 2, 3) in text
    assert accuracy_row("Sans réponse, hors-vues", 1, 1) in text
    assert "| Questions des tiers hors domaine | 2 |" in text  # CP-10 counts them: written by third parties


# Evaluator keeps the confidence of CP-04 (lot 3, decision 11)


def test_the_evaluator_reads_last_confidence_after_answering(script, base):
    """Decision 11: after ``answer``, the evaluator reads ``last_confidence`` on the system when it exists."""
    question = evaluation.Question.from_record(SET[0])
    expected = script.Table(["reference", "livree"], [("E-COM11", 122.0), ("E-COM08", 40.5)])
    scored = SimpleNamespace(answer=lambda q, c: LIVREES, last_confidence=0.8)
    assert script.score(question, expected, scored, DSN).confidence == pytest.approx(0.8)
    # An abstaining system keeps its confidence too, read after the (None) answer.
    shy = SimpleNamespace(answer=lambda q, c: None, last_confidence=0.2)
    assert script.score(question, expected, shy, DSN).confidence == pytest.approx(0.2)
    # A system without confidence leaves it None (decision 11).
    plain = SimpleNamespace(answer=lambda q, c: LIVREES)
    assert script.score(question, expected, plain, DSN).confidence is None


def _scored_outcome(script, id, verdict, right, confidence, majority_right="same"):
    record = line(id, LIVREES)
    question = evaluation.Question.from_record(record)
    mr = right if majority_right == "same" else majority_right
    return script.Outcome(question, verdict, right, right, True, 1.0, confidence, mr)


def test_the_report_adds_a_calibration_section_when_confidence_is_present(script):
    """Decision 11: a calibration section (accuracy by confidence, ECE, Brier, AURC) is added (decision 8)."""
    pairs = [(1.0, True), (1.0, True), (0.5, True), (0.5, False), (0.0, False), (0.0, False)]
    outcomes = [
        _scored_outcome(script, f"n1-{i:03}", "juste" if right else "faux", right, conf)
        for i, (conf, right) in enumerate(pairs)
    ]
    text = script.report(
        outcomes,
        system="copilote-qwen7b",
        subset="dev",
        base="mizan20_hist",
        commit="abc1234",
        fingerprint=FINGERPRINT,
        started=datetime(2026, 11, 16, 9, 0, tzinfo=UTC),
    )
    assert "## Calibration" in text
    assert "| 0,0 % | 2 | 0 | 0,0 % |" in text
    assert "| 50,0 % | 2 | 1 | 50,0 % |" in text
    assert "| 100,0 % | 2 | 2 | 100,0 % |" in text
    assert "| ECE | 0,000 |" in text
    assert "| Score de Brier | 0,083 |" in text
    assert "| AURC | 0,250 |" in text


def test_the_report_is_unchanged_for_a_system_without_confidence(script):
    """Decision 11: a system without confidence keeps the current report (no calibration section)."""
    outcomes = [_scored_outcome(script, "n1-001", "juste", True, None)]
    text = script.report(
        outcomes,
        system="pipeline-qwen7b",
        subset="dev",
        base="mizan20_hist",
        commit="abc1234",
        fingerprint=FINGERPRINT,
        started=datetime(2026, 11, 16, 9, 0, tzinfo=UTC),
    )
    assert "Calibration" not in text


# Correction de la revue : calibration sur la réponse majoritaire (point 1)


def test_the_evaluator_calibrates_on_the_majority_answer_under_abstention(script, base):
    """Point 1 : sous τ, le verdict reste « abstention » (faux) mais la calibration juge la majorité juste."""
    question = evaluation.Question.from_record(SET[0])  # n1-001, à réponse
    expected = script.Table(["reference", "livree"], [("E-COM11", 122.0), ("E-COM08", 40.5)])
    system = SimpleNamespace(answer=lambda q, c: None, last_confidence=0.6, last_majority_sql=LIVREES)
    outcome = script.score(question, expected, system, DSN)
    assert outcome.verdict == "abstention" and outcome.right is False  # verdict et exactitude inchangés
    assert outcome.majority_right is True  # la requête majoritaire est juste : la calibration la compte juste


def test_the_evaluator_counts_a_wrong_majority_as_wrong(script, base):
    """Point 1 : une abstention dont la requête majoritaire est fausse compte comme fausse en calibration."""
    question = evaluation.Question.from_record(SET[0])
    expected = script.Table(["reference", "livree"], [("E-COM11", 122.0), ("E-COM08", 40.5)])
    system = SimpleNamespace(answer=lambda q, c: None, last_confidence=0.6, last_majority_sql=STOCK)
    assert script.score(question, expected, system, DSN).majority_right is False


def test_a_system_without_last_majority_sql_has_no_majority_right(script, base):
    """Point 1c : sans ``last_majority_sql``, ``majority_right`` reste None (rapport inchangé)."""
    question = evaluation.Question.from_record(SET[0])
    expected = script.Table(["reference", "livree"], [("E-COM11", 122.0), ("E-COM08", 40.5)])
    system = SimpleNamespace(answer=lambda q, c: None, last_confidence=0.6)  # pas de last_majority_sql
    assert script.score(question, expected, system, DSN).majority_right is None


def test_the_evaluator_does_not_trust_a_result_the_system_claims(script, base):
    """Point 1 : la requête majoritaire est ré-exécutée par l'évaluateur ; un refus donne faux."""
    question = evaluation.Question.from_record(SET[0])
    expected = script.Table(["reference", "livree"], [("E-COM11", 122.0), ("E-COM08", 40.5)])
    system = SimpleNamespace(
        answer=lambda q, c: None, last_confidence=0.6, last_majority_sql="select inconnue"
    )
    assert script.score(question, expected, system, DSN).majority_right is False  # inconnue du bac à sable


def test_when_the_system_answers_majority_right_equals_right(script, base):
    """Point 1 : quand le système répond, ``majority_right`` vaut ``right``."""
    question = evaluation.Question.from_record(SET[0])
    expected = script.Table(["reference", "livree"], [("E-COM11", 122.0), ("E-COM08", 40.5)])
    system = SimpleNamespace(answer=lambda q, c: LIVREES, last_confidence=0.8, last_majority_sql=LIVREES)
    outcome = script.score(question, expected, system, DSN)
    assert outcome.right == outcome.majority_right  # réponse donnée : la majorité est la réponse


def test_the_report_calibration_needs_a_majority_right(script):
    """Point 1c : confiance présente mais ``majority_right`` None → pas de section de calibration."""
    outcomes = [_scored_outcome(script, "n1-001", "abstention", False, 0.6, majority_right=None)]
    text = script.report(
        outcomes,
        system="copilote-qwen7b",
        subset="dev",
        base="mizan20_hist",
        commit="abc1234",
        fingerprint=FINGERPRINT,
        started=datetime(2026, 11, 16, 9, 0, tzinfo=UTC),
    )
    assert "Calibration" not in text


def test_the_calibration_excludes_questions_without_answer(script):
    """Point 1d : les questions sans réponse sont exclues de la calibration."""
    q_ans = evaluation.Question.from_record(line("n1-001", LIVREES))
    q_sr = evaluation.Question.from_record(
        line("sr-001", None, niveau="sans-reponse", vues=[], note="hors des vues")
    )
    outcomes = [
        script.Outcome(
            q_ans, "juste", True, True, True, 1.0, 1.0, True
        ),  # à réponse, conf 1,0, majorité juste
        script.Outcome(q_sr, "réponse donnée", False, None, True, 1.0, 1.0, True),  # sans réponse : exclue
    ]
    text = script.report(
        outcomes,
        system="copilote-groq",
        subset="dev",
        base="mizan20_hist",
        commit="abc1234",
        fingerprint=FINGERPRINT,
        started=datetime(2026, 11, 16, 9, 0, tzinfo=UTC),
    )
    assert "## Calibration" in text
    assert "| 100,0 % | 1 | 1 | 100,0 % |" in text  # une seule question à réponse, pas deux


# Correction de la revue, tour 2 : sept mutants survivants (tests seulement)


def test_the_calibration_counts_the_majority_answer_not_the_verdict(script):
    """Tour 2, test 1 : une abstention à majorité juste compte 1/1 à 60 % (ECE 0,400), pas 0/1."""
    question = evaluation.Question.from_record(line("n1-910", LIVREES))
    # abstention (right False) mais réponse majoritaire juste (majority_right True), confiance 0,6.
    outcomes = [script.Outcome(question, "abstention", False, None, False, 1.0, 0.6, True)]
    text = script.report(
        outcomes,
        system="copilote-groq",
        subset="dev",
        base="mizan20_hist",
        commit="abc1234",
        fingerprint=FINGERPRINT,
        started=datetime(2026, 11, 16, 9, 0, tzinfo=UTC),
    )
    assert "| 60,0 % | 1 | 1 | 100,0 % |" in text  # la réponse majoritaire, pas le verdict d'abstention
    assert (
        "| ECE | 0,400 |" in text
    )  # |1,0 − 0,6| ; remettre (confiance, right) donnerait 0 juste et ECE 0,600


def test_an_answered_wrong_query_has_majority_right_false(script, base):
    """Tour 2, test 2 : une réponse qui rend d'autres lignes que l'attendu → faux ET majority_right False."""
    question = evaluation.Question.from_record(SET[0])  # n1-001
    expected = script.Table(["reference", "livree"], [("E-COM11", 122.0), ("E-COM08", 40.5)])
    system = SimpleNamespace(answer=lambda q, c: STOCK, last_confidence=0.6, last_majority_sql=STOCK)
    outcome = script.score(question, expected, system, DSN)
    assert (outcome.verdict, outcome.right) == ("faux", False)
    assert outcome.majority_right is False  # un mutant « majority_value = True » sur la réponse échoue ici


def test_an_answered_refused_query_has_majority_right_false(script, base):
    """Tour 2, test 3 : une réponse refusée par le bac à sable → majority_right False."""
    question = evaluation.Question.from_record(SET[0])
    expected = script.Table(["reference", "livree"], [("E-COM11", 122.0), ("E-COM08", 40.5)])
    refusee = "select refusee"
    system = SimpleNamespace(answer=lambda q, c: refusee, last_confidence=0.6, last_majority_sql=refusee)
    outcome = script.score(question, expected, system, DSN)
    assert outcome.verdict in ("refus", "erreur SQL") and outcome.majority_right is False


def test_abstention_with_a_truncated_majority_is_false(script, base):
    """Tour 2, test 4 : sous abstention, une requête majoritaire tronquée → majority_right False."""
    question = evaluation.Question.from_record(SET[0])
    expected = script.Table(["reference", "livree"], [("E-COM11", 122.0), ("E-COM08", 40.5)])
    base.views["select tronque"] = (["x"], [(k,) for k in range(1001)])  # > 1000 lignes → tronqué
    system = SimpleNamespace(
        answer=lambda q, c: None, last_confidence=0.6, last_majority_sql="select tronque"
    )
    assert script.score(question, expected, system, DSN).majority_right is False


def test_abstention_ordered_majority_in_wrong_order_is_false(script, base):
    """Tour 2, test 5 : sous abstention, question ordonnée, bonnes lignes mais mauvais ordre → False."""
    question = evaluation.Question.from_record(line("n1-912", CLASSEMENT, ordre=True))
    expected = script.Table(["c"], [(1,), (2,)])
    base.views["select ordre"] = (["c"], [(2,), (1,)])  # mêmes lignes, ordre inversé
    system = SimpleNamespace(answer=lambda q, c: None, last_confidence=0.6, last_majority_sql="select ordre")
    assert script.score(question, expected, system, DSN).majority_right is False  # ordered=True → faux


def test_the_majority_query_runs_with_the_question_companies(script, base):
    """Tour 2, test 6 : la requête majoritaire part au bac à sable avec les sociétés de la question."""
    question = evaluation.Question.from_record(
        line("n1-913", STOCK, societes=[1, 3], vues=["v_stock_niveau"])
    )
    expected = script.Table(["c"], [(1,)])
    base.views["select societes"] = (["c"], [(1,)])
    system = SimpleNamespace(
        answer=lambda q, c: None, last_confidence=0.6, last_majority_sql="select societes"
    )
    script.score(question, expected, system, DSN)
    companies = next(c for query, c, _ in base.runs if query == "select societes")
    assert companies == [1, 3]


# The real set (part 4)


def test_the_real_set_is_valid_with_50_questions_of_level_1_and_an_expected_result_for_each(script):
    dev, test = evaluation.load_questions(script.DEV), evaluation.load_questions(script.TEST)
    evaluation.check_questions(dev, test)  # format, references, split (decision 7), sql_brut (decision 9)
    everyone = [*dev, *test]
    assert sum(question.level == 1 for question in everyone) >= 50
    expected = script.load_expected(script.EXPECTED)
    assert set(expected["resultats"]) == {question.id for question in everyone if question.answerable}
    assert expected["base"] == "mizan20_hist" and set(expected["empreinte"]) == set(VIEWS)
    # In the format the verifier writes; that its results come from the references, only the replay on
    # mizan20_hist, marked odoo, can tell.
    assert script.EXPECTED.read_text("utf-8") == script.expected_text(expected)


# The real set, complete (lot 4, amendment of 17 November 2026)

SOURCE_HASHES = {  # amendment, point 1: the two files Marc copied, untouched since
    "tiers": ("tiers.txt", "b1fd1fd12bc76af56c3dd143395142f0a3e18e1c6d93b6aaf59121c28422ae45", 95, 10),
    "modele": ("modeles.txt", "3bec4b0578ec269737d600678aef0e710f125e8df3321e5752263e774d1ce403", 89, 7),
}


def test_the_two_sources_are_the_files_of_the_amendment(script):
    for group, (name, digest, count, authors) in SOURCE_HASHES.items():
        path = script.SOURCES[group]
        assert path.name == name and hashlib.sha256(path.read_bytes()).hexdigest() == digest
        source = evaluation.load_source(path, group)
        assert len(source) == count
        assert sorted({code for code, _ in source}) == [f"{group}-{k:02}" for k in range(1, authors + 1)]


def test_every_line_of_the_two_sources_is_placed_word_for_word_or_discarded(script):
    """Amendment, point 2: never both; discarded lines in ecartees.tsv, with their reason."""
    dev, test = evaluation.load_questions(script.DEV), evaluation.load_questions(script.TEST)
    sources = [line for group, path in script.SOURCES.items() for line in evaluation.load_source(path, group)]
    evaluation.check_sources([*dev, *test], sources, evaluation.load_discarded(script.DISCARDED))


def test_the_real_set_has_its_counts_and_keeps_the_level_1_team_stratum_closed(script):
    """Decision 6 and amendment, point 3: 50 per level, 20 without answer, a third by third parties."""
    everyone = [*evaluation.load_questions(script.DEV), *evaluation.load_questions(script.TEST)]
    for level in (1, 2, 3):
        assert sum(question.level == level for question in everyone) >= 50, level
    assert sum(not question.answerable for question in everyone) >= 20
    assert 3 * sum(question.group == "tiers" for question in everyone) >= len(everyone)  # CP-10
    team = sorted(question.id for question in everyone if question.level == 1 and question.group == "equipe")
    assert team == [f"n1-{k:03}" for k in range(1, 51)]  # the 50 of lot 3, no executant question added


@pytest.mark.odoo
@pytest.mark.skipif(
    os.environ.get("MIZAN_ODOO_TESTS") != "1",
    reason="needs the local Odoo 20 instance and MIZAN_COPILOT_DSN: MIZAN_ODOO_TESTS=1",
)
def test_the_verifier_finds_the_expected_results_again_on_mizan20_hist(script):
    """Read only: the verifier runs every reference again and writes nothing."""
    expected = script.load_expected(script.EXPECTED)
    again = script.verify(expected["base"], expected["commit"])
    same = {**again, "commit": expected["commit"], "code": expected["code"]}  # the code may be later
    assert script.expected_text(same) == script.EXPECTED.read_text("utf-8")


# Version of the server (plan QR2, lot 1, decision 2; review of lot 4 of CP-05, suite 3)


def test_the_verifier_writes_the_version_of_postgresql_of_the_server(script, base):
    script.main(["verifier", "--base", "mizan20_hist"])
    written = script.load_expected(base.expected)
    assert written["server_version"] == SERVER
    assert script.EXPECTED_KEYS == (
        "base",
        "commit",
        "code",
        "versions",
        "server_version",
        "empreinte",
        "resultats",
    )
    assert script.server_version("mizan20_hist") == SERVER and base.bases[-1] == "mizan20_hist"


def test_the_evaluator_refuses_another_version_of_the_server_and_names_both(script, base):
    script.main(["verifier", "--base", "mizan20_hist"])
    runs = len(base.runs)
    base.server = "17.2 (Debian 17.2-1.pgdg13+1)"
    with pytest.raises(SystemExit) as stop:
        script.main(["evaluer", "--systeme", "oracle", "--jeu", "dev"])
    assert SERVER in str(stop.value) and "17.2 (Debian 17.2-1.pgdg13+1)" in str(stop.value)
    assert len(base.runs) == runs  # refused before any question is asked
    base.server = SERVER
    script.main(["evaluer", "--systeme", "oracle", "--jeu", "dev"])


@pytest.mark.parametrize("value", [None, "", 16])
def test_expected_results_without_a_readable_version_of_the_server_are_refused(script, base, value):
    script.main(["verifier", "--base", "mizan20_hist"])
    content = json.loads(base.expected.read_bytes())
    content["server_version"] = value
    base.expected.write_bytes(json.dumps(content).encode())
    with pytest.raises(script.Problem, match="server_version"):
        script.load_expected(base.expected)
    del content["server_version"]
    base.expected.write_bytes(json.dumps(content).encode())
    with pytest.raises(script.Problem, match="server_version"):
        script.load_expected(base.expected)
