"""Role ``mizan_copilot_brut`` of the raw schema of CP-09 (plan QR2, lot 2, decision 2).

Without a database, in the CI: the grants of migration ``0006_role_brut.sql`` are exactly the columns of
``eval/text2sql/schema-brut.json``, and the login goes, as for ``mizan_copilot``, by the SCRAM verifier of
its password only, on ``mizan20_hist``. The class ``TestOnTheBases`` runs psql in the ``db`` container, in
transactions rolled back: nothing is committed, on ``mizan20`` nor on ``mizan20_hist``. It is skipped unless
``MIZAN_ODOO_TESTS=1``.
"""

import importlib.util
import json
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from mizan_text2sql import migrations, sandbox

SERVICE = Path(__file__).resolve().parents[1]
MIGRATION = SERVICE / "migrations" / "0006_role_brut.sql"
SCHEMA_FILE = SERVICE.parent / "eval" / "text2sql" / "schema-brut.json"
SET_PASSWORD = SERVICE / "scripts" / "set_role_password.py"
ROLE = "mizan_copilot_brut"
GRANT = re.compile(r"grant\s+select\s*\(([^)]*)\)\s+on\s+public\.(\w+)\s+to\s+mizan_copilot_brut", re.I)
BOUNDS = {
    "default_transaction_read_only": "on",
    "statement_timeout": "5s",
    "temp_file_limit": "256MB",
    "search_path": "public",
}


def schema_columns() -> dict[str, list[str]]:
    """The columns of each table in ``schema-brut.json``, in its order."""
    content = json.loads(SCHEMA_FILE.read_bytes().decode("utf-8"))
    return {table: [column["colonne"] for column in columns] for table, columns in content["tables"].items()}


def granted_by_the_migration() -> dict[str, list[str]]:
    """The columns each ``grant select (…) on public.<table>`` of migration 0006 gives the role."""
    text = MIGRATION.read_bytes().decode("utf-8")
    found: dict[str, list[str]] = {}
    for columns, table in GRANT.findall(text):
        assert table not in found, f"{table} granted twice"
        found[table] = [column.strip() for column in columns.split(",")]
    return found


def test_migration_0006_follows_the_others():
    names = [path.name for path in migrations.migration_files()]
    assert names[5] == "0006_role_brut.sql" == MIGRATION.name


def test_the_migration_grants_exactly_the_columns_of_the_raw_schema():
    granted = granted_by_the_migration()
    assert granted == schema_columns()
    assert set(granted) <= sandbox.PERIMETER  # the tables of the sql_brut, nothing else (decision 2)


def test_the_raw_sandbox_knows_the_columns_granted_and_the_tables_of_the_perimeter():
    """Review before the PR of lot 2, point 1: the analysis checks a name q.n against these columns."""
    assert {table: columns.split() for table, columns in sandbox.RAW_COLUMNS.items()} == schema_columns()
    assert set(sandbox.RAW_COLUMNS) == sandbox.PERIMETER


def test_the_migration_acts_on_mizan20_hist_only_and_creates_the_role_without_login():
    text = MIGRATION.read_bytes().decode("utf-8").lower()
    assert "current_database() <> 'mizan20_hist'" in text
    assert re.search(r"create role mizan_copilot_brut\s+nologin", text)
    assert not re.search(r"with\s+login|\blogin\s+password", text)  # the login is Marc's, by its script
    for name, value in BOUNDS.items():
        assert f"alter role mizan_copilot_brut set {name} = '{value}'".lower() in text
    assert not re.search(r"grant[^;]*mizan_analytics", text)  # no right on the views
    assert migrations.migration_sql()  # 0006 holds no transaction control nor psql command


def test_the_login_of_the_raw_role_sends_only_the_scram_verifier_of_the_password():
    script = migrations.login_sql("pencil", role=ROLE)
    verifier = r"SCRAM-SHA-256\$4096:[\w+/=]+\$[\w+/=]+:[\w+/=]+"
    assert re.fullmatch(f"alter role {ROLE} with login password '{verifier}';\n", script)
    assert "pencil" not in script
    assert migrations.login_sql("pencil").startswith("alter role mizan_copilot with login")  # unchanged
    with pytest.raises(ValueError, match="odoo"):
        migrations.login_sql("pencil", role="odoo")
    assert migrations.ROLES == {"mizan_copilot": "mizan20", ROLE: "mizan20_hist"}


@pytest.mark.parametrize(
    ("argv", "role", "base"), [([], "mizan_copilot", "mizan20"), (["--role", ROLE], ROLE, "mizan20_hist")]
)
def test_the_password_of_each_role_goes_to_its_base(monkeypatch, argv, role, base):
    sent = []

    def run(command, **kwargs):
        sent.append((command, kwargs["input"].decode()))
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(
        migrations, "subprocess", SimpleNamespace(run=run, CompletedProcess=subprocess.CompletedProcess)
    )
    monkeypatch.setenv("MIZAN_COPILOT_DB_PASSWORD", "pencil")
    module = _load_set_password()
    assert module.main(argv) == 0
    ((command, script),) = sent
    psql = command[command.index("psql") :]
    assert psql[psql.index("-d") + 1] == base
    assert script.startswith(f"alter role {role} with login password 'SCRAM-SHA-256$")
    assert "pencil" not in script


def test_the_password_command_refuses_another_role(monkeypatch):
    monkeypatch.setenv("MIZAN_COPILOT_DB_PASSWORD", "pencil")
    with pytest.raises(SystemExit) as refused:
        _load_set_password().main(["--role", "odoo"])
    assert refused.value.code == 2


def _load_set_password():
    spec = importlib.util.spec_from_file_location("set_role_password", SET_PASSWORD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- On the bases, in transactions rolled back ------------------------------------------------------------

# The role, its rights on every base, schema and relation, as the superuser reads them.
STATE = """select jsonb_build_object(
    'role', (select jsonb_build_array(rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolinherit,
        (select coalesce(jsonb_agg(s order by s), '[]') from unnest(rolconfig) s))
        from pg_roles where rolname = 'mizan_copilot_brut'),
    'members', (select count(*) from pg_auth_members m join pg_roles r on r.oid = m.member
        where r.rolname = 'mizan_copilot_brut'),
    'connect', (select coalesce(jsonb_agg(datname order by datname), '[]') from pg_database
        where datallowconn and exists (select from pg_roles where rolname = 'mizan_copilot_brut')
        and has_database_privilege('mizan_copilot_brut', datname, 'CONNECT')),
    'temporary', (select has_database_privilege('mizan_copilot_brut', current_database(), 'TEMPORARY')
        where exists (select from pg_roles where rolname = 'mizan_copilot_brut')),
    'schemas', (select jsonb_object_agg(nspname, jsonb_build_array(
        has_schema_privilege('mizan_copilot_brut', nspname, 'USAGE'),
        has_schema_privilege('mizan_copilot_brut', nspname, 'CREATE')))
        from pg_namespace where nspname in ('public', 'mizan_analytics')
        and exists (select from pg_roles where rolname = 'mizan_copilot_brut')),
    'tables', (select count(*) from pg_class c, unnest(array['SELECT', 'INSERT', 'UPDATE', 'DELETE',
        'TRUNCATE', 'REFERENCES', 'TRIGGER']) p
        where c.relnamespace in ('public'::regnamespace, 'mizan_analytics'::regnamespace)
        and c.relkind in ('r', 'v', 'm', 'p', 'f')
        and exists (select from pg_roles where rolname = 'mizan_copilot_brut')
        and has_table_privilege('mizan_copilot_brut', c.oid, p)),
    'columns', (select coalesce(jsonb_object_agg(relname, columns), '{}') from (
        select c.relname, jsonb_agg(a.attname order by a.attnum) as columns
        from pg_class c join pg_attribute a on a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped
        where c.relnamespace in ('public'::regnamespace, 'mizan_analytics'::regnamespace)
        and exists (select from pg_roles where rolname = 'mizan_copilot_brut')
        and has_column_privilege('mizan_copilot_brut', c.oid, a.attnum, 'SELECT')
        group by c.relname) t),
    'other_column_rights', (select count(*) from pg_class c
        join pg_attribute a on a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped,
        unnest(array['INSERT', 'UPDATE', 'REFERENCES']) p
        where c.relnamespace = 'public'::regnamespace
        and exists (select from pg_roles where rolname = 'mizan_copilot_brut')
        and has_column_privilege('mizan_copilot_brut', c.oid, a.attnum, p)));
"""


def read_states(base: str, between: str = "") -> list[dict]:
    """``STATE`` before the migrations, after them and after them again, in one transaction rolled back."""
    script = f"begin;\n{STATE}{migrations.migration_sql()}{between}{STATE}{migrations.migration_sql()}{STATE}"
    result = migrations.run_psql(script + "rollback;\n", database=base)
    assert result.returncode == 0, result.stderr
    return [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]


@pytest.mark.odoo
@pytest.mark.skipif(
    os.environ.get("MIZAN_ODOO_TESTS") != "1", reason="needs the local Odoo 20 instance: MIZAN_ODOO_TESTS=1"
)
class TestOnTheBases:
    def test_on_mizan20_hist_the_role_reads_the_columns_of_the_raw_schema_and_nothing_else(self):
        before, after, again = read_states("mizan20_hist")
        assert after == again  # replayable
        login, superuser, createdb, createrole, inherit, settings = after["role"]
        existed = before["role"] is not None
        assert login is (before["role"][0] if existed else False)  # NOLOGIN, until Marc gives the login
        assert (superuser, createdb, createrole, inherit) == (False, False, False, True)
        assert settings == sorted(f"{name}={value}" for name, value in BOUNDS.items())
        assert after["members"] == 0  # member of no role, so no right by inheritance
        assert after["connect"] == ["mizan20_hist"] and after["temporary"] is False
        assert after["schemas"] == {"public": [True, False], "mizan_analytics": [False, False]}
        assert after["tables"] == 0 and after["other_column_rights"] == 0
        assert after["columns"] == schema_columns()

    def test_on_another_base_the_migration_does_nothing(self):
        before, after, again = read_states("mizan20")
        assert before == after == again
        if after["role"] is not None:  # the role of mizan20_hist exists for the whole server
            assert "mizan20" not in after["connect"] and after["columns"] == {}

    def test_a_column_not_granted_is_refused_by_postgresql(self):
        granted = schema_columns()
        table = next(name for name in granted if "write_date" not in granted[name])  # every Odoo table has it
        checks = (
            "set local role mizan_copilot_brut;\n"
            f"select count(*) >= 0 from public.{table};\n"  # a column granted is enough for count(*)
            f"select {granted[table][0]} from public.{table} limit 0;\n"
            f"select write_date from public.{table} limit 0;\n"
        )
        result = migrations.run_psql(
            f"begin;\n{migrations.migration_sql()}{checks}rollback;\n", database="mizan20_hist"
        )
        assert result.returncode != 0
        assert f"permission denied for table {table}" in result.stderr
        assert result.stdout.splitlines()[-1:] == ["t"]
