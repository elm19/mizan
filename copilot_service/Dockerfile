# syntax=docker/dockerfile:1
# Image du service du copilote, mizan/copilot-service (plan HITL-02-CP-06, lot 3, décision 14 ; REP-02).
#
# Construite depuis Mizan/ (le contexte : l'espace de travail uv), par copilot_service/docker-compose.yml :
#   $env:MIZAN_CODE_COMMIT = git describe --always --dirty --abbrev=7
#   docker compose --env-file .env -f copilot_service/docker-compose.yml build
#
# Seul le paquet mizan-text2sql est installé, depuis uv.lock, sans le groupe dev : ni torch ni le reste de
# l'espace de travail. D'eval/text2sql, seuls dev.jsonl (les exemples de C) et corrections.jsonl (les requêtes
# relues, HITL-04) entrent dans l'image, jamais test.jsonl. Aucun secret : ils arrivent au lancement par env_file (../.env), jamais copiés ici.
# Un seul processus uvicorn, sous un utilisateur qui n'est pas root.

FROM python:3.12.12-slim-trixie

COPY --from=ghcr.io/astral-sh/uv:0.9.17 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Les dépendances d'abord (couche gardée tant que uv.lock ne change pas) : uv lit les pyproject.toml de tout
# l'espace de travail pour vérifier que uv.lock est à jour (--locked), mais n'installe que mizan-text2sql.
COPY pyproject.toml uv.lock ./
COPY simulator/pyproject.toml simulator/pyproject.toml
COPY rl_service/pyproject.toml rl_service/pyproject.toml
COPY copilot_service/pyproject.toml copilot_service/pyproject.toml
RUN uv sync --locked --no-dev --package mizan-text2sql --no-install-workspace

# Le code du service, les migrations des vues (leurs descriptions), celles du registre, les exemples de C et les
# requêtes relues.
COPY copilot_service/mizan_text2sql copilot_service/mizan_text2sql
COPY copilot_service/migrations copilot_service/migrations
COPY copilot_service/registry copilot_service/registry
COPY eval/text2sql/dev.jsonl eval/text2sql/dev.jsonl
COPY eval/text2sql/corrections.jsonl eval/text2sql/corrections.jsonl
RUN uv sync --locked --no-dev --package mizan-text2sql

# La version du code, que le registre enregistre (code_commit) : sans git dans l'image, elle est passée ici.
ARG CODE_COMMIT=inconnue
LABEL org.opencontainers.image.title="mizan/copilot-service" \
      org.opencontainers.image.description="Service du copilote Text-to-SQL de Mizan" \
      org.opencontainers.image.version="0.1.0" \
      org.opencontainers.image.revision="${CODE_COMMIT}"
ENV MIZAN_CODE_COMMIT=${CODE_COMMIT} \
    PATH=/app/.venv/bin:${PATH}

# Le journal SEC-06 va sur un volume monté sur outputs/copilote, écrit par l'utilisateur du service.
RUN useradd --system --uid 10001 --no-create-home --home-dir /nonexistent copilote \
    && mkdir -p /app/outputs/copilote \
    && chown copilote /app/outputs/copilote
USER copilote

EXPOSE 8010
# 0.0.0.0 dans le conteneur seulement : le port n'est publié que sur 127.0.0.1 (docker-compose.yml).
CMD ["uvicorn", "mizan_text2sql.service.app:app", "--host", "0.0.0.0", "--port", "8010"]
