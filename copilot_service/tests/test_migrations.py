"""Order and transaction of the SQL migrations of ``mizan_analytics`` (CP-01), without a database.

Also the login of ``mizan_copilot`` (SEC-05): the server only receives the SCRAM verifier of its password.
"""

import base64
import hashlib
import hmac
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlglot
from mizan_text2sql import migrations, prompts, sandbox
from sqlglot import exp

SET_PASSWORD = Path(__file__).resolve().parents[1] / "scripts" / "set_role_password.py"
MIGRATE = Path(__file__).resolve().parents[1] / "scripts" / "migrate.py"


def load_migrate():
    """The module of ``scripts/migrate.py``, which is not a package."""
    spec = importlib.util.spec_from_file_location("migrate", MIGRATE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def commands(monkeypatch):
    """The commands that ``run_psql`` would send to docker, recorded instead of run."""
    sent = []

    def run(command, **kwargs):
        sent.append(command)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    fake = SimpleNamespace(run=run, CompletedProcess=subprocess.CompletedProcess)
    monkeypatch.setattr(migrations, "subprocess", fake)
    return sent


def test_migration_files_are_numbered_in_order():
    names = [path.name for path in migrations.migration_files()]
    assert names[:3] == ["0001_schema_et_role.sql", "0002_vues.sql", "0003_bornes_du_role.sql"]
    assert [int(name[:4]) for name in names] == list(range(1, len(names) + 1))


def propositions_branches() -> list[sqlglot.exp.Select]:
    """The query of each branch of ``v_propositions`` in 0007: with the add-on, then without it."""
    text = (migrations.MIGRATIONS_DIR / "0007_propositions.sql").read_bytes().decode("utf-8")
    assert "to_regclass('public.mizan_proposal')" in text
    created = re.findall(
        r"create or replace view mizan_analytics\.v_propositions with \(security_barrier\) as\s+(.*?);",
        text,
        re.DOTALL,
    )
    return [sqlglot.parse_one(query, read="postgres") for query in created]


def test_both_branches_of_the_proposals_have_the_same_columns_and_types():
    """Plan CP-01, decision 1: ``create or replace view`` refuses to change the name, the order or the type of
    a column, so each branch writes its types."""
    branches = propositions_branches()
    assert len(branches) == 2
    columns = sandbox.VIEW_COLUMNS["v_propositions"].split()
    for branch in branches:
        assert branch.named_selects == columns
        assert all(isinstance(column.unalias(), exp.Cast) for column in branch.selects)
    with_addon, without = ([column.unalias().to for column in branch.selects] for branch in branches)
    assert with_addon == without


def test_only_the_branch_with_the_add_on_reads_its_table_and_filters_the_companies():
    with_addon, without = propositions_branches()
    assert "mizan_proposal" in {table.name for table in with_addon.find_all(exp.Table)}
    assert "mizan.company_ids" in with_addon.args["where"].sql("postgres")
    assert list(without.find_all(exp.Table)) == []
    assert without.args["where"].sql("postgres").casefold() == "where false"


def test_the_proposals_are_granted_to_the_copilot_alone_and_name_no_user():
    """Plan CP-01, decisions 1 and 2: nothing for ``mizan_copilot_brut``, nobody who decided."""
    text = (migrations.MIGRATIONS_DIR / "0007_propositions.sql").read_bytes().decode("utf-8")
    code = re.sub(r"--[^\n]*", "", text)
    assert re.findall(r"grant [^;]*;", code) == [
        "grant select on mizan_analytics.v_propositions to mizan_copilot;"
    ]
    assert "decided_by_id" not in code and "res_users" not in code
    described = prompts.view_descriptions()["v_propositions"]
    assert described.comment and all(described.columns.values())


def test_rollback_sends_one_transaction_that_is_never_committed(monkeypatch):
    sent = []
    monkeypatch.setattr(migrations, "run_psql", lambda script, **kwargs: sent.append(script))
    migrations.migrate(rollback=True)
    migrations.migrate(rollback=False)
    dry_run, applied = sent
    start = "begin;\nset local lock_timeout = '10s';\n"
    assert dry_run == f"{start}{migrations.migration_sql()}rollback;\n"
    assert applied == f"{start}{migrations.migration_sql()}commit;\n"


@pytest.mark.parametrize("argv, base", [([], "mizan20"), (["--base", "mizan20_hist"], "mizan20_hist")])
def test_migrate_reaches_the_base_asked_mizan20_by_default(commands, argv, base):
    assert load_migrate().main(["--rollback", *argv]) == 0
    (command,) = commands
    psql = command[command.index("psql") :]
    assert psql[psql.index("-d") + 1] == base


@pytest.mark.parametrize("base", ["mizan20_test", "postgres", "template1"])
def test_another_base_is_refused_before_anything_is_sent(commands, base):
    with pytest.raises(SystemExit) as refused:
        load_migrate().main(["--rollback", "--base", base])
    assert refused.value.code == 2
    with pytest.raises(ValueError, match=base):
        migrations.run_psql("select 1;\n", database=base)
    assert commands == []


@pytest.mark.parametrize(
    "statement",
    [
        "commit;",
        "ROLLBACK;",
        "end transaction;",
        "begin;",
        "start transaction;",
        "/* l'article */ commit;",
        "\\connect mizan20",
        "select 'l''article', E'\\'', \"l'id\"; commit;",
        "create view a$b$c as select 1; commit; select $b$;",
    ],
)
def test_a_migration_cannot_end_the_transaction_itself(tmp_path, statement):
    (tmp_path / "0001_essai.sql").write_bytes(f"create schema if not exists s;\n{statement}\n".encode())
    with pytest.raises(ValueError, match="0001_essai.sql"):
        migrations.migration_sql(tmp_path)


def test_an_empty_folder_is_refused(tmp_path):
    with pytest.raises(FileNotFoundError, match="no migration"):
        migrations.migration_sql(tmp_path)


def test_the_login_sends_only_the_scram_verifier_of_the_password():
    script = migrations.login_sql("pencil")
    verifier = r"SCRAM-SHA-256\$4096:[\w+/=]+\$[\w+/=]+:[\w+/=]+"
    assert re.fullmatch(f"alter role mizan_copilot with login password '{verifier}';\n", script)
    assert "pencil" not in script
    # Exchange of RFC 7677, section 3: the verifier must check its client proof and give its server signature.
    verifier = migrations.scram_verifier("pencil", salt=base64.b64decode("W22ZaJ0SNY7soEsUEjb6gQ=="))
    stored_key, server_key = map(base64.b64decode, verifier.split("$")[2].split(":"))
    nonce = "rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0"
    message = f"n=user,r=rOprNGfwEbeRWgbNEkqO,r={nonce},s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096,c=biws,r={nonce}"
    signature = base64.b64encode(hmac.digest(server_key, message.encode(), "sha256")).decode()
    assert signature == "6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4="
    proof = base64.b64decode("dHzbZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ=")
    client_signature = hmac.digest(stored_key, message.encode(), "sha256")
    client_key = bytes(a ^ b for a, b in zip(proof, client_signature, strict=True))
    assert hashlib.sha256(client_key).digest() == stored_key


@pytest.mark.parametrize("password", ["", "mot de passe é", "ligne\nsuivante"])
def test_a_password_that_saslprep_could_change_is_refused(password):
    with pytest.raises(ValueError, match="printable ASCII"):
        migrations.login_sql(password)


def test_the_password_command_stops_without_the_variable():
    env = {key: value for key, value in os.environ.items() if key != "MIZAN_COPILOT_DB_PASSWORD"}
    result = subprocess.run([sys.executable, str(SET_PASSWORD)], env=env, capture_output=True, timeout=60)
    assert result.returncode == 1
    assert b"MIZAN_COPILOT_DB_PASSWORD" in result.stderr  # bytes: the console encoding varies
