"""API of the copilot service (plan HITL-02-CP-06, lot 2, decisions 6 to 11, DOC-02).

Without a base and without a model: a fake engine stands for B, C or D, a fake sandbox runs the questions
pré-remplies and the probe of ``/health``. Each client goes through the lifespan of the application, as
uvicorn does. The token is made up; it must never come back in a response.
"""

import json
import math
import threading
import time
import types
import uuid
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from fastapi.testclient import TestClient
from mizan_text2sql import confidence, config, corrections, llm, rewriting, sandbox, systems
from mizan_text2sql.evaluation import Question
from mizan_text2sql.service import app as service_app
from mizan_text2sql.service import context, engines, offer, registry
from mizan_text2sql.service.schemas import AskResponse
from mizan_text2sql.service.settings import Settings

TOKEN = "jeton-de-test-5d1e8b20aa"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
DSN = "host=127.0.0.1 port=5433 dbname=mizan20 user=mizan_copilot password=pw-de-test"
QUESTION = "Quel est le stock en main de la chaise de bureau FURN_7777 ?"
ASK = {"question": QUESTION, "user_login": "acheteur", "company_ids": [1, 3]}
RESULT = sandbox.Result(
    ["semaine", "quantite"],
    [(date(2026, 10, 5), Decimal("3")), (date(2026, 10, 12), Decimal("4.5"))],
    'SELECT "semaine" /* régénérée */',
    0.01,
    False,
)
ANSWER = engines.Answer(result=RESULT, majority_sql="select semaine", confidence=0.8, message=None, draws=5)
FEEDBACK_ID = uuid.UUID("0b8f6a52-6d1e-4d3a-9a7c-2c4e1f5b9d10")
FEEDBACK = {"answer_id": str(FEEDBACK_ID), "user_login": "acheteur", "verdict": "erronee"}


class Engine:
    """A fake engine: the answer, or the error, it is given; it keeps each question asked."""

    name = "fonctions-qwen7b"
    model = "qwen2.5-coder:7b-instruct-q4_K_M"

    def __init__(self, answer: engines.Answer = ANSWER, error: Exception | None = None) -> None:
        self.answer_value = answer
        self.error = error
        self.asked: list[tuple[str, list[int]]] = []

    def answer(self, question, companies):
        self.asked.append((question, list(companies)))
        if self.error is not None:
            raise self.error
        return self.answer_value


class Base:
    """A fake sandbox: one result for any query, or an error; it keeps each query and its companies."""

    def __init__(self, result: sandbox.Result | None = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.runs: list[tuple[str, list[int]]] = []

    def __call__(self, sql, companies):
        self.runs.append((sql, list(companies)))
        if self.error is not None:
            raise self.error
        return self.result or sandbox.Result(["valeur"], [(1,)], f"/* régénérée */ {sql}", 0.0, False)


class Registry:
    """A fake registry: it keeps each entry and each correction, or fails as a registry out of reach."""

    def __init__(self, known=(), error: Exception | None = None) -> None:
        self.entries: list = []
        self.corrections: list[dict] = []
        self.known = set(known)
        self.error = error

    def log_query(self, entry) -> None:
        if self.error is not None:
            raise self.error
        self.entries.append(entry)
        self.known.add(entry.id)

    def add_correction(self, query_id, **fields):
        if self.error is not None:
            raise self.error
        if query_id not in self.known:
            return None
        self.corrections.append({"query_id": query_id, **fields})
        return len(self.corrections)

    def ping(self) -> bool:
        return self.error is None


class Rewriter:
    """A fake rewriting (plan CP-01, decision 13): the question understood it is given; it keeps its calls."""

    def __init__(self, understood: rewriting.Understood | None = None, during=None) -> None:
        self.understood = understood
        self.during = during  # called while the rewriting runs
        self.calls: list[tuple[str, str]] = []

    def rewrite(self, question, previous):
        self.calls.append((question, previous))
        if self.during is not None:
            self.during()
        return self.understood or rewriting.Understood(question)


class Ollama:
    """A fake Ollama without a model: ``test_service_offer.py`` tests the choices of a question."""

    def installed(self) -> list[str]:
        return []


def service(
    engine=None, base=None, *, timeout: float = 5.0, registry=None, rewriter=None, reviewed=None
) -> service_app.Service:
    settings = Settings(token=TOKEN, dsn=DSN, queue_timeout=timeout)
    found = registry if registry is not None else Registry(known=[FEEDBACK_ID])
    return service_app.Service(
        settings,
        engine or Engine(),
        base or Base(),
        found,
        rewriter or Rewriter(),
        code_commit="abc1234",
        reviewed=reviewed or {},
        choices=offer.Offer(settings.mode, Ollama()),
    )


def client(built: service_app.Service | None = None) -> TestClient:
    built = built or service()
    return TestClient(service_app.create_app(lambda: built))


# --- /health (decision 7) ---------------------------------------------------------


def test_health_answers_without_a_token_and_gives_no_data():
    base = Base()
    with client(service(base=base)) as api:
        response = api.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "engine": "fonctions-qwen7b",
        "model": "qwen2.5-coder:7b-instruct-q4_K_M",
        "mode": "local",
        "database": "mizan20",
        "code_commit": "abc1234",
        "version": "0.1.0",
        "database_reachable": True,
        "registry_reachable": True,
    }
    assert base.runs == [("select 1", [1])]


def test_health_says_when_the_base_cannot_be_reached_under_the_role_of_the_copilot():
    with client(service(base=Base(error=psycopg.OperationalError("connexion refusée")))) as api:
        response = api.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "degrade" and response.json()["database_reachable"] is False
    assert response.json()["registry_reachable"] is True


def test_health_says_when_the_registry_cannot_be_reached():
    with client(service(registry=Registry(error=registry.RegistryError("registre injoignable")))) as api:
        found = api.get("/health").json()
    assert (found["status"], found["database_reachable"], found["registry_reachable"]) == (
        "degrade",
        True,
        False,
    )


# --- The token (decision 10) --------------------------------------------------------

ROUTES = [
    ("get", "/v1/views", None),
    ("get", "/v1/context-questions?product_id=12&supplier_id=7", None),
    ("get", "/v1/moteurs", None),
    ("post", "/v1/ask", ASK),
    ("post", "/v1/feedback", FEEDBACK),
]
CREATED = {"/v1/feedback": 201}  # the status of each route that answers otherwise than 200
WRONG = [
    {},
    {"Authorization": "Bearer un-autre-jeton"},
    {"Authorization": f"Basic {TOKEN}"},
    {"Authorization": f"Bearer {TOKEN}x"},
    {"Authorization": TOKEN},
    {"Authorization": "Bearer "},
]


@pytest.mark.parametrize("headers", WRONG)
@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
def test_each_route_of_v1_refuses_a_missing_or_wrong_token(method, path, body, headers):
    engine, base = Engine(), Base()
    with client(service(engine, base)) as api:
        response = api.request(method, path, json=body, headers=headers)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert TOKEN not in response.text
    assert engine.asked == [] and base.runs == []


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
def test_each_route_of_v1_answers_with_the_token(method, path, body):
    with client() as api:
        assert api.request(method, path, json=body, headers=AUTH).status_code == CREATED.get(path, 200)


# --- POST /v1/ask: validation (decision 7) --------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"question": ""},
        {"question": "   "},
        {"question": "x" * 1001},
        {"question": None},
        {"company_ids": []},
        {"company_ids": ["a"]},
        {"company_ids": ["1"]},
        {"company_ids": [1.5]},
        {"company_ids": [True]},
        {"company_ids": [0]},
        {"company_ids": [-1]},
        {"company_ids": None},
        {"user_login": ""},
        {"user_login": None},
        {"preset_id": "ventes-8-semaines", "context": {"product_id": 12}},  # both a question and a preset
        {"context": {"product_id": "12"}},
        {"context": {"product_id": -1}},
        {"context": {"supplier_id": 1.5}},
        {"context": {"proposal_id": 0}},
        {"company_ids": [2_147_483_648]},  # beyond an integer of PostgreSQL
        {"context": {"product_id": 2_147_483_648}},
        {"question": None, "preset_id": "x" * 65},
        {"context": {"question_precedente": ""}},
        {"context": {"question_precedente": "  "}},
        {"context": {"question_precedente": "x" * 1001}},
        {"context": {"question_precedente": ["une question"]}},
        {"context": {"reponse_precedente": "une réponse"}},  # the text of a question only (decision 12)
        {"inconnu": 1},
    ],
)
def test_a_malformed_question_is_refused_before_any_engine(change):
    body = {key: value for key, value in {**ASK, **change}.items() if value is not None}
    engine, base = Engine(), Base()
    with client(service(engine, base)) as api:
        response = api.post("/v1/ask", json=body, headers=AUTH)
    assert response.status_code == 422
    assert engine.asked == [] and base.runs == []


def test_a_question_of_1000_characters_is_accepted():
    engine = Engine()
    with client(service(engine)) as api:
        assert api.post("/v1/ask", json={**ASK, "question": "x" * 1000}, headers=AUTH).status_code == 200
    assert engine.asked == [("x" * 1000, [1, 3])]


# --- POST /v1/ask: the answer (decisions 7 and 9) ----------------------------------------


def test_an_answer_gives_every_field_and_the_query_executed():
    engine = Engine()
    context_ids = {"proposal_id": 4, "product_id": 12, "supplier_id": 7}
    with client(service(engine)) as api:
        response = api.post("/v1/ask", json={**ASK, "context": context_ids}, headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert uuid.UUID(body.pop("answer_id"))
    assert body.pop("latency_s") >= 0
    assert body == {
        "sql": RESULT.sql,  # the query executed, regenerated by sqlglot: never the text of the model
        "columns": ["semaine", "quantite"],
        "rows": [["2026-10-05", 3.0], ["2026-10-12", 4.5]],
        "truncated": False,
        "chart": {"type": "line", "x": "semaine", "y": ["quantite"]},
        "confidence": 0.8,
        "abstained": False,
        "message": None,
        "engine": "fonctions-qwen7b",
        "model": "qwen2.5-coder:7b-instruct-q4_K_M",
        "question_comprise": QUESTION,
        "avertissement": None,
        "fiche_demandee": None,
        "essais": 5,
        "modele_evalue": True,
        "reponse": None,  # no narrator here: see test_service_narration.py
    }
    assert engine.asked == [(QUESTION, [1, 3])]


def test_an_abstention_gives_neither_rows_nor_query_but_the_message_of_cp04():
    message = confidence.abstention_message(0.4, 0.6)
    abstention = engines.Answer(result=None, majority_sql="select x", confidence=0.4, message=message)
    with client(service(Engine(abstention))) as api:
        body = api.post("/v1/ask", json=ASK, headers=AUTH).json()
    assert body["abstained"] is True and body["message"] == message
    assert (body["sql"], body["columns"], body["rows"], body["chart"]) == (None, [], [], None)
    assert body["confidence"] == 0.4
    assert "select x" not in str(body)


# --- POST /v1/ask: the draws behind the confidence (plan ERG-01, decision 1) ----------------------


@pytest.mark.parametrize("draws", [5, 3])
def test_an_answer_says_how_many_draws_its_engine_made(draws):
    """``essais``: the number of draws of the system served, as its engine gives it, never 5 written here."""
    with client(service(Engine(replace(ANSWER, draws=draws)))) as api:
        body = api.post("/v1/ask", json=ASK, headers=AUTH).json()
    assert (body["essais"], body["confidence"], body["abstained"]) == (draws, 0.8, False)


def test_an_abstention_says_its_draws_too():
    message = confidence.abstention_message(0.4, 0.6)
    abstention = engines.Answer(
        result=None, majority_sql="select x", confidence=0.4, message=message, draws=5
    )
    with client(service(Engine(abstention))) as api:
        body = api.post("/v1/ask", json=ASK, headers=AUTH).json()
    assert (body["essais"], body["confidence"], body["message"]) == (5, 0.4, message)


def test_neither_a_question_pre_remplie_nor_a_reviewed_query_has_draws():
    preset = {"preset_id": "ventes-8-semaines", "user_login": "acheteur", "company_ids": [3]}
    preset["context"] = {"product_id": 12}
    reviewed = corrections.served([corrected(QUESTION)])
    with client(service(Engine(), Base(RESULT), reviewed=reviewed)) as api:
        given = api.post("/v1/ask", json=preset, headers=AUTH).json()
        checked = api.post("/v1/ask", json=ASK, headers=AUTH).json()
    assert (given["engine"], given["essais"]) == ("catalogue", None)
    assert (checked["engine"], checked["essais"]) == ("requete-relue", None)


def test_the_answer_gains_essais_modele_evalue_then_reponse_and_no_other_field():
    """Plans ERG-01 and CP-02/ODO-08: one field each; a panel of before reads the others as they were."""
    assert set(AskResponse.model_fields) == {
        "answer_id",
        "sql",
        "columns",
        "rows",
        "truncated",
        "chart",
        "confidence",
        "essais",
        "abstained",
        "message",
        "latency_s",
        "engine",
        "model",
        "question_comprise",
        "avertissement",
        "fiche_demandee",
        "modele_evalue",
        "reponse",
    }


def test_the_values_are_converted_for_json_and_the_truncation_is_kept():
    key = uuid.UUID(int=7)
    row = (
        Decimal("12.50"),
        Decimal("NaN"),
        date(2026, 10, 31),
        datetime(2026, 10, 31, 8, 30),
        timedelta(days=1),
        key,
        None,
        True,
        "texte",
        3,
        2.5,
        math.inf,
        Decimal("1E+400"),  # finite, but beyond the range of a float
    )
    columns = [f"c{index}" for index in range(len(row))]
    result = sandbox.Result(columns, [row], "SELECT 1", 0.0, True)
    answer = engines.Answer(result=result, majority_sql="select 1", confidence=1.0, message=None)
    with client(service(Engine(answer))) as api:
        body = api.post("/v1/ask", json=ASK, headers=AUTH).json()
    assert body["rows"] == [
        [12.5, "NaN", "2026-10-31", "2026-10-31T08:30:00", "1 day, 0:00:00", str(key), None, True]
        + ["texte", 3, 2.5, "inf", "1E+400"]
    ]
    assert body["truncated"] is True


# --- POST /v1/ask: errors (decision 11) ----------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        llm.LlmUnavailable("Ollama est injoignable sur http://127.0.0.1:11435"),
        engines.Unavailable("lexique de plus de 1000 lignes"),
    ],
)
def test_an_outage_of_the_model_gives_a_503_without_detail(error):
    with client(service(Engine(error=error))) as api:
        response = api.post("/v1/ask", json=ASK, headers=AUTH)
    assert response.status_code == 503
    assert "Ollama" not in response.text and "11435" not in response.text and "lexique" not in response.text


def test_a_quota_reached_gives_a_503_with_the_delay_left():
    with client(service(Engine(error=llm.RateLimited(12.3)))) as api:
        response = api.post("/v1/ask", json=ASK, headers=AUTH)
    assert response.status_code == 503 and response.headers["Retry-After"] == "13"
    assert "429" not in response.text and "groq" not in response.text.lower()


@pytest.mark.parametrize(
    "error",
    [
        llm.ServerError("groq a répondu 502"),
        RuntimeError("détail interne : GROQ_API_KEY_2"),
        psycopg.OperationalError("connection to 127.0.0.1 failed"),
    ],
)
def test_any_other_error_gives_a_generic_500(error):
    with client(service(Engine(error=error))) as api:
        response = api.post("/v1/ask", json=ASK, headers=AUTH)
    assert response.status_code == 500
    assert response.json() == {"detail": "Erreur interne du copilote."}


# --- One question at a time (decision 6) ---------------------------------------------


def test_a_question_that_waits_beyond_the_timeout_gets_a_503_with_retry_after():
    built = service(timeout=0.05)
    engine = built.engine
    with client(built) as api, built.turn.hold():
        response = api.post("/v1/ask", json=ASK, headers=AUTH)
    assert response.status_code == 503
    assert response.headers["Retry-After"] == str(engines.BUSY_RETRY_AFTER)
    assert engine.asked == []


class StatefulEngine:
    """An engine that keeps the question on itself, as ``confidence.Copilot`` keeps its draws."""

    name = "fonctions-qwen7b"
    model = "m"

    def __init__(self) -> None:
        self.current: str | None = None
        self.active = 0
        self.most_active = 0

    def answer(self, question, companies):
        self.active += 1
        self.most_active = max(self.most_active, self.active)
        self.current = question
        time.sleep(0.15)  # another question would overwrite ``current`` here
        found = self.current
        self.active -= 1
        result = sandbox.Result(["question"], [(found,)], "SELECT 1", 0.0, False)
        return engines.Answer(result=result, majority_sql="select 1", confidence=1.0, message=None)


def test_two_questions_at_once_never_mix_their_traces():
    engine = StatefulEngine()
    answers: dict[str, object] = {}
    with client(service(engine)) as api:

        def ask(text):
            answers[text] = api.post("/v1/ask", json={**ASK, "question": text}, headers=AUTH).json()

        threads = [
            threading.Thread(target=ask, args=(text,)) for text in ("première", "seconde", "troisième")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert {text: body["rows"] for text, body in answers.items()} == {
        text: [[text]] for text in ("première", "seconde", "troisième")
    }
    assert engine.most_active == 1


# --- Follow-up questions (plan CP-01, lot 2, decisions 12 to 14) ----------------------------

PREVIOUS = "Quel montant avons-nous livré en mars 2026 ?"
FOLLOW_UP = "Et en novembre ?"
UNDERSTOOD = "Quel montant avons-nous livré en novembre 2026 ?"
NEXT = {**ASK, "question": FOLLOW_UP, "context": {"proposal_id": 4, "question_precedente": PREVIOUS}}


def test_without_a_previous_question_the_question_is_not_rewritten():
    """The answers measured by lot 1 are those of this path: not a call more."""
    engine, rewriter = Engine(), Rewriter()
    with client(service(engine, rewriter=rewriter)) as api:
        body = api.post("/v1/ask", json=ASK, headers=AUTH).json()
        null = {**ASK, "context": {"question_precedente": None}}
        assert api.post("/v1/ask", json=null, headers=AUTH).status_code == 200
    assert rewriter.calls == [] and engine.asked == [(QUESTION, [1, 3])] * 2
    assert (body["question_comprise"], body["avertissement"]) == (QUESTION, None)


def test_the_engine_answers_the_question_understood_and_the_answer_gives_it():
    engine, rewriter, found = Engine(), Rewriter(rewriting.Understood(UNDERSTOOD)), Registry()
    with client(service(engine, registry=found, rewriter=rewriter)) as api:
        body = api.post("/v1/ask", json=NEXT, headers=AUTH).json()
    assert rewriter.calls == [(FOLLOW_UP, PREVIOUS)]
    assert engine.asked == [(UNDERSTOOD, [1, 3])]
    assert (body["question_comprise"], body["avertissement"]) == (UNDERSTOOD, None)
    (line,) = found.entries
    assert (line.question, line.previous_question, line.understood_question) == (
        FOLLOW_UP,
        PREVIOUS,
        UNDERSTOOD,
    )


@pytest.mark.parametrize(
    "reason",
    [
        *(rewriting.EMPTY, rewriting.TOO_LONG, rewriting.UNREADABLE, rewriting.LOST_NUMBER),
        *(rewriting.TOO_SLOW, rewriting.UNREACHABLE),
    ],
)
def test_a_failed_rewriting_keeps_the_question_typed_and_the_answer_says_so(reason):
    """Decision 13: never an error for the rewriting alone."""
    engine, rewriter = Engine(), Rewriter(rewriting.Understood(FOLLOW_UP, failure=reason))
    with client(service(engine, rewriter=rewriter)) as api:
        response = api.post("/v1/ask", json=NEXT, headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert engine.asked == [(FOLLOW_UP, [1, 3])] and body["rows"]
    assert body["question_comprise"] == FOLLOW_UP
    assert body["avertissement"] == service_app.NOT_REWRITTEN.format(reason=reason)
    assert "telle quelle" in body["avertissement"] and "Ollama" not in body["avertissement"]


def test_an_abstention_gives_the_question_understood_too():
    abstention = engines.Answer(result=None, majority_sql=None, confidence=0.2, message="Je m'abstiens.")
    rewriter = Rewriter(rewriting.Understood(UNDERSTOOD))
    with client(service(Engine(abstention), rewriter=rewriter)) as api:
        body = api.post("/v1/ask", json=NEXT, headers=AUTH).json()
    assert body["abstained"] is True and body["question_comprise"] == UNDERSTOOD


def test_the_rewriting_runs_within_the_turn_of_its_question_and_counts_in_its_duration():
    busy = []
    built = service()

    def during():
        busy.append(not built.turn._lock.acquire(blocking=False))
        time.sleep(0.2)

    built.rewriter = Rewriter(rewriting.Understood(UNDERSTOOD), during)
    with client(built) as api:
        body = api.post("/v1/ask", json=NEXT, headers=AUTH).json()
    assert busy == [True] and body["latency_s"] >= 0.2


def test_a_follow_up_without_a_turn_is_not_rewritten():
    rewriter, found = Rewriter(), Registry()
    built = service(timeout=0.05, registry=found, rewriter=rewriter)
    with client(built) as api, built.turn.hold():
        assert api.post("/v1/ask", json=NEXT, headers=AUTH).status_code == 503
    assert rewriter.calls == []
    (line,) = found.entries
    assert (line.previous_question, line.understood_question, line.error) == (PREVIOUS, None, "Busy")


def test_the_line_of_an_error_keeps_the_question_understood():
    found = Registry()
    engine = Engine(error=llm.LlmUnavailable("Ollama est injoignable"))
    rewriter = Rewriter(rewriting.Understood(UNDERSTOOD))
    with client(service(engine, registry=found, rewriter=rewriter)) as api:
        assert api.post("/v1/ask", json=NEXT, headers=AUTH).status_code == 503
    assert [(line.understood_question, line.error) for line in found.entries] == [
        (UNDERSTOOD, "LlmUnavailable")
    ]


def test_the_rewriting_reads_neither_row_nor_query():
    """What the model gets is what ``rewrite`` gets: two texts of questions (decision 12)."""
    rewriter = Rewriter()
    with client(service(rewriter=rewriter)) as api:
        first = api.post("/v1/ask", json=ASK, headers=AUTH).json()
        api.post(
            "/v1/ask",
            json={**NEXT, "context": {"question_precedente": first["question_comprise"]}},
            headers=AUTH,
        )
    assert rewriter.calls == [(FOLLOW_UP, QUESTION)]


def test_a_question_pre_remplie_takes_no_previous_question_and_has_no_question_understood():
    body = {"preset_id": "couverture-stock", "user_login": "acheteur", "company_ids": [1]}
    rewriter, base = Rewriter(), Base()
    with client(service(base=base, rewriter=rewriter)) as api:
        refused = {**body, "context": {"product_id": 12, "question_precedente": PREVIOUS}}
        assert api.post("/v1/ask", json=refused, headers=AUTH).status_code == 422
        assert base.runs == []
        answer = api.post("/v1/ask", json={**body, "context": {"product_id": 12}}, headers=AUTH).json()
    assert (answer["question_comprise"], answer["avertissement"]) == (None, None)
    assert rewriter.calls == []


# --- The reviewed queries (plan HITL-04, decision 5) -----------------------------------------------

REVIEWED_SQL = "select stock_en_main from v_stock_niveau where reference = 'FURN_7777'"


def corrected(question: str, sql: str = REVIEWED_SQL, usage: str = "exemple") -> corrections.Correction:
    """A line of ``corrections.jsonl``."""
    found = Question("n1-501", question, 1, (1,), sql, False, ("v_stock_niveau",), "utilisateur", "")
    return corrections.Correction(found, usage, "registre", 1, date(2026, 12, 16))


def test_a_question_reviewed_gets_its_query_however_it_is_typed_without_the_model_nor_a_turn():
    engine, base = Engine(error=AssertionError("aucun modèle")), Base(RESULT)
    built = service(engine, base, timeout=0.05, reviewed=corrections.served([corrected(QUESTION)]))
    typed = "  quel est le stock en main de la CHAISE de  bureau furn_7777"
    with client(built) as api, built.turn.hold():  # another question holds the model: nothing waits for it
        body = api.post("/v1/ask", json={**ASK, "question": typed}, headers=AUTH).json()
    assert (body["engine"], body["model"], body["confidence"]) == ("requete-relue", None, 1.0)
    assert (body["sql"], body["abstained"], body["message"]) == (RESULT.sql, False, None)
    assert body["rows"] and body["question_comprise"] == typed.strip()
    assert base.runs == [(REVIEWED_SQL, [1, 3])]  # under the companies of the user, not those of the review


@pytest.mark.parametrize(
    "typed",
    [
        "Quel est le stock en main de la chaise de bureau FURN_7778 ?",  # another article
        "Quel était le stock en main de la chaise de bureau FURN_7777 en mars 2026 ?",  # another period
    ],
)
def test_a_question_only_close_to_a_reviewed_one_goes_to_the_engine(typed):
    engine, base = Engine(), Base()
    with client(service(engine, base, reviewed=corrections.served([corrected(QUESTION)]))) as api:
        body = api.post("/v1/ask", json={**ASK, "question": typed}, headers=AUTH).json()
    assert engine.asked == [(typed, [1, 3])] and base.runs == []
    assert body["engine"] == "fonctions-qwen7b"


def test_an_evaluation_is_never_served():
    engine = Engine()
    found = corrections.served([corrected(QUESTION, usage="evaluation")])
    with client(service(engine, reviewed=found)) as api:
        assert api.post("/v1/ask", json=ASK, headers=AUTH).json()["engine"] == "fonctions-qwen7b"
    assert found == {} and engine.asked == [(QUESTION, [1, 3])]


def test_a_follow_up_gets_the_reviewed_query_of_the_question_understood():
    """The text typed, « Et en novembre ? », is another question after each one: its rewriting counts."""
    engine = Engine()
    reviewed = corrections.served([corrected(UNDERSTOOD), corrected(FOLLOW_UP, "select 1 as un")])
    rewriter = Rewriter(rewriting.Understood(UNDERSTOOD))
    with client(service(engine, base := Base(RESULT), rewriter=rewriter, reviewed=reviewed)) as api:
        body = api.post("/v1/ask", json=NEXT, headers=AUTH).json()
    assert rewriter.calls == [(FOLLOW_UP, PREVIOUS)] and engine.asked == []
    assert (body["engine"], body["question_comprise"]) == ("requete-relue", UNDERSTOOD)
    assert base.runs == [(REVIEWED_SQL, [1, 3])]


def test_a_complete_question_gets_its_reviewed_query_even_if_its_rewriting_failed():
    """The model out of reach: the text typed is a question reviewed, which a reviewer found complete."""
    engine, rewriter = Engine(), Rewriter(rewriting.Understood(QUESTION, rewriting.UNREACHABLE))
    reviewed = corrections.served([corrected(QUESTION)])
    with client(service(engine, Base(RESULT), rewriter=rewriter, reviewed=reviewed)) as api:
        body = api.post("/v1/ask", json={**NEXT, "question": QUESTION}, headers=AUTH).json()
    assert engine.asked == [] and body["engine"] == "requete-relue"


@pytest.mark.parametrize(
    "error",
    [
        sandbox.Refused(sandbox.Rule.DATABASE, "valeur-confidentielle"),
        psycopg.OperationalError("valeur-confidentielle"),
    ],
)
def test_a_reviewed_query_that_fails_gives_the_hand_to_the_engine_and_is_logged(caplog, error):
    engine = Engine()
    with client(
        service(engine, Base(error=error), reviewed=corrections.served([corrected(QUESTION)]))
    ) as api:
        body = api.post("/v1/ask", json=ASK, headers=AUTH).json()
    assert engine.asked == [(QUESTION, [1, 3])]
    assert (body["engine"], body["confidence"], body["sql"]) == ("fonctions-qwen7b", 0.8, RESULT.sql)
    [warning] = [entry for entry in caplog.records if entry.levelname == "WARNING"]
    assert "n1-501" in warning.getMessage() and "valeur-confidentielle" not in caplog.text


def built_with(monkeypatch, tmp_path, text: str) -> service_app.Service:
    """The service built at the start, with ``text`` as its corrections and no registry."""
    path = tmp_path / "corrections.jsonl"
    path.write_bytes(text.encode("utf-8"))
    monkeypatch.setattr(systems, "CORRECTIONS", path)
    monkeypatch.setattr(service_app.registry, "Registry", lambda dsn: types.SimpleNamespace(migrate=list))
    settings = Settings(token=TOKEN, dsn=DSN, engine="copilote-local", registry_dsn="host=127.0.0.1")
    return service_app.build_service(settings)


def test_the_service_reads_the_corrections_at_its_start_and_gives_them_to_its_engine(monkeypatch, tmp_path):
    """Decisions 5 and 6: the examples reviewed are served, and join the examples of C."""
    lines = [
        corrections.record(corrected(QUESTION)),
        corrections.record(corrected("Autre ?", usage="evaluation")),
    ]
    lines[1]["id"] = "n1-502"
    built = built_with(monkeypatch, tmp_path, "".join(json.dumps(line) + "\n" for line in lines))
    assert list(built.reviewed) == [corrections.question_key(QUESTION)]
    examples = built.engine.system.pipeline.examples
    assert examples[:-1] == systems.dev_examples() and examples[-1].question == QUESTION


def test_the_service_refuses_to_start_on_corrections_it_cannot_read(monkeypatch, tmp_path):
    with pytest.raises(config.ConfigError, match="corrections.jsonl"):
        built_with(monkeypatch, tmp_path, "{\n")


@pytest.mark.parametrize("engine", ["fonctions-qwen7b-propositions", "copilote-api"])
def test_the_rewriting_is_done_by_the_local_model_whatever_the_engine(monkeypatch, engine):
    """Decision 13: the engine by API changes neither the model nor the client of the rewriting."""
    built = {}
    monkeypatch.setattr(service_app.registry, "Registry", lambda dsn: types.SimpleNamespace(migrate=list))
    monkeypatch.setattr(
        service_app.engines, "build_engine", lambda name, **clients: built.update(clients) or Engine()
    )
    settings = Settings(
        token=TOKEN, dsn=DSN, registry_dsn="dbname=r", engine=engine, mode="api", ollama_host="http://o:1"
    )
    rewriter = service_app.build_service(settings).rewriter
    assert isinstance(rewriter, rewriting.Rewriter) and type(rewriter.client) is llm.Client
    assert rewriter.client.host == "http://o:1" and rewriter.model == rewriting.MODEL
    assert rewriter.client.timeout == rewriting.TIMEOUT <= 60  # Odoo waits 180 s for the whole answer


# --- Questions pré-remplies (decision 8) ----------------------------------------------


def test_a_question_pre_remplie_calls_no_model_and_runs_under_the_companies_of_the_user():
    engine = Engine(error=AssertionError("aucun modèle pour une question pré-remplie"))
    base = Base(result=RESULT)
    body = {
        "preset_id": "ventes-8-semaines",
        "user_login": "acheteur",
        "company_ids": [3],
        "context": {"product_id": 12},
    }
    with client(service(engine, base)) as api:
        response = api.post("/v1/ask", json=body, headers=AUTH)
    assert response.status_code == 200
    found = response.json()
    assert (found["engine"], found["model"], found["confidence"], found["abstained"]) == (
        "catalogue",
        None,
        1.0,
        False,
    )
    assert found["sql"] == RESULT.sql and found["rows"] == [["2026-10-05", 3.0], ["2026-10-12", 4.5]]
    assert found["chart"] == {"type": "line", "x": "semaine", "y": ["quantite"]}
    assert base.runs == [(context.preset_sql("ventes-8-semaines", product_id=12), [3])]
    assert engine.asked == []


def test_a_question_pre_remplie_does_not_wait_for_the_model():
    built = service(timeout=0.05)
    body = {
        "preset_id": "couverture-stock",
        "user_login": "acheteur",
        "company_ids": [1],
        "context": {"product_id": 12},
    }
    with client(built) as api, built.turn.hold():
        assert api.post("/v1/ask", json=body, headers=AUTH).status_code == 200


@pytest.mark.parametrize(
    ("preset", "ids"),
    [
        ("ventes-8-semaines", {}),
        ("ventes-8-semaines", {"supplier_id": 7}),
        ("fiabilite-fournisseur", {"product_id": 12}),
        ("historique_decisions", {"supplier_id": 7}),
        ("marges", {"product_id": 12, "supplier_id": 7}),
    ],
)
def test_a_question_pre_remplie_without_its_identifier_or_unknown_is_refused(preset, ids):
    body = {"preset_id": preset, "user_login": "acheteur", "company_ids": [1], "context": ids}
    base = Base()
    with client(service(base=base)) as api:
        assert api.post("/v1/ask", json=body, headers=AUTH).status_code == 422
    assert base.runs == []


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("product_id=12&supplier_id=7", 5),
        ("product_id=12", 4),
        ("supplier_id=7", 1),
        ("", 0),
    ],
)
def test_the_questions_pre_remplies_of_a_context(query, expected):
    with client() as api:
        response = api.get(f"/v1/context-questions?{query}", headers=AUTH)
    assert response.status_code == 200
    found = response.json()
    assert len(found) == expected
    assert all(set(item) == {"preset_id", "question"} and item["question"] for item in found)
    if expected == 4:
        assert "fiabilite-fournisseur" not in {item["preset_id"] for item in found}


@pytest.mark.parametrize(
    "query", ["product_id=abc", "product_id=1.5", "product_id=-1", "supplier_id=0", "product_id=2147483648"]
)
def test_a_context_with_an_identifier_that_is_not_a_positive_integer_is_refused(query):
    with client() as api:
        assert api.get(f"/v1/context-questions?{query}", headers=AUTH).status_code == 422


# --- /v1/views and OpenAPI (decision 7, DOC-02) -------------------------------------


def test_the_views_and_their_columns_are_described_without_a_base():
    base = Base(error=AssertionError("aucune requête pour décrire les vues"))
    with client(service(base=base)) as api:
        found = api.get("/v1/views", headers=AUTH).json()
    assert [view["name"] for view in found] == list(sandbox.VIEWS)
    for view in found:
        assert view["description"]
        assert [column["name"] for column in view["columns"]] == sandbox.VIEW_COLUMNS[view["name"]].split()
        assert all(column["description"] for column in view["columns"])
    assert base.runs == []


def test_docs_and_openapi_describe_the_routes():
    with client() as api:
        docs = api.get("/docs")
        schema = api.get("/openapi.json").json()
    assert docs.status_code == 200 and "text/html" in docs.headers["content-type"]
    assert {
        "/health",
        "/v1/views",
        "/v1/context-questions",
        "/v1/moteurs",
        "/v1/ask",
        "/v1/feedback",
    } <= set(schema["paths"])
    assert schema["paths"]["/v1/feedback"]["post"]["security"]
    assert schema["paths"]["/v1/ask"]["post"]["description"]
    assert "HTTPBearer" in schema["components"]["securitySchemes"]
    assert (
        schema["paths"]["/v1/ask"]["post"]["security"] and "security" not in schema["paths"]["/health"]["get"]
    )


# --- Start (decision 10) --------------------------------------------------------------


def test_the_application_refuses_to_start_without_a_token(monkeypatch, tmp_path):
    for variable in ("MIZAN_COPILOT_TOKEN", "MIZAN_COPILOT_DSN"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(sandbox, "ENV_FILE", tmp_path / ".env")
    assert service_app.app.title  # importing the module reads no configuration
    with pytest.raises(config.ConfigError, match="MIZAN_COPILOT_TOKEN"), TestClient(service_app.create_app()):
        pass


# --- POST /v1/feedback (lot 3, decision 12) ------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"answer_id": "pas-un-uuid"},
        {"answer_id": None},
        {"user_login": ""},
        {"verdict": "fausse"},
        {"verdict": None},
        {"corrected_sql": ""},
        {"corrected_sql": "select 1 " + "x" * sandbox.MAX_LENGTH},
        {"comment": "x" * 2001},
        {"verdict": "correcte", "corrected_sql": "select stock_en_main from v_stock_niveau"},
        {"inconnu": 1},
    ],
)
def test_a_malformed_report_is_refused_before_the_registry(change):
    body = {key: value for key, value in {**FEEDBACK, **change}.items() if value is not None}
    found = Registry(known=[FEEDBACK_ID])
    with client(service(registry=found)) as api:
        assert api.post("/v1/feedback", json=body, headers=AUTH).status_code == 422
    assert found.corrections == []


def test_a_report_whose_corrected_query_breaks_the_rules_of_the_sandbox_is_refused_without_running_it():
    found, base = Registry(known=[FEEDBACK_ID]), Base()
    body = {**FEEDBACK, "corrected_sql": "select name from res_partner"}
    with client(service(base=base, registry=found)) as api:
        response = api.post("/v1/feedback", json=body, headers=AUTH)
    assert response.status_code == 422 and "table" in response.json()["detail"]
    assert found.corrections == [] and base.runs == []


def test_a_report_of_an_unknown_answer_is_a_404():
    found = Registry()
    with client(service(registry=found)) as api:
        response = api.post("/v1/feedback", json=FEEDBACK, headers=AUTH)
    assert response.status_code == 404 and found.corrections == []


def test_a_report_is_recorded_to_review_without_running_its_query():
    found, base = Registry(known=[FEEDBACK_ID]), Base()
    body = {**FEEDBACK, "corrected_sql": "select stock_en_main from v_stock_niveau", "comment": "À revoir."}
    with client(service(base=base, registry=found)) as api:
        response = api.post("/v1/feedback", json=body, headers=AUTH)
    assert response.status_code == 201
    assert response.json() == {"correction_id": 1, "review_status": "a_relire"}
    assert found.corrections == [
        {
            "query_id": FEEDBACK_ID,
            "user_login": "acheteur",
            "verdict": "erronee",
            "corrected_sql": "select stock_en_main from v_stock_niveau",
            "comment": "À revoir.",
        }
    ]
    assert base.runs == []


def test_each_answer_is_recorded_under_its_answer_id():
    found = Registry()
    with client(service(registry=found)) as api:
        body = api.post("/v1/ask", json=ASK, headers=AUTH).json()
    assert [entry.id for entry in found.entries] == [uuid.UUID(body["answer_id"])]


def test_a_registry_that_fails_gives_a_503_and_no_answer():
    engine = Engine()
    with client(
        service(engine, registry=Registry(error=registry.RegistryError("registre injoignable")))
    ) as api:
        response = api.post("/v1/ask", json=ASK, headers=AUTH)
    assert response.status_code == 503 and set(response.json()) == {"detail"}
    assert "2026-10-05" not in response.text and engine.asked == [(QUESTION, [1, 3])]


# --- Version of the code in an image (suite of the review of lot 2) ------------------------


def test_without_git_the_version_of_the_code_is_the_one_given_to_the_image(monkeypatch):
    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(service_app.subprocess, "run", no_git)
    monkeypatch.setenv("MIZAN_CODE_COMMIT", "1a2b3c4")
    assert service_app.code_commit() == "1a2b3c4"
    monkeypatch.delenv("MIZAN_CODE_COMMIT")
    assert service_app.code_commit() == "inconnue"
