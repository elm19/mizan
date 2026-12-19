"""Fixtures shared by the tests of the catalogue, of A and of B (plan CP-05, lot 5): a lexicon, no base.

A fake sandbox answers the lexicon queries of ``catalog.LEXICON_QUERIES`` with made-up rows, close to those
of ``mizan20_hist``: two variants under one name, a name that holds another, an article without reference,
two suppliers that start alike.

The tests of the registry of the service (plan HITL-02-CP-06, lot 3) run on the PostgreSQL server of
``MIZAN_REGISTRY_TEST_DSN``: in the CI, its service ``postgres:16.15``; on the station, the container of the
registry. Each test gets an empty base of its own, created on that server and dropped after it: never the
base of the registry the service writes. Without the variable, they are skipped.
"""

import importlib
import os
import uuid

import psycopg
import pytest
from mizan_text2sql import config, sandbox
from psycopg import sql as pgsql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

REGISTRY_TEST_DSN = "MIZAN_REGISTRY_TEST_DSN"


def _server_dsn() -> str:
    """The connection of ``MIZAN_REGISTRY_TEST_DSN``; on the station, with the password of ``.env``.

    The variable names the server and a base to connect to (``postgres``), never a password on the station:
    the password of ``mizan_registre`` is read by ``config`` (``MIZAN_REGISTRY_PASSWORD``), never shown.
    """
    dsn = os.environ[REGISTRY_TEST_DSN]
    if "password" in conninfo_to_dict(dsn):
        return dsn
    try:
        password = config.api_key("MIZAN_REGISTRY_PASSWORD")
    except config.ConfigError:  # the CI: its server trusts the runner
        return dsn
    return make_conninfo(dsn, password=password)


@pytest.fixture
def registry_dsn():
    """The connection to an empty base of its own, created for the test on the test server and then dropped.

    The test is skipped without ``MIZAN_REGISTRY_TEST_DSN``.
    """
    if not os.environ.get(REGISTRY_TEST_DSN):
        pytest.skip(
            f"{REGISTRY_TEST_DSN} absente : serveur de test du registre (CI, ou conteneur du registre)"
        )
    server = _server_dsn()
    name = f"registre_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(server, autocommit=True, connect_timeout=10) as connection:
        connection.execute(pgsql.SQL("create database {}").format(pgsql.Identifier(name)))
    try:
        yield make_conninfo(server, dbname=name)
    finally:
        with psycopg.connect(server, autocommit=True, connect_timeout=10) as connection:
            connection.execute(pgsql.SQL("drop database {} with (force)").format(pgsql.Identifier(name)))


ARTICLES = [
    (1, "E-COM11", "Armoire avec portes"),
    (2, "E-COM12", "Chaise de conférence"),
    (3, "E-COM13", "Chaise de conférence"),
    (4, "FURN_7777", "Chaise de bureau"),
    (5, "FURN_0269", "Chaise de bureau noire"),
    (6, "FURN_8888", "Lampe de bureau"),
    (7, None, "Grand bureau"),
    (8, "FURN_8900", "Tiroir noir"),
    (9, "FURN_8855", "Tiroir"),
]
SUPPLIERS = ["Acme Corporation", "Acme Mobilier", "Gemini Furniture", "Wood Corner"]
PARTNERS = ["Gemini Furniture", "Lumber Inc", "Wood Corner"]
WAREHOUSES = ["YourCompany", "My Company (Chicago)"]


def make_run(calls: list | None = None):
    """A fake sandbox: the rows of each lexicon query; ``calls`` keeps each query and its companies."""
    catalog = importlib.import_module("mizan_text2sql.catalog")  # at use: the other tests run without it
    rows = {
        catalog.LEXICON_QUERIES["articles"]: (["article_id", "reference", "article"], ARTICLES),
        catalog.LEXICON_QUERIES["fournisseurs"]: (["fournisseur"], [(name,) for name in SUPPLIERS]),
        catalog.LEXICON_QUERIES["partenaires"]: (["partenaire"], [(name,) for name in PARTNERS]),
        catalog.LEXICON_QUERIES["entrepots"]: (["entrepot"], [(name,) for name in WAREHOUSES]),
    }

    def run(sql, companies):
        if calls is not None:
            calls.append((sql, list(companies)))
        columns, found = rows[sql]
        return sandbox.Result(columns, list(found), sql, 0.0, False)

    return run


@pytest.fixture
def fake_run():
    """``fake_run(calls)``: a fake sandbox that answers the lexicon queries."""
    return make_run


@pytest.fixture(scope="session")
def lexicon():
    """The lexicon of the made-up rows, read through the fake sandbox."""
    return importlib.import_module("mizan_text2sql.catalog").Lexicon.read(make_run())


@pytest.fixture(scope="session")
def lexicon_values() -> list[str]:
    """Every value of the lexicon, which a prompt of B must never hold (decision 6)."""
    references = [reference for _, reference, _ in ARTICLES if reference]
    names = sorted({name for _, _, name in ARTICLES})
    return [*references, *names, *SUPPLIERS, *PARTNERS, *WAREHOUSES]
