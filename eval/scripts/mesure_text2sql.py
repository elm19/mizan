"""Measure the local models on the reference machine (CP-02, CP-04, PERF-01, plan CP-02, lot 1).

The skeleton systems of ``systemes_text2sql.py`` (every view, no example, no correction) are run on the
development set, model by model to spare the disk (decision 2). This script reuses the checks of ``evaluer``
(clean tree, code and versions of ``attendus.json``, fingerprint of the base) by calling the functions of
``jeu_text2sql.py`` without changing it, and judges each answer by ``score``. For each of the six
configurations it records, row by row in a resumable CSV (``docs/resultats/cp02-poste.csv``):

- the loading time and the share in video memory (``/api/ps``), the first call excluded (decision 4);
- N = 1 on the 17 questions: verdict of ``score``, tokens, speeds, response time, type of failure, with the
  errors proper to SQLite counted apart;
- N = 5 on the first five questions: total time and the size of the majority group (first sign of coherence);
- stability: three questions run a second time greedily;
- function calling for the Qwen models (decision 14).

``rapport`` turns the CSV into ``docs/resultats/cp02-poste.md``. The script reaches PostgreSQL only through
the read-only sandbox, and Ollama only through the container of decision 1.

Lot 5 of plan CP-05 (decision 7) runs the campaign ``cp04`` on system B too: ``--systeme fonctions-qwen7b``,
with its own CSV and, by ``--md``, its own report (``docs/resultats/cp05-fonctions-confiance.{csv,md}``). Its
rows keep the reason of each null draw; the published report of CP-04 does not change.

Lot 1 of the protocol QR2 (decision 5) runs the campaign ``cp04 --campagne qr2`` on the development set grown
to 88 questions, for ``copilote-qwen7b`` then ``copilote-groq``: its own CSV and report
(``docs/resultats/qr2-dev-confiance.{csv,md}``) and its own SEC-06 journal (``qr2-sec06-journal.jsonl``). The
published files of CP-04, and those of B, are never written by it.
"""

import argparse
import csv
import importlib.util
import json
import math
import re
import shutil
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from types import MethodType
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import psycopg
from mizan_text2sql import confidence, evaluation, llm, pipeline, prompts, sandbox
from mizan_text2sql.evaluation import Table
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = Path(__file__).resolve().parent
RESULTS = ROOT / "docs" / "resultats"
CSV_PATH = RESULTS / "cp02-poste.csv"
MD_PATH = RESULTS / "cp02-poste.md"
PIPELINE_CSV = RESULTS / "cp02-pipeline-dev.csv"  # working file, not a published output (décision 13)
PIPELINE_MD = RESULTS / "cp02-pipeline-dev.md"
DEV = ROOT / "eval" / "text2sql" / "dev.jsonl"
TEST = ROOT / "eval" / "text2sql" / "test.jsonl"
# N of CP-04 by default (decision 4), the first five development questions, three for stability (step 1.2.3).
N_DRAWS = 5
N5_QUESTIONS = 5
STABILITY_QUESTIONS = 3
PULL_TIMEOUT = 3600  # a 4.7 GB model can take a while to download
MIN_FREE_GB = 5.0  # never fill C: under this floor (piège « Disque »)
# Rough on-disk size of each model (section 2), to keep MIN_FREE_GB free once it is pulled.
EXPECTED_GB = {"qwen7b": 5.0, "qwen3b": 2.0, "omnisql": 5.0, "arctic": 5.0}
# Errors proper to SQLite, which OmniSQL and Arctic learned on (section 2): counted apart on PostgreSQL.
SQLITE_TOKENS = ("strftime", "julianday", "unixepoch", "no such function", "datetime(")

# Confidence campaign of CP-04 (lot 3). The three copilote systems are measured on the 17 development
# questions with N = 5 draws (decision 8); the confidence and calibration are also read at N = 3 on the first
# three draws (decision 6). The CSV holds one row per (system, question) and resumes at that grain.
CP04_CSV = RESULTS / "cp04-confiance-dev.csv"  # working file, resumable (décision 13)
CP04_MD = RESULTS / "cp04-confiance-dev.md"
CP04_SYSTEMS = ("copilote-qwen7b", "copilote-mistral", "copilote-groq")
N3 = 3  # decision 6: confidence and calibration also at N = 3, on the first three draws, no draw beyond N
PERF01_SECONDS = 15.0  # PERF-01: the median response time must be at most 15 s
# Public paid tariffs, per million tokens (input, output), cited with their date in the report. The free
# offers cost nothing; this is the paid-tariff cost of CP-07 (décision de Marc). From each provider's public
# pricing page (consultées le 16 novembre 2026). What the terms say about the use of requests, for CP-07.
API_PRICES = {
    "mistral": {
        "input": 1.65,
        "output": 8.25,
        "currency": "$",
        "source": "https://mistral.ai/pricing (tarif Mistral de Medium 3.5 = mistral-medium-2604)",
        "date": "2026-11-15",
        "confidentialite": (
            "D'après le centre d'aide de Mistral, l'API La Plateforme n'entraîne pas ses modèles sur les "
            "requêtes ni les réponses, sur l'offre payante ; l'offre gratuite « Experiment » pourrait les "
            "utiliser (réglage à vérifier dans le panneau Admin). Rétention d'abus 30 jours, ZDR possible. "
            "Un déploiement réel demanderait le mode local ou une offre excluant l'usage des requêtes."
        ),
    },
    "groq": {
        "input": 0.15,
        "output": 0.60,
        "currency": "$",
        "source": "https://groq.com/pricing (GroqCloud, openai/gpt-oss-120b)",
        "date": "2026-11-16",
        "confidentialite": (
            "D'après les conditions de GroqCloud et son addendum (DPA), Groq n'entraîne pas ses modèles sur "
            "les données des requêtes ; rétention standard de 30 jours, option « Zero Data Retention » "
            "activable dans la console."
        ),
    },
}
CP04_FIELDNAMES = (
    "horodatage",
    "config",
    "mode",
    "fournisseur",
    "modele",
    "question",
    "niveau",
    "a_reponse",
    "seed",
    "n5_confiance",
    "n5_sql",
    "n5_juste",
    "n3_confiance",
    "n3_juste",
    "duree_serie_s",
    "duree_parallele_s",
    "attente_s",
    "prompt_tokens",
    "eval_tokens",
    "n_tirages",
    "n_succes",
)
FUNCTIONS_FIELDNAMES = (*CP04_FIELDNAMES, "raisons")  # B keeps the reason of each null draw (lot 5 of CP-05)
FUNCTIONS_CSV = RESULTS / "cp05-fonctions-confiance.csv"  # B's own files (lot 5 of CP-05, decision 7)
FUNCTIONS_MD = RESULTS / "cp05-fonctions-confiance.md"
# The campaign of QR2, lot 1 (decision 5): C-local and C-API on the 88 development questions, its own files.
CP04 = "cp04"
QR2 = "qr2"
QR2_CSV = RESULTS / "qr2-dev-confiance.csv"
QR2_MD = RESULTS / "qr2-dev-confiance.md"
QR2_SEC06 = RESULTS / "qr2-sec06-journal.jsonl"
QR2_SYSTEMS = ("copilote-qwen7b", "copilote-groq")


def campaign_paths(system: str | None, csv_path: Path | None, md_path: Path | None) -> tuple[Path, Path]:
    """The CSV and the report of a campaign: B's own by default, those of CP-04 for its systems.

    Raises:
        SystemExit: if B would write into a published file of CP-04, which does not change (decision 7).
    """
    if not (system or "").startswith("fonctions-"):
        return csv_path or CP04_CSV, md_path or CP04_MD
    csv_path, md_path = csv_path or FUNCTIONS_CSV, md_path or FUNCTIONS_MD
    if Path(csv_path).resolve() == CP04_CSV.resolve() or Path(md_path).resolve() == CP04_MD.resolve():
        raise SystemExit(f"{system} n'écrit jamais dans les fichiers publiés de CP-04 : --csv et --md à part")
    return csv_path, md_path


def qr2_paths(csv_path: Path | None, md_path: Path | None) -> tuple[Path, Path, Path]:
    """The CSV, the report and the SEC-06 journal of the campaign of QR2 (decision 5 of its lot 1).

    The journal goes with the CSV: a trial on another CSV keeps its own journal beside it, so that its start
    never empties the journal of the real campaign (review of step 1.2).

    Raises:
        SystemExit: if the CSV or the report would be a published file of CP-04 or of B, which do not change.
    """
    csv_path, md_path = Path(csv_path or QR2_CSV), Path(md_path or QR2_MD)
    published = {path.resolve() for path in (CP04_CSV, CP04_MD, FUNCTIONS_CSV, FUNCTIONS_MD)}
    if csv_path.resolve() in published or md_path.resolve() in published:
        raise SystemExit("la campagne de QR2 n'écrit jamais dans les fichiers publiés de CP-04 ni de B")
    if csv_path.resolve() == QR2_CSV.resolve():
        return csv_path, md_path, QR2_SEC06
    return csv_path, md_path, csv_path.with_name(f"{csv_path.stem}-sec06-journal.jsonl")


def fieldnames_for(name: str) -> tuple[str, ...]:
    """The columns of a system's CSV: those of CP-04, plus the reasons of the null draws for B."""
    return FUNCTIONS_FIELDNAMES if name.startswith("fonctions-") else CP04_FIELDNAMES


def _load(name: str):
    """Load a sibling script that is not a package, as ``jeu_text2sql`` loads ``systemes_text2sql``."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


jeu = _load("jeu_text2sql")
systemes = _load("systemes_text2sql")


# --- Aggregates (step 1.1) --------------------------------------------------


def percentile(values: list[float], p: float) -> float:
    """The ``p``-th percentile by linear interpolation between the closest ranks.

    Raises:
        ValueError: on an empty sample.
    """
    ordered = sorted(values)
    if not ordered:
        raise ValueError("échantillon vide")
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (len(ordered) - 1) * p / 100
    low, high = math.floor(rank), math.ceil(rank)
    return float(ordered[low] + (ordered[high] - ordered[low]) * (rank - low))


def median(values: list[float]) -> float:
    """The median, as the 50th percentile."""
    return percentile(values, 50)


def tokens_per_second(tokens: int, seconds: float) -> float | None:
    """``tokens / seconds``, or None when the duration is zero or unknown."""
    return tokens / seconds if seconds else None


# --- Resumable CSV (step 1.2.3) ---------------------------------------------

FIELDNAMES = (
    "horodatage",
    "config",
    "modele",
    "modele_nom",
    "gabarit",
    "mode",
    "question",
    "seed",
    "verdict",
    "repondu",
    "prompt_tokens",
    "eval_tokens",
    "tokens_lecture_s",
    "tokens_generation_s",
    "duree_modele_s",
    "duree_totale_s",
    "chargement_s",
    "taille_octets",
    "vram_octets",
    "digest",
    "echec",
    "sqlite",
    "coherence",
    "outil",
    "bien_forme",
    "decision",
    "sql",
)


def measurement_key(row: dict) -> tuple[str, str, str, str]:
    """The identity of a measurement: configuration, mode, question and seed."""
    return (
        str(row.get("config", "")),
        str(row.get("mode", "")),
        str(row.get("question", "")),
        str(row.get("seed", "")),
    )


def done_keys(path: Path) -> set[tuple[str, str, str, str]]:
    """The keys already written in ``path``, for a resumed run; empty if the file is absent."""
    if not path.exists():
        return set()
    with path.open(encoding="utf-8", newline="") as handle:
        return {measurement_key(row) for row in csv.DictReader(handle)}


def append_measurement(path: Path, row: dict, *, fieldnames: tuple[str, ...] = FIELDNAMES) -> None:
    """Append ``row`` to ``path``, writing the header once; unknown keys are dropped, missing ones empty."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore", restval="")
        if new:
            writer.writeheader()
        writer.writerow(row)


# --- API campaign retry on 429 (lot 3, décision de Marc du 16 novembre 2026) -
#
# No fallback in a campaign: each system pins one provider. On a 429, wait the indicated delay, apart from the
# latencies of PERF-01, and retry the same provider. After 10 consecutive refusals the campaign stops; the CSV
# written row by row lets it resume later. With several keys (décision de Marc, 20 novembre 2026, lot 1 of
# QR2), the client goes on with the next key by itself: a refusal here means that every key waits.
MAX_REFUSALS = 10
DEFAULT_API_WAIT = llm.DEFAULT_RETRY_AFTER  # a 429 with no Retry-After header waits this bounded default


class CampaignStopped(Exception):
    """A measurement campaign stopped after 10 consecutive 429 refusals; resume later with the CSV."""


@dataclass
class ApiWaits:
    """The 429 waits of a campaign: their total seconds (apart from latencies) and the consecutive count."""

    seconds: float = 0.0
    refusals: int = 0


def call_with_retry(call, waits: ApiWaits, *, max_refusals: int = MAX_REFUSALS, sleep=time.sleep):
    """Call ``call``; on a 429 wait the indicated delay and retry the same provider (décision de Marc).

    The waits accumulate in ``waits.seconds``, apart from the latencies of PERF-01. A success resets the
    consecutive refusal count. After ``max_refusals`` refusals in a row, the campaign stops.

    Raises:
        CampaignStopped: after ``max_refusals`` consecutive 429 refusals.
    """
    while True:
        try:
            reply = call()
        except llm.RateLimited as refusal:
            waits.refusals += 1
            if waits.refusals >= max_refusals:
                raise CampaignStopped(
                    f"{waits.refusals} refus 429 de suite : campagne arrêtée, reprise par le CSV"
                ) from None
            sleep(refusal.retry_after)
            waits.seconds += refusal.retry_after
            continue
        waits.refusals = 0  # a success resets the consecutive count
        return reply


def without_waits(copilot) -> None:
    """Let ``call_with_retry`` see the 429 of an API copilot (suite S9 of QR2, plan HITL-02 and CP-06, lot 4).

    ``copilote-groq`` and ``copilote-mistral`` are built with ``systemes.WaitingApiClient`` (lot 3 of QR2),
    which waits on a 429 inside the draw: the latency of the campaign would count the wait, and
    ``call_with_retry`` would never see the refusal. The campaign gives that very client the ``chat`` of
    ``llm.ApiClient``: the same keys, mode and journal, but a 429 rises to ``call_with_retry``, whose waits
    stay apart (``attente_s``), as at lot 1 of QR2. The construction of the systems does not change.
    """
    client = copilot.pipeline.client
    if isinstance(client, systemes.WaitingApiClient):
        client.chat = MethodType(llm.ApiClient.chat, client)


# --- Function-calling catalogue (decision 14) -------------------------------

_JSON_TYPE = {"string": "string", "integer": "integer", "date": "string"}


@dataclass(frozen=True)
class Param:
    """A typed parameter of a function of the catalogue."""

    name: str
    kind: str  # "string", "integer" or "date"
    description: str


@dataclass(frozen=True)
class FunctionSpec:
    """A throwaway function of decision 14: a fixed query on the views, with typed parameters."""

    name: str
    description: str
    params: tuple[Param, ...]
    sql: str

    def tool_schema(self) -> dict:
        """The function as an Ollama/OpenAI tool (``tools`` of ``/api/chat``)."""
        properties = {
            param.name: {"type": _JSON_TYPE[param.kind], "description": param.description}
            for param in self.params
        }
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": [param.name for param in self.params],
                },
            },
        }


CATALOG: dict[str, FunctionSpec] = {
    "livraisons_article_periode": FunctionSpec(
        "livraisons_article_periode",
        "Quantité totale d'un article livrée aux clients sur une période (début inclus, fin exclue).",
        (
            Param("reference", "string", "Référence interne de l'article, par exemple E-COM11."),
            Param("debut", "date", "Premier jour de la période (AAAA-MM-JJ), inclus."),
            Param("fin", "date", "Lendemain du dernier jour voulu (AAAA-MM-JJ), exclu."),
        ),
        "select sum(quantite_livree) as quantite_livree from v_ventes_jour "
        "where reference = {reference} and jour >= {debut} and jour < {fin}",
    ),
    "stock_en_main_article_entrepot": FunctionSpec(
        "stock_en_main_article_entrepot",
        "Stock physiquement en main d'un article dans un entrepôt donné.",
        (
            Param("reference", "string", "Référence interne de l'article."),
            Param("entrepot", "string", "Nom de l'entrepôt, par exemple « San Francisco »."),
        ),
        "select sum(stock_en_main) as stock_en_main from v_stock_niveau "
        "where reference = {reference} and entrepot = {entrepot}",
    ),
    "lignes_en_cours_type_partenaire": FunctionSpec(
        "lignes_en_cours_type_partenaire",
        "Nombre de lignes en cours d'un type (« achat » ou « vente ») pour un partenaire.",
        (
            Param("type", "string", "« achat » ou « vente »."),
            Param("partenaire", "string", "Nom du fournisseur ou du client."),
        ),
        "select count(*) as lignes from v_commandes_en_cours "
        "where type = {type} and partenaire = {partenaire}",
    ),
}

# The development questions a function answers; the rest are answered best by calling nothing (decision 14).
EXPECTED_FUNCTION: dict[str, str] = {
    "n1-007": "livraisons_article_periode",
    "n1-013": "livraisons_article_periode",
}


class CallError(ValueError):
    """A function call the catalogue refuses, with the reason (decision 14)."""


def validate_and_render(call: llm.ToolCall) -> str:
    """Check ``call`` against the catalogue and render its SQL, each argument an escaped literal.

    Raises:
        CallError: an unknown function, a missing or extra argument, or an argument of the wrong type.
    """
    spec = CATALOG.get(call.name)
    if spec is None:
        raise CallError(f"fonction inconnue : {call.name}")
    names = {param.name for param in spec.params}
    missing = [param.name for param in spec.params if param.name not in call.arguments]
    if missing:
        raise CallError(f"argument manquant : {', '.join(missing)}")
    extra = [name for name in call.arguments if name not in names]
    if extra:
        raise CallError(f"argument en trop : {', '.join(extra)}")
    literals = {param.name: _literal(param, call.arguments[param.name]) for param in spec.params}
    return spec.sql.format(**literals)


def _literal(param: Param, value: object) -> str:
    """Render ``value`` of ``param`` as a SQL literal, or refuse it for its type."""
    if param.kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise CallError(f"argument {param.name} de mauvais type (entier attendu)")
        return prompts.sql_literal(value)
    if param.kind == "date":
        if not isinstance(value, str):
            raise CallError(f"argument {param.name} de mauvais type (date attendue)")
        try:
            return prompts.sql_literal(date.fromisoformat(value))
        except ValueError:
            raise CallError(f"argument {param.name} de mauvais type (date AAAA-MM-JJ attendue)") from None
    if not isinstance(value, str):
        raise CallError(f"argument {param.name} de mauvais type (texte attendu)")
    return prompts.sql_literal(value)


def tool_schemas() -> list[dict]:
    """The three functions as tools for ``/api/chat``."""
    return [spec.tool_schema() for spec in CATALOG.values()]


def decision_correct(question_id: str, called: str | None) -> bool:
    """Whether calling ``called`` (or nothing) is the right decision for ``question_id`` (decision 14)."""
    return called == EXPECTED_FUNCTION.get(question_id)


def reply_tool_call(reply: llm.Reply) -> llm.ToolCall | None:
    """The function call of a reply, structured or as bare JSON in the content (decision 14).

    Ollama 0.40.2 returns a Qwen tool call as a JSON object in the message content, not in ``tool_calls`` (see
    the journal): reading only ``tool_calls`` would report no call where the model did make one. The content
    is read as a fallback, so the aptitude is not under-counted.
    """
    if reply.tool_calls:
        return reply.tool_calls[0]
    match = re.search(r"\{.*\}", reply.text, re.DOTALL)
    if match is None:
        return None
    try:
        data = json.loads(match.group())
    except ValueError:
        return None
    name, arguments = data.get("name"), data.get("arguments")
    return llm.ToolCall(name, arguments) if isinstance(name, str) and isinstance(arguments, dict) else None


# --- Ollama model management (decisions 1 and 2) ----------------------------


def _ollama(host: str, path: str, payload: dict | None = None, *, method: str, timeout: float) -> dict:
    """One call to Ollama's REST API; raises a named :class:`llm.LlmError` on failure."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = Request(host.rstrip("/") + path, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read()
    except HTTPError as error:
        raise llm.LlmHTTPError(f"Ollama a répondu {error.code} sur {path}") from None
    except TimeoutError:
        raise llm.LlmTimeout(f"Ollama n'a pas répondu en {timeout:g} s sur {path}") from None
    except URLError:
        raise llm.LlmUnavailable(f"Ollama est injoignable sur {path}") from None
    return json.loads(body or b"{}")


def pull_model(host: str, name: str) -> None:
    """Download ``name`` into the container (decision 2); blocks until the download ends."""
    print(f"  téléchargement de {name}…", file=sys.stderr, flush=True)
    status = _ollama(host, "/api/pull", {"model": name, "stream": False}, method="POST", timeout=PULL_TIMEOUT)
    if status.get("status") != "success":
        raise llm.LlmError(f"téléchargement de {name} : {status}")


def delete_model(host: str, name: str) -> None:
    """Remove ``name`` from the container to free the disk before the next model (decision 2)."""
    _ollama(host, "/api/delete", {"model": name}, method="DELETE", timeout=60)
    print(f"  {name} effacé", file=sys.stderr, flush=True)


def model_catalogue(host: str, name: str) -> dict:
    """The ``/api/tags`` entry of ``name`` (its digest and size), or an empty dict."""
    for entry in _ollama(host, "/api/tags", method="GET", timeout=60).get("models", []):
        if entry.get("name") == name or entry.get("model") == name:
            return entry
    return {}


def loaded_share(host: str, name: str) -> dict:
    """The ``/api/ps`` entry of ``name`` (its ``size`` and ``size_vram``), or an empty dict."""
    for entry in _ollama(host, "/api/ps", method="GET", timeout=60).get("models", []):
        if entry.get("name") == name or entry.get("model") == name:
            return entry
    return {}


def free_gb(path: str = "C:/") -> float:
    """Free space on the disk of ``path``, in gibibytes."""
    return shutil.disk_usage(path).free / 1024**3


# --- Campaign (step 1.2.3) --------------------------------------------------


def _reply_fields(reply: llm.Reply | None) -> dict:
    """The token and duration columns of ``reply``, empty when it is missing."""
    if reply is None:
        return {}
    return {
        "prompt_tokens": reply.prompt_tokens,
        "eval_tokens": reply.eval_tokens,
        "tokens_lecture_s": _round(reply.read_tokens_per_second),
        "tokens_generation_s": _round(reply.gen_tokens_per_second),
        "duree_modele_s": _round(reply.total_duration),
    }


def _round(value: float | None, digits: int = 3) -> str:
    """A number rounded for the CSV, empty when None."""
    return "" if value is None else f"{value:.{digits}f}"


def _failure(verdict: str) -> str:
    """The type of failure of a verdict (step 1.2.3)."""
    return {
        "abstention": "pas de SQL",
        "refus": "refus du bac à sable",
        "erreur SQL": "erreur de PostgreSQL",
        "faux": "résultat faux",
        "tronquée": "résultat tronqué",
        "erreur du système": "erreur du modèle",
    }.get(verdict, "")


def _sql_error(sql: str, companies: list[int], dsn: str) -> str:
    """The message of a PostgreSQL error, to tell the SQLite-specific ones apart; empty if it runs."""
    try:
        sandbox.run(sql, companies, dsn=dsn)
    except sandbox.Refused as refusal:
        return str(refusal)
    except Exception:  # noqa: BLE001 - only used to classify, never to judge
        return ""
    return ""


def _is_sqlite(message: str) -> bool:
    """Whether a PostgreSQL error comes from SQL written for SQLite (section 2)."""
    low = message.lower()
    return any(token in low for token in SQLITE_TOKENS)


def _base_row(label: str, ollama_name: str, gabarit: str, mode: str) -> dict:
    """The columns shared by every row of a configuration."""
    return {
        "horodatage": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
        "config": f"{label}-{systemes.GABARIT_LABEL[gabarit]}",
        "modele": label,
        "modele_nom": ollama_name,
        "gabarit": systemes.GABARIT_LABEL[gabarit],
        "mode": mode,
    }


def _measure_n1(config, question, table, skeleton, dsn: str) -> dict:
    """One greedy answer judged by ``score`` (decision 2 baseline), with its tokens and failure type."""
    outcome = jeu.score(question, table, skeleton, dsn)
    reply = skeleton.last_reply
    row = {
        **config,
        "question": question.id,
        "seed": "0",
        "verdict": outcome.verdict,
        "repondu": outcome.answered,
        "duree_totale_s": _round(outcome.duration),
        "echec": _failure(outcome.verdict),
        "sql": prompts.extract_sql(reply.text) or "" if reply else "",
        **_reply_fields(reply),
    }
    if outcome.verdict == "erreur SQL" and row["sql"]:
        message = _sql_error(row["sql"], list(question.companies), dsn)
        row["sqlite"] = _is_sqlite(message)
    return row


def _majority(results: list, *, ordered: bool) -> int:
    """The size of the largest group of equal results (``same_result``), 0 without any success."""
    groups: list = []
    for result in results:
        for index, (representative, count) in enumerate(groups):
            if evaluation.same_result(representative, result, ordered=ordered):
                groups[index] = (representative, count + 1)
                break
        else:
            groups.append((result, 1))
    return max((count for _, count in groups), default=0)


def _measure_n5(config, question, skeleton, dsn: str, csv_path: Path, done) -> None:
    """Five draws at temperature 0.7, seeds 1..N: per-draw rows and a coherence summary (step 1.2.3).

    The N = 5 of a question is atomic on its summary: the per-draw results are not stored in the CSV, so a
    resumed run that lacks the summary redraws every seed to rebuild the majority (it only re-appends the draw
    rows still missing). A question whose summary is present is skipped whole.
    """
    if (config["config"], "n5", question.id, "") in done:
        return
    results, start = [], time.perf_counter()
    for seed in range(1, N_DRAWS + 1):
        options = llm.Options(num_predict=skeleton.num_predict, temperature=0.7, seed=seed)
        row = {**config, "mode": "n5", "question": question.id, "seed": str(seed)}
        try:
            sql, reply = skeleton.generate(question.question, options=options)
            row.update(_reply_fields(reply))
            if sql is not None:
                try:
                    results.append(sandbox.run(sql, list(question.companies), dsn=dsn))
                    row["verdict"] = "exécutée"
                except sandbox.Refused:
                    row["verdict"] = "refus/erreur"
            else:
                row["verdict"] = "pas de SQL"
        except llm.LlmError as error:
            if jeu.is_outage(error):  # stops the run, as score does: neither this draw nor the summary
                raise
            row["verdict"] = "erreur du modèle"
            row["sql"] = str(error)
        if (config["config"], "n5", question.id, str(seed)) not in done:
            append_measurement(csv_path, row)
    append_measurement(
        csv_path,
        {
            **config,
            "mode": "n5",
            "question": question.id,
            "seed": "",
            "coherence": _majority(results, ordered=question.ordered),
            "duree_totale_s": _round(time.perf_counter() - start),
        },
    )


def _measure_stability(config, question, skeleton, dsn: str) -> dict:
    """Run ``question`` twice greedily and tell whether the two results match (step 1.2.3).

    Self-contained, so a resumed run never leans on a stale reply: the GPU may make a greedy draw slightly
    unstable, and the measure says so without hiding it (piège « Reproductibilité »).
    """
    row = {**config, "question": question.id, "seed": "0"}
    options = llm.Options(num_predict=skeleton.num_predict, temperature=0.0, seed=0)
    try:
        results = []
        for _ in range(2):
            sql, reply = skeleton.generate(question.question, options=options)
            try:
                results.append(
                    sandbox.run(sql, list(question.companies), dsn=dsn) if sql is not None else None
                )
            except sandbox.Refused:
                results.append(None)
        row.update(_reply_fields(reply))  # tokens of the last draw, for information
        first, second = results
        if first is None or second is None:
            row["verdict"] = "indéterminé"
        else:
            same = evaluation.same_result(first, second, ordered=question.ordered)
            row["verdict"] = "stable" if same else "instable"
    except llm.LlmError as error:
        if jeu.is_outage(error):  # stops the run, as score does: nothing is journaled
            raise
        row["verdict"] = "erreur du modèle"
    return row


def _outils_messages(question: str) -> list[dict]:
    """Messages for the function-calling measure: choose at most one function, or none (decision 14)."""
    system = (
        "Tu réponds à une question sur des données d'approvisionnement en appelant au plus une fonction "
        "parmi celles fournies, avec ses paramètres. Si aucune ne convient, n'appelle aucune fonction."
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": question}]


def _measure_outils(config, question, table, client: llm.Client, model: str, dsn: str) -> dict:
    """One function-calling turn for Qwen: well-formed call, decision, result judged by ``score``."""
    row = {**config, "question": question.id, "seed": "0", "mode": "outils"}
    options = llm.Options(num_predict=llm.NUM_PREDICT_SQL, temperature=0.0, seed=0)
    try:
        reply = client.chat(model, _outils_messages(question.question), options=options, tools=tool_schemas())
    except llm.LlmError as error:
        if jeu.is_outage(error):  # stops the run, as score does: nothing is journaled
            raise
        return {**row, "verdict": "erreur du modèle", "sql": str(error)}
    row.update(_reply_fields(reply))
    called = reply_tool_call(reply)
    row["outil"] = called.name if called else ""
    row["decision"] = decision_correct(question.id, called.name if called else None)
    if called is None:
        row["verdict"] = "abstention juste" if not question.answerable else "abstention"
        row["bien_forme"] = ""
        row["sql"] = reply.text  # what the model wrote instead of calling a tool, for the error analysis
        return row
    try:
        sql = validate_and_render(called)
        row["bien_forme"] = True
    except CallError as error:
        row["bien_forme"] = False
        row["verdict"] = "appel mal formé"
        row["sql"] = str(error)
        return row
    row["sql"] = sql
    try:
        result = sandbox.run(sql, list(question.companies), dsn=dsn)
        right = table is not None and evaluation.same_result(table, result, ordered=question.ordered)
        row["verdict"] = "juste" if right else "faux"
    except sandbox.Refused as refusal:
        row["verdict"] = "erreur SQL" if refusal.rule is sandbox.Rule.DATABASE else "refus"
        row["echec"] = _failure(row["verdict"])
    return row


def measure_model(spec, client: llm.Client, host: str, questions, tables, dsn: str, csv_path: Path) -> None:
    """Measure the configurations of one model: loading, N = 1, N = 5, stability and function calling."""
    label, ollama_name, gabarits, qwen = spec
    done = done_keys(csv_path)
    catalogue = model_catalogue(host, ollama_name)
    for gabarit in gabarits:
        skeleton = systemes.Squelette(ollama_name, gabarit, host=host)
        config = _base_row(label, ollama_name, gabarit, "n1")
        # Warm-up, excluded from the latencies (decision 4): it pays the loading of the model.
        warm = time.perf_counter()
        skeleton.generate(questions[0].question, options=llm.Options(num_predict=skeleton.num_predict))
        load = skeleton.last_reply.load_duration if skeleton.last_reply else time.perf_counter() - warm
        running = loaded_share(host, ollama_name)
        vram = running.get("size_vram", 0)
        if not vram:  # decision 1: the container does not see the GPU
            raise SystemExit(
                f"size_vram nul pour {ollama_name} dans /api/ps : le conteneur ne voit pas le GPU ; arrêt"
            )
        # One loading row per model (same weights for every template): the first gabarit records it.
        load_key = (label, "chargement", "", "")
        if gabarit == gabarits[0] and load_key not in done:
            append_measurement(
                csv_path,
                {
                    **_base_row(label, ollama_name, gabarit, "chargement"),
                    "seed": "",
                    "chargement_s": _round(load),
                    "taille_octets": running.get("size", catalogue.get("size", "")),
                    "vram_octets": vram,
                    "digest": catalogue.get("digest", ""),
                },
            )
        for question in questions:
            n1_key = (config["config"], "n1", question.id, "0")
            if n1_key not in done:
                row = _measure_n1(config, question, tables.get(question.id), skeleton, dsn)
                append_measurement(csv_path, row)
                print(f"  {config['config']} {question.id} : {row['verdict']}", file=sys.stderr, flush=True)
        for question in questions[:N5_QUESTIONS]:
            _measure_n5(config, question, skeleton, dsn, csv_path, done)
        for question in questions[:STABILITY_QUESTIONS]:
            stab_config = _base_row(label, ollama_name, gabarit, "stabilite")
            if (stab_config["config"], "stabilite", question.id, "0") not in done:
                append_measurement(csv_path, _measure_stability(stab_config, question, skeleton, dsn))
    if qwen:
        config = _base_row(label, ollama_name, gabarits[0], "outils")
        for question in questions:
            if (config["config"], "outils", question.id, "0") not in done:
                row = _measure_outils(config, question, tables.get(question.id), client, ollama_name, dsn)
                append_measurement(csv_path, row)
                print(
                    f"  {config['config']} outils {question.id} : {row.get('verdict')}",
                    file=sys.stderr,
                    flush=True,
                )


def run_campaign(host: str, only: str | None, *, keep: bool, pull: bool) -> None:
    """The command ``campagne``: measure every model, or only ``only``, one at a time (decision 2)."""
    questions, tables, dsn, base, _ = _preflight()
    client = llm.Client(host)
    print(f"Ollama {client.version()} sur {host} ; base {base}", file=sys.stderr, flush=True)
    for spec in systemes.MODELS:
        label, ollama_name = spec[0], spec[1]
        if only and label != only:
            continue
        print(f"Modèle {label} ({ollama_name})", file=sys.stderr, flush=True)
        if pull:
            need = EXPECTED_GB.get(label, 5.0) + MIN_FREE_GB
            if free_gb() < need:
                raise SystemExit(
                    f"espace libre {free_gb():.1f} Go < {need:.1f} Go pour {label} : arrêt (piège Disque)"
                )
            pull_model(host, ollama_name)
        try:
            measure_model(spec, client, host, questions, tables, dsn, CSV_PATH)
        finally:
            if pull and not keep:
                delete_model(host, ollama_name)
    print("Campagne terminée.", file=sys.stderr, flush=True)


# --- Report (step 1.2.4) ----------------------------------------------------


def _read_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _float(value: str) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fmt(value: float | None, digits: int = 2) -> str:
    return "-" if value is None else f"{value:.{digits}f}".replace(".", ",")


def run_report(csv_path: Path, md_path: Path) -> None:
    """The command ``rapport``: turn the CSV into ``cp02-poste.md`` (step 1.2.4)."""
    rows = _read_rows(csv_path)
    commit = jeu.git("rev-parse", "--short", "HEAD").strip()
    configs = sorted({row["config"] for row in rows if row["mode"] == "n1"})
    lines = [
        "# CP-02 — Mesure des modèles locaux sur le poste de référence",
        "",
        "Produit par `eval/scripts/mesure_text2sql.py rapport` (plan "
        "`docs/plans/CP-02-CP-04-pipeline-et-confiance.md`, lot 1). Jeu de développement (jeu de réglage), "
        "17 questions de niveau 1. Systèmes squelettes : toutes les vues, aucun exemple, aucune correction.",
        "",
        f"Commit : `{commit}`. Détail par appel dans `cp02-poste.csv`.",
        "",
        "## Par configuration",
        "",
        "| Configuration | Taille | Part VRAM | Lecture (t/s) | Génération (t/s) | Réponse moy. (jetons) "
        "| Médiane N=1 (s) | 95e c. N=1 (s) | Temps N=5 (s) | Exactitude | Wilson 95 % | Erreurs SQLite |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for config in configs:
        lines.append(_config_line(config, rows))
    lines += _perf01_lines(configs, rows)
    lines += [
        "",
        "## Échecs par type",
        "",
        "| Configuration | " + " | ".join(_FAILURES) + " |",
        "|---|" + "---|" * len(_FAILURES),
    ]
    for config in configs:
        counts = {f: 0 for f in _FAILURES}
        for row in rows:
            if row["config"] == config and row["mode"] == "n1" and row["echec"]:
                counts[row["echec"]] = counts.get(row["echec"], 0) + 1
        lines.append(f"| `{config}` | " + " | ".join(str(counts[f]) for f in _FAILURES) + " |")
    lines += _function_calling_section(rows)
    lines += ["", "## Machine et modèles", "", _machine_line(rows), ""]
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    print(f"Rapport écrit dans {md_path}")


_FAILURES = (
    "pas de SQL",
    "refus du bac à sable",
    "erreur de PostgreSQL",
    "résultat faux",
    "résultat tronqué",
)


def _perf01_lines(configs: list[str], rows: list[dict]) -> list[str]:
    """PERF-01: the median response time per configuration, and whether it holds the 15 s threshold."""
    out = [
        "",
        "## PERF-01 — seuil de 15 s",
        "",
        "Médiane du temps de réponse du modèle ; PERF-01 demande une médiane ≤ 15 s.",
        "",
        "| Configuration | Médiane N=1 (s) | ≤ 15 s (N=1) | Médiane N=5 (s) | ≤ 15 s (N=5) |",
        "|---|---|---|---|---|",
    ]
    for config in configs:
        n1 = [
            d
            for row in rows
            if row["config"] == config
            and row["mode"] == "n1"
            and (d := _float(row["duree_modele_s"])) is not None
        ]
        n5 = [
            d
            for row in rows
            if row["config"] == config
            and row["mode"] == "n5"
            and row["seed"] == ""
            and (d := _float(row["duree_totale_s"])) is not None
        ]
        m1 = median(n1) if n1 else None
        m5 = median(n5) if n5 else None
        out.append(f"| `{config}` | {_fmt(m1)} | {_held(m1)} | {_fmt(m5)} | {_held(m5)} |")
    return out


def _held(value: float | None) -> str:
    """Whether a median holds the 15 s threshold of PERF-01."""
    return "-" if value is None else ("oui" if value <= 15 else "non")


def _config_line(config: str, rows: list[dict]) -> str:
    n1 = [row for row in rows if row["config"] == config and row["mode"] == "n1"]
    label = n1[0]["modele"] if n1 else config
    charge = next((row for row in rows if row["modele"] == label and row["mode"] == "chargement"), {})
    size = _float(charge.get("taille_octets", "")) or 0
    vram = _float(charge.get("vram_octets", "")) or 0
    durations = [d for row in n1 if (d := _float(row["duree_modele_s"])) is not None]
    read = [r for row in n1 if (r := _float(row["tokens_lecture_s"])) is not None]
    gen = [g for row in n1 if (g := _float(row["tokens_generation_s"])) is not None]
    lengths = [t for row in n1 if (t := _float(row["eval_tokens"])) is not None]
    right = sum(row["verdict"] == "juste" for row in n1)
    total = len(n1)
    low, high = evaluation.wilson(right, total) if total else (0.0, 0.0)
    n5_times = [
        t
        for row in rows
        if row["config"] == config
        and row["mode"] == "n5"
        and row["seed"] == ""
        and (t := _float(row["duree_totale_s"])) is not None
    ]
    sqlite = sum(row.get("sqlite") == "True" for row in n1)
    gib = 1024**3
    return (
        f"| `{config}` | {_fmt(size / gib, 1)} Gio | {_fmt(vram / size if size else None, 2)} | "
        f"{_fmt(_mean(read), 0)} | {_fmt(_mean(gen), 0)} | {_fmt(_mean(lengths), 0)} | "
        f"{_fmt(median(durations) if durations else None)} | "
        f"{_fmt(percentile(durations, 95) if durations else None)} | "
        f"{_fmt(_mean(n5_times))} | {right}/{total} | "
        f"{_fmt(100 * low, 1)}–{_fmt(100 * high, 1)} % | {sqlite} |"
    )


def _function_calling_section(rows: list[dict]) -> list[str]:
    outils = [row for row in rows if row["mode"] == "outils"]
    if not outils:
        return []
    lines = [
        "",
        "## Appel de fonctions (décision 14)",
        "",
        "| Modèle | Appels bien formés | Bonnes décisions | Résultats justes |",
        "|---|---|---|---|",
    ]
    for label in sorted({row["modele"] for row in outils}):
        rows_m = [row for row in outils if row["modele"] == label]
        well = sum(row.get("bien_forme") == "True" for row in rows_m)
        calls = sum(bool(row.get("outil")) for row in rows_m)
        decisions = sum(row.get("decision") == "True" for row in rows_m)
        right = sum(row.get("verdict") == "juste" for row in rows_m)
        lines.append(f"| `{label}` | {well}/{calls} | {decisions}/{len(rows_m)} | {right}/{len(rows_m)} |")
    return lines


def _machine_line(rows: list[dict]) -> str:
    seen, parts = set(), []
    for row in rows:
        key = (row["modele_nom"], row["digest"])
        if row["mode"] != "chargement" or not row.get("digest") or key in seen:
            continue
        seen.add(key)
        parts.append(f"`{row['modele_nom']}` (digest `{row['digest']}`)")
    models = "; ".join(parts)
    return (
        "Intel i7-11850H, 31,7 Gio de RAM, NVIDIA RTX A2000 Laptop 4 096 Mio, pilote 595.95. "
        "Conteneur `mizan-ollama`, image `ollama/ollama:0.40.2` (digest REP-02 au § 11 du plan). "
        f"Modèles : {models or '—'}."
    )


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


# --- Pipeline of lot 2 (step 2.2) -------------------------------------------

PIPELINE_SYSTEMS = (
    "pipeline-qwen7b",
    "pipeline-qwen7b-sans-exemples",
    "pipeline-qwen7b-toutes-vues",
    "pipeline-qwen7b-sans-correction",
)
PIPELINE_FIELDNAMES = (
    "horodatage",
    "config",
    "mode",
    "question",
    "seed",
    "niveau",
    "verdict",
    "right",
    "repondu",
    "duree_s",
    "tentatives",
    "vues",
    "exemples",
    "digest",
    "vram_octets",
    "taille_octets",
    "sql",
)
# View recall is reported for these depths (step 2.2); k = 2 is the pipeline default (decision 7).
RECALL_KS = (1, 2, 3)


def _preflight():
    """The checks of ``evaluer`` (clean tree, code and versions, fingerprint) and the data of a run.

    Shared by the lot-1 campaign and the lot-2 pipeline.

    Returns:
        The development questions sorted by id, the expected tables, the DSN of ``mizan20_hist``, the base and
        its fingerprint. The DSN holds the password and is never printed.
    """
    jeu._refuse_uncommitted_code(jeu.CODE[:3])
    expected = jeu.load_expected(jeu.EXPECTED)
    if jeu.code_hash() != expected["code"]:
        raise SystemExit(f"le code diffère d'attendus.json ({expected['commit']}) : relancer le vérificateur")
    if jeu.installed_versions() != expected["versions"]:
        raise SystemExit("versions différentes d'attendus.json : relancer le vérificateur")
    jeu.check_server(expected)  # the version of PostgreSQL of the server (decision 2 of QR2, lot 1)
    dev, test = evaluation.load_questions(DEV), evaluation.load_questions(TEST)
    evaluation.check_questions(dev, test)
    questions = sorted(dev, key=lambda q: q.id)
    base = expected["base"]
    moved = evaluation.fingerprint_differences(expected["empreinte"], jeu.fingerprint(base))
    if moved:
        raise SystemExit(f"l'empreinte de {base} diffère d'attendus.json : vues {', '.join(moved)}")
    dsn = make_conninfo(sandbox.copilot_dsn(), dbname=base)  # never printed: it holds the password
    tables = {
        qid: Table(result["colonnes"], [tuple(row) for row in result["lignes"]])
        for qid, result in expected["resultats"].items()
    }
    return questions, tables, dsn, base, expected["empreinte"]


def _measure_pipeline_question(name: str, system, question, table, dsn: str) -> dict:
    """One greedy answer of the pipeline, judged by ``score``, timed by the pipeline itself (remark 1).

    ``score`` gives the verdict; the latency is ``last_answer.duration``, the end-to-end time of the pipeline
    (selection, generation and its own sandbox runs), so the extra run ``score`` does to judge the final query
    is not counted. A system error, before any trace, falls back to the duration of ``score``.
    """
    outcome = jeu.score(question, table, system, dsn)
    trace = getattr(system, "last_answer", None)
    duration = trace.duration if trace and trace.duration else outcome.duration
    return {
        "horodatage": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
        "config": name,
        "mode": "dev",
        "question": question.id,
        "seed": "0",
        "niveau": question.level,
        "verdict": outcome.verdict,
        "right": outcome.right,
        "repondu": outcome.answered,
        "duree_s": _round(duration),
        "tentatives": len(trace.attempts) if trace else "",
        "vues": " ".join(trace.views) if trace else "",
        "exemples": len(trace.examples) if trace else "",
        "sql": (trace.sql or "") if trace else "",
    }


def _measure_pipeline_stability(system, question, dsn: str) -> dict:
    """Run the full pipeline twice greedily and tell whether the two results match (remark 2, piège repro)."""
    results = []
    for _ in range(2):
        try:
            sql = system.answer(question.question, list(question.companies))
            results.append(sandbox.run(sql, list(question.companies), dsn=dsn) if sql else None)
        except (sandbox.Refused, llm.LlmError, psycopg.OperationalError) as error:
            if jeu.is_outage(error):  # stops the run, as score does: nothing is journaled
                raise
            results.append(None)
    first, second = results
    if first is None or second is None:
        verdict = "indéterminé"
    else:
        verdict = "stable" if evaluation.same_result(first, second, ordered=question.ordered) else "instable"
    return {
        "horodatage": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
        "config": "pipeline-qwen7b",
        "mode": "stabilite",
        "question": question.id,
        "seed": "0",
        "verdict": verdict,
    }


def run_pipeline(host: str, csv_path: Path, md_path: Path) -> None:
    """The command ``pipeline``: measure the pipeline and its ablations on the development set (step 2.2)."""
    questions, tables, dsn, base, _ = _preflight()
    done = done_keys(csv_path)
    client = llm.Client(host)
    print(f"Ollama {client.version()} sur {host} ; base {base}", file=sys.stderr, flush=True)
    if ("pipeline-qwen7b", "modele", "", "") not in done:
        # Warm-up, excluded from the latencies (decision 4), and the GPU check (decision 1).
        warm = systemes.Squelette(systemes.REFERENCE_MODEL, prompts.SQL_ONLY, host=host)
        warm.generate(questions[0].question, options=llm.Options(num_predict=llm.NUM_PREDICT_SQL))
        running = loaded_share(host, systemes.REFERENCE_MODEL)
        vram = running.get("size_vram", 0)
        if not vram:  # decision 1: the container does not see the GPU
            raise SystemExit(
                f"size_vram nul pour {systemes.REFERENCE_MODEL} dans /api/ps : "
                "le conteneur ne voit pas le GPU ; arrêt"
            )
        catalogue = model_catalogue(host, systemes.REFERENCE_MODEL)
        append_measurement(
            csv_path,
            {
                "config": "pipeline-qwen7b",
                "mode": "modele",
                "digest": catalogue.get("digest", ""),
                "vram_octets": vram,
                "taille_octets": running.get("size", catalogue.get("size", "")),
            },
            fieldnames=PIPELINE_FIELDNAMES,
        )
    for name in PIPELINE_SYSTEMS:
        system = systemes.SYSTEMS[name]()
        for question in questions:
            if (name, "dev", question.id, "0") in done:
                continue
            row = _measure_pipeline_question(name, system, question, tables.get(question.id), dsn)
            append_measurement(csv_path, row, fieldnames=PIPELINE_FIELDNAMES)
            print(f"  {name} {question.id} : {row['verdict']} ({row['tentatives']})", file=sys.stderr)
    stability = systemes.SYSTEMS["pipeline-qwen7b"]()
    for question in questions[:STABILITY_QUESTIONS]:
        if ("pipeline-qwen7b", "stabilite", question.id, "0") in done:
            continue
        append_measurement(
            csv_path, _measure_pipeline_stability(stability, question, dsn), fieldnames=PIPELINE_FIELDNAMES
        )
    run_pipeline_report(csv_path, md_path)
    print("Pipeline mesuré.", file=sys.stderr, flush=True)


# --- Pipeline report (step 2.2.4) -------------------------------------------


def _recall_by_k(questions) -> dict[int, float]:
    """The mean view recall at each depth of ``RECALL_KS`` (decision 7), leave-one-out on development."""
    descriptions = prompts.view_descriptions()
    view_index = pipeline.ViewIndex(descriptions)
    example_index = pipeline.ExampleIndex(systemes.dev_examples())
    return {k: pipeline.view_recall(questions, view_index, example_index, k) for k in RECALL_KS}


def _dev_rows(rows: list[dict], name: str) -> list[dict]:
    return [row for row in rows if row["config"] == name and row["mode"] == "dev"]


def _accuracy_line(label: str, rows: list[dict], name: str) -> str:
    dev = _dev_rows(rows, name)
    total = len(dev)
    right = sum(row["right"] == "True" for row in dev)
    low, high = evaluation.wilson(right, total) if total else (0.0, 0.0)
    rate = _fmt(100 * right / total, 1) if total else "-"
    return f"| `{label}` | {total} | {right} | {rate} % | {_fmt(100 * low, 1)}–{_fmt(100 * high, 1)} % |"


def _latency_line(label: str, rows: list[dict], name: str) -> str:
    durations = [d for row in _dev_rows(rows, name) if (d := _float(row["duree_s"])) is not None]
    med = median(durations) if durations else None
    p95 = percentile(durations, 95) if durations else None
    return f"| `{label}` | {_fmt(med)} | {_fmt(p95)} | {_held(med)} |"


def _attempts_line(label: str, rows: list[dict], name: str) -> str:
    counts = [int(row["tentatives"]) for row in _dev_rows(rows, name) if row["tentatives"]]
    corrected = sum(count >= 2 for count in counts)
    return (
        f"| `{label}` | {_fmt(_mean([float(c) for c in counts]), 2)} | "
        f"{max(counts) if counts else '-'} | {corrected} |"
    )


def run_pipeline_report(csv_path: Path, md_path: Path) -> None:
    """Turn the pipeline CSV into ``cp02-pipeline-dev.md`` (step 2.2.4)."""
    rows = _read_rows(csv_path)
    questions = sorted(evaluation.load_questions(DEV), key=lambda q: q.id)
    commit = jeu.git("rev-parse", "--short", "HEAD").strip()
    modele = next((row for row in rows if row["mode"] == "modele"), {})
    labels = {
        "pipeline-qwen7b": "complet",
        "pipeline-qwen7b-sans-exemples": "sans exemples",
        "pipeline-qwen7b-toutes-vues": "toutes les vues",
        "pipeline-qwen7b-sans-correction": "sans correction",
    }
    recall = _recall_by_k(questions)
    lines = [
        "# CP-02 — Pipeline Text-to-SQL sur le développement",
        "",
        "Produit par `eval/scripts/mesure_text2sql.py pipeline` (plan "
        "`docs/plans/CP-02-CP-04-pipeline-et-confiance.md`, lot 2). Jeu de développement (jeu de réglage), "
        "17 questions de niveau 1. Modèle de référence (décision 6) : "
        f"`{systemes.REFERENCE_MODEL}`, gabarit « SQL seul », greedy (température 0, graine 0). "
        "Exactitude d'exécution stricte jugée par `score` ; intervalles de Wilson à 95 %. Latences de bout "
        "en bout sur l'horloge du poste (remarque 1 de la revue).",
        "",
        f"Commit : `{commit}`. Base : `mizan20_hist`. Modèle : digest `{modele.get('digest', '—')}`, "
        f"part VRAM ~{_vram_share(modele)}. Conteneur `mizan-ollama`, image `ollama/ollama:0.40.2`. "
        f"k = {pipeline.DEFAULT_K} vues par défaut, {pipeline.N_EXAMPLES} exemples. "
        "Détail par question ci-dessous ; `cp02-pipeline-dev.csv` est un fichier de travail, non publié.",
        "",
        "## Rappel des vues selon k",
        "",
        "Part des vues requises retenues (moyenne sur les 17 questions, un exclu). La vue d'un exemple "
        "retenu compte aussi (décision 7).",
        "",
        "| k | Rappel des vues (moyenne) |",
        "|---|---|",
        *(f"| {k} | {_fmt(100 * recall[k], 1)} % |" for k in RECALL_KS),
        "",
        "## Exactitude — pipeline et ablations",
        "",
        "| Système | Questions | Justes | Exactitude | Wilson 95 % |",
        "|---|---|---|---|---|",
        *(_accuracy_line(labels[name], rows, name) for name in PIPELINE_SYSTEMS),
        "",
        "## Latence de bout en bout (horloge du poste)",
        "",
        "Médiane et 95e centile du temps de réponse de bout en bout ; PERF-01 demande une médiane ≤ 15 s.",
        "",
        "| Système | Médiane (s) | 95e centile (s) | ≤ 15 s (médiane) |",
        "|---|---|---|---|",
        *(_latency_line(labels[name], rows, name) for name in PIPELINE_SYSTEMS),
        "",
        "## Nombre de tentatives",
        "",
        "Nombre de requêtes par question (1 à 3). « ≥ 2 » compte les questions ayant demandé au moins une "
        "correction.",
        "",
        "| Système | Moyenne | Maximum | Questions ≥ 2 |",
        "|---|---|---|---|",
        *(_attempts_line(labels[name], rows, name) for name in PIPELINE_SYSTEMS),
        "",
        "## Stabilité",
        "",
        "Trois questions repassées une seconde fois en glouton ; le GPU peut rendre un glouton légèrement "
        "instable (piège « Reproductibilité »).",
        "",
        "| Question | Verdict |",
        "|---|---|",
        *(f"| `{row['question']}` | {row['verdict']} |" for row in rows if row["mode"] == "stabilite"),
        "",
        "## Analyse des erreurs — pipeline complet, par question",
        "",
        "| Question | Niveau | Vues retenues | Tentatives | Verdict |",
        "|---|---|---|---|---|",
        *(
            f"| `{row['question']}` | {row['niveau']} | {row['vues'] or '—'} | "
            f"{row['tentatives'] or '—'} | {row['verdict']} |"
            for row in sorted(_dev_rows(rows, "pipeline-qwen7b"), key=lambda r: r["question"])
        ),
        "",
        "## Amélioration côté invite (méthode 6)",
        "",
        "L'analyse des erreurs a relevé deux fautes récurrentes et générales : le modèle filtrait sur le nom "
        "d'article, souvent mal deviné, au lieu de la référence donnée, et ajoutait un filtre `societe_id` "
        "inutile (les vues ne montrent déjà que les sociétés autorisées). Le gabarit du pipeline "
        "(`prompts.build_pipeline_messages`) demande désormais de filtrer sur `reference` et de ne jamais "
        "filtrer sur `societe_id`. Aucune migration ni description de vue n'est touchée (décision 7, "
        "méthode 6). L'effet mesuré avant et après sur le développement est consigné au § 11 du plan ; les "
        "tableaux ci-dessus sont postérieurs à l'amélioration.",
        "",
        "## Machine et modèle",
        "",
        _pipeline_machine_line(modele),
        "",
    ]
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    print(f"Rapport écrit dans {md_path}")


def _pipeline_machine_line(modele: dict) -> str:
    """The machine and model line of the pipeline report, from the ``modele`` row of the CSV (step 2.2.4)."""
    return (
        "Intel i7-11850H, 31,7 Gio de RAM, NVIDIA RTX A2000 Laptop 4 096 Mio, pilote 595.95. "
        "Conteneur `mizan-ollama`, image `ollama/ollama:0.40.2` (digest REP-02 au § 11 du plan). "
        f"Modèle `{systemes.REFERENCE_MODEL}`, digest `{modele.get('digest', '—')}`, "
        f"part en mémoire vidéo ~{_vram_share(modele)}."
    )


def _vram_share(modele: dict) -> str:
    """The share of the model in video memory, from the ``modele`` row; a signal, not a guarantee."""
    size = _float(modele.get("taille_octets", "")) or 0
    vram = _float(modele.get("vram_octets", "")) or 0
    return _fmt(100 * vram / size, 0) + " %" if size else "—"


# --- Confidence campaign of CP-04 (lot 3, étape 3.2.3) ----------------------


def _cp04_done(path: Path) -> set[tuple[str, str, str]]:
    """The (config, mode, question) keys already written, for a resumed confidence campaign."""
    if not path.exists():
        return set()
    with path.open(encoding="utf-8", newline="") as handle:
        return {
            (row["config"], row.get("mode") or "serie", row["question"]) for row in csv.DictReader(handle)
        }


def _majority_right(result: confidence.ConfidenceResult, draws, table, question) -> bool:
    """Whether the majority answer runs to the expected result (decision 10); False without an answer."""
    if result.answer_seed is None or table is None:
        return False
    draw = next((drawn for drawn in draws if drawn.seed == result.answer_seed), None)
    if draw is None or draw.result is None:
        return False
    return evaluation.same_result(table, draw.result, ordered=question.ordered)


def _measure_cp04_question(name, copilot, question, table, dsn, waits: ApiWaits) -> dict:
    """N = 5 draws of a copilot on one question: confidence at N = 5 and N = 3, latency, tokens, waits.

    The latency is the sum of the draws' own end-to-end durations (the 429 waits are excluded, decision 9).
    The confidence at N = 3 is read on the first three draws, with no draw beyond N (decision 6).
    """
    before = waits.seconds
    draws: list[confidence.Draw] = []
    reasons: list[str] = []  # B: why each null draw is null (lot 5 of CP-05, decision 6)
    serie_s = prompt_tokens = eval_tokens = 0.0
    for seed in range(1, copilot.n + 1):
        trace, result = call_with_retry(
            lambda seed=seed: copilot.pipeline.draw(
                question.question, list(question.companies), seed=seed, temperature=copilot.temperature
            ),
            waits,
        )
        serie_s += trace.duration  # the pipeline's own end-to-end time; the 429 waits are apart
        prompt_tokens += sum(attempt.prompt_tokens for attempt in trace.attempts)
        eval_tokens += sum(attempt.eval_tokens for attempt in trace.attempts)
        draws.append(confidence.Draw(seed=seed, sql=trace.sql, result=result))
        if getattr(trace, "reason", None):
            reasons.append(f"{seed}:{trace.reason}")
    res5 = confidence.confidence(draws)
    res3 = confidence.confidence(draws[:N3])
    return {
        "horodatage": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
        "config": name,
        "mode": "serie",
        "fournisseur": copilot.provider or "",
        "modele": copilot.pipeline.model,
        "question": question.id,
        "niveau": question.level,
        "a_reponse": question.answerable,
        "seed": "",
        "n5_confiance": _round(res5.confidence),
        "n5_sql": res5.sql or "",
        "n5_juste": _majority_right(res5, draws, table, question),
        "n3_confiance": _round(res3.confidence),
        "n3_juste": _majority_right(res3, draws[:N3], table, question),
        "duree_serie_s": _round(serie_s),
        "duree_parallele_s": "",
        "attente_s": _round(waits.seconds - before),
        "prompt_tokens": int(prompt_tokens),
        "eval_tokens": int(eval_tokens),
        "n_tirages": copilot.n,
        "n_succes": sum(1 for drawn in draws if drawn.result is not None),
        "raisons": ";".join(reasons),
    }


def _measure_cp04_parallel(name, copilot, question) -> dict:
    """N = 5 draws in parallel (``OLLAMA_NUM_PARALLEL``): wall time, compared to the series (decision 6)."""
    from concurrent.futures import ThreadPoolExecutor

    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=copilot.n) as pool:
        futures = [
            pool.submit(
                copilot.pipeline.draw,
                question.question,
                list(question.companies),
                seed=seed,
                temperature=copilot.temperature,
            )
            for seed in range(1, copilot.n + 1)
        ]
        for future in futures:
            # a failed draw still counts toward the parallel wall time; it is measured, not judged
            try:
                future.result()
            except (llm.LlmError, sandbox.Refused, psycopg.OperationalError) as error:
                if jeu.is_outage(error):  # an outage is no draw: the measure stops, as score does
                    raise
    return {
        "horodatage": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
        "config": name,
        "mode": "parallele",
        "modele": copilot.pipeline.model,
        "question": question.id,
        "niveau": question.level,
        "duree_parallele_s": _round(time.perf_counter() - start),
    }


def run_cp04(
    host: str,
    only: str | None,
    csv_path: Path,
    md_path: Path,
    *,
    parallel: bool,
    campaign: str = CP04,
    journal: Path | None = None,
) -> None:
    """The command ``cp04``: measure the copilote systems on the development set (étape 3.2.3).

    Each system is pinned to one provider, with no fallback (décision de Marc). The local ``copilote-qwen7b``
    is warmed up once (excluded) and its GPU share checked (decision 1); an API system is not warmed up, its
    network latency being part of the measure. After 10 consecutive 429 refusals, a system's campaign stops
    and the next begins; the CSV resumes it later. The campaign of QR2 measures ``QR2_SYSTEMS`` and journals
    the API sends in ``journal``, its own (decision 5 of its lot 1).
    """
    questions, tables, dsn, base, _ = _preflight()
    done = _cp04_done(csv_path)
    systems = [only] if only else list(QR2_SYSTEMS if campaign == QR2 else CP04_SYSTEMS)
    journal = Path(journal or systemes.SEC06_JOURNAL)
    reset_sec06_journal(csv_path, systems, journal)
    print(f"Base {base} ; systèmes {', '.join(systems)}", file=sys.stderr, flush=True)
    for name in systems:
        copilot = systemes.SYSTEMS[name]()
        without_waits(copilot)  # its 429 waited by call_with_retry, apart from the latencies
        if isinstance(copilot.pipeline.client, llm.ApiClient):  # each send goes to the campaign's journal
            copilot.pipeline.client.journal = llm.Journal(journal)
        fieldnames = fieldnames_for(name)
        if isinstance(copilot.pipeline.client, llm.Client) and (name, "modele", "") not in done:
            _warmup_local(name, copilot, questions[0], host, csv_path, fieldnames)
            done.add((name, "modele", ""))
        waits = ApiWaits()
        try:
            for question in questions:
                if (name, "serie", question.id) in done:
                    continue
                row = _measure_cp04_question(name, copilot, question, tables.get(question.id), dsn, waits)
                append_measurement(csv_path, row, fieldnames=fieldnames)
                print(
                    f"  {name} {question.id} : conf {row['n5_confiance']} "
                    f"({'juste' if row['n5_juste'] else 'faux'}), {row['duree_serie_s']} s",
                    file=sys.stderr,
                    flush=True,
                )
            if parallel and name == "copilote-qwen7b":
                for question in questions:
                    if (name, "parallele", question.id) in done:
                        continue
                    row = _measure_cp04_parallel(name, copilot, question)
                    append_measurement(csv_path, row, fieldnames=CP04_FIELDNAMES)
                    print(f"  {name} {question.id} parallèle : {row['duree_parallele_s']} s", file=sys.stderr)
        except CampaignStopped as stop:
            print(f"{name} : {stop}", file=sys.stderr, flush=True)
            continue
    run_cp04_report(csv_path, md_path, campaign=campaign, journal=journal)
    print("Confiance mesurée.", file=sys.stderr, flush=True)


def reset_sec06_journal(csv_path: Path, systems: list[str], journal: Path | None = None) -> None:
    """A new campaign, its CSV absent, starts its SEC-06 journal empty; a resume keeps it.

    The journal is that of CP-04 by default, its own for the campaign of QR2. A campaign of B alone (lot 5 of
    CP-05) sends nothing to an API: it leaves the published journal as it is.
    """
    journal = Path(journal or systemes.SEC06_JOURNAL)
    if Path(csv_path).exists() or all(name.startswith("fonctions-") for name in systems):
        return
    if journal.exists():
        journal.unlink()


def _warmup_local(name, copilot, question, host: str, csv_path: Path, fieldnames=CP04_FIELDNAMES) -> None:
    """Warm up the local model (excluded, decision 4) and check the GPU is seen (decision 1).

    The first call, its cache cold, reads the whole prompt: its ``prompt_eval_count`` is printed for the
    journal (lot 5 of CP-05, decision 6).
    """
    trace, _ = copilot.pipeline.draw(question.question, list(question.companies), seed=0, temperature=0.0)
    first = trace.attempts[0].prompt_tokens if trace.attempts else 0
    print(f"  {name} : préchauffage, prompt_eval_count = {first}", file=sys.stderr, flush=True)
    running = loaded_share(host, copilot.pipeline.model)
    vram = running.get("size_vram", 0)
    if not vram:
        raise SystemExit(
            f"size_vram nul pour {copilot.pipeline.model} dans /api/ps : le GPU n'est pas vu ; arrêt"
        )
    append_measurement(
        csv_path,
        {
            "config": name,
            "mode": "modele",
            "modele": copilot.pipeline.model,
            "prompt_tokens": running.get("size", ""),
            "eval_tokens": vram,
        },
        fieldnames=fieldnames,
    )


def _percent(value: float) -> str:
    return f"{100 * value:.1f} %".replace(".", ",")


def _sec06_summary(path: Path) -> list[str]:
    """Summarise the SEC-06 journal: what parts, of what sizes, went to each provider; never a result line."""
    if not path.exists():
        return ["Aucun envoi journalisé (le journal de SEC-06 est vide)."]
    sends: dict[str, list[dict]] = {}
    with path.open(encoding="utf-8") as handle:
        for raw in handle:
            raw = raw.strip()
            if not raw:
                continue
            entry = json.loads(raw)
            sends.setdefault(entry.get("fournisseur", "?"), []).append(entry)
    lines = []
    for provider, entries in sorted(sends.items()):
        natures: dict[str, list[int]] = {}
        for entry in entries:
            for part in entry.get("parties", []):
                natures.setdefault(part["nature"], []).append(part["caracteres"])
        lines.append(
            f"- **{provider}** : {len(entries)} envois. Parties envoyées (nature → taille moyenne) :"
        )
        for nature, sizes in natures.items():
            lines.append(f"  - {nature} : {sum(sizes) // len(sizes)} caractères en moyenne")
    lines.append("")
    lines.append(
        "Aucune ligne de résultat n'est envoyée : les natures journalisées sont le schéma des vues, règles "
        "et exemples, la question et, en correction, la requête fautive et le message d'erreur (SEC-06)."
    )
    return lines


def _cp04_system_section(name: str, rows: list[dict]) -> list[str]:
    """One system's stats: accuracy (Wilson), τ, coverage, calibration at N = 5 and N = 3, latency, cost."""
    answerable = [row for row in rows if row.get("a_reponse") == "True"]
    if not answerable:
        return [f"### `{name}`", "", "Aucune mesure (campagne non terminée).", ""]
    provider = next((row.get("fournisseur") for row in rows if row.get("fournisseur")), "") or "local"
    display = provider if provider in API_PRICES else "local"  # local = a system with no API tariff
    model = next((row.get("modele") for row in rows if row.get("modele")), "")
    right5 = sum(row["n5_juste"] == "True" for row in answerable)
    n = len(answerable)
    low, high = evaluation.wilson(right5, n)
    records = [
        confidence.TauRecord(
            _float(row["n5_confiance"]) or 0.0, row["n5_juste"] == "True", row["a_reponse"] == "True"
        )
        for row in rows
    ]
    tau = confidence.tune_tau(records, N_DRAWS)
    answered = [
        row
        for row in answerable
        if (_float(row["n5_confiance"]) or 0.0) >= tau and (_float(row["n5_confiance"]) or 0.0) > 0
    ]
    pairs5 = [(_float(row["n5_confiance"]) or 0.0, row["n5_juste"] == "True") for row in answerable]
    pairs3 = [(_float(row["n3_confiance"]) or 0.0, row["n3_juste"] == "True") for row in answerable]
    durations = [_float(row["duree_serie_s"]) for row in rows if _float(row["duree_serie_s"]) is not None]
    with_waits = [
        (_float(row["duree_serie_s"]) or 0.0) + (_float(row.get("attente_s", "")) or 0.0)
        for row in rows
        if _float(row["duree_serie_s"]) is not None
    ]
    prompt = [int(row["prompt_tokens"]) for row in rows if row.get("prompt_tokens", "").isdigit()]
    output = [int(row["eval_tokens"]) for row in rows if row.get("eval_tokens", "").isdigit()]
    waited = sum(_float(row.get("attente_s", "")) or 0.0 for row in rows)
    price = API_PRICES.get(provider)
    cost = (sum(prompt) / 1e6 * price["input"] + sum(output) / 1e6 * price["output"]) if price else 0.0
    currency = price["currency"] if price else ""
    med = _fmt(median(durations)) if durations else "-"
    p95 = _fmt(percentile(durations, 95)) if durations else "-"
    med_waits = _fmt(median(with_waits)) if with_waits else "-"
    exact5 = _percent(right5 / n)
    perf_note: list[str] = []
    if price is not None and waited > 0:  # an API free offer whose 429 waits push the effective latency up
        if with_waits and median(with_waits) > PERF01_SECONDS:
            perf_note = [
                "",
                f"Sur l'offre gratuite, PERF-01 (médiane ≤ 15 s) n'est tenu par {display.capitalize()} qu'en "
                f"dehors de ses limites de débit : avec les attentes 429, la latence médiane monte à "
                f"{med_waits} s (> 15 s).",
            ]
        else:
            perf_note = [
                "",
                f"Avec les attentes 429 de l'offre gratuite, la latence médiane de {display.capitalize()} "
                f"est de {med_waits} s : PERF-01 reste tenu, attentes comprises.",
            ]
    return [
        f"### `{name}`",
        "",
        f"Fournisseur : {display} ; modèle : `{model}`.",
        "",
        "| Mesure | Valeur |",
        "|---|---|",
        f"| Exactitude de la réponse majoritaire, N = 5 (avant abstention) | {right5}/{n} = {exact5} |",
        f"| Intervalle de Wilson à 95 % | {_percent(low)} – {_percent(high)} |",
        f"| τ réglé (décision 8) | {_fmt(tau, 2)} |",
        f"| Couverture à τ (part des questions à réponse) | {_percent(len(answered) / n)} |",
        f"| ECE à N = 5 (moyenne) | {_fmt(confidence.ece(pairs5), 3)} |",
        f"| Brier à N = 5 (moyenne) | {_fmt(confidence.brier(pairs5), 3)} |",
        f"| AURC à N = 5 | {_fmt(confidence.aurc(pairs5), 3)} |",
        f"| ECE à N = 3 (moyenne) | {_fmt(confidence.ece(pairs3), 3)} |",
        f"| Brier à N = 3 (moyenne) | {_fmt(confidence.brier(pairs3), 3)} |",
        f"| AURC à N = 3 | {_fmt(confidence.aurc(pairs3), 3)} |",
        f"| Latence N = 5 en série, médiane | {med} s |",
        f"| Latence N = 5 en série, 95e centile | {p95} s |",
        f"| Latence avec les attentes 429, médiane | {med_waits} s |",
        f"| Jetons d'invite par question (moyenne) | {_fmt(_mean([float(t) for t in prompt]), 0)} |",
        f"| Jetons de réponse par question (moyenne) | {_fmt(_mean([float(t) for t in output]), 0)} |",
        f"| Attentes 429 cumulées (hors latences) | {_fmt(waited)} s |",
        f"| Jetons d'invite cumulés | {sum(prompt)} |",
        f"| Jetons de réponse cumulés | {sum(output)} |",
        "| Coût réel (offre gratuite) | 0,00 |",
        f"| Coût au tarif payant | {_fmt(cost, 4)} {currency} |",
        *perf_note,
        "",
        *_confidence_table(pairs5, pairs3),
        "",
        (
            f"Prix au tarif payant : {price['source']}, consulté le {price['date']}."
            if price
            else "Modèle local : coût nul."
        ),
        "",
    ]


def _confidence_table(pairs5, pairs3) -> list[str]:
    """Accuracy by confidence value, at N = 5 and N = 3, on the majority answer (decision 8, point 5)."""
    acc5 = confidence.accuracy_by_confidence(pairs5)
    acc3 = confidence.accuracy_by_confidence(pairs3)

    def cell(acc: dict, value: float) -> str:
        if value not in acc:
            return "–"
        right, total = acc[value]
        return f"{right}/{total} ({_percent(right / total)})"

    rows = [
        f"| {_percent(value)} | {cell(acc5, value)} | {cell(acc3, value)} |"
        for value in sorted(set(acc5) | set(acc3))
    ]
    return [
        "Exactitude de la réponse majoritaire par valeur de confiance (décision 8) :",
        "",
        "| Confiance | Exactitude N = 5 | Exactitude N = 3 |",
        "|---|---|---|",
        *rows,
    ]


def _cp04_parallel_section(rows: list[dict]) -> list[str]:
    """N = 5 in parallel against in series for copilote-qwen7b (decision 6): the two medians."""
    serie = [
        _float(r["duree_serie_s"])
        for r in rows
        if r["config"] == "copilote-qwen7b"
        and r.get("mode") == "serie"
        and _float(r["duree_serie_s"]) is not None
    ]
    parallele = [
        _float(r["duree_parallele_s"])
        for r in rows
        if r["config"] == "copilote-qwen7b"
        and r.get("mode") == "parallele"
        and _float(r["duree_parallele_s"]) is not None
    ]
    if not parallele:
        return ["La mesure N = 5 en parallèle (`OLLAMA_NUM_PARALLEL`) n'a pas été faite."]
    return [
        "| Mode | Latence médiane N = 5 |",
        "|---|---|",
        f"| En série | {_fmt(median(serie)) if serie else '-'} s |",
        f"| En parallèle (`OLLAMA_NUM_PARALLEL`) | {_fmt(median(parallele))} s |",
    ]


def run_cp04_report(
    csv_path: Path, md_path: Path, *, campaign: str = CP04, journal: Path | None = None
) -> None:
    """Write ``cp04-confiance-dev.md`` from the confidence CSV (étape 3.2.4).

    A CSV of system B alone (lot 5 of CP-05) gives the report of B instead, at ``md_path``; the campaign of
    QR2 gives its own report, with the SEC-06 journal ``journal`` (decision 5 of its lot 1).
    """
    rows = _read_rows(csv_path) if csv_path.exists() else []
    serie = [row for row in rows if row.get("mode") == "serie"]
    present = [name for name in CP04_SYSTEMS if any(row["config"] == name for row in serie)]
    if rows and all(row["config"].startswith("fonctions-") for row in rows):
        _functions_report(rows, md_path)
        return
    if campaign == QR2:
        _qr2_report(serie, md_path, Path(journal or QR2_SEC06))
        return
    commit = jeu.git("rev-parse", "--short", "HEAD").strip()
    lines = [
        "# Confiance par cohérence d'exécution sur le développement (CP-04, CP-02, SEC-06)",
        "",
        "Jeu de développement (jeu de réglage), 17 questions de niveau 1. Produit par "
        "`eval/scripts/mesure_text2sql.py cp04`. Confiance = taille du groupe majoritaire / N (décision 8), "
        "N = 5 (graines 1 à 5, température 0,7). Chaque statistique dit si c'est une moyenne ou une médiane.",
        "",
        f"- Commit : `{commit}`",
        f"- Modèles : local `{systemes.REFERENCE_MODEL}` (digest `dae161e27b0e…`) ; "
        f"Mistral `{llm.MISTRAL.model}` ; Groq `{llm.GROQ.model}`.",
        "",
        "## Ce qui part chez chaque fournisseur (journal de SEC-06)",
        "",
        *_sec06_summary(systemes.SEC06_JOURNAL),
        "",
        "## Par système",
        "",
    ]
    for name in CP04_SYSTEMS:
        lines += _cp04_system_section(name, [row for row in serie if row["config"] == name])
    lines += [
        "## Coût et confidentialité (CP-07)",
        "",
        "Coût réel nul sur l'offre gratuite. Coût au tarif payant d'après la page de prix publique de chaque "
        "fournisseur (citée ci-dessus par système). Usage des requêtes selon les conditions :",
        "",
        *(
            f"- **{provider}** ({API_PRICES[provider]['input']}/{API_PRICES[provider]['output']} "
            f"{API_PRICES[provider]['currency']}/M jetons entrée-sortie, {API_PRICES[provider]['date']}) : "
            f"{API_PRICES[provider]['confidentialite']}"
            for provider in ("mistral", "groq")
        ),
        "",
        "Les envois ne portent que sur des données de démonstration et d'historique simulé (SEC-06).",
        "",
        "## N = 5 en parallèle contre en série (copilote-qwen7b, décision 6)",
        "",
        *_cp04_parallel_section(rows),
        "",
    ]
    if not present:
        lines += [
            "> Aucune campagne terminée : relancer `cp04` (Mistral peut être limité par son offre gratuite).",
            "",
        ]
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))


def _qr2_report(serie: list[dict], md_path: Path, journal: Path) -> None:
    """The report of the campaign of QR2 on the development set (lot 1, decision 5): τ, calibration."""
    questions = {row["question"]: row.get("a_reponse") == "True" for row in serie}
    lines = [
        "# Confiance par cohérence d'exécution sur le développement agrandi (QR2, lot 1)",
        "",
        f"Jeu de développement, jeu de réglage : {len(questions)} questions, dont "
        f"{sum(questions.values())} à réponse. Produit par `eval/scripts/mesure_text2sql.py cp04 "
        "--campagne qr2` (protocole QR2, lot 1, décision 5). Confiance = taille du groupe majoritaire / N "
        "(décision 8 de CP-04), N = 5 (graines 1 à 5, température 0,7) ; τ réglé par `tune_tau` avec les "
        "coûts de CP-04, inscrit dans `TAU`. Les valeurs de CP-04, réglées sur 17 questions, restent dans "
        "son rapport et son journal. Chaque statistique dit si c'est une moyenne ou une médiane.",
        "",
        f"- Commit : `{jeu.git('rev-parse', '--short', 'HEAD').strip()}`",
        f"- Modèles : local `{systemes.REFERENCE_MODEL}` ; Groq `{llm.GROQ.model}`.",
        "",
        "## Ce qui part chez chaque fournisseur (journal de SEC-06)",
        "",
        *_sec06_summary(journal),
        "",
        "## Par système",
        "",
    ]
    for name in QR2_SYSTEMS:
        lines += _cp04_system_section(name, [row for row in serie if row["config"] == name])
    groq = API_PRICES["groq"]
    lines += [
        "## Coût et confidentialité (CP-07)",
        "",
        f"Coût réel nul sur l'offre gratuite. Groq ({groq['input']}/{groq['output']} {groq['currency']}/M "
        f"jetons entrée-sortie, {groq['date']}) : {groq['confidentialite']} Les envois ne portent que sur "
        "des données de démonstration et d'historique simulé (SEC-06).",
        "",
    ]
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))


def _functions_report(rows: list[dict], md_path: Path) -> None:
    """The report of B on the development set (lot 5 of CP-05, decision 7), with its null draws by reason."""
    names = list(dict.fromkeys(row["config"] for row in rows))
    serie = [row for row in rows if row.get("mode") == "serie"]
    model = next((row.get("modele") for row in serie if row.get("modele")), "")
    draws = sum(int(row.get("n_tirages") or 0) for row in serie)
    reasons = Counter(
        item.partition(":")[2] for row in serie for item in (row.get("raisons") or "").split(";") if item
    )
    unreadable = reasons.get("illisible", 0)
    answerable = sum(row.get("a_reponse") == "True" for row in serie)
    lines = [
        "# Appel de fonctions (système B) : confiance sur le développement (CP-05, lot 5)",
        "",
        f"Jeu de développement, jeu de réglage : {len(serie)} questions, dont {answerable} à réponse. "
        "Produit par `eval/scripts/mesure_text2sql.py cp04 --systeme fonctions-qwen7b --md …`. "
        "Chaque tirage appelle une fonction du catalogue partagé ; un tirage nul (`aucune_fonction`, appel "
        "refusé, ancrage manqué, "
        "réponse illisible) ne rejoint aucun groupe. Confiance = taille du groupe majoritaire / N "
        "(décision 8 de CP-04), N = 5 (graines 1 à 5, température 0,7). Chaque statistique dit si c'est une "
        "moyenne ou une médiane.",
        "",
        f"- Commit : `{jeu.git('rev-parse', '--short', 'HEAD').strip()}`",
        f"- Modèle : `{model}`, local (conteneur Ollama), aucun envoi à une API.",
        "",
        "## Par système",
        "",
    ]
    for name in names:
        lines += _cp04_system_section(name, [row for row in serie if row["config"] == name])
    lines += [
        "## Tirages nuls par raison",
        "",
        "| Raison | Tirages |",
        "|---|---|",
        *(f"| {reason} | {count} |" for reason, count in sorted(reasons.items(), key=lambda item: -item[1])),
        "",
        f"Tirages illisibles : {unreadable} sur {draws} ({_percent(unreadable / draws) if draws else '-'}).",
        "",
    ]
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    commands = parser.add_subparsers(dest="commande", required=True)
    campaign = commands.add_parser(
        "campagne", help="mesure les modèles un par un et écrit le CSV au fil de l'eau"
    )
    campaign.add_argument("--host", default=llm.DEFAULT_HOST, help=f"défaut : {llm.DEFAULT_HOST}")
    campaign.add_argument(
        "--modele", default=None, help="limiter à un modèle (qwen7b, qwen3b, omnisql, arctic)"
    )
    campaign.add_argument("--garder", action="store_true", help="ne pas effacer le modèle après la mesure")
    campaign.add_argument("--sans-pull", action="store_true", help="modèle déjà présent : ne pas télécharger")
    commands.add_parser("rapport", help="écrit cp02-poste.md à partir du CSV")
    pipeline_cmd = commands.add_parser(
        "pipeline", help="mesure le pipeline et ses ablations sur le développement (lot 2)"
    )
    pipeline_cmd.add_argument("--host", default=llm.DEFAULT_HOST, help=f"défaut : {llm.DEFAULT_HOST}")
    pipeline_cmd.add_argument("--csv", type=Path, default=PIPELINE_CSV, help="fichier de travail résumable")
    rapport_pipeline = commands.add_parser(
        "pipeline-rapport", help="écrit cp02-pipeline-dev.md à partir du CSV du pipeline"
    )
    rapport_pipeline.add_argument("--csv", type=Path, default=PIPELINE_CSV, help="CSV de travail du pipeline")
    cp04 = commands.add_parser("cp04", help="mesure la confiance des copilotes sur le développement (lot 3)")
    cp04.add_argument("--host", default=llm.DEFAULT_HOST, help=f"défaut : {llm.DEFAULT_HOST}")
    cp04.add_argument(
        "--systeme",
        default=None,
        help="limiter à un système (copilote-qwen7b, copilote-mistral, copilote-groq, fonctions-qwen7b)",
    )
    cp04.add_argument("--csv", type=Path, help="fichier de travail résumable ; défaut selon le système")
    cp04.add_argument("--md", type=Path, help="rapport ; défaut selon le système")
    cp04.add_argument(
        "--parallele", action="store_true", help="mesure aussi N = 5 en parallèle pour copilote-qwen7b"
    )
    campaign_help = f"cp04 (défaut) ; qr2 : {QR2_CSV.name}, {QR2_MD.name} et {QR2_SEC06.name}"
    cp04.add_argument("--campagne", choices=(CP04, QR2), default=CP04, help=campaign_help)
    rapport_cp04 = commands.add_parser(
        "cp04-rapport", help="écrit cp04-confiance-dev.md à partir du CSV de la confiance"
    )
    rapport_cp04.add_argument("--csv", type=Path, help=f"CSV de la confiance ; défaut : {CP04_CSV.name}")
    rapport_cp04.add_argument("--md", type=Path, help=f"rapport ; défaut : {CP04_MD.name}")
    rapport_cp04.add_argument("--campagne", choices=(CP04, QR2), default=CP04, help=campaign_help)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    if args.commande == "campagne":
        run_campaign(args.host, args.modele, keep=args.garder, pull=not args.sans_pull)
    elif args.commande == "rapport":
        run_report(CSV_PATH, MD_PATH)
    elif args.commande == "pipeline":
        run_pipeline(args.host, args.csv, PIPELINE_MD)
    elif args.commande == "pipeline-rapport":
        run_pipeline_report(args.csv, PIPELINE_MD)
    elif args.commande == "cp04" and args.campagne == QR2:
        if args.parallele or (args.systeme and args.systeme not in QR2_SYSTEMS):
            raise SystemExit(f"la campagne de QR2 mesure {', '.join(QR2_SYSTEMS)} en série, rien d'autre")
        csv_path, md_path, journal = qr2_paths(args.csv, args.md)
        run_cp04(args.host, args.systeme, csv_path, md_path, parallel=False, campaign=QR2, journal=journal)
    elif args.commande == "cp04":
        csv_path, md_path = campaign_paths(args.systeme, args.csv, args.md)
        run_cp04(args.host, args.systeme, csv_path, md_path, parallel=args.parallele)
    elif args.campagne == QR2:
        csv_path, md_path, journal = qr2_paths(args.csv, args.md)
        run_cp04_report(csv_path, md_path, campaign=QR2, journal=journal)
    else:
        run_cp04_report(*campaign_paths(None, args.csv, args.md))


if __name__ == "__main__":
    main()
