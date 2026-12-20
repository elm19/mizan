"""The answers in natural language: the sentence of a result, the explanation of a model (``narration.py``)."""

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from mizan_text2sql import llm, systems
from mizan_text2sql.service import app as service_app
from mizan_text2sql.service import narration

from test_service_app import ANSWER, ASK, AUTH, Base, Engine, Registry, service

SENTENCE = "Le produit le plus vendu est la lampe, avec 1 234 unités."
EXPLAIN = {
    "question": "Pourquoi ?",
    "sujet": "Régression · Lampe",
    "faits": "Trend: +0.04",
    "user_login": "acheteur",
    "company_ids": [1],
}


class Chat:
    """A fake client of a model: it keeps each call and gives ``text``, or raises ``error``."""

    def __init__(self, text: str = SENTENCE, error: Exception | None = None) -> None:
        self.text, self.error = text, error
        self.calls: list[tuple[str, list[dict]]] = []

    def chat(self, model, messages, *, options, tools=None):
        self.calls.append((model, messages))
        if self.error is not None:
            raise self.error
        return llm.Reply(self.text, (), 0, 0, 0.0, 0.0, 0.0, 0.0, model, "stop")


def api(chat, *, answer=ANSWER, journal=None, base=None) -> TestClient:
    built = service(Engine(answer), base or Base(), registry=journal or Registry())
    built.narrator = narration.Narrator(chat)
    built.choices.check = lambda engine, model, default: (engine or default, model or systems.REFERENCE_MODEL)
    built.kept = None
    built.choose = lambda engine, model: (built.engine, built.rewriter)
    return TestClient(service_app.create_app(lambda: built))


def test_the_answer_is_written_from_the_query_and_its_rows():
    chat, journal = Chat(f"**{SENTENCE}**"), Registry()
    with api(chat, journal=journal) as client:
        found = client.post("/v1/ask", json=ASK, headers=AUTH).json()
    assert found["reponse"] == SENTENCE and found["rows"]  # no Markdown, and the rows stay
    ((model, (rules, question, data)),) = chat.calls
    assert model == systems.REFERENCE_MODEL
    assert question == {"role": "user", "content": ASK["question"]}
    assert ANSWER.result.sql in data["content"] and "2026-10-05 | 3" in data["content"]
    assert "langue de la question" in rules["content"]
    assert SENTENCE not in repr(journal.entries)


@pytest.mark.parametrize("error", [llm.LlmUnavailable("x"), llm.RateLimited(60.0), llm.PromptTooLong("x")])
def test_an_answer_that_cannot_be_written_leaves_the_rows(error):
    with api(Chat(error=error)) as client:
        response = client.post("/v1/ask", json=ASK, headers=AUTH)
    assert response.status_code == 200
    assert response.json()["reponse"] is None and response.json()["rows"]


def test_a_question_pre_remplie_is_told_too():
    chat, base = Chat(), Base()
    preset = {k: v for k, v in ASK.items() if k != "question"}
    preset |= {"preset_id": "couverture-stock", "context": {"product_id": 3}}
    with api(chat, base=base) as client:
        found = client.post("/v1/ask", json=preset, headers=AUTH).json()
    assert (found["reponse"], found["engine"], found["model"]) == (SENTENCE, "catalogue", None)
    ((_, (_, question, data)),) = chat.calls
    assert question["content"].startswith("Couverture du stock") and found["sql"] in data["content"]


def test_an_engine_by_api_tells_without_the_turn():
    """A question being answered does not hold the sentence of another: no local model is shared."""
    built = service(Engine(ANSWER), Base(), registry=Registry(), timeout=0.05)
    built.narrator = narration.Narrator(Chat(), Chat())
    built.choices.check = lambda engine, model, default: (engine or default, model or systems.REFERENCE_MODEL)
    preset = {"preset_id": "couverture-stock", "user_login": "a", "company_ids": [1], "context": {"product_id": 3}}
    with TestClient(service_app.create_app(lambda: built)) as client, built.turn.hold():
        for engine, told in (("copilote-api", SENTENCE), ("copilote-local", None)):
            response = client.post("/v1/ask", json=preset | {"moteur": engine}, headers=AUTH)
            assert (response.status_code, response.json()["reponse"]) == (200, told)


def test_nothing_is_written_for_an_abstention():
    chat = Chat()
    with api(chat, answer=service_app.engines.Answer(None, None, 0.2, "Je préfère ne pas répondre", 5)) as client:
        assert client.post("/v1/ask", json=ASK, headers=AUTH).json()["reponse"] is None
    assert chat.calls == []


def test_a_long_result_is_cut_and_said_so():
    rows = [[f"article {i}", "x" * 500] for i in range(100)]
    text = narration.result_text("select 1", ["article", "note"], rows, truncated=True)
    assert "plus de 100 ligne(s), 30 donnée(s) ici" in text
    assert "article 29" in text and "article 30" not in text and "x" * 121 not in text


@pytest.mark.parametrize(
    ("value", "written"),
    [
        (22357.0, "22357"),
        (Decimal("22357.00"), "22357"),
        (1.5, "1.5"),
        (None, ""),
        (Decimal("Infinity"), "Infinity"),
        (True, "True"),
    ],
)
def test_a_whole_number_is_given_without_decimals(value, written):
    assert narration.result_text("select 1", ["n"], [[value]], truncated=False).endswith(f"\nn\n{written}")


def test_an_engine_by_api_writes_with_its_client_only():
    local, remote = Chat(), Chat()
    narrator = narration.Narrator(local, remote)
    narrator.explain("?", "s", "f", engine="copilote-api", local_model="qwen")
    assert [model for model, _ in remote.calls] == [llm.GROQ.model] and local.calls == []
    narrator.explain("?", "s", "f", engine="copilote-local", local_model="qwen")
    assert [model for model, _ in local.calls] == ["qwen"] and len(remote.calls) == 1
    with pytest.raises(llm.LlmUnavailable):  # local mode: no client of an API
        narration.Narrator(local).explain("?", "s", "f", engine="copilote-api", local_model="qwen")


def test_each_model_of_the_api_replaces_the_other_at_its_limit():
    result = ("select 1", ["n"], [[1]], False)
    way = {"engine": "copilote-api", "local_model": "qwen"}
    first, second = narration.API_WRITERS
    main, writer = Chat("main"), Chat("writer")
    narrator = narration.Narrator(Chat("local"), main, {first: writer, second: Chat("second")})
    assert narrator.answer("?", *result, **way) == narration.Told("writer", first)
    assert main.calls == []  # the requests of the main model are left to the SQL
    assert narrator.explain("?", "s", "f", **way) == narration.Told("main", llm.GROQ.model)
    limited = Chat(error=llm.RateLimited(60.0))
    assert narration.Narrator(None, main, {first: limited, second: writer}).answer("?", *result, **way).model == second
    assert narration.Narrator(None, main, {first: limited, second: limited}).answer("?", *result, **way).text == "main"
    assert narration.Narrator(None, limited, {first: writer}).explain("?", "s", "f", **way).model == first
    down = Chat(error=llm.LlmUnavailable("x"))
    with pytest.raises(llm.RateLimited):  # the first failure, which says when to try again; never the local model
        narration.Narrator(Chat("local"), limited, {first: down}).explain("?", "s", "f", **way)


@pytest.mark.parametrize(
    ("written", "kept"),
    [
        ("Il y en a 3.\n\narticle | n\nLampe | 3", "Il y en a 3."),
        ("Il y en a 3.\n| article | n |\n|---|---|\n| Lampe | 3 |", "Il y en a 3."),
        ("article | n\nLampe | 3", "article | n\nLampe | 3"),  # nothing else: kept
        ("L'article a deux noms :\n- Lampe | Lampadaire", "L'article a deux noms :\n- Lampe | Lampadaire"),
    ],
)
def test_the_table_copied_after_the_sentence_is_cut(written, kept):
    narrator = narration.Narrator(Chat(written))
    told = narrator.answer("?", "select 1", ["article", "n"], [["Lampe", 3]], False, engine="hybride", local_model="q")
    assert told.text == kept


def test_the_journal_tells_the_data_from_the_question():
    messages = [{"role": "system", "content": "r"}, {"role": "user", "content": "q"}, {"role": "user", "content": "ddd"}]
    natures = [nature for nature, _ in llm.classify_parts(messages)]
    assert natures[1:] == ["question", "résultat ou faits (réponse rédigée)"]


def test_a_model_is_explained_from_its_facts_which_the_registry_does_not_keep():
    chat, journal = Chat("Parce que les ventes montent."), Registry()
    with api(chat, journal=journal) as client:
        response = client.post("/v1/explain", json=EXPLAIN, headers=AUTH)
        assert client.post("/v1/explain", json=EXPLAIN).status_code == 401
    found = response.json()
    assert (response.status_code, found["reponse"]) == (200, "Parce que les ventes montent.")
    assert EXPLAIN["faits"] in chat.calls[0][1][2]["content"]
    (entry,) = journal.entries
    assert (entry.question, entry.engine) == ("[Régression · Lampe] Pourquoi ?", "explication")
    assert EXPLAIN["faits"] not in repr(entry) and "montent" not in repr(entry)


def test_an_explanation_that_fails_is_an_error_with_its_line():
    journal = Registry()
    with api(Chat(text=" "), journal=journal) as client:
        assert client.post("/v1/explain", json=EXPLAIN, headers=AUTH).status_code == 503
    assert [entry.error for entry in journal.entries] == ["LlmUnavailable"]
