"""The containers of the copilot service and the CI, read as files (plan HITL-02-CP-06, decisions 14, 15).

No Docker: the Dockerfile, ``.dockerignore``, ``copilot_service/docker-compose.yml`` and the workflow of the
CI are read and checked against the plan. Images pinned to an exact version, never ``latest`` (REP-02); of the
Text-to-SQL set, the development only; no secret in a file; ports on ``127.0.0.1`` only; the job ``tests``
keeps its name, which the protection of ``main`` requires.
"""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]  # Mizan/
DOCKERFILE = ROOT / "copilot_service" / "Dockerfile"
COMPOSE = ROOT / "copilot_service" / "docker-compose.yml"
DOCKERIGNORE = ROOT / ".dockerignore"
CI = ROOT / ".github" / "workflows" / "ci.yml"


def text(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def instructions(path: Path) -> list[str]:
    """The instructions of a Dockerfile, continuation lines joined, comments dropped."""
    joined = re.sub(r"\\\n\s*", " ", text(path))
    return [line.strip() for line in joined.splitlines() if line.strip() and not line.strip().startswith("#")]


def compose() -> dict:
    return yaml.safe_load(text(COMPOSE))


# --- Dockerfile (decision 14) ------------------------------------------------------------


def test_the_images_of_the_dockerfile_are_pinned_to_an_exact_version():
    images = [line.split()[1] for line in instructions(DOCKERFILE) if line.upper().startswith("FROM ")]
    images += re.findall(r"--from=(\S+)", text(DOCKERFILE))
    assert any(re.fullmatch(r"python:3\.12\.\d+-slim-\w+", image) for image in images), images
    assert any(re.fullmatch(r"ghcr\.io/astral-sh/uv:\d+\.\d+\.\d+", image) for image in images), images
    assert not any(
        image.endswith(":latest") or ":" not in image for image in images if "/" in image or ":" in image
    )


def test_the_image_installs_the_copilot_alone_from_the_lock_without_dev():
    syncs = [line for line in instructions(DOCKERFILE) if "uv sync" in line]
    assert syncs and all(
        all(flag in line for flag in ("--locked", "--no-dev", "--package mizan-text2sql")) for line in syncs
    )


def test_the_image_holds_the_development_set_only_never_the_test():
    copies = [line for line in instructions(DOCKERFILE) if line.upper().startswith(("COPY ", "ADD "))]
    sources = [word for line in copies for word in line.split()[1:-1] if not word.startswith("--")]
    assert "eval/text2sql/dev.jsonl" in sources
    assert "eval/text2sql/corrections.jsonl" in sources  # the reviewed queries (plan HITL-04, decision 5)
    assert not any(
        "test.jsonl" in source or source in (".", "eval", "eval/", "eval/text2sql") for source in sources
    )
    assert not any(source.startswith(".env") for source in sources)


def test_the_image_runs_one_uvicorn_as_a_user_that_is_not_root():
    lines = instructions(DOCKERFILE)
    users = [line.split()[1] for line in lines if line.upper().startswith("USER ")]
    assert users and users[-1] not in ("root", "0")
    [command] = [line for line in lines if line.upper().startswith("CMD ")]
    assert "uvicorn" in command and "mizan_text2sql.service.app:app" in command
    assert "--workers" not in command and '"0.0.0.0"' in command and '"8010"' in command


def test_the_image_receives_the_version_of_the_code_and_no_secret():
    content = text(DOCKERFILE)
    assert "ARG CODE_COMMIT" in content and "MIZAN_CODE_COMMIT" in content
    assert "org.opencontainers.image.revision" in content
    for name in ("TOKEN", "PASSWORD", "API_KEY", "DSN"):
        assert name not in content, name


def test_the_dockerignore_excludes_the_secrets_the_data_and_the_test_set():
    lines = {line.strip() for line in text(DOCKERIGNORE).splitlines()}
    for excluded in (".env", "data/", "outputs/", "mlruns/", "docs/", "eval/text2sql/test.jsonl"):
        assert excluded in lines, excluded
    assert not any(line.startswith("!") and "test.jsonl" in line for line in lines)


# --- docker-compose.yml (decision 14) ---------------------------------------------------


def test_the_compose_runs_the_service_and_its_registry_on_tagged_images():
    services = compose()["services"]
    assert set(services) == {"copilot-service", "copilot-registry"}
    assert services["copilot-service"]["image"] == "mizan/copilot-service:0.1.0"
    assert services["copilot-registry"]["image"] == "postgres:16.15"
    assert services["copilot-service"]["build"]["dockerfile"] == "copilot_service/Dockerfile"


def test_every_port_is_published_on_127_0_0_1_only():
    published = {name: service.get("ports", []) for name, service in compose()["services"].items()}
    assert published == {
        "copilot-service": ["127.0.0.1:8010:8010"],
        "copilot-registry": ["127.0.0.1:5434:5432"],
    }


def test_the_secrets_come_from_dotenv_never_from_the_compose():
    services = compose()["services"]
    service = services["copilot-service"]
    assert [entry["path"] for entry in service["env_file"]] == ["../.env"]
    environment = {**service.get("environment", {}), **services["copilot-registry"]["environment"]}
    for name, value in environment.items():
        if any(word in name for word in ("PASSWORD", "TOKEN", "KEY", "DSN")):
            assert re.fullmatch(r"\$\{[A-Z_]+(:\?[^}]*)?\}", str(value)), name  # interpolated, never written
    assert "password" not in text(COMPOSE).lower().replace("mizan_registry_password", "").replace(
        "postgres_password", ""
    )


def test_the_base_of_odoo_and_ollama_are_reached_through_the_host():
    service = compose()["services"]["copilot-service"]
    assert service["extra_hosts"] == ["host.docker.internal:host-gateway"]
    assert service["environment"]["MIZAN_COPILOT_DB_HOST"] == "host.docker.internal"
    assert service["environment"]["MIZAN_OLLAMA_HOST"].startswith("http://host.docker.internal:")
    assert service["environment"]["MIZAN_COPILOT_ODOO_URL"] == "http://host.docker.internal:8069"
    assert service["environment"]["MIZAN_REGISTRY_HOST"] == "copilot-registry"


def test_the_registry_keeps_its_data_on_a_named_volume_and_is_checked_by_pg_isready():
    document = compose()
    registry = document["services"]["copilot-registry"]
    [volume] = registry["volumes"]
    assert volume.split(":")[0] in document["volumes"] and volume.endswith(":/var/lib/postgresql/data")
    assert "pg_isready" in " ".join(registry["healthcheck"]["test"])
    depends = document["services"]["copilot-service"]["depends_on"]
    assert depends == {"copilot-registry": {"condition": "service_healthy"}}


def test_the_sec06_journal_goes_to_a_volume():
    document = compose()
    service = document["services"]["copilot-service"]
    journal = service["environment"]["MIZAN_COPILOT_SEC06_JOURNAL"]
    mounts = {volume.split(":")[1]: volume.split(":")[0] for volume in service["volumes"]}
    assert any(
        journal.startswith(f"{target}/") and source in document["volumes"]
        for target, source in mounts.items()
    )


# --- CI (decision 15) ---------------------------------------------------------------------


def test_the_job_tests_keeps_its_name_and_gains_a_postgresql_for_the_registry():
    workflow = yaml.safe_load(text(CI))
    assert (
        list(workflow["jobs"]) == ["tests", "odoo", "deploiement"]
        and workflow["jobs"]["tests"]["name"] == "tests"
    )
    services = workflow["jobs"]["tests"]["services"]
    assert [service["image"] for service in services.values()] == ["postgres:16.15"]
    assert "MIZAN_REGISTRY_TEST_DSN" in workflow["jobs"]["tests"]["env"]
    assert "password" not in workflow["jobs"]["tests"]["env"]["MIZAN_REGISTRY_TEST_DSN"]
