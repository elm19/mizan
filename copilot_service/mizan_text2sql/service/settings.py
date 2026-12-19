"""The configuration of the copilot service (plan HITL-02-CP-06, decisions 2, 4, 6, 10 and 11).

Every value is read by ``config``: from the environment, else from the ``.env`` of the repository, which only
the code opens. The service refuses to start without a token, on an unknown engine, on ``copilote-api`` in
local mode, or on a connection of the views that is malformed or names another role than ``mizan_copilot``.
No error of the configuration quotes the token, a key or the connection, which holds a password; the
``repr`` of the settings shows neither the token nor the connection.

Variables (documented in ``.env.example``):

- ``MIZAN_COPILOT_TOKEN``: the token shared with Odoo, required on every route ``/v1/*``;
- ``MIZAN_COPILOT_ENGINE``: the engine of the questions that name none, ``fonctions-qwen7b-propositions`` (B
  and the queries on the proposals, default), ``fonctions-qwen7b`` (B as QR2 measured it), ``copilote-local``,
  ``copilote-api`` or ``hybride``; Odoo names that of its Settings (plan CP-02/ODO-08, decision 12);
- ``MIZAN_COPILOT_MODE``: ``local`` (default) or ``api``, which allows ``copilote-api`` and requires a key of
  Groq at the start, whatever the engine (plan CP-02/ODO-08, decision 4);
- ``MIZAN_COPILOT_DB``: the base of Odoo the service reads, ``mizan20`` by default, as ``mizan_copilot``
  through ``MIZAN_COPILOT_DSN``, whose base name it replaces;
- ``MIZAN_COPILOT_QUEUE_TIMEOUT``: the seconds a question waits for its turn, 120 by default;
- ``MIZAN_COPILOT_API_WAIT``: the seconds one call to the API may wait when its limit is reached, 0 by default
  (the question then fails at once);
- ``MIZAN_COPILOT_SEC06_JOURNAL``: the SEC-06 journal of the sends to an API;
- ``MIZAN_OLLAMA_HOST``: the address of Ollama, ``http://127.0.0.1:11435`` by default;
- ``MIZAN_COPILOT_DB_HOST``: the host of the base of Odoo, in place of that of ``MIZAN_COPILOT_DSN``, for the
  container (``host.docker.internal``), never a copy of the connection (lot 3, decision 14);
- ``MIZAN_COPILOT_DB_PORT``: the port of the base of Odoo, in place of that of ``MIZAN_COPILOT_DSN``: in the
  network of ``compose.yaml``, the base listens on 5432, not on the port published on the station (plan
  DEP-01, decision 8);
- ``MIZAN_COPILOT_ODOO_URL``: the address of Odoo for its records by JSON-2, ``http://127.0.0.1:8069`` by
  default; no key with it: Odoo gives one for each record (plan CP-08, decision 9);
- ``MIZAN_REGISTRY_PASSWORD`` (required), ``MIZAN_REGISTRY_HOST``, ``MIZAN_REGISTRY_PORT`` and
  ``MIZAN_REGISTRY_DB``: the registry of the answers (lot 3, decision 12; see ``registry.registry_dsn``).

The service also refuses to start without the development examples (``eval/text2sql/dev.jsonl``), which C
reads: in an image, ``systems.ROOT`` must lead to them.
"""

import math
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from mizan_text2sql import config, llm, sandbox, systems
from mizan_text2sql.service import registry
from mizan_text2sql.service.engines import API_ENGINES, DEFAULT_ENGINE, ENGINES

MODES = ("local", "api")
DEFAULT_DATABASE = "mizan20"  # decision 4
DEFAULT_QUEUE_TIMEOUT = 120.0  # seconds (decision 6)
DEFAULT_ODOO_URL = "http://127.0.0.1:8069"  # never localhost: Docker publishes on IPv4 only
DEFAULT_SEC06_JOURNAL = systems.ROOT / "outputs" / "copilote" / "sec06-journal.jsonl"
ROLE = "mizan_copilot"  # the only role of the service (decision 4)
PLACEHOLDER = "a-remplacer"  # the value of .env.example: no token configured


@dataclass(frozen=True)
class Settings:
    """The settings of the service, checked when built.

    Attributes:
        token: The shared token, neither empty nor the value of ``.env.example``; never shown by ``repr``.
        dsn: The connection of ``mizan_copilot`` to ``database``; holds the password, never shown by ``repr``.
        engine: The engine of the questions that name none (decision 2).
        mode: ``local`` or ``api`` (decision 11).
        database: The base of Odoo read (decision 4).
        queue_timeout: The seconds a question waits for its turn (decision 6).
        sec06_journal: Where the SEC-06 journal of the sends to an API is appended.
        ollama_host: The address of Ollama.
        registry_dsn: The connection of ``mizan_registre`` to the registry; holds the password, never shown
            by ``repr``. None in a test that gives the service a registry of its own.
        odoo_url: The address of Odoo, for its records by JSON-2 (plan CP-08, decision 9).

    Raises:
        config.ConfigError: for an empty token, a connection malformed or of another role than
            ``mizan_copilot``, an unknown engine or mode, ``copilote-api`` in local mode, a timeout that is
            not a positive number, or an address of Odoo that is none; the message never quotes the token nor
            the connection.
    """

    token: str = field(repr=False)
    dsn: str = field(repr=False)
    engine: str = DEFAULT_ENGINE
    mode: str = "local"
    database: str = DEFAULT_DATABASE
    queue_timeout: float = DEFAULT_QUEUE_TIMEOUT
    sec06_journal: Path = DEFAULT_SEC06_JOURNAL
    ollama_host: str = llm.DEFAULT_HOST
    registry_dsn: str | None = field(default=None, repr=False)
    odoo_url: str = DEFAULT_ODOO_URL
    api_wait: float = 0.0  # seconds one call to the API may wait on a 429

    def __post_init__(self) -> None:
        if not self.token or self.token == PLACEHOLDER:
            raise config.ConfigError(
                "MIZAN_COPILOT_TOKEN vide ou laissé à la valeur de .env.example : le service ne démarre pas "
                "sans jeton"
            )
        _check_role(self.dsn)
        if self.engine not in ENGINES:
            raise config.ConfigError(
                f"MIZAN_COPILOT_ENGINE inconnu : {self.engine!r} ; connus : {', '.join(ENGINES)}"
            )
        if self.mode not in MODES:
            raise config.ConfigError(f"MIZAN_COPILOT_MODE inconnu : {self.mode!r} ; connus : local, api")
        if self.engine in API_ENGINES and self.mode != "api":
            raise config.ConfigError(
                f"{self.engine} envoie à une API : il demande le mode api (MIZAN_COPILOT_MODE=api)"
            )
        if not (math.isfinite(self.queue_timeout) and self.queue_timeout > 0):
            raise config.ConfigError("MIZAN_COPILOT_QUEUE_TIMEOUT doit être un nombre de secondes positif")
        if not (math.isfinite(self.api_wait) and self.api_wait >= 0):
            raise config.ConfigError("MIZAN_COPILOT_API_WAIT doit être un nombre de secondes, 0 ou plus")
        if not _is_address(self.odoo_url):
            raise config.ConfigError(
                f"MIZAN_COPILOT_ODOO_URL doit être l'adresse d'Odoo, comme {DEFAULT_ODOO_URL}"
            )


def load_settings() -> Settings:
    """The settings of the service, read by ``config`` (environment, then ``.env``).

    Raises:
        config.ConfigError: if the token, the connection or the password of the registry is missing, a value
            is wrong, the connection is malformed or names another role, the mode ``api`` has no key of Groq,
            or the development examples are absent; never quoting a secret.
    """
    token = config.api_key("MIZAN_COPILOT_TOKEN")
    if not systems.DEV.is_file():
        raise config.ConfigError(f"exemples du développement absents : {systems.DEV} (dev.jsonl), lus par C")
    engine = config.setting("MIZAN_COPILOT_ENGINE", DEFAULT_ENGINE)
    mode = config.setting("MIZAN_COPILOT_MODE", "local")
    database = config.setting("MIZAN_COPILOT_DB", DEFAULT_DATABASE)
    timeout = config.setting("MIZAN_COPILOT_QUEUE_TIMEOUT")
    try:
        queue_timeout = float(timeout) if timeout is not None else DEFAULT_QUEUE_TIMEOUT
    except ValueError:
        raise config.ConfigError(
            "MIZAN_COPILOT_QUEUE_TIMEOUT doit être un nombre de secondes positif"
        ) from None
    try:
        api_wait = float(config.setting("MIZAN_COPILOT_API_WAIT", "0"))
    except ValueError:
        raise config.ConfigError(
            "MIZAN_COPILOT_API_WAIT doit être un nombre de secondes, 0 ou plus"
        ) from None
    journal = config.setting("MIZAN_COPILOT_SEC06_JOURNAL")
    found = Settings(
        token=token,
        dsn=views_dsn(
            database,
            host=config.setting("MIZAN_COPILOT_DB_HOST"),
            port=config.setting("MIZAN_COPILOT_DB_PORT"),
        ),
        engine=engine,
        mode=mode,
        database=database,
        queue_timeout=queue_timeout,
        sec06_journal=Path(journal) if journal else DEFAULT_SEC06_JOURNAL,
        ollama_host=config.setting("MIZAN_OLLAMA_HOST", llm.DEFAULT_HOST),
        registry_dsn=registry.registry_dsn(),
        odoo_url=config.setting("MIZAN_COPILOT_ODOO_URL", DEFAULT_ODOO_URL).rstrip("/"),
        api_wait=api_wait,
    )
    if found.mode == "api":  # Odoo may ask copilote-api whatever the engine of the server
        config.api_keys(llm.GROQ.key_variable)  # refuse to start without a key, never shown
    return found


def views_dsn(database: str, host: str | None = None, port: str | None = None) -> str:
    """The connection of ``mizan_copilot`` to ``database``, from ``MIZAN_COPILOT_DSN``, checked at the start.

    ``host``, when given, replaces the host of the connection, and drops its ``hostaddr``: from a container,
    the base of Odoo published on the station is ``host.docker.internal``, never the ``127.0.0.1`` of
    ``.env`` (lot 3). ``port``, when given, replaces its port: in the network of ``compose.yaml``, the base is
    ``db:5432``, whatever port the station publishes (plan DEP-01, decision 8). The role and the password stay
    those of ``MIZAN_COPILOT_DSN``.

    Suite of the review of lot 1: a malformed connection stops the service with a message that quotes
    nothing of it, as the sandbox of CP-09 does for its own; a connection of another role is refused
    (decision 4).

    Raises:
        config.ConfigError: if the variable is missing, malformed, or names another role than
            ``mizan_copilot``, or if ``port`` is not a port; never quoting the connection.
    """
    if port is not None and not (port.isdecimal() and port.isascii() and 0 < int(port) < 65536):
        raise config.ConfigError("MIZAN_COPILOT_DB_PORT doit être un port, de 1 à 65535")
    try:
        dsn = sandbox.copilot_dsn()
    except RuntimeError as error:  # it names the variable, never a value
        raise config.ConfigError(str(error)) from None
    _check_role(dsn)
    parts = conninfo_to_dict(dsn)
    parts["dbname"] = database
    if host:
        parts["host"] = host
        parts.pop("hostaddr", None)
    if port is not None:
        parts["port"] = port
    return make_conninfo(**parts)


def _is_address(url: str) -> bool:
    """Whether ``url`` is the address of a site, by HTTP or HTTPS."""
    try:
        parts = urlsplit(url)
    except ValueError:  # a bracket without its pair
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def _check_role(dsn: str) -> None:
    """Refuse a connection that libpq cannot read, or that names another role than ``mizan_copilot``.

    Raises:
        config.ConfigError: quoting nothing of the connection, which holds the password.
    """
    try:
        parts = conninfo_to_dict(dsn)
    except psycopg.ProgrammingError:  # its message quotes the piece it cannot read, maybe the password
        raise config.ConfigError(
            "MIZAN_COPILOT_DSN est mal formée : la corriger dans .env (voir .env.example), rien n'en est cité"
        ) from None
    if parts.get("user") != ROLE:
        raise config.ConfigError(f"MIZAN_COPILOT_DSN doit nommer le rôle {ROLE}, le seul du service")
