"""Raw schema of CP-09, ``eval/text2sql/schema-brut.json`` (plan QR2, lot 2, decisions 2 and 4).

Without a base, in the CI: the columns granted are those the views of ``mizan_analytics`` read, those the
``sql_brut`` of the test read, and ``id`` and ``company_id`` of each table of the perimeter that has them,
found by sqlglot; each column keeps its PostgreSQL type, the table of its foreign key and its English label
in Odoo; a column absent from the base is refused. The test set is read by the script, which shows nothing
of it but names of columns and counts (decision 1). The class ``TestUnderTheRole`` runs the 57 ``sql_brut``
under ``mizan_copilot_brut``, through ``MIZAN_COPILOT_BRUT_DSN`` read from the environment or else from
``.env`` as ``sandbox.raw_dsn`` does: it is skipped unless ``MIZAN_ODOO_TESTS=1``.
"""

import importlib.util
import json
import os
from pathlib import Path

import pytest
from mizan_text2sql import evaluation, sandbox

EVAL = Path(__file__).resolve().parents[1]
SCRIPT = EVAL / "scripts" / "schema_brut.py"
SCHEMA_FILE = EVAL / "text2sql" / "schema-brut.json"


def load_script():
    spec = importlib.util.spec_from_file_location("schema_brut", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return load_script()


# The catalog of a few tables, in the order of their columns: (column, type, table of the key, label).
CATALOG = {
    "stock_move": [
        ("id", "integer", None, "ID"),
        ("company_id", "integer", "res_company", "Company"),
        ("product_id", "integer", "product_product", "Product"),
        ("location_id", "integer", "stock_location", "Source Location"),
        ("product_qty", "numeric", None, "Real Quantity"),
        ("state", "character varying", None, "Status"),
        ("write_date", "timestamp without time zone", None, "Last Updated on"),
    ],
    "stock_location": [
        ("id", "integer", None, "ID"),
        ("company_id", "integer", "res_company", "Company"),
        ("warehouse_id", "integer", "stock_warehouse", "Warehouse"),
        ("usage", "character varying", None, "Location Type"),
    ],
    "product_product": [
        ("id", "integer", None, "ID"),
        ("default_code", "character varying", None, "Internal Reference"),
        ("product_tmpl_id", "integer", "product_template", "Product Template"),
    ],
    "uom_uom": [("id", "integer", None, "ID"), ("factor", "numeric", None, "Ratio")],
    "res_users": [("id", "integer", None, "ID"), ("login", "character varying", None, "Login")],
}
COLUMNS = {table: [column for column, *_ in columns] for table, columns in CATALOG.items()}


def test_the_columns_read_are_found_through_aliases_ctes_laterals_and_correlations(script):
    sql = """with attente as (
        select m.product_id, src.warehouse_id from stock_move m
        join stock_location src on src.id = m.location_id where m.state = 'assigned')
    select a.product_id, p.default_code, o.q
    from attente a join product_product p on p.id = a.product_id
    left join lateral (select sum(product_qty) as q from stock_move where product_id = p.id) o on true
    where exists (select 1 from uom_uom u where u.factor > 0)"""
    assert script.columns_read(sql, COLUMNS) == {
        ("stock_move", "product_id"),
        ("stock_move", "location_id"),
        ("stock_move", "state"),
        ("stock_move", "product_qty"),
        ("stock_location", "id"),
        ("stock_location", "warehouse_id"),
        ("product_product", "id"),
        ("product_product", "default_code"),
        ("uom_uom", "factor"),
    }


def test_a_view_of_mizan_analytics_read_by_a_view_brings_no_column(script):
    sql = "select societe_id, sum(quantite_a_temps) from mizan_analytics.v_achats_lignes group by 1"
    assert script.columns_read(sql, COLUMNS) == set()


def test_the_columns_granted_are_those_read_with_id_and_company_id_of_each_table(script):
    queries = ["select p.default_code from product_product p", "select m.state from stock_move m"]
    granted = script.granted_columns(queries, COLUMNS)
    assert granted == {  # in the order of the catalog; res_users is out of the perimeter
        "product_product": ["id", "default_code"],
        "stock_location": ["id", "company_id"],
        "stock_move": ["id", "company_id", "state"],
        "uom_uom": ["id"],
    }


def test_each_column_keeps_its_type_its_key_and_its_label(script):
    content = script.describe({"stock_move": ["id", "company_id", "state"]}, CATALOG)
    assert content == {
        "base": "mizan20_hist",
        "tables": {
            "stock_move": [
                {"colonne": "id", "type": "integer", "cle": None, "libelle": "ID"},
                {"colonne": "company_id", "type": "integer", "cle": "res_company", "libelle": "Company"},
                {"colonne": "state", "type": "character varying", "cle": None, "libelle": "Status"},
            ]
        },
    }


def test_a_column_absent_from_the_base_is_refused(script):
    with pytest.raises(script.Problem, match="stock_move.quantite"):
        script.describe({"stock_move": ["id", "quantite"]}, CATALOG)
    with pytest.raises(script.Problem, match="stock_picking"):
        script.describe({"stock_picking": ["id"]}, CATALOG)
    with pytest.raises(script.Problem, match="stock_move.inconnue"):
        script.granted_columns(["select m.inconnue from stock_move m"], COLUMNS)


def test_the_views_are_read_from_the_migrations_last_definition_first(script, tmp_path):
    (tmp_path / "0001_a.sql").write_bytes(
        b"-- une vue ; un commentaire\n"
        b"create or replace view mizan_analytics.v_a with (security_barrier) as\n"
        b"select m.state -- l'etat ; ici\nfrom stock_move m;\n"
        b"comment on view mizan_analytics.v_a is 'a ; b';\n"
    )
    (tmp_path / "0002_b.sql").write_bytes(
        b"create or replace view mizan_analytics.v_a as select m.product_id from stock_move m;\n"
        b"create or replace view mizan_analytics.v_b as\nselect u.factor from uom_uom u;\n"
    )
    queries = script.view_queries(tmp_path)
    assert sorted(queries) == ["v_a", "v_b"]
    assert script.columns_read(queries["v_a"], COLUMNS) == {("stock_move", "product_id")}
    assert script.columns_read(queries["v_b"], COLUMNS) == {("uom_uom", "factor")}


def test_the_catalog_is_read_in_a_read_only_transaction_on_mizan20_hist(script, monkeypatch):
    sent = []

    def psql(sql, base, *, csv=False):
        sent.append((sql, base, csv))
        # A null is unquoted and empty, as COPY writes it.
        return '"stock_move","1","id","integer",,\n"stock_move","2","state","character varying",,"Status"\n'

    monkeypatch.setattr(script.jeu, "psql", psql)
    assert script.read_catalog() == {
        "stock_move": [("id", "integer", None, None), ("state", "character varying", None, "Status")]
    }
    ((sql, base, csv),) = sent
    assert base == "mizan20_hist" and sql.startswith("copy (") and "ir_model_fields" in sql
    assert all(f"'{table}'" in sql for table in sandbox.PERIMETER)


# --- The file committed ---------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def committed():
    return json.loads(SCHEMA_FILE.read_bytes().decode("utf-8"))


def test_the_file_committed_is_the_columns_the_views_and_the_sql_brut_of_the_test_read(script, committed):
    columns = {table: [c["colonne"] for c in described] for table, described in committed["tables"].items()}
    test = evaluation.load_questions(EVAL / "text2sql" / "test.jsonl")  # read, never shown (decision 1)
    raw = [question.raw_sql for question in test if question.raw_sql is not None]
    assert len(raw) == 57
    queries = [*script.view_queries().values(), *raw]
    assert script.granted_columns(queries, columns) == columns
    assert committed["base"] == "mizan20_hist" and set(columns) <= sandbox.PERIMETER


def test_each_column_committed_has_a_type_a_key_and_a_label_field(committed):
    for table, described in committed["tables"].items():
        assert described[0]["colonne"] == "id", table
        for column in described:
            assert set(column) == {"colonne", "type", "cle", "libelle"}
            assert isinstance(column["type"], str) and column["type"], (table, column["colonne"])
            assert column["cle"] is None or isinstance(column["cle"], str)
            assert column["libelle"] is None or isinstance(column["libelle"], str)
    raw = SCHEMA_FILE.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n")


@pytest.mark.odoo
@pytest.mark.skipif(
    os.environ.get("MIZAN_ODOO_TESTS") != "1",
    reason="needs mizan20_hist and MIZAN_COPILOT_BRUT_DSN (prerequisite of Marc): MIZAN_ODOO_TESTS=1",
)
class TestUnderTheRole:
    def test_the_57_sql_brut_run_under_the_role_and_give_the_expected_results(self):
        """Counts only: neither a question of the test nor a result is shown (decision 1)."""
        expected = json.loads((EVAL / "text2sql" / "attendus.json").read_bytes().decode("utf-8"))["resultats"]
        test = evaluation.load_questions(EVAL / "text2sql" / "test.jsonl")
        refused = different = same = 0
        for question in (q for q in test if q.raw_sql is not None):
            try:
                result = sandbox.run_raw(question.raw_sql)
            except sandbox.Refused:
                refused += 1
                continue
            table = evaluation.Table(expected[question.id]["colonnes"], expected[question.id]["lignes"])
            if evaluation.same_result(table, result, ordered=question.ordered):
                same += 1
            else:
                different += 1
        assert (same, refused, different) == (57, 0, 0)
