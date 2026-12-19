"""The registry behind the API of the service (plan HITL-02-CP-06, lot 3, decision 12; HITL-02).

Every answer of ``/v1/ask`` writes one line of ``query_log``, abstentions, questions pré-remplies and errors
included, and never a row of the result; a report of ``/v1/feedback`` writes one line of ``correction``. No
answer without a trace: a registry that cannot be written gives a 503, and the answer is not given.

Without a model and without a base of Odoo: a fake engine and a fake sandbox. The registry is real, on a base
of its own (fixture ``registry_dsn``), except for the registry that cannot be reached, which needs none.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from fastapi.testclient import TestClient
from mizan_text2sql import confidence, corrections, llm, rewriting, sandbox
from mizan_text2sql.evaluation import Question
from mizan_text2sql.service import app as service_app
from mizan_text2sql.service import context, engines, registry
from mizan_text2sql.service.settings import Settings

TOKEN = "jeton-de-test-0e6b51c9f3"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
DSN = "host=127.0.0.1 port=5433 dbname=mizan20 user=mizan_copilot password=pw-de-test"
QUESTION = "Quel est le stock en main de chaque article ?"
UNDERSTOOD = "Quel montant avons-nous livré en novembre 2026 ?"
ASK = {"question": QUESTION, "user_login": "acheteur", "company_ids": [3, 1], "context": {"proposal_id": 4}}
VALUES = ("valeur-de-l-erp-7c2f", "autre-valeur-de-l-erp-91ad")  # rows of the ERP, never kept
EXECUTED = 'SELECT "article", "stock_en_main" FROM "mizan_analytics"."v_stock_niveau"'
RESULT = sandbox.Result(
    ["article", "stock_en_main"],
    [(VALUES[0], Decimal("98765.4321")), (VALUES[1], Decimal("3"))],
    EXECUTED,
    0.01,
    False,
)
MAJORITY = "select article, stock_en_main from v_stock_niveau"
ANSWER = engines.Answer(result=RESULT, majority_sql=MAJORITY, confidence=0.8, message=None)
UNREACHABLE = "host=127.0.0.1 port=1 dbname=r user=mizan_registre password=x connect_timeout=2"


class Engine:
    """A fake engine: the answer, or the error, it is given."""

    name = "fonctions-qwen7b"
    model = "qwen2.5-coder:7b-instruct-q4_K_M"

    def __init__(self, answer: engines.Answer = ANSWER, error: Exception | None = None) -> None:
        self.answer_value = answer
        self.error = error
        self.asked: list[str] = []

    def answer(self, question, companies):
        self.asked.append(question)
        if self.error is not None:
            raise self.error
        return self.answer_value


def base(sql, companies):
    """A fake sandbox of the views: the rows of the ERP for any query."""
    return sandbox.Result(RESULT.columns, RESULT.rows, f"/* régénérée */ {sql}", 0.0, False)


class Rewriter:
    """A fake rewriting of a follow-up (plan CP-01, decision 13)."""

    def rewrite(self, question, previous):
        return rewriting.Understood(UNDERSTOOD)


def correction(question: str, sql: str) -> corrections.Correction:
    """An example reviewed, as ``corrections.jsonl`` gives it."""
    found = Question("n1-501", question, 1, (1,), sql, False, ("v_stock_niveau",), "utilisateur", "")
    return corrections.Correction(found, "exemple", "registre", 1, date(2026, 12, 16))


def client(registry_dsn: str, engine=None, *, timeout: float = 5.0, reviewed=None) -> TestClient:
    found = registry.Registry(registry_dsn)
    if registry_dsn != UNREACHABLE:
        found.migrate()
    settings = Settings(token=TOKEN, dsn=DSN, queue_timeout=timeout)
    built = service_app.Service(
        settings, engine or Engine(), base, found, Rewriter(), code_commit="abc1234", reviewed=reviewed or {}
    )
    return TestClient(service_app.create_app(lambda: built))


def lines(dsn: str, table: str) -> list[dict]:
    with psycopg.connect(dsn) as connection:
        cursor = connection.execute(f"select * from {table} order by created_at")  # noqa: S608 (a fixed name)
        names = [column.name for column in cursor.description]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


# --- /v1/ask: one line by answer (decision 12) ---------------------------------------


def test_an_answer_writes_one_line_with_the_fields_of_decision_12(registry_dsn):
    before = datetime.now(UTC)
    with client(registry_dsn) as api:
        body = api.post("/v1/ask", json=ASK, headers=AUTH).json()
    [line] = lines(registry_dsn, "query_log")
    created = line.pop("created_at")
    assert before - timedelta(seconds=5) <= created <= datetime.now(UTC) + timedelta(seconds=5)
    assert line == {
        "id": uuid.UUID(body["answer_id"]),
        "user_login": "acheteur",
        "company_ids": [3, 1],
        "question": QUESTION,
        "preset_id": None,
        "proposal_id": 4,
        "engine": "fonctions-qwen7b",
        "model": "qwen2.5-coder:7b-instruct-q4_K_M",
        "views": ["v_stock_niveau"],
        "sql": EXECUTED,  # the query executed, as the answer gives it
        "majority_sql": MAJORITY,
        "confidence": 0.8,
        "abstained": False,
        "row_count": 2,
        "latency_s": body["latency_s"],
        "code_commit": "abc1234",
        "error": None,
        "previous_question": None,
        "understood_question": QUESTION,  # the question typed, when nothing is taken up (plan CP-01)
        "odoo_call": None,  # a record read by JSON-2 only (plan CP-08)
    }
    assert body["sql"] == EXECUTED and len(body["rows"]) == 2


def test_a_follow_up_writes_the_question_typed_the_previous_one_and_the_one_understood(registry_dsn):
    """Plan CP-01, decision 14: a report bears on the question understood, which its line keeps."""
    typed, previous = "Et en novembre ?", "Quel montant avons-nous livré en mars 2026 ?"
    body = {**ASK, "question": typed, "context": {"question_precedente": previous}}
    with client(registry_dsn) as api:
        answer = api.post("/v1/ask", json=body, headers=AUTH).json()
        report = {"answer_id": answer["answer_id"], "user_login": "a", "verdict": "erronee"}
        assert api.post("/v1/feedback", json=report, headers=AUTH).status_code == 201
    [line] = lines(registry_dsn, "query_log")
    assert (line["question"], line["previous_question"], line["understood_question"]) == (
        typed,
        previous,
        UNDERSTOOD,
    )
    [correction] = lines(registry_dsn, "correction")
    assert correction["query_id"] == line["id"] and answer["question_comprise"] == UNDERSTOOD


def test_an_abstention_writes_its_majority_query_but_no_query_executed(registry_dsn):
    message = confidence.abstention_message(0.4, 0.6)
    abstention = engines.Answer(result=None, majority_sql=MAJORITY, confidence=0.4, message=message)
    with client(registry_dsn, Engine(abstention)) as api:
        body = api.post("/v1/ask", json=ASK, headers=AUTH).json()
    [line] = lines(registry_dsn, "query_log")
    assert body["abstained"] is True and body["sql"] is None
    assert (line["id"], line["sql"], line["majority_sql"]) == (uuid.UUID(body["answer_id"]), None, MAJORITY)
    assert (line["abstained"], line["confidence"], line["row_count"], line["error"]) == (True, 0.4, 0, None)
    assert line["views"] == ["v_stock_niveau"]  # the views of the majority query, run as a draw


def test_a_reviewed_query_writes_a_line_with_its_own_engine(registry_dsn):
    """Plan HITL-04, decision 5: ``requete-relue`` in the registry, without a model nor a majority."""
    engine = Engine(error=AssertionError("aucun modèle pour une requête relue"))
    reviewed = {corrections.question_key(QUESTION): correction(QUESTION, MAJORITY)}
    with client(registry_dsn, engine, reviewed=reviewed) as api:
        answer = api.post("/v1/ask", json=ASK, headers=AUTH).json()
    [line] = lines(registry_dsn, "query_log")
    assert (line["engine"], line["model"], line["confidence"]) == ("requete-relue", None, 1.0)
    assert (line["sql"], line["majority_sql"], line["views"]) == (answer["sql"], None, ["v_stock_niveau"])
    assert (line["question"], line["understood_question"], line["abstained"]) == (QUESTION, QUESTION, False)


def test_a_question_pre_remplie_writes_a_line_of_the_catalogue(registry_dsn):
    engine = Engine(error=AssertionError("aucun modèle pour une question pré-remplie"))
    body = {
        "preset_id": "couverture-stock",
        "user_login": "acheteur",
        "company_ids": [1],
        "context": {"product_id": 39, "proposal_id": 7},
    }
    with client(registry_dsn, engine) as api:
        answer = api.post("/v1/ask", json=body, headers=AUTH).json()
    [line] = lines(registry_dsn, "query_log")
    preset = context.preset("couverture-stock")
    assert line["id"] == uuid.UUID(answer["answer_id"])
    assert (line["engine"], line["model"], line["preset_id"], line["question"]) == (
        "catalogue",
        None,
        "couverture-stock",
        preset.question,
    )
    assert (line["confidence"], line["abstained"], line["row_count"], line["proposal_id"]) == (
        1.0,
        False,
        2,
        7,
    )
    assert line["sql"] == answer["sql"] and line["majority_sql"] is None
    assert line["views"] == sorted(preset.views)
    assert (line["previous_question"], line["understood_question"]) == (None, None)
    assert engine.asked == []


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (llm.LlmUnavailable("Ollama est injoignable"), 503),
        (llm.RateLimited(12.3), 503),
        (engines.Unavailable("lexique trop grand"), 503),
        (RuntimeError("détail interne"), 500),
    ],
)
def test_an_error_writes_a_line_with_its_class_and_no_answer(registry_dsn, error, status):
    with client(registry_dsn, Engine(error=error)) as api:
        response = api.post("/v1/ask", json=ASK, headers=AUTH)
    assert response.status_code == status
    [line] = lines(registry_dsn, "query_log")
    assert line["error"] == type(error).__name__
    assert (line["sql"], line["majority_sql"], line["confidence"], line["abstained"], line["row_count"]) == (
        None,
        None,
        None,
        None,
        None,
    )
    assert (line["question"], line["engine"], line["user_login"]) == (
        QUESTION,
        "fonctions-qwen7b",
        "acheteur",
    )


def test_a_question_refused_for_want_of_a_turn_writes_a_line(registry_dsn):
    found = registry.Registry(registry_dsn)
    found.migrate()
    settings = Settings(token=TOKEN, dsn=DSN, queue_timeout=0.05)
    built = service_app.Service(settings, Engine(), base, found, Rewriter())
    with TestClient(service_app.create_app(lambda: built)) as api, built.turn.hold():
        assert api.post("/v1/ask", json=ASK, headers=AUTH).status_code == 503
    assert [line["error"] for line in lines(registry_dsn, "query_log")] == ["Busy"]


def test_a_malformed_question_writes_nothing(registry_dsn):
    with client(registry_dsn) as api:
        assert api.post("/v1/ask", json={**ASK, "company_ids": []}, headers=AUTH).status_code == 422
        unknown = {"preset_id": "marges", "user_login": "a", "company_ids": [1], "context": {"product_id": 1}}
        assert api.post("/v1/ask", json=unknown, headers=AUTH).status_code == 422
        assert api.post("/v1/ask", json=ASK).status_code == 401
    assert lines(registry_dsn, "query_log") == []


def test_no_row_of_a_result_is_kept(registry_dsn):
    preset = {
        "preset_id": "commandes-en-cours",
        "user_login": "a",
        "company_ids": [1],
        "context": {"product_id": 3},
    }
    with client(registry_dsn) as api:
        answers = [api.post("/v1/ask", json=body, headers=AUTH).json() for body in (ASK, preset)]
        api.post(
            "/v1/feedback",
            json={"answer_id": answers[0]["answer_id"], "user_login": "a", "verdict": "erronee"},
            headers=AUTH,
        )
    assert all(VALUES[0] in str(answer["rows"]) for answer in answers)  # the rows were answered
    with psycopg.connect(registry_dsn) as connection:
        stored = [
            text
            for table in ("query_log", "correction", "schema_version")
            for (text,) in connection.execute(f"select t::text from {table} t")  # noqa: S608 (fixed names)
        ]
    assert len(stored) == 7  # two answers, a report and the four migrations
    assert not any(value in text for text in stored for value in VALUES)
    assert not any("98765.4321" in text for text in stored)


# --- No answer without a trace (decision 12) -------------------------------------------


def test_a_registry_that_cannot_be_reached_gives_a_503_and_no_answer():
    engine = Engine()
    preset = {
        "preset_id": "couverture-stock",
        "user_login": "a",
        "company_ids": [1],
        "context": {"product_id": 3},
    }
    with client(UNREACHABLE, engine) as api:
        responses = [api.post("/v1/ask", json=body, headers=AUTH) for body in (ASK, preset)]
        feedback = api.post(
            "/v1/feedback",
            json={"answer_id": str(uuid.uuid4()), "user_login": "a", "verdict": "erronee"},
            headers=AUTH,
        )
    for response in [*responses, feedback]:
        assert response.status_code == 503
        assert set(response.json()) == {"detail"} and "registre" in response.json()["detail"]
        assert not any(value in response.text for value in VALUES) and "v_stock_niveau" not in response.text
    assert engine.asked == [QUESTION]  # the question was answered, but its answer is not given


# --- /v1/feedback (decision 12, HITL-02) ---------------------------------------------------


def test_feedback_on_an_unknown_answer_is_a_404_and_writes_nothing(registry_dsn):
    with client(registry_dsn) as api:
        api.post("/v1/ask", json=ASK, headers=AUTH)
        response = api.post(
            "/v1/feedback",
            json={"answer_id": str(uuid.uuid4()), "user_login": "a", "verdict": "erronee"},
            headers=AUTH,
        )
    assert response.status_code == 404
    assert lines(registry_dsn, "correction") == []


@pytest.mark.parametrize(
    "corrected",
    [
        "delete from v_stock_niveau",
        "select name from res_partner",
        "select 1; select 2",
        "select set_config('mizan.company_ids', '2', false)",
        "select * from",
    ],
)
def test_feedback_with_a_corrected_query_out_of_the_rules_is_a_422_and_writes_nothing(
    registry_dsn, corrected
):
    with client(registry_dsn) as api:
        answer = api.post("/v1/ask", json=ASK, headers=AUTH).json()
        response = api.post(
            "/v1/feedback",
            json={
                "answer_id": answer["answer_id"],
                "user_login": "a",
                "verdict": "erronee",
                "corrected_sql": corrected,
            },
            headers=AUTH,
        )
    assert response.status_code == 422
    assert lines(registry_dsn, "correction") == []


def test_feedback_writes_a_correction_to_review_with_its_user(registry_dsn):
    corrected = "select article, sum(stock_en_main) as stock from v_stock_niveau group by article"
    with client(registry_dsn) as api:
        answer = api.post("/v1/ask", json=ASK, headers=AUTH).json()
        response = api.post(
            "/v1/feedback",
            json={
                "answer_id": answer["answer_id"],
                "user_login": "relecteur",
                "verdict": "erronee",
                "corrected_sql": corrected,
                "comment": "Le stock se somme par article.",
            },
            headers=AUTH,
        )
    assert response.status_code == 201
    [line] = lines(registry_dsn, "correction")
    assert response.json() == {"correction_id": line["id"], "review_status": "a_relire"}
    assert (line["query_id"], line["user_login"], line["verdict"]) == (
        uuid.UUID(answer["answer_id"]),
        "relecteur",
        "erronee",
    )
    assert (line["corrected_sql"], line["comment"], line["review_status"], line["reviewed_at"]) == (
        corrected,  # as the user wrote it
        "Le stock se somme par article.",
        "a_relire",
        None,
    )


def test_feedback_on_an_abstention_or_a_question_pre_remplie(registry_dsn):
    abstention = engines.Answer(result=None, majority_sql=MAJORITY, confidence=0.0, message="non")
    preset = {
        "preset_id": "couverture-stock",
        "user_login": "a",
        "company_ids": [1],
        "context": {"product_id": 3},
    }
    with client(registry_dsn, Engine(abstention)) as api:
        ids = [api.post("/v1/ask", json=body, headers=AUTH).json()["answer_id"] for body in (ASK, preset)]
        statuses = [
            api.post(
                "/v1/feedback",
                json={"answer_id": answer_id, "user_login": "a", "verdict": verdict},
                headers=AUTH,
            ).status_code
            for answer_id, verdict in zip(ids, ("erronee", "correcte"), strict=True)
        ]
    assert statuses == [201, 201]
    assert [line["verdict"] for line in lines(registry_dsn, "correction")] == ["erronee", "correcte"]


# --- Start (decision 12) -------------------------------------------------------------


def test_the_service_applies_the_migrations_of_its_registry_when_it_starts(registry_dsn):
    settings = Settings(token=TOKEN, dsn=DSN, registry_dsn=registry_dsn)
    with TestClient(service_app.create_app(lambda: service_app.build_service(settings))):
        pass
    with psycopg.connect(registry_dsn) as connection:
        names = connection.execute("select name from schema_version order by version").fetchall()
    assert names == [
        ("0001_registre.sql",),
        ("0002_questions_de_suite.sql",),
        ("0003_relecture.sql",),
        ("0004_appel_odoo.sql",),
    ]


def test_the_service_does_not_start_when_its_registry_cannot_be_reached():
    settings = Settings(token=TOKEN, dsn=DSN, registry_dsn=UNREACHABLE)
    with (
        pytest.raises(registry.RegistryError),
        TestClient(service_app.create_app(lambda: service_app.build_service(settings))),
    ):
        pass
