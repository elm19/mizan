"""Versioned SQL migrations of the schema ``mizan_analytics`` (CP-01).

The files of ``copilot_service/migrations/`` are numbered ``0001_<name>.sql``, ``0002_<name>.sql``... Each one
can be replayed (decision 2 of plan CP-01-SEC): applying them to a database that already has the schema gives
the same result. They are sent in order, in one transaction, to ``psql`` in the ``db`` container of
``../odoo``, as the owner ``odoo`` and without a password (local authentication in the container). The login
of ``mizan_copilot`` (lot 2, SEC-05) goes the same way.
"""

import base64
import hashlib
import hmac
import os
import re
import subprocess
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"
COMPOSE_FILE = Path(__file__).resolve().parents[3] / "odoo" / "docker-compose.yml"
DATABASE = "mizan20"
# The only bases reached: mizan20, and its copy with the history of SIM-06 (plan SIM-06, decision 14).
DATABASES = (DATABASE, "mizan20_hist")
# The roles whose login ``login_sql`` gives, and the base each one reaches: mizan_copilot_brut, the role of
# the raw schema of CP-09, exists on mizan20_hist only (plan QR2, lot 2, decision 2).
ROLES = {"mizan_copilot": DATABASE, "mizan_copilot_brut": "mizan20_hist"}
PSQL = ["psql", "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-U", "odoo"]
# Removed before looking for transaction control: what PostgreSQL does not read as statements.
_QUOTED = re.compile(
    r"""(?<![\w$])\$([A-Za-z_]\w*|)\$.*?\$\1\$  # dollar-quoted body; a tag cannot follow a name character
    |[eE]'(?:[^'\\]|\\.|'')*'|'(?:[^']|'')*'|"(?:[^"]|"")*"  # strings and quoted names
    |--[^\n]*|/\*.*?\*/  # comments""",
    re.DOTALL | re.VERBOSE,
)
_TRANSACTION_CONTROL = frozenset(
    ["abort", "begin", "commit", "end", "prepare", "release", "rollback", "savepoint", "start"]
)


def migration_files(directory: Path = MIGRATIONS_DIR) -> list[Path]:
    """Return the migration files of ``directory`` in the order they are applied."""
    return sorted(directory.glob("[0-9][0-9][0-9][0-9]_*.sql"))


def migration_sql(directory: Path = MIGRATIONS_DIR) -> str:
    """Return the migrations of ``directory`` as one script, without transaction control.

    Raises:
        FileNotFoundError: if ``directory`` holds no migration, which would apply nothing yet succeed.
        ValueError: if a file begins, ends or splits the transaction itself, or holds a ``psql`` command such
            as ``\\connect``: either would let a dry run commit.
    """
    files = migration_files(directory)
    if not files:
        raise FileNotFoundError(f"no migration in {directory}")
    parts = []
    for path in files:
        text = path.read_bytes().decode("utf-8")
        code = _QUOTED.sub(" ", text)
        if "\\" in code:
            raise ValueError(f"{path.name}: psql commands are not allowed")
        for statement in code.split(";"):
            words = statement.split()
            if words and words[0].lower() in _TRANSACTION_CONTROL:
                raise ValueError(f"{path.name}: transaction control is not allowed ({' '.join(words[:2])})")
        parts.append(f"-- {path.name}\n{text.rstrip()}\n")
    return "".join(parts)


def run_psql(
    script: str, *, timeout: float = 300, database: str = DATABASE, options: str = "", csv: bool = False
) -> subprocess.CompletedProcess[str]:
    """Send ``script`` to ``psql`` on ``database`` in the ``db`` container and return its result.

    Output is unaligned, tuples only and quiet: one line per row, no command tag; in CSV if ``csv``. The
    script is sent as UTF-8 bytes, so that Windows does not turn its line ends into CRLF. ``options`` are
    settings of the session, passed as ``PGOPTIONS`` (``-c default_transaction_read_only=on`` for instance).

    Raises:
        ValueError: if ``database`` is not one of ``DATABASES``; nothing is sent.
    """
    if database not in DATABASES:
        raise ValueError(f"database {database!r} refused: only {', '.join(DATABASES)}")
    compose = ["docker", "compose", "-f", str(COMPOSE_FILE), "exec", "-T", "-e", "PGCLIENTENCODING=UTF8"]
    if options:
        compose += ["-e", f"PGOPTIONS={options}"]
    command = [*compose, "db", *PSQL, *(["--csv"] if csv else []), "-d", database]
    result = subprocess.run(command, input=script.encode("utf-8"), capture_output=True, timeout=timeout)
    return subprocess.CompletedProcess(
        result.args, result.returncode, result.stdout.decode("utf-8"), result.stderr.decode("utf-8")
    )


def migrate(*, rollback: bool, database: str = DATABASE) -> subprocess.CompletedProcess[str]:
    """Apply every migration to ``database`` in one transaction, then roll it back or commit it.

    With ``ON_ERROR_STOP``, the first error stops ``psql`` and the transaction is never committed. A lock held
    by another session makes a statement fail after 10 s instead of waiting past the timeout of ``run_psql``,
    which would stop the client while ``psql`` keeps the script in the container.
    """
    end = "rollback" if rollback else "commit"
    script = f"begin;\nset local lock_timeout = '10s';\n{migration_sql()}{end};\n"
    return run_psql(script, database=database)


def scram_verifier(password: str, *, salt: bytes | None = None, iterations: int = 4096) -> str:
    """Return the SCRAM-SHA-256 verifier that PostgreSQL stores for ``password`` (RFC 5802 and 7677).

    psql's ``\\password`` computes it the same way, so that the server never receives the password: neither
    ``pg_stat_activity`` nor the server log, which records a failing statement, can show it.
    """
    salt = os.urandom(16) if salt is None else salt
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    stored_key = hashlib.sha256(hmac.digest(salted, b"Client Key", "sha256")).digest()
    server_key = hmac.digest(salted, b"Server Key", "sha256")
    encoded = [base64.b64encode(data).decode() for data in (salt, stored_key, server_key)]
    return "SCRAM-SHA-256${}:{}${}:{}".format(iterations, *encoded)


def login_sql(password: str, role: str = "mizan_copilot") -> str:
    """Return the statement that gives ``role`` the login and ``password``, by its verifier only.

    Raises:
        ValueError: if ``role`` is not one of ``ROLES``, or unless ``password`` is non-empty printable ASCII.
            libpq normalizes a password (SASLprep) before it authenticates and leaves only such a password
            unchanged: another one could not match the verifier computed here.
    """
    if role not in ROLES:
        raise ValueError(f"role {role!r} refused: only {', '.join(ROLES)}")
    if not password or not all(" " <= char <= "~" for char in password):
        raise ValueError("the password must be non-empty printable ASCII")
    return f"alter role {role} with login password '{scram_verifier(password)}';\n"
