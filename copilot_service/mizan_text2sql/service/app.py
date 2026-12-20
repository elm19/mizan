"""The FastAPI application of the copilot service (plan HITL-02-CP-06, decisions 6 to 12, DOC-02).

Launched by ``uv run uvicorn mizan_text2sql.service.app:app --port 8010``: one process, on ``127.0.0.1``
only, the default of uvicorn; in its container (``copilot_service/Dockerfile``), on ``0.0.0.0``, the port
being published on ``127.0.0.1`` only. Importing the module reads no configuration: the settings are read when
the application starts, and a missing token, an unknown engine, a malformed connection or a registry out of
reach stop it there. At its start, the service applies the migrations of its registry.

Routes: ``GET /health`` without a token; ``GET /v1/views``, ``GET /v1/context-questions``,
``GET /v1/moteurs``, ``POST /v1/ask``, ``POST /v1/records`` and ``POST /v1/feedback`` with
``Authorization: Bearer <MIZAN_COPILOT_TOKEN>``, compared in constant time.
``/docs`` and ``/openapi.json`` describe them. A question goes to the engine within its turn (one at a
time); a question pré-remplie runs at once in the sandbox, without a model. The rows come from the majority
draw, run under the companies of the user, converted for JSON; on an abstention, neither rows nor query. A
failure of the model or a quota reached gives a 503, any other error a generic 500: no message of an
exception reaches a response.

Engine and local model (plan CP-02/ODO-08): Odoo names those of its Settings with each question, and
``offer.py`` refuses (422) what the server does not allow or Ollama does not have, before the turn and
without a model nor a line. The engine of the couple is built at its first use and kept; the turn is the
same for all. What passes through no engine, a question pré-remplie, a reviewed query or a record, is answered
whatever both fields say; they only name the model that writes the sentence of the first two.

Follow-up questions (plan CP-01, lot 2, decisions 12 to 14): when the panel gives the last question understood
(``context.question_precedente``), the local model first writes the new one in full, within the same turn; the
engine answers this question, which the response gives (``question_comprise``) and the registry keeps. A
rewriting that fails leaves the question as typed, and the response says so (``avertissement``).

Reviewed queries (plan HITL-04, decision 5): a question of ``corrections.jsonl`` of usage ``exemple``, the
same but for its case, accents, spaces, simple plurals and final punctuation, gets its reviewed query, run
under the companies of the user, without the model nor its turn; a follow-up question, once rewritten. The
engine of the response is then ``requete-relue``. A reviewed query that fails leaves the question to the
engine, and the journal of the service names its correction.

Records of Odoo (plan CP-08): « commande P00012 » is recognised by a fixed rule (``records.py``), before
anything else. ``/v1/ask`` then says so to Odoo (``fiche_demandee``), without the engine, a turn nor a line in
the registry: the answer is that of ``POST /v1/records``, which Odoo asks at once with a key of the user, able
to read only, in the header ``X-Mizan-Odoo-Key``. The record is read by JSON-2 with the rights of this user. A
refusal of Odoo is an answer; a failure is a 502, with a short message. The key is in no log, no error and no
line.

Answers in natural language (``narration.py``): the model that the question chose writes the answer from the rows
(``reponse``), a question pré-remplie included; a failure leaves it empty, and the rows stay the answer. ``/v1/explain``
writes the explanation of a forecasting model or of an agent from the facts that Odoo sends. Neither the sentence
nor the facts go to the registry.

Registry (decision 12, HITL-02): each question of ``/v1/ask`` that passes the validation writes one line of
``query_log``, answer, abstention, question pré-remplie or error (its class only), never a row of the result;
its ``answer_id`` is the identifier of the line. No answer without a trace: if the line cannot be written,
the service answers 503 and gives no answer. ``/v1/feedback`` writes a report to review, after the analysis of
its corrected query by the sandbox, never run (422 if it breaks a rule, 404 for an unknown answer).
"""

import contextlib
import datetime as dt
import hmac
import logging
import math
import os
import re
import subprocess
import time
import uuid
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from importlib.metadata import version as package_version
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from mizan_text2sql import config, corrections, llm, prompts, rewriting, sandbox, systems
from mizan_text2sql.service import charts, context, engines, narration, odoo, offer, records, registry
from mizan_text2sql.service.schemas import (
    MAX_ID,
    AskRequest,
    AskResponse,
    ChartSuggestion,
    ContextQuestion,
    EnginesResponse,
    ExplainRequest,
    ExplainResponse,
    FeedbackRequest,
    FeedbackResponse,
    Health,
    InstalledModel,
    OfferedEngine,
    RecordCard,
    RecordCell,
    RecordsRequest,
    RecordsResponse,
    RequestedRecord,
    ViewColumn,
    ViewSchema,
)
from mizan_text2sql.service.settings import Settings, load_settings

logger = logging.getLogger(__name__)

VERSION = package_version("mizan-text2sql")
UNAVAILABLE = "Le copilote est indisponible pour l'instant : réessayer plus tard."
BUSY = "Le copilote répond à une autre question : réessayer dans quelques instants."
INTERNAL = "Erreur interne du copilote."
UNAUTHORIZED = "Jeton absent ou invalide."
NO_TRACE = (
    "Le registre du copilote est injoignable : aucune réponse n'est rendue sans trace, réessayer plus tard."
)
UNKNOWN_ANSWER = "Réponse inconnue du registre."
# The models that write the SQL when that of ``copilote-api`` is at its limit: not the best writer of sentences first,
# whose requests each answer needs.
BACKUP_MODELS = tuple(reversed(narration.API_WRITERS))
NO_KEY = "Clé de lecture absente ou mal formée (en-tête X-Mizan-Odoo-Key)."
RECORD_REQUESTED = (
    "Cette question demande une fiche d'Odoo : mettre à jour le module Mizan Copilote d'Odoo pour l'afficher."
)
KEY = re.compile(r"(ro_)?[0-9a-f]{40}(_oak)?")  # as Odoo writes its keys; the affixes since December 2026
REVIEWED = "requete-relue"  # the engine of a reviewed query, which the panel reads
NOT_REWRITTEN = (
    "La question précédente n'a pas pu être reprise (réécriture : {reason}) : la question est traitée telle "
    "quelle."
)


def code_commit() -> str:
    """The short hash of HEAD, with « (modifié) » when the code of the service differs.

    Without git, as in a container, the version given to the image (``MIZAN_CODE_COMMIT``, set by the
    Dockerfile from its argument ``CODE_COMMIT``, REP-02); else « inconnue ».
    """

    def git(*arguments: str) -> str:
        return subprocess.run(
            ["git", *arguments], cwd=systems.ROOT, capture_output=True, text=True, check=True, timeout=10
        ).stdout

    try:
        commit = git("rev-parse", "--short", "HEAD").strip()
        files = ("copilot_service", "eval/text2sql/dev.jsonl", "eval/text2sql/corrections.jsonl")
        modified = git("status", "--porcelain", "--", *files).strip()
    except (OSError, subprocess.SubprocessError):  # no git, as in a container
        return os.environ.get("MIZAN_CODE_COMMIT") or "inconnue"
    return f"{commit} (modifié)" if modified else commit


@dataclass
class Service:
    """What the application serves: its settings, its engines, the sandbox and the descriptions of the views.

    Attributes:
        settings: The settings read at the start.
        engine: The engine of the questions that name none (an ``engines.Engine``): ``name``, ``model``,
            ``answer(question, companies)``.
        run: ``run(sql, companies)``, the sandbox of the views on the base of the service.
        registry: The registry of the answers (``registry.Registry``): ``log_query``, ``add_correction``,
            ``ping``.
        rewriter: The rewriting of a follow-up question (``rewriting.Rewriter``), by the local model whatever
            the engine: ``rewrite(question, previous)``; ``with_model(model)``, by another local model.
        descriptions: The descriptions of the views, read from the migrations.
        code_commit: The version of the code.
        turn: One question at a time on the engine, refused after ``settings.queue_timeout`` seconds.
        reviewed: The reviewed queries (``corrections.served``), by ``corrections.question_key``.
        transport: How a request reaches Odoo, for its records (``odoo.Transport``).
        kept: The engines that the questions name (``engines.Kept``), built at their first use.
        choices: What a question may name (``offer.Offer``).
        narrator: Who writes the answers in natural language (``narration.Narrator``); None writes none.
    """

    settings: Settings
    engine: Any
    run: Callable[[str, Sequence[int]], sandbox.Result]
    registry: Any
    rewriter: Any
    descriptions: dict[str, prompts.ViewDescription] = field(default_factory=prompts.view_descriptions)
    code_commit: str = field(default_factory=code_commit)
    turn: engines.Turn | None = None
    reviewed: dict[str, corrections.Correction] = field(default_factory=dict)
    transport: odoo.Transport = odoo.urllib_transport
    kept: engines.Kept | None = None
    choices: offer.Offer | None = None
    narrator: narration.Narrator | None = None

    def __post_init__(self) -> None:
        if self.turn is None:
            self.turn = engines.Turn(self.settings.queue_timeout)

    def reachable(self) -> bool:
        """Whether the base answers a query of the sandbox, as ``mizan_copilot``."""
        try:
            self.run("select 1", [1])
        except Exception:  # an outage, a refused login, a timeout: the base is not reachable
            return False
        return True

    def choose(self, engine: str | None, model: str | None) -> tuple[Any, Any]:
        """The engine and the rewriting of a question, by the engine and the local model it names, or None.

        A question that names neither gets those of the start, without a call to Ollama: as before the choice.

        Raises:
            offer.InvalidChoice: if the service refuses them.
        """
        if engine is None and model is None:
            return self.engine, self.rewriter
        engine, model = self.choices.check(engine, model, self.settings.engine)
        return self.kept.get(engine, model), self.rewriter.with_model(model)

    def tell(self, body: AskRequest, question: str, response: AskResponse) -> str | None:
        """The answer to ``question`` in natural language, from the rows of ``response``, or None.

        None without a narrator, without rows to tell of (an abstention), or if the model fails or is refused: the
        rows are the answer, the sentence only says them.
        """
        if self.narrator is None or response.abstained:
            return None
        try:
            # checked again: a reviewed query and a question pré-remplie read neither the engine nor the local model
            engine, model = self.choices.check(body.moteur, body.modele_local, self.settings.engine)
            # the turn keeps the local model for one question at a time; an API does not need it
            api = engine in engines.API_ENGINES
            with contextlib.nullcontext() if api else self.turn.hold():
                return self.narrator.answer(
                    question,
                    response.sql,
                    response.columns,
                    response.rows,
                    response.truncated,
                    engine=engine,
                    local_model=model,
                ).text
        except (offer.InvalidChoice, engines.Busy, llm.LlmError) as error:
            logger.warning("réponse non rédigée : %s", type(error).__name__)
            return None

    def reviewed_answer(self, question: str, companies: Sequence[int]) -> engines.Answer | None:
        """The answer of the reviewed query of ``question``, run under ``companies``, or None.

        None, for the engine to answer, if no correction has this question or if its query fails: a view
        renamed, the base out of reach.
        """
        found = self.reviewed.get(corrections.question_key(question))
        if found is None:
            return None
        try:
            result = self.run(found.question.sql, companies)
        except (sandbox.Refused, psycopg.Error) as error:  # its message may quote a value: its class only
            logger.warning(
                "requête relue %s en échec (%s) : le moteur répond", found.question.id, type(error).__name__
            )
            return None
        return engines.Answer(result, None, 1.0, None)


def build_service(settings: Settings | None = None) -> Service:
    """The service of ``settings``, read from the environment and ``.env`` when None; its registry migrated.

    Raises:
        config.ConfigError: if the settings are missing or wrong, or name no registry; never quoting a secret;
            or if ``corrections.jsonl`` cannot be read.
        registry.RegistryError: if the registry cannot be reached or migrated: no answer without a trace.
    """
    settings = settings if settings is not None else load_settings()
    if settings.registry_dsn is None:
        raise config.ConfigError(
            "aucun registre configuré : le service ne répond pas sans trace (MIZAN_REGISTRY_*)"
        )
    try:
        reviewed = corrections.load_corrections()  # before the registry: a wrong file migrates nothing
    except corrections.InvalidCorrection as error:
        raise config.ConfigError(str(error)) from None
    answers = registry.Registry(settings.registry_dsn)
    applied = answers.migrate()
    logger.info("registre à jour, %d migration(s) appliquée(s)", len(applied))
    run = engines.Sandbox(settings.dsn)
    api_client, writer_clients = None, {}
    if settings.mode == "api":  # S3: the keys alternate on a 429, then a 503 (decision 11)
        journal = llm.Journal(settings.sec06_journal)

        def by_api() -> llm.ApiClient:
            if settings.api_wait:  # a short 429 is waited out (MIZAN_COPILOT_API_WAIT)
                return engines.PatientApiClient(
                    llm.GROQ, max_wait=settings.api_wait, mode=settings.mode, journal=journal
                )
            return llm.ApiClient(llm.GROQ, mode=settings.mode, journal=journal)

        api_client = by_api()
        writer_clients = {model: by_api() for model in narration.API_WRITERS}
    local_client = llm.Client(settings.ollama_host)
    lexicons = engines.Lexicons(run)  # the same articles whatever the engine, read within the turn
    examples = corrections.with_examples(systems.dev_examples(), reviewed)

    def build(name: str, local_model: str) -> engines.Engine:
        return engines.build_engine(
            name,
            run=run,
            local_client=local_client,
            api_client=api_client,
            lexicons=lexicons,
            examples=examples,
            local_model=local_model,
            backup_clients={model: writer_clients[model] for model in BACKUP_MODELS if model in writer_clients},
        )

    kept = engines.Kept(build)
    return Service(
        settings,
        kept.get(settings.engine, systems.REFERENCE_MODEL),
        run,
        answers,
        rewriting.Rewriter(llm.Client(settings.ollama_host, timeout=rewriting.TIMEOUT)),
        reviewed=corrections.served(reviewed),
        kept=kept,
        choices=offer.Offer(settings.mode, llm.Client(settings.ollama_host, timeout=offer.OLLAMA_TIMEOUT)),
        narrator=narration.Narrator(local_client, api_client, writer_clients),
    )


def json_value(value: object) -> object:
    """A value of a row for JSON: a ``Decimal`` as a number, a date as ISO 8601, any other type as a text.

    A number that JSON cannot write as a number becomes a text: ``NaN``, an infinity, or a ``Decimal`` beyond
    the range of a float (``1E+400``), which would otherwise become an infinity, then ``null``.
    """
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Decimal):
        number = float(value) if value.is_finite() else math.inf
        return number if math.isfinite(number) else str(value)
    if isinstance(value, dt.date | dt.time):  # a datetime is a date
        return value.isoformat()
    return str(value)


def _response(
    result: sandbox.Result | None,
    *,
    answer_id: uuid.UUID,
    confidence: float,
    message: str | None,
    engine: str,
    model: str | None,
    start: float,
    understood: rewriting.Understood | None,
    requested: records.Requested | None = None,
    draws: int | None = None,
) -> AskResponse:
    """The answer: the query executed, its rows and the chart, or none of them on an abstention."""
    sql, columns, rows, truncated, chart = None, [], [], False, None
    if result is not None:
        suggested = charts.suggest(result.columns, result.rows)
        if suggested is not None:
            chart = ChartSuggestion(type=suggested.type, x=suggested.x, y=list(suggested.y))
        sql, columns, truncated = result.sql, list(result.columns), result.truncated
        rows = [[json_value(value) for value in row] for row in result.rows]
    failure = understood.failure if understood is not None else None
    return AskResponse(
        answer_id=str(answer_id),
        sql=sql,
        columns=columns,
        rows=rows,
        truncated=truncated,
        chart=chart,
        confidence=confidence,
        essais=draws,
        abstained=result is None,
        message=message,
        latency_s=round(time.perf_counter() - start, 3),
        engine=engine,
        model=model,
        modele_evalue=engines.evaluated(engine, model),
        question_comprise=understood.question if understood is not None else None,
        avertissement=NOT_REWRITTEN.format(reason=failure) if failure is not None else None,
        fiche_demandee=None
        if requested is None
        else RequestedRecord(type=requested.kind, reference=requested.reference),
    )


def _record_card(record: records.Record) -> RecordCard:
    """``record`` as the API gives it."""

    def cells(found: Sequence[records.Cell]) -> list[RecordCell]:
        return [
            RecordCell(
                nom=cell.name, libelle=cell.label, type=cell.kind, valeur=cell.value, devise=cell.currency
            )
            for cell in found
        ]

    return RecordCard(
        modele=record.model,
        id=record.id,
        titre=record.title,
        champs=cells(record.cells),
        lignes=[cells(line) for line in record.lines],
        lignes_tronquees=record.truncated,
    )


def _http_error(error: Exception) -> HTTPException:
    """The answer to an error: a 503, a 502 or a generic 500, without detail (decision 11)."""
    if isinstance(error, engines.Busy):
        return HTTPException(503, BUSY, headers={"Retry-After": str(error.retry_after)})
    if isinstance(error, llm.RateLimited):  # every key waits: the delay left, never the provider
        return HTTPException(
            503, UNAVAILABLE, headers={"Retry-After": str(max(1, math.ceil(error.retry_after)))}
        )
    if isinstance(error, llm.LlmUnavailable | engines.Unavailable):
        return HTTPException(503, UNAVAILABLE)
    if isinstance(error, odoo.OdooError):  # its messages are ours, and quote nothing (plan CP-08)
        logger.warning("fiche non lue : %s", type(error).__name__)
        return HTTPException(502, str(error))
    # its message may name a provider or quote a value: only its class is logged
    logger.error("erreur interne du copilote : %s", type(error).__name__)
    return HTTPException(500, INTERNAL)


def _record(service: Service, entry: registry.QueryEntry) -> None:
    """Write ``entry`` in the registry, or answer 503: no answer without a trace (decision 12)."""
    try:
        service.registry.log_query(entry)
    except registry.RegistryError as error:
        logger.error("réponse non rendue, faute de trace : %s", error)
        raise HTTPException(503, NO_TRACE) from None


def _answered(
    service: Service,
    call: Callable[[], Any],
    entry: Callable[..., registry.QueryEntry],
    start: float,
) -> Any:
    """The value of ``call``; on an error, its line in the registry (its class only), then its answer."""
    try:
        return call()
    except Exception as error:
        failure = _http_error(error)
        latency = round(time.perf_counter() - start, 3)
        _record(
            service,
            entry(
                views=[],
                sql=None,
                majority_sql=None,
                confidence=None,
                abstained=None,
                row_count=None,
                latency_s=latency,
                error=type(error).__name__,
            ),
        )
        raise failure from None


_bearer = HTTPBearer(auto_error=False, description="Le jeton partagé MIZAN_COPILOT_TOKEN")
_reading_key = APIKeyHeader(
    name="X-Mizan-Odoo-Key",
    scheme_name="Clé de lecture",
    auto_error=False,
    description="La clé de l'utilisateur, faite par Odoo pour une seule fiche : lecture seule, deux minutes",
)


def _require_token(
    request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> None:
    """Refuse a request without the token of the service, compared in constant time (decision 10)."""
    expected = request.app.state.service.settings.token.encode("utf-8")
    given = credentials.credentials.encode("utf-8") if credentials is not None else b""
    if credentials is None or not hmac.compare_digest(given, expected):
        raise HTTPException(401, UNAUTHORIZED, headers={"WWW-Authenticate": "Bearer"})


def create_app(factory: Callable[[], Service] = build_service) -> FastAPI:
    """The application; ``factory`` builds its service when it starts (by default, from the configuration)."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.service = factory()
        yield

    app = FastAPI(
        title="Copilote Text-to-SQL de Mizan",
        description=(
            "Service du copilote Text-to-SQL : il répond aux questions des acheteurs sur les vues "
            "mizan_analytics d'Odoo, avec le système retenu par l'étude QR2, une confiance et une abstention "
            "(CP-04), la requête exécutée et un graphique suggéré (CP-03), et des questions pré-remplies "
            "(CP-06). Il lit aussi une fiche d'Odoo par JSON-2, avec les droits de l'utilisateur (CP-08). "
            "Toutes les routes /v1 demandent le jeton partagé."
        ),
        version=VERSION,
        lifespan=lifespan,
    )
    router = APIRouter(prefix="/v1", dependencies=[Depends(_require_token)])

    @app.get(
        "/health",
        response_model=Health,
        summary="État du service",
        description="Statut, moteur, modèle, mode, base et version du code ; la base joignable sous le rôle "
        "mizan_copilot, et le registre des réponses joignable. Sans jeton, et sans aucune donnée de l'ERP.",
    )
    def health(request: Request) -> Health:
        service: Service = request.app.state.service
        reachable = service.reachable()
        registry_reachable = service.registry.ping()
        return Health(
            status="ok" if reachable and registry_reachable else "degrade",
            engine=service.engine.name,
            model=service.engine.model,
            mode=service.settings.mode,
            database=service.settings.database,
            code_commit=service.code_commit,
            version=VERSION,
            database_reachable=reachable,
            registry_reachable=registry_reachable,
        )

    @router.get(
        "/views",
        response_model=list[ViewSchema],
        summary="Les vues et leurs colonnes",
        description="Les six vues de mizan_analytics que lit le copilote, et chaque colonne décrite.",
    )
    def views(request: Request) -> list[ViewSchema]:
        descriptions = request.app.state.service.descriptions
        return [
            ViewSchema(
                name=view,
                description=described.comment,
                columns=[ViewColumn(name=name, description=text) for name, text in described.columns.items()],
            )
            for view, described in descriptions.items()
        ]

    @router.get(
        "/context-questions",
        response_model=list[ContextQuestion],
        summary="Les questions pré-remplies d'un contexte",
        description="Les questions pré-remplies de CP-06 pour un article et un fournisseur : cinq avec les "
        "deux, sans la fiabilité du fournisseur si aucun fournisseur n'est donné.",
    )
    def context_questions(
        product_id: Annotated[
            int | None, Query(gt=0, le=MAX_ID, description="Identifiant de l'article")
        ] = None,
        supplier_id: Annotated[
            int | None, Query(gt=0, le=MAX_ID, description="Identifiant du fournisseur")
        ] = None,
    ) -> list[ContextQuestion]:
        return [
            ContextQuestion(preset_id=preset.id, question=preset.question)
            for preset in context.questions(product_id, supplier_id)
        ]

    @router.get(
        "/moteurs",
        response_model=EnginesResponse,
        summary="Les moteurs et les modèles au choix",
        description="Les cinq moteurs, et les modèles installés dans Ollama, pour les Réglages d'Odoo "
        "(CP-02, ODO-08) ; aucun modèle n'est appelé. Un moteur par API n'est disponible que si le serveur "
        "est en mode api. Ollama injoignable : la liste des modèles est vide et raison dit pourquoi. Avec "
        "moteur et modele_local, refus dit ce que /v1/ask répondrait à ce choix.",
    )
    def offered(
        request: Request,
        moteur: Annotated[str | None, Query(description="Le moteur à vérifier")] = None,
        modele_local: Annotated[str | None, Query(description="Le modèle local à vérifier")] = None,
    ) -> EnginesResponse:
        service: Service = request.app.state.service
        installed = service.choices.installed()
        reasons = {name: service.choices.unavailable(name) for name in engines.ENGINES}
        default = service.settings.engine
        return EnginesResponse(
            moteurs=[
                OfferedEngine(
                    nom=name,
                    libelle=offer.LABELS[name],
                    api=name in engines.API_ENGINES,
                    disponible=reason is None,
                    raison=reason,
                )
                for name, reason in reasons.items()
            ],
            mode=service.settings.mode,
            moteur_par_defaut=default,
            modele_de_reference=systems.REFERENCE_MODEL,
            modeles_installes=[
                InstalledModel(nom=name, outils=None if abilities is None else "tools" in abilities)
                for name, abilities in installed.models.items()
            ],
            raison=None if installed.reachable else offer.OLLAMA_OUT,
            refus=service.choices.refusal(
                default if moteur is None else moteur,
                systems.REFERENCE_MODEL if modele_local is None else modele_local,
                installed,
            ),
        )

    @router.post(
        "/ask",
        response_model=AskResponse,
        summary="Poser une question",
        description="Une question en langage naturel, ou une question pré-remplie par son identifiant et son "
        "contexte. La réponse donne la requête exécutée et ses lignes, sous les sociétés de l'utilisateur, "
        "la confiance et le graphique suggéré ; sur une abstention, ni requête ni lignes, et le message. Une "
        "question attend son tour au plus MIZAN_COPILOT_QUEUE_TIMEOUT secondes, puis reçoit un 503 avec "
        "Retry-After ; une panne du modèle ou un quota épuisé donne aussi un 503. Avec question_precedente, "
        "une question de suite est d'abord réécrite en question complète par le modèle local : la réponse "
        "porte sur question_comprise. Une question dont un relecteur a validé la requête (HITL-04) reçoit "
        "cette requête, sans modèle ni attente : engine vaut requete-relue. Une demande de fiche, comme "
        "« commande P00012 », n'est pas traitée ici : fiche_demandee la nomme, pour /v1/records (CP-08), et "
        "rien n'est écrit au registre. moteur et modele_local choisissent le moteur et le modèle d'Ollama, "
        "parmi ceux de /v1/moteurs (422 sinon, sans appel au modèle) ; ni τ, ni le nombre d'essais, ni la "
        "température ne se demandent. Toute autre réponse est écrite au "
        "registre (HITL-02), sans aucune ligne du résultat ; si elle ne peut l'être, 503 et aucune réponse.",
        responses={
            503: {"description": "Copilote occupé ou indisponible, ou registre injoignable"},
            422: {"description": "Invalide, ou moteur ou modèle local que le service refuse"},
        },
    )
    def ask(body: AskRequest, request: Request) -> AskResponse:
        service: Service = request.app.state.service
        start = time.perf_counter()
        answer_id = uuid.uuid4()
        if body.question is not None and (requested := records.recognise(body.question)):
            return _response(  # no line in the registry: the answer is that of /v1/records
                None,
                answer_id=answer_id,
                confidence=0.0,
                message=RECORD_REQUESTED,
                engine=records.ENGINE,
                model=None,
                start=start,
                understood=None,
                requested=requested,
            )
        previous = body.context.question_precedente
        understood: rewriting.Understood | None = None  # until the question has its turn
        if body.preset_id is not None:
            try:
                preset = context.preset(body.preset_id)
                sql = context.preset_sql(
                    body.preset_id, product_id=body.context.product_id, supplier_id=body.context.supplier_id
                )
            except context.InvalidContext as error:
                raise HTTPException(422, str(error)) from None
            question, engine, model = preset.question, context.ENGINE, None
        else:
            question, engine, model = body.question, service.engine.name, service.engine.model

        def entry(**answered) -> registry.QueryEntry:
            return registry.QueryEntry(
                id=answer_id,
                user_login=body.user_login,
                company_ids=list(body.company_ids),
                question=question,
                preset_id=body.preset_id,
                proposal_id=body.context.proposal_id,
                engine=engine,
                model=model,
                code_commit=service.code_commit,
                previous_question=previous,
                understood_question=understood.question if understood is not None else None,
                **answered,
            )

        if body.preset_id is not None:
            result = _answered(service, lambda: service.run(sql, body.company_ids), entry, start)
            found = engines.Answer(result, None, context.CONFIDENCE, None)
        else:

            def reviewed(asked: rewriting.Understood) -> engines.Answer | None:
                """The answer of a reviewed query, which is then that of the registry and the response."""
                nonlocal understood, engine, model
                found = service.reviewed_answer(asked.question, body.company_ids)
                if found is not None:
                    understood, engine, model = asked, REVIEWED, None
                return found

            def answer() -> engines.Answer:
                nonlocal understood
                with service.turn.hold():  # the rewriting and the answer, within one turn (decision 13)
                    understood = rewriting.Understood(body.question)
                    if previous is not None:
                        understood = rewriter.rewrite(body.question, previous)
                        if found := reviewed(understood):
                            return found
                    return chosen.answer(understood.question, body.company_ids)

            found = None
            if previous is None:  # without the model: nothing to wait for, and no choice to check
                asked = rewriting.Understood(body.question)
                found = _answered(service, lambda: reviewed(asked), entry, start)
            if found is None:
                try:
                    chosen, rewriter = service.choose(body.moteur, body.modele_local)
                except offer.InvalidChoice as refused:
                    raise HTTPException(422, str(refused)) from None
                engine, model = chosen.name, chosen.model
                found = _answered(service, answer, entry, start)
                model = found.model or model  # a backup may have answered
        response = _response(
            found.result,
            answer_id=answer_id,
            confidence=found.confidence,
            message=found.message,
            engine=engine,
            model=model,
            start=start,
            understood=understood,
            draws=found.draws,
        )
        response.reponse = service.tell(body, question if understood is None else understood.question, response)
        response.latency_s = round(time.perf_counter() - start, 3)
        _record(
            service,
            entry(
                views=registry.views_of(response.sql or found.majority_sql),
                sql=response.sql,
                majority_sql=found.majority_sql,
                confidence=found.confidence,
                abstained=found.abstained,
                row_count=len(response.rows),
                latency_s=response.latency_s,
                error=None,
            ),
        )
        return response

    @router.post(
        "/explain",
        response_model=ExplainResponse,
        summary="Expliquer un modèle ou un agent",
        description="Une question sur un modèle de prévision ou un agent d'approvisionnement d'Odoo, et les faits "
        "qu'Odoo a enregistrés à son sujet. Le modèle de langage n'écrit que d'après ces faits, dans la langue de la "
        "question. Le registre garde le sujet et la question, jamais les faits ni l'explication.",
        responses={
            503: {"description": "Copilote occupé ou indisponible, ou registre injoignable"},
            422: {"description": "Invalide, ou moteur ou modèle local que le service refuse"},
        },
    )
    def explain(body: ExplainRequest, request: Request) -> ExplainResponse:
        service: Service = request.app.state.service
        start = time.perf_counter()
        answer_id = uuid.uuid4()
        try:
            engine, local_model = service.choices.check(body.moteur, body.modele_local, service.settings.engine)
        except offer.InvalidChoice as refused:
            raise HTTPException(422, str(refused)) from None
        model = service.narrator.model(engine, local_model)

        def entry(**answered) -> registry.QueryEntry:
            return registry.QueryEntry(
                id=answer_id,
                user_login=body.user_login,
                company_ids=list(body.company_ids),
                question=f"[{body.sujet}] {body.question}",
                preset_id=None,
                proposal_id=None,
                engine=narration.EXPLAINER,
                model=model,
                code_commit=service.code_commit,
                **answered,
            )

        def write() -> str:
            nonlocal model
            with service.turn.hold():
                told = service.narrator.explain(
                    body.question, body.sujet, body.faits, engine=engine, local_model=local_model
                )
            model = told.model
            return told.text

        text = _answered(service, write, entry, start)
        latency = round(time.perf_counter() - start, 3)
        _record(
            service,
            entry(
                views=[],
                sql=None,
                majority_sql=None,
                confidence=1.0,  # no draws: as for a record
                abstained=False,
                row_count=0,
                latency_s=latency,
                error=None,
            ),
        )
        return ExplainResponse(
            answer_id=str(answer_id), reponse=text, engine=narration.EXPLAINER, model=model, latency_s=latency
        )

    @router.post(
        "/records",
        response_model=RecordsResponse,
        summary="Lire une fiche d'Odoo",
        description="Une fiche d'Odoo reconnue par /v1/ask (CP-08), lue par JSON-2 avec la clé de "
        "l'utilisateur : Odoo applique ses droits. Seuls search_read et fields_get sont appelés. Une fiche "
        "absente, ou que l'utilisateur n'a pas le droit de lire, donne un message sans fiche ; "
        "une panne d'Odoo donne un 502. La réponse est écrite au registre (HITL-02), sans le contenu de la "
        "fiche ; si elle ne peut l'être, 503 et aucune réponse.",
        responses={
            422: {"description": "Invalide, ou clé de lecture absente ou mal formée"},
            502: {"description": "Odoo injoignable, trop lent, ou clé refusée"},
            503: {"description": "Registre injoignable"},
        },
    )
    def read_records(
        body: RecordsRequest, request: Request, key: Annotated[str | None, Depends(_reading_key)]
    ) -> RecordsResponse:
        service: Service = request.app.state.service
        start = time.perf_counter()
        answer_id = uuid.uuid4()
        if key is None or KEY.fullmatch(key) is None:  # checked here: FastAPI would quote it in its 422
            raise HTTPException(422, NO_KEY)
        client = odoo.OdooClient(
            service.settings.odoo_url,
            service.settings.database,
            key,
            context={"allowed_company_ids": list(body.company_ids), "lang": body.lang},
            transport=service.transport,
        )

        def entry(**answered) -> registry.QueryEntry:
            return registry.QueryEntry(
                id=answer_id,
                user_login=body.user_login,
                company_ids=list(body.company_ids),
                question=body.question,
                preset_id=None,
                proposal_id=body.proposal_id,
                engine=records.ENGINE,
                model=None,
                code_commit=service.code_commit,
                **answered,
            )

        requested = records.Requested(body.type, body.reference)
        found = _answered(service, lambda: records.read(client, requested), entry, start)
        response = RecordsResponse(
            answer_id=str(answer_id),
            fiches=[_record_card(record) for record in found.records],
            message=found.message,
            appel=found.call,
            latency_s=round(time.perf_counter() - start, 3),
            engine=records.ENGINE,
        )
        _record(
            service,
            entry(
                views=[],
                sql=None,
                majority_sql=None,
                confidence=1.0,
                abstained=False,
                row_count=len(found.records),  # their number, never what they hold
                latency_s=response.latency_s,
                error=None,
                odoo_call=found.call,
            ),
        )
        return response

    @router.post(
        "/feedback",
        response_model=FeedbackResponse,
        status_code=201,
        summary="Signaler une réponse",
        description="Le signalement d'une réponse par son answer_id (HITL-02) : son verdict, et la requête "
        "correcte si l'utilisateur la donne. La requête corrigée est analysée par le bac à sable, jamais "
        "exécutée : si elle enfreint une règle, 422 et rien n'est écrit. Le signalement est écrit au "
        "registre, au statut a_relire.",
        responses={
            404: {"description": "Réponse inconnue du registre"},
            422: {"description": "Invalide, ou requête corrigée refusée par le bac à sable"},
            503: {"description": "Registre injoignable"},
        },
    )
    def feedback(body: FeedbackRequest, request: Request) -> FeedbackResponse:
        service: Service = request.app.state.service
        if body.corrected_sql is not None:
            try:
                sandbox.analyse(body.corrected_sql)  # the rules of the sandbox, without running it
            except sandbox.Refused as refused:  # it quotes the query of the user, never a value of the ERP
                raise HTTPException(422, f"requête corrigée refusée par le bac à sable : {refused}") from None
        try:
            correction_id = service.registry.add_correction(
                body.answer_id,
                user_login=body.user_login,
                verdict=body.verdict,
                corrected_sql=body.corrected_sql,
                comment=body.comment,
            )
        except registry.RegistryError as error:
            logger.error("signalement non écrit : %s", error)
            raise HTTPException(503, NO_TRACE) from None
        if correction_id is None:
            raise HTTPException(404, UNKNOWN_ANSWER)
        return FeedbackResponse(correction_id=correction_id, review_status="a_relire")

    app.include_router(router)
    return app


app = create_app()
