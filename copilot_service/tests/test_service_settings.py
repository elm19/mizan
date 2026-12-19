"""Configuration of the copilot service (plan HITL-02-CP-06, lot 2, decisions 2, 4, 6, 10 and 11).

Without a base and without a model. Each test reads its settings from an environment of its own and from a
``.env`` of a temporary folder, never from the ``.env`` of the repository. The token, the keys and the
password of the connection are made up; none may appear in a ``repr`` or an error.
"""

import os
from pathlib import Path

import psycopg
import pytest
from mizan_text2sql import config, llm, sandbox
from mizan_text2sql.service import engines, settings
from mizan_text2sql.service.settings import Settings, load_settings
from psycopg.conninfo import conninfo_to_dict

TOKEN = "jeton-de-test-7f3a9c41d2"
PASSWORD = "mot-de-passe-9b2e"
DSN = f"host=127.0.0.1 port=5433 dbname=mizan20 user=mizan_copilot password={PASSWORD}"
BRUT_DSN = f"host=127.0.0.1 port=5433 dbname=mizan20_hist user=mizan_copilot_brut password={PASSWORD}"
SERVICE = Path(__file__).resolve().parents[1] / "mizan_text2sql" / "service"
VARIABLES = (
    "MIZAN_COPILOT_TOKEN",
    "MIZAN_COPILOT_ENGINE",
    "MIZAN_COPILOT_MODE",
    "MIZAN_COPILOT_DB",
    "MIZAN_COPILOT_QUEUE_TIMEOUT",
    "MIZAN_COPILOT_SEC06_JOURNAL",
    "MIZAN_OLLAMA_HOST",
    "MIZAN_COPILOT_ODOO_URL",
    "MIZAN_COPILOT_DSN",
    "MIZAN_COPILOT_BRUT_DSN",
    "GROQ_API_KEY",
    "MIZAN_COPILOT_DB_HOST",
    "MIZAN_COPILOT_DB_PORT",
    "MIZAN_REGISTRY_PASSWORD",
    "MIZAN_REGISTRY_HOST",
    "MIZAN_REGISTRY_PORT",
    "MIZAN_REGISTRY_DB",
)
REGISTRY_PASSWORD = "mot-de-passe-du-registre-61af"


@pytest.fixture
def env(monkeypatch, tmp_path):
    """An environment with the token and the connection only, and a ``.env`` that does not exist."""
    for variable in VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    for variable in list(os.environ):  # GROQ_API_KEY_1, GROQ_API_KEY_2…, which config.api_keys reads too
        if variable.startswith(("GROQ_API_KEY", "MISTRAL_API_KEY")):
            monkeypatch.delenv(variable)
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(sandbox, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("MIZAN_COPILOT_TOKEN", TOKEN)
    monkeypatch.setenv("MIZAN_COPILOT_DSN", DSN)
    monkeypatch.setenv("MIZAN_REGISTRY_PASSWORD", REGISTRY_PASSWORD)
    return monkeypatch


def test_the_defaults_serve_b_with_the_proposals_in_local_mode_on_mizan20(env):
    found = load_settings()
    assert (found.engine, found.mode, found.database) == (
        "fonctions-qwen7b-propositions",  # plan CP-01, decision 6
        "local",
        "mizan20",
    )
    assert found.queue_timeout == 120.0
    assert found.ollama_host == llm.DEFAULT_HOST
    assert found.sec06_journal == settings.DEFAULT_SEC06_JOURNAL
    assert found.token == TOKEN


def test_each_setting_is_read_from_the_environment(env, tmp_path):
    env.setenv("MIZAN_COPILOT_ENGINE", "hybride")
    env.setenv("MIZAN_COPILOT_DB", "mizan20_hist")
    env.setenv("MIZAN_COPILOT_QUEUE_TIMEOUT", "2.5")
    env.setenv("MIZAN_COPILOT_SEC06_JOURNAL", str(tmp_path / "journal.jsonl"))
    env.setenv("MIZAN_OLLAMA_HOST", "http://127.0.0.1:11999")
    found = load_settings()
    assert (found.engine, found.database, found.queue_timeout) == ("hybride", "mizan20_hist", 2.5)
    assert found.sec06_journal == tmp_path / "journal.jsonl"
    assert found.ollama_host == "http://127.0.0.1:11999"


def test_odoo_is_reached_on_the_station_or_at_the_address_given(env):
    """Plan CP-08, decision 9."""
    assert load_settings().odoo_url == "http://127.0.0.1:8069"  # never localhost
    env.setenv("MIZAN_COPILOT_ODOO_URL", "http://odoo:8069/")
    assert load_settings().odoo_url == "http://odoo:8069"


@pytest.mark.parametrize("url", ["odoo:8069", "ftp://odoo", "http://", "http://[::1"])
def test_an_address_of_odoo_that_is_none_is_refused(env, url):
    env.setenv("MIZAN_COPILOT_ODOO_URL", url)
    with pytest.raises(config.ConfigError, match="MIZAN_COPILOT_ODOO_URL"):
        load_settings()


def test_the_settings_are_read_from_dotenv_when_the_environment_has_none(env, tmp_path):
    env.delenv("MIZAN_COPILOT_TOKEN")
    (tmp_path / ".env").write_bytes(
        f"MIZAN_COPILOT_TOKEN={TOKEN}\nMIZAN_COPILOT_ENGINE=copilote-local\n".encode()
    )
    found = load_settings()
    assert (found.token, found.engine) == (TOKEN, "copilote-local")


def test_b_as_measured_stays_served_on_request(env):
    """Plan CP-01, decision 6: the engine QR2 measured is chosen by MIZAN_COPILOT_ENGINE."""
    env.setenv("MIZAN_COPILOT_ENGINE", "fonctions-qwen7b")
    assert load_settings().engine == "fonctions-qwen7b"


def test_the_service_refuses_to_start_without_a_token(env):
    env.delenv("MIZAN_COPILOT_TOKEN")
    with pytest.raises(config.ConfigError, match="MIZAN_COPILOT_TOKEN"):
        load_settings()


@pytest.mark.parametrize("engine", ["inconnu", "copilote-qwen7b", "copilote-mistral", ""])
def test_the_service_refuses_to_start_on_an_unknown_engine(env, engine):
    env.setenv("MIZAN_COPILOT_ENGINE", engine)
    if engine == "":  # an empty value is no value: the default engine
        assert load_settings().engine == "fonctions-qwen7b-propositions"
        return
    with pytest.raises(config.ConfigError, match="MIZAN_COPILOT_ENGINE"):
        load_settings()


def test_the_service_refuses_copilote_api_in_local_mode(env):
    env.setenv("MIZAN_COPILOT_ENGINE", "copilote-api")
    env.setenv("GROQ_API_KEY", "cle-de-test")
    with pytest.raises(config.ConfigError, match="mode api"):
        load_settings()


def test_copilote_api_starts_in_api_mode_with_a_key_and_not_without(env):
    env.setenv("MIZAN_COPILOT_ENGINE", "copilote-api")
    env.setenv("MIZAN_COPILOT_MODE", "api")
    with pytest.raises(config.ConfigError, match="GROQ_API_KEY"):
        load_settings()
    env.setenv("GROQ_API_KEY", "cle-de-test")
    assert (load_settings().engine, load_settings().mode) == ("copilote-api", "api")


@pytest.mark.parametrize("engine", [None, "copilote-local"])
def test_the_api_mode_needs_its_key_at_start_even_with_a_local_engine(env, engine):
    """Plan CP-02/ODO-08, decision 4: Odoo may ask for the engine by API, its key is checked at the start."""
    if engine is not None:
        env.setenv("MIZAN_COPILOT_ENGINE", engine)
    assert load_settings().mode == "local"  # the local mode needs no key
    env.setenv("MIZAN_COPILOT_MODE", "api")
    with pytest.raises(config.ConfigError, match="GROQ_API_KEY"):
        load_settings()
    env.setenv("GROQ_API_KEY", "cle-de-test")
    found = load_settings()
    assert (found.mode, found.engine) == ("api", engine or engines.DEFAULT_ENGINE)
    assert "cle-de-test" not in repr(found)


@pytest.mark.parametrize(
    ("variable", "value"), [("MIZAN_COPILOT_MODE", "cloud"), ("MIZAN_COPILOT_QUEUE_TIMEOUT", "0")]
)
def test_a_wrong_mode_or_timeout_is_refused(env, variable, value):
    env.setenv(variable, value)
    with pytest.raises(config.ConfigError, match=variable):
        load_settings()


@pytest.mark.parametrize("value", ["deux", "-1", "nan", "inf"])
def test_the_queue_timeout_is_a_positive_finite_number(env, value):
    env.setenv("MIZAN_COPILOT_QUEUE_TIMEOUT", value)
    with pytest.raises(config.ConfigError, match="MIZAN_COPILOT_QUEUE_TIMEOUT"):
        load_settings()


# --- Secrets (decision 10) ---------------------------------------------------


def test_neither_the_token_nor_the_password_appear_in_repr(env):
    found = load_settings()
    for text in (repr(found), str(found)):
        assert TOKEN not in text and PASSWORD not in text and REGISTRY_PASSWORD not in text


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("MIZAN_COPILOT_ENGINE", "inconnu"),
        ("MIZAN_COPILOT_MODE", "cloud"),
        ("MIZAN_COPILOT_QUEUE_TIMEOUT", "deux"),
        ("MIZAN_COPILOT_DSN", BRUT_DSN),
        ("MIZAN_COPILOT_DSN", f"host=127.0.0.1 password={PASSWORD} dbname"),
    ],
)
def test_no_error_of_the_configuration_quotes_the_token_or_the_password(env, variable, value):
    env.setenv(variable, value)
    with pytest.raises(config.ConfigError) as error:
        load_settings()
    assert TOKEN not in str(error.value) and PASSWORD not in str(error.value)
    assert error.value.__cause__ is None  # no chained error of psycopg, which may quote the connection
    assert error.value.__context__ is None or error.value.__suppress_context__


def test_settings_built_by_hand_check_their_values_without_quoting_the_token():
    with pytest.raises(config.ConfigError) as error:
        Settings(token=TOKEN, dsn=DSN, engine="inconnu")
    assert TOKEN not in str(error.value)
    with pytest.raises(config.ConfigError, match="jeton"):
        Settings(token="", dsn=DSN)
    with pytest.raises(config.ConfigError, match="jeton"):  # the value of .env.example is no token
        Settings(token="a-remplacer", dsn=DSN)


@pytest.mark.parametrize("dsn", [BRUT_DSN, "host=127.0.0.1 dbname=mizan20", f"password={PASSWORD} dbname"])
def test_settings_built_by_hand_refuse_another_role_or_a_malformed_connection(dsn):
    with pytest.raises(config.ConfigError, match="MIZAN_COPILOT_DSN") as error:
        Settings(token=TOKEN, dsn=dsn)
    assert PASSWORD not in str(error.value)


# --- Connection of the views (decision 4, suite of the review of lot 1) --------


def test_the_connection_names_the_base_of_the_service(env):
    env.setenv("MIZAN_COPILOT_DB", "mizan20_hist")
    parts = conninfo_to_dict(load_settings().dsn)
    assert (parts["dbname"], parts["user"], parts["host"]) == ("mizan20_hist", "mizan_copilot", "127.0.0.1")


def test_the_service_refuses_the_raw_role(env):
    env.setenv("MIZAN_COPILOT_DSN", BRUT_DSN)
    with pytest.raises(config.ConfigError, match="mizan_copilot"):
        load_settings()


def test_the_service_refuses_a_connection_without_a_role(env):
    env.setenv("MIZAN_COPILOT_DSN", "host=127.0.0.1 port=5433 dbname=mizan20")
    with pytest.raises(config.ConfigError, match="mizan_copilot"):
        load_settings()


@pytest.mark.parametrize(
    "dsn",
    [
        f"host=127.0.0.1 password={PASSWORD} dbname",
        f"host=127.0.0.1 password='{PASSWORD}",
        f"postgresql://mizan_copilot:{PASSWORD}@127.0.0.1:5433/mizan20?sslmode=x y",
    ],
)
def test_a_malformed_connection_stops_the_start_without_quoting_any_piece_of_it(env, dsn):
    env.setenv("MIZAN_COPILOT_DSN", dsn)
    with pytest.raises(config.ConfigError, match="MIZAN_COPILOT_DSN") as error:
        load_settings()
    message = str(error.value)
    for piece in dsn.replace("=", " ").replace("'", " ").replace("@", " ").replace(":", " ").split():
        if len(piece) > 3:
            assert piece not in message, piece


def test_a_missing_connection_is_named_without_a_value(env):
    env.delenv("MIZAN_COPILOT_DSN")
    with pytest.raises(config.ConfigError, match="MIZAN_COPILOT_DSN"):
        load_settings()


def test_the_service_never_uses_the_raw_role_nor_its_connection(env, monkeypatch):
    """Decision 4: the service connects as mizan_copilot, never with the connection of mizan_copilot_brut."""
    env.setenv("MIZAN_COPILOT_BRUT_DSN", BRUT_DSN)
    used = []

    def connect(dsn, **kwargs):
        used.append(conninfo_to_dict(dsn))
        raise psycopg.OperationalError("base arrêtée")

    monkeypatch.setattr(sandbox.psycopg, "connect", connect)
    run = engines.Sandbox(load_settings().dsn)
    with pytest.raises(psycopg.OperationalError):
        run("select 1", [1])
    assert [(parts["user"], parts["dbname"]) for parts in used] == [("mizan_copilot", "mizan20")]
    assert PASSWORD not in repr(run)
    for path in SERVICE.glob("*.py"):  # no module of the service reaches the raw sandbox
        text = path.read_bytes().decode("utf-8")
        for name in ("raw_dsn", "run_raw", "_execute_raw", "BRUT_DSN", "RawSandbox", "brut"):
            assert name not in text, (path.name, name)


# --- The registry (lot 3, decision 12) ------------------------------------------------


def test_the_registry_is_reached_on_the_station_by_default_with_the_password_of_the_configuration(env):
    parts = conninfo_to_dict(load_settings().registry_dsn)
    assert parts == {
        "host": "127.0.0.1",
        "port": "5434",
        "dbname": "copilot_registry",
        "user": "mizan_registre",
        "password": REGISTRY_PASSWORD,
        "connect_timeout": "5",
    }


def test_the_registry_is_reached_in_its_container_by_the_variables_of_the_compose(env):
    env.setenv("MIZAN_REGISTRY_HOST", "copilot-registry")
    env.setenv("MIZAN_REGISTRY_PORT", "5432")
    env.setenv("MIZAN_REGISTRY_DB", "registre_essai")
    parts = conninfo_to_dict(load_settings().registry_dsn)
    assert (parts["host"], parts["port"], parts["dbname"], parts["user"]) == (
        "copilot-registry",
        "5432",
        "registre_essai",
        "mizan_registre",
    )


@pytest.mark.parametrize("password", [None, "a-remplacer"])
def test_the_service_refuses_to_start_without_the_password_of_its_registry(env, password):
    if password is None:
        env.delenv("MIZAN_REGISTRY_PASSWORD")
    else:
        env.setenv("MIZAN_REGISTRY_PASSWORD", password)
    with pytest.raises(config.ConfigError, match="MIZAN_REGISTRY_PASSWORD"):
        load_settings()


@pytest.mark.parametrize("port", ["cinq", "0", "70000", "-1", "5434²", "٥٤٣٤"])
def test_a_wrong_port_of_the_registry_is_refused_without_quoting_the_password(env, port):
    env.setenv("MIZAN_REGISTRY_PORT", port)
    with pytest.raises(config.ConfigError, match="MIZAN_REGISTRY_PORT") as error:
        load_settings()
    assert REGISTRY_PASSWORD not in str(error.value) and error.value.__cause__ is None


def test_the_service_cannot_be_built_without_a_registry():
    from mizan_text2sql.service import app as service_app

    with pytest.raises(config.ConfigError, match="registre"):
        service_app.build_service(Settings(token=TOKEN, dsn=DSN))


# --- The base of Odoo seen from a container (lot 3, decision 14) -------------------------


def test_the_host_of_the_base_of_odoo_replaces_that_of_the_connection_without_copying_it(env):
    env.setenv(
        "MIZAN_COPILOT_DSN",
        f"postgresql://mizan_copilot:{PASSWORD}@127.0.0.1:5433/mizan20?hostaddr=127.0.0.1",
    )
    env.setenv("MIZAN_COPILOT_DB_HOST", "host.docker.internal")
    env.setenv("MIZAN_COPILOT_DB", "mizan20_hist")
    parts = conninfo_to_dict(load_settings().dsn)
    assert parts == {
        "host": "host.docker.internal",
        "port": "5433",
        "dbname": "mizan20_hist",
        "user": "mizan_copilot",
        "password": PASSWORD,
    }


def test_without_a_host_of_the_base_the_connection_keeps_its_own(env):
    parts = conninfo_to_dict(load_settings().dsn)
    assert (parts["host"], parts["port"]) == ("127.0.0.1", "5433")


# --- The port of the base in a compose network (plan DEP-01, decision 8) -------------------


def test_the_port_of_the_base_replaces_that_of_the_connection_with_its_host(env):
    env.setenv(
        "MIZAN_COPILOT_DSN",
        f"postgresql://mizan_copilot:{PASSWORD}@127.0.0.1:5433/mizan20?hostaddr=127.0.0.1",
    )
    env.setenv("MIZAN_COPILOT_DB_HOST", "db")
    env.setenv("MIZAN_COPILOT_DB_PORT", "5432")
    parts = conninfo_to_dict(load_settings().dsn)
    assert parts == {
        "host": "db",
        "port": "5432",
        "dbname": "mizan20",
        "user": "mizan_copilot",
        "password": PASSWORD,
    }


def test_the_port_of_the_base_replaces_that_of_the_connection_without_a_host(env):
    env.setenv("MIZAN_COPILOT_DB_PORT", "15433")
    parts = conninfo_to_dict(load_settings().dsn)
    assert (parts["host"], parts["port"], parts["password"]) == ("127.0.0.1", "15433", PASSWORD)


def test_a_connection_without_a_port_gets_that_of_the_base(env):
    env.setenv("MIZAN_COPILOT_DSN", f"postgresql://mizan_copilot:{PASSWORD}@127.0.0.1/mizan20")
    env.setenv("MIZAN_COPILOT_DB_PORT", "5432")
    assert conninfo_to_dict(load_settings().dsn)["port"] == "5432"


def test_without_a_port_of_the_base_the_connection_keeps_its_own_with_another_host(env):
    env.setenv("MIZAN_COPILOT_DB_HOST", "db")
    parts = conninfo_to_dict(load_settings().dsn)
    assert (parts["host"], parts["port"]) == ("db", "5433")


@pytest.mark.parametrize("port", ["cinq", "0", "70000", "-1", "5432²", "٥٤٣٢", " 5432"])
def test_a_wrong_port_of_the_base_is_refused_without_quoting_the_connection(env, port):
    env.setenv("MIZAN_COPILOT_DB_PORT", port)
    with pytest.raises(config.ConfigError, match="MIZAN_COPILOT_DB_PORT") as error:
        load_settings()
    assert PASSWORD not in str(error.value) and "mizan_copilot:" not in str(error.value)
    assert error.value.__cause__ is None


def test_views_dsn_takes_the_port_of_the_base(env):
    parts = conninfo_to_dict(settings.views_dsn("mizan20_hist", host="db", port="5432"))
    assert (parts["host"], parts["port"], parts["dbname"]) == ("db", "5432", "mizan20_hist")


# --- The examples of the development set (suite of the review of lot 2) -------------------


def test_the_service_refuses_to_start_without_the_development_examples(env, monkeypatch, tmp_path):
    from mizan_text2sql import systems

    assert systems.DEV.is_file() and systems.DEV.parent.name == "text2sql"
    monkeypatch.setattr(systems, "DEV", tmp_path / "eval" / "text2sql" / "dev.jsonl")
    with pytest.raises(config.ConfigError, match="dev.jsonl"):
        load_settings()
