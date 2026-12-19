"""The registry of the copilot service: each answer and each report, in a base of its own (HITL-02, -03).

Plan HITL-02-CP-06, lot 3, decisions 12 and 13. The registry is a PostgreSQL 16 base apart, in the container
``copilot-registry``, owned by the role ``mizan_registre``; the service is the only one that writes there.

- **Migrations.** The SQL files of ``copilot_service/registry/`` (``0001_<name>.sql``…), apart from those of
  the views, are applied by the service when it starts: one transaction by file, noted in ``schema_version``;
  a file applied is never applied again, a file that fails leaves the base as it was.
- **``query_log``.** One line by answer of ``/v1/ask``, abstentions, questions pré-remplies and errors
  included: the fields of decision 12, the number of rows but never a row. One line by answer of
  ``/v1/records`` too: the call made to Odoo and the number of records, never what they hold (plan CP-08).
- **``correction``.** One line by report of ``/v1/feedback``, to review (``a_relire``). The review tool
  (``copilot_service/scripts/relire_signalements.py``, plan HITL-04) reads them by ``reports`` and writes its
  decision by ``review``: ``acceptee`` or ``rejetee``, once.
- **No answer without a trace.** Any failure to reach or write the registry raises :class:`RegistryError`,
  whose message quotes nothing of the connection; the API answers 503 and gives no answer.
- **Export** (HITL-03): ``query_log.csv`` and ``correction.csv``, UTF-8, LF, one header.
"""

import csv
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import astuple, dataclass, fields
from datetime import date, datetime
from pathlib import Path

import psycopg
import sqlglot
from psycopg.conninfo import make_conninfo
from sqlglot import exp

from mizan_text2sql import config, migrations, sandbox

REGISTRY_DIR = Path(__file__).resolve().parents[2] / "registry"  # copilot_service/registry
ROLE = "mizan_registre"
DEFAULT_HOST = "127.0.0.1"  # the port published by copilot_service/docker-compose.yml, never localhost
DEFAULT_PORT = 5434
DEFAULT_DATABASE = "copilot_registry"
CONNECT_TIMEOUT = 5  # seconds before an unreachable registry gives a 503
PLACEHOLDER = "a-remplacer"  # the value of .env.example: no password configured
VERDICTS = ("erronee", "correcte")
REVIEW_STATUSES = ("a_relire", "acceptee", "rejetee")
QUERY_LOG_COLUMNS = (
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
CORRECTION_COLUMNS = (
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
_VERSION_TABLE = """create table if not exists schema_version (
    version integer primary key,
    name text not null,
    applied_at timestamptz not null default now()
)"""
_LOCK = 4_242_020_312  # pg_advisory_xact_lock: two starts never apply the same migration twice


class RegistryError(Exception):
    """The registry cannot be reached, migrated or written; the message never quotes the connection."""


@dataclass(frozen=True)
class QueryEntry:
    """One line of ``query_log``: the fields of decision 12 but ``created_at``, which the base gives.

    For an error, ``error`` is the class of the exception, and the answer fields (``sql``, ``majority_sql``,
    ``confidence``, ``abstained``, ``row_count``) are None. ``previous_question`` and ``understood_question``
    are those of a free question (plan CP-01, decision 14), None for a question pré-remplie. ``odoo_call`` is
    the call of JSON-2 that looked for a record of Odoo, in place of a query (plan CP-08, decision 7).
    """

    id: uuid.UUID
    user_login: str
    company_ids: list[int]
    question: str
    preset_id: str | None
    proposal_id: int | None
    engine: str
    model: str | None
    views: list[str]
    sql: str | None
    majority_sql: str | None
    confidence: float | None
    abstained: bool | None
    row_count: int | None
    latency_s: float
    code_commit: str
    error: str | None
    previous_question: str | None = None
    understood_question: str | None = None
    odoo_call: str | None = None


_ENTRY_COLUMNS = tuple(field.name for field in fields(QueryEntry))


@dataclass(frozen=True)
class Report:
    """A report and the answer it is about, for its review (plan HITL-04, decision 1): no name of a user.

    ``question`` is the question understood, the one the engine answered, ``typed_question`` the one typed
    after ``previous_question``; ``sql`` is the query served, None for an abstention, an error or a record of
    Odoo, which has its call in ``odoo_call``.
    """

    id: int
    created_at: datetime
    verdict: str
    corrected_sql: str | None
    comment: str | None
    review_status: str
    question: str
    preset_id: str | None
    company_ids: list[int]
    sql: str | None
    majority_sql: str | None
    abstained: bool | None
    error: str | None
    previous_question: str | None
    typed_question: str
    odoo_call: str | None


# The columns of the first two migrations only: the reports are read before the next ones are applied too. A
# line as JSON has no ``odoo_call`` before 0004, where its column would be an error.
_REPORTS = """select c.id, c.created_at, c.verdict, c.corrected_sql, c.comment, c.review_status,
    coalesce(q.understood_question, q.question), q.preset_id, q.company_ids, q.sql, q.majority_sql,
    q.abstained, q.error, q.previous_question, q.question, to_jsonb(q) ->> 'odoo_call'
from correction c join query_log q on q.id = c.query_id"""


def registry_dsn() -> str:
    """The connection of ``mizan_registre`` to the registry, read by ``config`` (environment, then ``.env``).

    ``MIZAN_REGISTRY_HOST`` (127.0.0.1), ``MIZAN_REGISTRY_PORT`` (5434) and ``MIZAN_REGISTRY_DB``
    (``copilot_registry``) name the registry, from the station by default; the compose names its container.
    ``MIZAN_REGISTRY_PASSWORD`` is required, and never shown.

    Raises:
        config.ConfigError: if the password is missing or left to the value of ``.env.example``, or the port
            is not a port; never quoting the password.
    """
    password = config.api_key("MIZAN_REGISTRY_PASSWORD")
    if password == PLACEHOLDER:
        raise config.ConfigError(
            "MIZAN_REGISTRY_PASSWORD laissé à la valeur de .env.example : le service ne démarre pas "
            "sans registre"
        )
    port = config.setting("MIZAN_REGISTRY_PORT", str(DEFAULT_PORT))
    if not (port.isdecimal() and port.isascii() and 0 < int(port) < 65536):  # never a ValueError of int()
        raise config.ConfigError("MIZAN_REGISTRY_PORT doit être un port, de 1 à 65535")
    return make_conninfo(
        host=config.setting("MIZAN_REGISTRY_HOST", DEFAULT_HOST),
        port=port,
        dbname=config.setting("MIZAN_REGISTRY_DB", DEFAULT_DATABASE),
        user=ROLE,
        password=password,
        connect_timeout=CONNECT_TIMEOUT,
    )


def views_of(query: str | None) -> list[str]:
    """The views of ``mizan_analytics`` that ``query`` names, sorted; none if the sandbox refuses it.

    The query is read as the sandbox reads it (``sandbox.analyse``, which qualifies each view), so that a
    common table expression is never taken for a view, whatever its name or case.
    """
    if not query:
        return []
    try:
        tree = sqlglot.parse_one(sandbox.analyse(query), read="postgres")
    except (sandbox.Refused, sqlglot.errors.SqlglotError):
        return []
    return sorted({table.name for table in tree.find_all(exp.Table) if table.db == sandbox.SCHEMA})


class Registry:
    """The registry of the service, reached by a connection of ``mizan_registre``.

    Each call opens its own connection, within ``CONNECT_TIMEOUT`` seconds, and writes in one transaction.
    Its ``repr`` never shows the connection, which holds the password.
    """

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def __repr__(self) -> str:
        return f"Registry({ROLE})"

    def _connect(self) -> psycopg.Connection:
        try:
            return psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT)
        except psycopg.Error as error:  # its message may quote the connection: only its class is kept
            raise RegistryError(f"registre injoignable ({type(error).__name__})") from None

    def ping(self) -> bool:
        """Whether the registry answers."""
        try:
            with self._connect() as connection:
                connection.execute("select 1")
        except (RegistryError, psycopg.Error):
            return False
        return True

    def migrate(self, directory: Path = REGISTRY_DIR) -> list[str]:
        """Apply the migrations of ``directory`` not applied yet, one transaction each, in order.

        Returns:
            The names of the files applied, none when the registry is up to date.

        Raises:
            RegistryError: if a file controls its transaction or holds a command of ``psql`` (nothing is
                applied), or fails (the files before it stay applied, it leaves nothing), or the registry
                cannot be reached; the message names the file, never the connection.
        """
        try:
            migrations.migration_sql(directory)  # refuses transaction control and psql commands in any file
        except (FileNotFoundError, ValueError) as error:
            raise RegistryError(f"migrations du registre refusées : {error}") from None
        found = migrations.migration_files(directory)
        files = {int(path.name[:4]): path for path in found}
        if len(files) != len(found):
            raise RegistryError("migrations du registre refusées : deux fichiers portent le même numéro")
        applied: list[str] = []
        current: str | None = None  # the file being applied, None between two files
        try:
            with self._connect() as connection:
                for version, path in sorted(files.items()):
                    current = path.name
                    with connection.transaction():
                        # the lock first: two starts at once neither race on schema_version nor apply a file
                        # twice
                        connection.execute("select pg_advisory_xact_lock(%s)", (_LOCK,))
                        connection.execute(_VERSION_TABLE)
                        done = connection.execute(
                            "select 1 from schema_version where version = %s", (version,)
                        ).fetchone()
                        if not done:
                            connection.execute(path.read_bytes().decode("utf-8"))
                            connection.execute(
                                "insert into schema_version (version, name) values (%s, %s)",
                                (version, path.name),
                            )
                    if not done:
                        applied.append(path.name)
                    current = None
        except psycopg.Error as error:  # in a file, or when the connection ends: its class only
            where = f"migration {current} du registre en échec" if current else "registre en échec"
            raise RegistryError(
                f"{where} ({type(error).__name__}) : rien de ce fichier n'est appliqué"
            ) from None
        return applied

    def log_query(self, entry: QueryEntry) -> None:
        """Write the line of ``entry`` in ``query_log``.

        Raises:
            RegistryError: if the registry cannot be reached or written.
        """
        columns = ", ".join(_ENTRY_COLUMNS)
        placeholders = ", ".join(["%s"] * len(_ENTRY_COLUMNS))
        self._write(f"insert into query_log ({columns}) values ({placeholders})", astuple(entry))

    def add_correction(
        self,
        query_id: uuid.UUID,
        *,
        user_login: str,
        verdict: str,
        corrected_sql: str | None = None,
        comment: str | None = None,
    ) -> int | None:
        """Write a report of the answer ``query_id`` in ``correction``, to review (``a_relire``).

        Returns:
            The identifier of the correction, or None if no answer ``query_id`` is in the registry (nothing is
            written then).

        Raises:
            RegistryError: if the registry cannot be reached or written.
        """
        found = self._write(
            "insert into correction (query_id, user_login, verdict, corrected_sql, comment) "
            "select %s, %s, %s, %s, %s where exists (select 1 from query_log where id = %s) returning id",
            (query_id, user_login, verdict, corrected_sql, comment, query_id),
        )
        return found[0] if found else None

    def reports(self) -> list[Report]:
        """The reports still to review, the oldest first.

        Raises:
            RegistryError: if the registry cannot be reached or read.
        """
        return self._reports("where c.review_status = 'a_relire'")

    def report(self, number: int) -> Report | None:
        """The report ``number``, reviewed or not, or None if the registry has none.

        Raises:
            RegistryError: if the registry cannot be reached or read.
        """
        found = self._reports("where c.id = %s", (number,))
        return found[0] if found else None

    def _reports(self, condition: str, params: Sequence = ()) -> list[Report]:
        try:
            with self._connect() as connection:
                rows = connection.execute(f"{_REPORTS} {condition} order by c.id", params).fetchall()
        except psycopg.Error as error:
            raise RegistryError(f"lecture du registre en échec ({type(error).__name__})") from None
        return [Report(*row) for row in rows]

    def review(
        self,
        number: int,
        *,
        status: str,
        reviewer: str,
        note: str | None = None,
        before_commit: Callable[[], object] | None = None,
    ) -> bool:
        """Write the review of the report ``number``, if it is still to review.

        Args:
            number: The report.
            status: ``acceptee`` or ``rejetee``.
            reviewer: Who reviewed it, kept in the registry only.
            note: Why it is rejected.
            before_commit: Called once the line is written and before it is committed: what it raises leaves
                the report to review, and goes to the caller. The correction joins its file there.

        Returns:
            False if the registry has no such report to review; ``before_commit`` is not called then.

        Raises:
            RegistryError: if the registry cannot be reached or written.
        """
        statement = (
            "update correction set review_status = %s, reviewed_at = now(), reviewed_by = %s, "
            "review_note = %s where id = %s and review_status = 'a_relire'"
        )
        try:
            with self._connect() as connection, connection.transaction():
                if connection.execute(statement, (status, reviewer, note, number)).rowcount != 1:
                    return False
                if before_commit is not None:
                    before_commit()
        except psycopg.Error as error:
            raise RegistryError(f"écriture au registre en échec ({type(error).__name__})") from None
        return True

    def _write(self, statement: str, params: Sequence) -> tuple | None:
        """One statement in one transaction; any error of psycopg, the end of the connection included, is a
        ``RegistryError``."""
        try:
            with self._connect() as connection, connection.transaction():
                cursor = connection.execute(statement, params)
                return cursor.fetchone() if cursor.description else None
        except psycopg.Error as error:
            raise RegistryError(f"écriture au registre en échec ({type(error).__name__})") from None

    def export(self, directory: Path) -> dict[str, int]:
        """Write ``query_log.csv`` and ``correction.csv`` into ``directory`` (HITL-03, decision 13).

        UTF-8 without BOM, LF line ends, one header, one record by line of the table, by date of creation.
        A text holding a line end, a comma or a quote is quoted (RFC 4180); a list is written in JSON, a date
        in ISO 8601, a boolean as ``true`` or ``false``, nothing as an empty field. The registry is read
        before any file is written: an unreachable registry leaves ``directory`` untouched. Texts are kept
        exactly as written, a leading ``=`` included: the files are a set for retraining, to read with
        ``csv`` or pandas, or to import as text into a spreadsheet, never to open there directly.

        Returns:
            The number of records of each file.

        Raises:
            RegistryError: if the registry cannot be reached or read.
        """
        tables = {"query_log.csv": QUERY_LOG_COLUMNS, "correction.csv": CORRECTION_COLUMNS}
        read: dict[str, list[tuple]] = {}
        try:
            with self._connect() as connection:
                for name, columns in tables.items():
                    table = name.removesuffix(".csv")
                    read[name] = connection.execute(
                        f"select {', '.join(columns)} from {table} order by created_at, id"
                    ).fetchall()
        except psycopg.errors.UndefinedColumn:  # a registry that the service of this version has not migrated
            raise RegistryError(
                "registre d'une version plus ancienne : redémarrer le service d'abord"
            ) from None
        except psycopg.Error as error:  # the end of the connection included
            raise RegistryError(f"lecture du registre en échec ({type(error).__name__})") from None
        directory.mkdir(parents=True, exist_ok=True)
        for name, columns in tables.items():
            with (directory / name).open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle, lineterminator="\n")
                writer.writerow(columns)
                writer.writerows([_csv_value(value) for value in row] for row in read[name])
        return {name: len(rows) for name, rows in read.items()}


def _csv_value(value: object) -> str:
    """A value of the registry as a field of CSV."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, date):  # a datetime is a date
        return value.isoformat()
    return str(value)
