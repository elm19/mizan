"""The registry of the copilot service (plan HITL-02-CP-06, lot 3, decisions 12 and 13; HITL-02).

The tests that need a base get one of their own, empty, on the server of ``MIZAN_REGISTRY_TEST_DSN``
(fixture ``registry_dsn``), and are skipped without it. The others run anywhere: the views of a query, the
files of the migrations, and a registry that cannot be reached.
"""

import contextlib
import shutil
import threading
import types
import uuid
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from mizan_text2sql import migrations
from mizan_text2sql.service import registry

QUERY_LOG = (
    "id",
    "created_at",
    "user_login",
    "company_ids",
    "question",
    "preset_id",
    "proposal_id",
    "engine",
    "model",
    "views",
    "sql",
    "majority_sql",
    "confidence",
    "abstained",
    "row_count",
    "latency_s",
    "code_commit",
    "error",
    "previous_question",
    "understood_question",
    "odoo_call",
)
MIGRATIONS = [
    "0001_registre.sql",
    "0002_questions_de_suite.sql",
    "0003_relecture.sql",
    "0004_appel_odoo.sql",
]
CORRECTION = (
    "id",
    "query_id",
    "created_at",
    "user_login",
    "verdict",
    "corrected_sql",
    "comment",
    "review_status",
    "reviewed_at",
    "reviewed_by",
    "review_note",
)
ENTRY = registry.QueryEntry(
    id=uuid.UUID("6f1c2a9e-0b7d-4c55-9a51-3f2d8e0c1b42"),
    user_login="acheteur",
    company_ids=[1, 3],
    question="Quel est le stock en main de la chaise de bureau ?",
    preset_id=None,
    proposal_id=4,
    engine="fonctions-qwen7b",
    model="qwen2.5-coder:7b-instruct-q4_K_M",
    views=["v_stock_niveau"],
    sql='SELECT "stock_en_main" FROM "mizan_analytics"."v_stock_niveau"',
    majority_sql="select stock_en_main from v_stock_niveau",
    confidence=0.8,
    abstained=False,
    row_count=2,
    latency_s=1.25,
    code_commit="abc1234",
    error=None,
)


def fetch(dsn: str, query: str, *params) -> list[tuple]:
    with psycopg.connect(dsn) as connection:
        return connection.execute(query, params).fetchall()


def columns(dsn: str, table: str) -> list[str]:
    return [
        name
        for (name,) in fetch(
            dsn,
            "select column_name from information_schema.columns where table_schema = 'public' "
            "and table_name = %s order by ordinal_position",
            table,
        )
    ]


def migrated(dsn: str) -> registry.Registry:
    found = registry.Registry(dsn)
    found.migrate()
    return found


# --- Migrations (decision 12) ----------------------------------------------------


def test_the_migrations_of_the_registry_are_its_own_files_apart_from_those_of_the_views():
    names = [path.name for path in migrations.migration_files(registry.REGISTRY_DIR)]
    assert names == MIGRATIONS
    assert registry.REGISTRY_DIR != migrations.MIGRATIONS_DIR  # a file hashed by attendus.json never changes


def test_the_migrations_apply_on_an_empty_base_then_a_second_time_without_effect(registry_dsn):
    found = registry.Registry(registry_dsn)
    assert found.migrate() == MIGRATIONS
    versions = fetch(registry_dsn, "select version, name, applied_at from schema_version order by version")
    assert [(version, name) for version, name, _ in versions] == list(enumerate(MIGRATIONS, start=1))
    assert columns(registry_dsn, "query_log") == list(QUERY_LOG)
    assert columns(registry_dsn, "correction") == list(CORRECTION)
    tables = fetch(registry_dsn, "select tablename from pg_tables where schemaname = 'public' order by 1")
    assert [name for (name,) in tables] == ["correction", "query_log", "schema_version"]
    assert found.migrate() == []
    assert (
        fetch(registry_dsn, "select version, name, applied_at from schema_version order by version")
        == versions
    )


def test_a_registry_in_service_keeps_its_lines_when_the_follow_ups_arrive(registry_dsn, tmp_path):
    """Plan CP-01, decision 14: the lines of before have neither a previous question nor one understood."""
    shutil.copy(registry.REGISTRY_DIR / MIGRATIONS[0], tmp_path / MIGRATIONS[0])
    found = registry.Registry(registry_dsn)
    assert found.migrate(tmp_path) == MIGRATIONS[:1]
    fetch(
        registry_dsn,
        "insert into query_log (id, user_login, company_ids, question, engine, confidence, abstained, "
        "latency_s, code_commit) values (%s, 'acheteur', '{1}', 'Quel stock ?', 'm', 0.8, false, 1, 'abc') "
        "returning id",
        ENTRY.id,
    )
    assert found.migrate() == MIGRATIONS[1:]
    found.log_query(
        replace(ENTRY, id=uuid.uuid4(), previous_question="Quel stock ?", understood_question="Et hier ?")
    )
    assert fetch(
        registry_dsn,
        "select question, previous_question, understood_question from query_log order by created_at",
    ) == [("Quel stock ?", None, None), (ENTRY.question, "Quel stock ?", "Et hier ?")]


def test_the_tables_belong_to_the_role_that_connects(registry_dsn):
    migrated(registry_dsn)
    owners = fetch(
        registry_dsn,
        "select tableowner = current_user from pg_tables where schemaname = 'public' order by tablename",
    )
    assert owners == [(True,), (True,), (True,)]


def write_migrations(directory, **files: str) -> None:
    shutil.copy(registry.REGISTRY_DIR / "0001_registre.sql", directory / "0001_registre.sql")
    for name, text in files.items():
        (directory / f"{name}.sql").write_bytes(text.encode("utf-8"))


def test_each_migration_is_one_transaction_and_a_failing_one_leaves_the_base_as_before(
    registry_dsn, tmp_path
):
    write_migrations(
        tmp_path,
        **{
            "0002_extra": "create table extra (a integer);",
            "0003_faute": "create table partielle (a integer);\nselect 1 / 0;",
        },
    )
    found = registry.Registry(registry_dsn)
    with pytest.raises(registry.RegistryError, match="0003_faute.sql"):
        found.migrate(tmp_path)
    assert fetch(registry_dsn, "select version from schema_version order by 1") == [(1,), (2,)]
    assert fetch(
        registry_dsn, "select to_regclass('extra') is not null, to_regclass('partielle') is null"
    ) == [(True, True)]
    (tmp_path / "0003_faute.sql").write_bytes(b"create table partielle (a integer);")
    assert found.migrate(tmp_path) == ["0003_faute.sql"]
    assert fetch(registry_dsn, "select version from schema_version order by 1") == [(1,), (2,), (3,)]


@pytest.mark.parametrize(
    "text", ["create table x (a integer);\ncommit;", "begin;\ncreate table x (a integer);"]
)
def test_a_migration_that_controls_its_transaction_is_refused_before_anything_is_applied(
    registry_dsn, tmp_path, text
):
    write_migrations(tmp_path, **{"0002_x": text})
    with pytest.raises(registry.RegistryError, match="0002_x.sql"):
        registry.Registry(registry_dsn).migrate(tmp_path)
    assert fetch(registry_dsn, "select to_regclass('schema_version') is null, to_regclass('x') is null") == [
        (True, True)
    ]


def test_two_migrations_of_the_same_number_are_refused_before_anything_is_applied(registry_dsn, tmp_path):
    write_migrations(
        tmp_path,
        **{"0002_une": "create table une (a integer);", "0002_autre": "create table autre (a integer);"},
    )
    with pytest.raises(registry.RegistryError, match="même numéro"):
        registry.Registry(registry_dsn).migrate(tmp_path)
    assert fetch(
        registry_dsn,
        "select to_regclass('schema_version') is null, to_regclass('query_log') is null, "
        "to_regclass('une') is null, to_regclass('autre') is null",
    ) == [(True, True, True, True)]


# --- Writing (decisions 12 and 7) ----------------------------------------------------


def test_an_entry_is_written_with_every_field_of_decision_12(registry_dsn):
    before = datetime.now(UTC)
    migrated(registry_dsn).log_query(ENTRY)
    with psycopg.connect(registry_dsn) as connection:
        cursor = connection.execute("select * from query_log")
        names = [column.name for column in cursor.description]
        rows = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
    assert len(rows) == 1
    created = rows[0].pop("created_at")
    assert before - timedelta(seconds=5) <= created <= datetime.now(UTC) + timedelta(seconds=5)
    assert rows[0] == asdict(ENTRY)


def test_an_entry_of_an_error_keeps_the_class_of_the_error_and_no_answer(registry_dsn):
    failed = replace(
        ENTRY,
        id=uuid.uuid4(),
        views=[],
        sql=None,
        majority_sql=None,
        confidence=None,
        abstained=None,
        row_count=None,
        error="LlmUnavailable",
    )
    migrated(registry_dsn).log_query(failed)
    assert fetch(registry_dsn, "select error, sql, abstained, row_count from query_log") == [
        ("LlmUnavailable", None, None, None)
    ]


def test_a_record_of_odoo_is_written_with_its_call(registry_dsn):
    """Plan CP-08, decision 7: the call, where a query would be, and the number of records."""
    call = 'POST /json/2/purchase.order/search_read {"limit": 6}'
    read = replace(
        ENTRY, engine="json-2", model=None, views=[], sql=None, majority_sql=None, row_count=1, odoo_call=call
    )
    found = migrated(registry_dsn)
    found.log_query(read)
    found.add_correction(ENTRY.id, user_login="acheteur", verdict="erronee")
    assert fetch(registry_dsn, "select engine, sql, odoo_call, row_count from query_log") == [
        ("json-2", None, call, 1)
    ]
    assert [report.odoo_call for report in found.reports()] == [call]


def test_a_correction_is_written_to_review_with_its_user(registry_dsn):
    found = migrated(registry_dsn)
    found.log_query(ENTRY)
    correction_id = found.add_correction(
        ENTRY.id,
        user_login="relecteur",
        verdict="erronee",
        corrected_sql="select article, stock_en_main from v_stock_niveau",
        comment="Il manque l'article.",
    )
    assert isinstance(correction_id, int)
    rows = fetch(
        registry_dsn,
        "select id, query_id, user_login, verdict, corrected_sql, comment, review_status, reviewed_at, "
        "created_at is not null from correction",
    )
    assert rows == [
        (
            correction_id,
            ENTRY.id,
            "relecteur",
            "erronee",
            "select article, stock_en_main from v_stock_niveau",
            "Il manque l'article.",
            "a_relire",
            None,
            True,
        )
    ]


def test_a_correction_of_an_unknown_answer_writes_nothing(registry_dsn):
    found = migrated(registry_dsn)
    found.log_query(ENTRY)
    assert found.add_correction(uuid.uuid4(), user_login="relecteur", verdict="correcte") is None
    assert fetch(registry_dsn, "select count(*) from correction") == [(0,)]


@pytest.mark.parametrize(
    ("column", "value"), [("verdict", "fausse"), ("review_status", "relue"), ("review_status", None)]
)
def test_the_base_refuses_an_unknown_verdict_or_review_status(registry_dsn, column, value):
    found = migrated(registry_dsn)
    found.log_query(ENTRY)
    values = {"verdict": "erronee", "review_status": "a_relire", column: value}
    with pytest.raises((psycopg.errors.CheckViolation, psycopg.errors.NotNullViolation)):
        fetch(
            registry_dsn,
            "insert into correction (query_id, user_login, verdict, review_status) values (%s, 'x', %s, %s) "
            "returning id",
            ENTRY.id,
            values["verdict"],
            values["review_status"],
        )


def test_the_verdicts_and_the_review_statuses_are_those_of_the_plan():
    assert registry.VERDICTS == ("erronee", "correcte")
    assert registry.REVIEW_STATUSES == ("a_relire", "acceptee", "rejetee")
    assert registry.QUERY_LOG_COLUMNS == QUERY_LOG and registry.CORRECTION_COLUMNS == CORRECTION


# --- The review of a report (plan HITL-04, decision 1) ------------------------------------------


def reported(dsn: str, **changes) -> tuple[registry.Registry, int]:
    """A registry with one report, and its number."""
    found = migrated(dsn)
    found.log_query(replace(ENTRY, **changes))
    number = found.add_correction(
        ENTRY.id, user_login="signaleur", verdict="erronee", corrected_sql="select 1 as un", comment="Non."
    )
    return found, number


def test_a_report_gives_what_its_review_needs_and_no_user(registry_dsn):
    found, number = reported(registry_dsn, question="Et hier ?", understood_question="Quel stock hier ?")
    [report] = found.reports()
    assert (report.id, report.verdict, report.review_status) == (number, "erronee", "a_relire")
    assert report.question == "Quel stock hier ?"  # the one the engine answered
    assert (report.company_ids, report.corrected_sql, report.sql) == ([1, 3], "select 1 as un", ENTRY.sql)
    assert (report.comment, report.preset_id) == ("Non.", None)
    assert "acheteur" not in repr(report) and "signaleur" not in repr(report)
    assert found.report(number) == report and found.report(number + 1) is None


def test_a_review_is_written_once(registry_dsn):
    found, number = reported(registry_dsn)
    written = []
    done = found.review(
        number, status="acceptee", reviewer="marc", before_commit=lambda: written.append("ligne")
    )
    assert done is True and written == ["ligne"] and found.reports() == []
    again = found.review(number, status="rejetee", reviewer="x", before_commit=lambda: written.append("non"))
    assert again is False and written == ["ligne"]
    query = "select review_status, reviewed_by, review_note, reviewed_at is not null from correction"
    assert fetch(registry_dsn, query) == [("acceptee", "marc", None, True)]


def test_a_review_whose_file_cannot_be_written_leaves_the_report_to_review(registry_dsn):
    found, number = reported(registry_dsn)

    def fail():
        raise PermissionError("fichier ouvert ailleurs")

    with pytest.raises(PermissionError):
        found.review(number, status="acceptee", reviewer="marc", before_commit=fail)
    assert [report.id for report in found.reports()] == [number]


def test_ping_says_whether_the_registry_answers(registry_dsn):
    assert registry.Registry(registry_dsn).ping() is True


# --- A registry that cannot be reached (decision 12: no answer without a trace) -------------------

SECRET = "mot-de-passe-du-registre-4c1d"


def test_a_registry_that_cannot_be_reached_raises_without_quoting_its_connection(monkeypatch, tmp_path):
    def connect(dsn, **kwargs):  # the worst case: an error of psycopg that would quote the connection
        raise psycopg.OperationalError(f"connection failed: {dsn}")

    monkeypatch.setattr(registry.psycopg, "connect", connect)
    found = registry.Registry(f"host=127.0.0.1 port=1 dbname=r user=mizan_registre password={SECRET}")
    calls = [
        found.migrate,
        lambda: found.log_query(ENTRY),
        lambda: found.add_correction(ENTRY.id, user_login="x", verdict="erronee"),
        lambda: found.export(tmp_path),
    ]
    for call in calls:
        with pytest.raises(registry.RegistryError) as error:
            call()
        assert SECRET not in str(error.value)
        assert error.value.__cause__ is None and error.value.__suppress_context__
    assert found.ping() is False
    assert SECRET not in repr(found)
    assert list(tmp_path.iterdir()) == []


def test_a_closed_port_is_an_unreachable_registry():
    found = registry.Registry(
        "host=127.0.0.1 port=1 dbname=r user=mizan_registre password=x connect_timeout=2"
    )
    with pytest.raises(registry.RegistryError):
        found.log_query(ENTRY)


# --- The views a query names (decision 12) ------------------------------------------


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("select stock_en_main from v_stock_niveau", ["v_stock_niveau"]),
        (
            'SELECT "s"."article" FROM "mizan_analytics"."v_stock_niveau" AS "s" JOIN '
            '"mizan_analytics"."v_ventes_jour" AS "v" ON "s"."article_id" = "v"."article_id"',
            ["v_stock_niveau", "v_ventes_jour"],
        ),
        (
            "with stock as (select article_id from v_stock_niveau) select * from stock "
            "where article_id in (select article_id from v_commandes_en_cours)",
            ["v_commandes_en_cours", "v_stock_niveau"],
        ),
        ("SELECT fournisseur FROM V_FOURNISSEURS_PERF", ["v_fournisseurs_perf"]),
        ("select 1", []),
        (None, []),
        ("", []),
        ("ce n'est pas une requête", []),
        ("select name from res_partner", []),  # refused by the sandbox: no view
    ],
)
def test_the_views_of_a_query(query, expected):
    assert registry.views_of(query) == expected


def test_two_starts_at_once_apply_each_migration_once(registry_dsn):
    applied: list[list[str]] = []
    errors: list[Exception] = []
    barrier = threading.Barrier(2)

    def start():
        barrier.wait()
        try:
            applied.append(registry.Registry(registry_dsn).migrate())
        except Exception as error:  # noqa: BLE001 (any failure of a start is reported)
            errors.append(error)

    threads = [threading.Thread(target=start) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert sorted(applied[0] + applied[1]) == MIGRATIONS  # the lock is taken file by file
    versions = fetch(registry_dsn, "select version from schema_version order by 1")
    assert versions == [(number,) for number in range(1, len(MIGRATIONS) + 1)]


class EndsBadly:
    """A connection whose statements run, but whose end fails, as a registry that restarts at that moment."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        raise psycopg.OperationalError(f"server closed the connection unexpectedly: {SECRET}")

    def transaction(self):
        return contextlib.nullcontext()

    def execute(self, *args, **kwargs):
        return types.SimpleNamespace(description=None, fetchone=lambda: None, fetchall=lambda: [])


def test_a_failure_at_the_end_of_the_connection_is_a_registry_error(monkeypatch, tmp_path):
    monkeypatch.setattr(registry.psycopg, "connect", lambda dsn, **kwargs: EndsBadly())
    found = registry.Registry("host=127.0.0.1 port=1 dbname=r user=mizan_registre")
    calls = [
        found.migrate,
        lambda: found.log_query(ENTRY),
        lambda: found.add_correction(ENTRY.id, user_login="x", verdict="erronee"),
        lambda: found.export(tmp_path / "export"),
    ]
    for call in calls:
        with pytest.raises(registry.RegistryError) as error:
            call()
        assert SECRET not in str(error.value) and error.value.__suppress_context__
    assert found.ping() is False
    assert not (tmp_path / "export").exists()
