"""Export of the registry (plan HITL-02-CP-06, lot 3, decision 13; HITL-03).

``uv run python copilot_service/scripts/export_registre.py --sortie <dossier>`` writes ``query_log.csv`` and
``correction.csv``: UTF-8, LF line ends, one header, one record by line of the table, nothing but the
registry. On a base of its own (fixture ``registry_dsn``), skipped without ``MIZAN_REGISTRY_TEST_DSN``.
"""

import csv
import importlib.util
import io
import json
import uuid
from dataclasses import replace
from pathlib import Path

import psycopg
import pytest
from mizan_text2sql.service import registry
from psycopg.conninfo import conninfo_to_dict

EXPORT = Path(__file__).resolve().parents[1] / "scripts" / "export_registre.py"
ENTRY = registry.QueryEntry(
    id=uuid.UUID("5d0c7a1e-2b3f-4e8a-9c6d-1f0e2a3b4c5d"),
    user_login="acheteur",
    company_ids=[1, 3],
    question='Stock « en main », par article ; et "réservé" ?',
    preset_id=None,
    proposal_id=None,
    engine="fonctions-qwen7b",
    model="qwen2.5-coder:7b-instruct-q4_K_M",
    views=["v_stock_niveau", "v_ventes_jour"],
    sql='SELECT "article" FROM "mizan_analytics"."v_stock_niveau"',
    majority_sql="select article\nfrom v_stock_niveau",
    confidence=0.6,
    abstained=False,
    row_count=12,
    latency_s=31.5,
    code_commit="abc1234",
    error=None,
    previous_question="Stock de l'article E-COM11 ?",
    understood_question='Stock « en main », par article ; et "réservé" ?',
)


def load_export():
    spec = importlib.util.spec_from_file_location("export_registre", EXPORT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def filled(dsn: str) -> registry.Registry:
    found = registry.Registry(dsn)
    found.migrate()
    found.log_query(ENTRY)
    second = replace(
        ENTRY,
        id=uuid.UUID("7e1d8b2f-3c4a-4f9b-8d7e-2a1b3c4d5e6f"),
        question="Couverture du stock",
        preset_id="couverture-stock",
        engine="catalogue",
        model=None,
        previous_question=None,
        understood_question=None,
        views=["v_stock_niveau"],
        majority_sql=None,
        confidence=1.0,
        row_count=1,
    )
    found.log_query(second)
    found.add_correction(
        ENTRY.id,
        user_login="relecteur",
        verdict="erronee",
        corrected_sql="select article, stock_en_main\nfrom v_stock_niveau",
        comment="Il manque le stock, ligne 1 ; voir « réservé ».",
    )
    return found


def test_the_export_of_a_registry_not_migrated_yet_says_what_to_do(registry_dsn, tmp_path):
    """After an update, before the service starts again (plan HITL-04, migration 0003)."""
    found = filled(registry_dsn)
    with psycopg.connect(registry_dsn) as connection:
        connection.execute("alter table correction drop column reviewed_by, drop column review_note")
    with pytest.raises(registry.RegistryError, match="redémarrer le service"):
        found.export(tmp_path / "sortie")
    assert not (tmp_path / "sortie").exists()


def test_the_export_writes_both_files_with_their_headers_in_utf8_and_lf(registry_dsn, tmp_path):
    counts = filled(registry_dsn).export(tmp_path)
    assert counts == {"query_log.csv": 2, "correction.csv": 1}
    assert sorted(path.name for path in tmp_path.iterdir()) == ["correction.csv", "query_log.csv"]
    for name, columns in (
        ("query_log.csv", registry.QUERY_LOG_COLUMNS),
        ("correction.csv", registry.CORRECTION_COLUMNS),
    ):
        data = (tmp_path / name).read_bytes()
        text = data.decode("utf-8")  # strict: UTF-8, no BOM
        assert not data.startswith(b"\xef\xbb\xbf") and b"\r" not in data and data.endswith(b"\n")
        records = list(csv.reader(io.StringIO(text, newline="")))
        assert tuple(records[0]) == columns
        assert len(records) == counts[name] + 1  # one record by line of the table


def test_the_values_are_written_as_the_registry_holds_them(registry_dsn, tmp_path):
    filled(registry_dsn).export(tmp_path)
    with (tmp_path / "query_log.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    first = next(row for row in rows if row["id"] == str(ENTRY.id))
    assert first["question"] == ENTRY.question and first["majority_sql"] == ENTRY.majority_sql
    assert first["previous_question"] == ENTRY.previous_question
    assert first["understood_question"] == ENTRY.understood_question
    assert json.loads(first["company_ids"]) == [1, 3]
    assert json.loads(first["views"]) == ["v_stock_niveau", "v_ventes_jour"]
    assert (first["abstained"], first["confidence"], first["row_count"]) == ("false", "0.6", "12")
    assert (first["preset_id"], first["error"]) == ("", "")
    assert "T" in first["created_at"] and first["created_at"][:4].isdigit()
    second = next(row for row in rows if row["id"] != str(ENTRY.id))
    assert (second["engine"], second["model"], second["preset_id"]) == ("catalogue", "", "couverture-stock")
    with (tmp_path / "correction.csv").open(encoding="utf-8", newline="") as handle:
        [correction] = list(csv.DictReader(handle))
    assert (correction["query_id"], correction["verdict"], correction["review_status"]) == (
        str(ENTRY.id),
        "erronee",
        "a_relire",
    )
    assert correction["corrected_sql"] == "select article, stock_en_main\nfrom v_stock_niveau"
    assert correction["comment"] == "Il manque le stock, ligne 1 ; voir « réservé »."
    assert correction["reviewed_at"] == ""


def test_the_command_exports_into_the_folder_given_and_prints_counts_only(
    registry_dsn, tmp_path, monkeypatch, capsys
):
    filled(registry_dsn)
    module = load_export()
    monkeypatch.setattr(module.registry, "registry_dsn", lambda: registry_dsn)
    monkeypatch.setenv("MIZAN_COPILOT_TOKEN", "jeton-de-test-c0ffee42")
    out = tmp_path / "export" / "registre"
    assert module.main(["--sortie", str(out)]) == 0
    printed = capsys.readouterr()
    assert "query_log.csv : 2" in printed.out and "correction.csv : 1" in printed.out
    secrets = ["jeton-de-test-c0ffee42", registry_dsn]
    password = conninfo_to_dict(registry_dsn).get("password")
    if password:
        secrets.append(password)
    files = [path.read_bytes().decode("utf-8") for path in out.iterdir()]
    for secret in secrets:  # no secret in what is printed or written
        assert secret not in printed.out + printed.err
        assert all(secret not in text for text in files)


def test_the_command_reports_an_unreachable_registry_without_quoting_it(tmp_path, monkeypatch, capsys):
    module = load_export()
    dsn = "host=127.0.0.1 port=1 dbname=r user=mizan_registre password=secret-export-77 connect_timeout=2"
    monkeypatch.setattr(module.registry, "registry_dsn", lambda: dsn)
    assert module.main(["--sortie", str(tmp_path / "x")]) == 1
    printed = capsys.readouterr()
    assert "secret-export-77" not in printed.out + printed.err and "registre" in printed.err
    assert not (tmp_path / "x").exists()


def test_the_command_needs_a_folder():
    with pytest.raises(SystemExit):
        load_export().main([])
