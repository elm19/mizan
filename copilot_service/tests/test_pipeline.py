"""Pipeline Text-to-SQL de CP-02 : BM25, sélection, correction et trace (CP-02, lot 2).

Sans base et sans modèle (plan CP-02, étape 2.1) : un faux client tient lieu d'Ollama et un faux exécuteur
tient lieu du bac à sable. Les scores BM25 sont calculés à la main sur trois documents ; la sélection des vues
s'appuie sur les commentaires lus dans les migrations. Rien ici ne touche PostgreSQL ni Ollama.
"""

import json
import math
from types import SimpleNamespace

import pytest
from mizan_text2sql import llm, pipeline, prompts, sandbox

# --- Faux client et faux exécuteur ------------------------------------------


def _reply(text: str) -> llm.Reply:
    return llm.Reply(
        text=text,
        tool_calls=(),
        prompt_tokens=11,
        eval_tokens=22,
        total_duration=0.5,
        load_duration=0.0,
        prompt_eval_duration=0.1,
        eval_duration=0.4,
        model="m",
        done_reason="stop",
    )


class FakeClient:
    """Returns scripted replies and keeps the messages of each call, to inspect the prompts."""

    def __init__(self, texts):
        self.texts = list(texts)
        self.calls: list[list[dict]] = []
        self.options: list = []

    def chat(self, model, messages, *, options, tools=None):
        self.calls.append([dict(message) for message in messages])
        self.options.append(options)
        return _reply(self.texts[len(self.calls) - 1])


def runner(*, rows=(("ok",),), bad="ÉCHEC"):
    """A fake executor: raises on a query that holds ``bad``, else returns ``rows`` (empty stays empty)."""

    def run(sql, companies):
        if bad in sql:
            raise sandbox.Refused(sandbox.Rule.DATABASE, "colonne inconnue boum")
        return sandbox.Result(["c"], list(rows), sql, 0.0, False)

    return run


def _example(question, sql, views):
    return pipeline.Example(question=question, sql=sql, views=tuple(views))


DESCRIPTIONS = prompts.view_descriptions()


# --- BM25 (étape 2.1) -------------------------------------------------------


def test_bm25_scores_computed_by_hand() -> None:
    """Three documents, query ``chat``: scores by hand, k1=1.5, b=0.75, idf=ln(1+(N-df+0.5)/(df+0.5))."""
    index = pipeline.Bm25(["chat chat chien", "chat chien oiseau", "oiseau"])
    scores = index.scores("chat")
    # N=3, df(chat)=2, idf=ln(1.6)=0.470004 ; avgdl=7/3.
    idf = math.log(1 + 1.5 / 2.5)
    b_len3 = 1 - 0.75 + 0.75 * 3 / (7 / 3)  # 1.214286
    doc0 = idf * 2 * 2.5 / (2 + 1.5 * b_len3)  # 0.6150
    doc1 = idf * 1 * 2.5 / (1 + 1.5 * b_len3)  # 0.4165
    assert scores[0] == pytest.approx(doc0, abs=1e-4)
    assert scores[1] == pytest.approx(doc1, abs=1e-4)
    assert scores[2] == 0.0
    assert index.top("chat", 2) == [0, 1]


def test_bm25_normalizes_accents_and_case() -> None:
    """A query compares to documents after folding case and stripping accents."""
    index = pipeline.Bm25(["Référence de l'ARTICLE", "quantité livrée"])
    assert index.top("reference article", 1) == [0]
    assert pipeline.normalize_text("La Référence d'un Article") == ["reference", "article"]


def test_bm25_breaks_ties_by_document_order() -> None:
    """Two identical documents score the same: the lower index comes first (étape 2.1)."""
    index = pipeline.Bm25(["chat chien", "chat chien", "oiseau"])
    assert index.top("chat", 2) == [0, 1]


# --- Sélection des vues (étape 2.1) -----------------------------------------


def test_view_selection_keeps_the_closest_view() -> None:
    """The distinctive vocabulary of a question selects its view, by the migration comments."""
    index = pipeline.ViewIndex(DESCRIPTIONS)
    assert "v_ventes_jour" in index.select("Quantités livrées à ses clients en octobre 2026", 1)
    assert "v_fournisseurs_perf" in index.select("Taux de ponctualité du fournisseur Wood Corner", 1)
    assert "v_stock_niveau" in index.select("Articles dont le stock est réservé dans l'entrepôt", 1)


def test_view_selection_adds_the_views_of_the_examples() -> None:
    """A view read by a retained example is kept, even outside the top-k (décision 7)."""
    index = pipeline.ViewIndex(DESCRIPTIONS)
    selected = index.select("Quantités livrées à ses clients", 1, extra=["v_commandes_en_cours"])
    assert "v_ventes_jour" in selected
    assert "v_commandes_en_cours" in selected


def test_view_selection_returns_views_in_canonical_order() -> None:
    """The selection is a subset of ``PROMPT_VIEWS``, in the order of that tuple (reproducibility)."""
    index = pipeline.ViewIndex(DESCRIPTIONS)
    selected = index.select("stock livré fournisseur", 3)
    assert selected == [view for view in prompts.PROMPT_VIEWS if view in selected]


def test_view_selection_never_gives_a_view_out_of_the_prompts() -> None:
    """C stays the system measured (plan CP-01, decision 4): its selection ignores ``v_propositions``."""
    index = pipeline.ViewIndex(DESCRIPTIONS)
    question = (
        "Propositions de l'agent, confiance et décisions de l'acheteur : état, quantité proposée, motif"
    )
    assert index.select(question, 5) == list(prompts.PROMPT_VIEWS)
    assert "v_propositions" not in index.select(question, 1, extra=["v_propositions"])
    assert index.index.count == 5  # the weights of BM25 count the documents: a sixth view would move them


def test_view_recall_rises_with_k() -> None:
    """Recall over fabricated questions never falls as k grows (étape 2.2 measures it for k=1,2,3)."""
    questions = [
        SimpleNamespace(question="Quantités livrées à ses clients", views=("v_ventes_jour",)),
        SimpleNamespace(question="Taux de ponctualité du fournisseur", views=("v_fournisseurs_perf",)),
        SimpleNamespace(question="Stock réservé dans l'entrepôt", views=("v_stock_niveau",)),
    ]
    view_index = pipeline.ViewIndex(DESCRIPTIONS)
    example_index = pipeline.ExampleIndex([])
    recalls = [pipeline.view_recall(questions, view_index, example_index, k) for k in (1, 2, 3)]
    assert recalls[0] <= recalls[1] <= recalls[2]
    assert recalls[2] == pytest.approx(1.0)


# --- Sélection des exemples (étape 2.1) -------------------------------------


EXAMPLES = [
    _example("Combien d'unités livrées en octobre", "select 1", ["v_ventes_jour"]),
    _example("Quantités livrées aux clients en mai", "select 2", ["v_ventes_jour"]),
    _example("Prix unitaire d'achat de l'article", "select 3", ["v_achats_lignes"]),
    _example("Délai moyen de réception du fournisseur", "select 4", ["v_fournisseurs_perf"]),
]


def test_example_selection_keeps_the_three_closest() -> None:
    """The three examples closest to the question, by BM25 over their text (décision 7)."""
    index = pipeline.ExampleIndex(EXAMPLES)
    chosen = index.select("Combien d'unités livrées aux clients", 3)
    assert len(chosen) == 3
    assert chosen[0].question in {EXAMPLES[0].question, EXAMPLES[1].question}


def test_a_question_is_never_its_own_example() -> None:
    """Leave-one-out on the development set: the asked question is excluded from its examples."""
    index = pipeline.ExampleIndex(EXAMPLES)
    chosen = index.select(EXAMPLES[0].question, 3)
    assert all(example.question != EXAMPLES[0].question for example in chosen)
    assert len(chosen) == 3


# --- Correction (étape 2.1) -------------------------------------------------


def test_correction_retries_at_most_twice_then_succeeds() -> None:
    """A model that fails then succeeds: two corrections at most, the error fed back (décision 7)."""
    client = FakeClient(["```sql\nselect ÉCHEC\n```", "```sql\nselect 1\n```"])
    pipe = pipeline.Pipeline("m", EXAMPLES, client=client, run=runner(), descriptions=DESCRIPTIONS)
    assert pipe.answer("Quantités livrées", [1]) == "select 1"
    assert len(pipe.last_answer.attempts) == 2
    assert pipe.last_answer.attempts[0].error and pipe.last_answer.attempts[1].error is None
    # The correction invite holds the faulty query and the error message (étape 2.1).
    correction = "\n".join(message["content"] for message in client.calls[1])
    assert "select ÉCHEC" in correction
    assert "boum" in correction


def test_none_after_three_failures() -> None:
    """Three queries that all fail: ``answer`` abstains with None (décision 7)."""
    client = FakeClient(["```sql\nselect ÉCHEC\n```"] * 3)
    pipe = pipeline.Pipeline("m", EXAMPLES, client=client, run=runner(), descriptions=DESCRIPTIONS)
    assert pipe.answer("Quantités livrées", [1]) is None
    assert len(pipe.last_answer.attempts) == 3
    assert len(client.calls) == 3


def test_an_empty_result_is_not_an_error() -> None:
    """A query that runs and returns no row is accepted, without a correction (décision 7)."""
    client = FakeClient(["```sql\nselect 1 where false\n```"])
    pipe = pipeline.Pipeline("m", EXAMPLES, client=client, run=runner(rows=()), descriptions=DESCRIPTIONS)
    assert pipe.answer("Quantités livrées", [1]) == "select 1 where false"
    assert len(pipe.last_answer.attempts) == 1
    assert len(client.calls) == 1


def test_without_correction_a_failure_stops_at_once() -> None:
    """The ablation without correction tries once and abstains on an error (étape 2.2)."""
    client = FakeClient(["```sql\nselect ÉCHEC\n```", "```sql\nselect 1\n```"])
    pipe = pipeline.Pipeline(
        "m", EXAMPLES, client=client, run=runner(), descriptions=DESCRIPTIONS, correct=False
    )
    assert pipe.answer("Quantités livrées", [1]) is None
    assert len(client.calls) == 1


# --- Trace et invites (étape 2.1) -------------------------------------------


def test_trace_gives_views_examples_attempts_and_final_sql() -> None:
    """The ``Answer`` trace carries the views, the examples, each attempt and the final SQL (décision 7)."""
    client = FakeClient(["```sql\nselect 1\n```"])
    pipe = pipeline.Pipeline("m", EXAMPLES, client=client, run=runner(), descriptions=DESCRIPTIONS)
    pipe.answer("Quantités livrées aux clients", [1])
    trace = pipe.last_answer
    assert "v_ventes_jour" in trace.views
    assert 0 < len(trace.examples) <= 3
    assert len(trace.attempts) == 1 and trace.attempts[0].sql == "select 1"
    assert trace.sql == "select 1"


def test_no_result_row_ever_enters_a_prompt_even_after_an_error() -> None:
    """The executed rows never reach the model, neither at first nor in a correction (étape 2.1)."""
    secret = "LIGNE-SECRÈTE-42"
    client = FakeClient(["```sql\nselect ÉCHEC\n```", "```sql\nselect 1\n```"])
    pipe = pipeline.Pipeline(
        "m", EXAMPLES, client=client, run=runner(rows=((secret,),)), descriptions=DESCRIPTIONS
    )
    pipe.answer("Quantités livrées", [1])
    for call in client.calls:
        assert all(secret not in message["content"] for message in call)


def test_the_ablation_without_examples_sends_no_example() -> None:
    """The ablation without examples builds no example turn (étape 2.2)."""
    client = FakeClient(["```sql\nselect 1\n```"])
    pipe = pipeline.Pipeline(
        "m", EXAMPLES, client=client, run=runner(), descriptions=DESCRIPTIONS, use_examples=False
    )
    pipe.answer("Quantités livrées aux clients", [1])
    assert pipe.last_answer.examples == ()


def test_the_ablation_with_all_views_keeps_every_view() -> None:
    """The ablation with all views skips the BM25 view selection (étape 2.2)."""
    client = FakeClient(["```sql\nselect 1\n```"])
    pipe = pipeline.Pipeline(
        "m", EXAMPLES, client=client, run=runner(), descriptions=DESCRIPTIONS, all_views=True
    )
    pipe.answer("Quantités livrées", [1])
    assert pipe.last_answer.views == prompts.PROMPT_VIEWS


# --- Réponse sans SQL terminale (revue du lot 2, suite 1) -------------------


def test_a_reply_without_sql_is_terminal_with_a_single_attempt() -> None:
    """Une réponse sans requête est terminale : une seule tentative, aucune relance (revue lot 2, suite 1)."""
    client = FakeClient(["Je ne sais pas écrire cette requête."])  # aucun bloc ```sql```
    pipe = pipeline.Pipeline("m", EXAMPLES, client=client, run=runner(), descriptions=DESCRIPTIONS)
    assert pipe.answer("Quantités livrées", [1]) is None
    assert len(client.calls) == 1  # pas de relance : une réponse sans SQL ne se corrige pas
    assert len(pipe.last_answer.attempts) == 1 and pipe.last_answer.attempts[0].sql is None


# --- Tirage unique pour la confiance de CP-04 (lot 3) -----------------------


def test_draw_runs_one_seed_and_returns_the_executed_result() -> None:
    """``draw`` lance un tirage à une graine et rend la trace et le résultat exécuté (décision 8, lot 3)."""
    client = FakeClient(["```sql\nselect 1\n```"])
    pipe = pipeline.Pipeline(
        "m", EXAMPLES, client=client, run=runner(rows=(("x",),)), descriptions=DESCRIPTIONS
    )
    trace, result = pipe.draw("Quantités livrées aux clients", [1], seed=4, temperature=0.7)
    assert trace.sql == "select 1"
    assert result is not None and result.rows == [("x",)]
    assert client.options[-1].seed == 4 and client.options[-1].temperature == pytest.approx(0.7)


def test_draw_returns_no_result_on_a_persistent_error() -> None:
    """Un tirage dont toutes les tentatives échouent rend un résultat None (décision 8, lot 3)."""
    client = FakeClient(["```sql\nselect ÉCHEC\n```"] * 3)
    pipe = pipeline.Pipeline("m", EXAMPLES, client=client, run=runner(), descriptions=DESCRIPTIONS)
    trace, result = pipe.draw("Quantités livrées", [1], seed=2, temperature=0.7)
    assert trace.sql is None and result is None


# --- Corrections de la revue : last_answer sur une erreur du modèle (point 2) --


class RaisingClient:
    """Succeeds, then raises ``llm.LlmTimeout`` on the ``raise_on`` call, to test a model error mid-answer."""

    def __init__(self, raise_on: int) -> None:
        self.calls = 0
        self.raise_on = raise_on

    def chat(self, model, messages, *, options, tools=None):
        self.calls += 1
        if self.calls == self.raise_on:
            raise llm.LlmTimeout("le modèle n'a pas répondu")
        return _reply("```sql\nselect 1\n```")


def test_last_answer_is_the_current_question_on_a_model_error() -> None:
    """Sur une ``llm.LlmError``, ``last_answer`` porte la question COURANTE, pas la précédente (point 2)."""
    client = RaisingClient(raise_on=2)  # la 1re question réussit, la 2e lève
    pipe = pipeline.Pipeline("m", EXAMPLES, client=client, run=runner(), descriptions=DESCRIPTIONS)
    pipe.answer("Première question sur les livraisons", [1])
    assert pipe.last_answer.question == "Première question sur les livraisons"
    with pytest.raises(llm.LlmTimeout):
        pipe.answer("Deuxième question sur les livraisons", [1])
    assert pipe.last_answer.question == "Deuxième question sur les livraisons"  # la courante, pas la 1re


# --- pipeline-arctic : gabarit « raisonnement », 1 024 jetons, une requête gloutonne (QR2, décision 4) ---


def test_the_reasoning_pipeline_asks_once_greedily_with_1024_tokens() -> None:
    """Une seule requête (N = 1), gloutonne, gabarit « raisonnement » et 1 024 jetons de génération."""
    client = FakeClient(["Je raisonne : les livraisons sont dans v_ventes_jour.\n```sql\nselect 1\n```"])
    pipe = pipeline.Pipeline(
        "arctic",
        EXAMPLES,
        client=client,
        run=runner(),
        descriptions=DESCRIPTIONS,
        template=prompts.REASONING,
        num_predict=llm.NUM_PREDICT_REASONING,
    )
    assert pipe.answer("Quantités livrées aux clients", [1]) == "select 1"
    assert len(client.calls) == 1
    options = client.options[0]
    assert (options.temperature, options.seed, options.num_predict, options.num_ctx) == (0.0, 0, 1024, 4096)
    assert "Raisonne pas à pas" in client.calls[0][0]["content"]


def test_the_default_template_of_the_pipeline_stays_sql_only() -> None:
    client = FakeClient(["```sql\nselect 1\n```"])
    pipe = pipeline.Pipeline("m", EXAMPLES, client=client, run=runner(), descriptions=DESCRIPTIONS)
    pipe.answer("Quantités livrées aux clients", [1])
    assert pipe.template == prompts.SQL_ONLY
    assert "Raisonne" not in client.calls[0][0]["content"]


def test_a_prompt_that_leaves_no_room_for_1024_tokens_is_refused_before_the_send(monkeypatch) -> None:
    """L'invite et la génération tiennent dans 4 096 jetons, sinon ``PromptTooLong``, sans rien envoyer."""
    sent = []
    monkeypatch.setattr(llm.Client, "_post", lambda self, path, payload: sent.append(payload))
    pipe = pipeline.Pipeline(
        "arctic",
        EXAMPLES,
        client=llm.Client(),
        run=runner(),
        descriptions=DESCRIPTIONS,
        template=prompts.REASONING,
        num_predict=llm.NUM_PREDICT_REASONING,
    )
    with pytest.raises(llm.PromptTooLong):
        pipe.answer("Quantités livrées " + "très " * 2500 + "?", [1])
    assert sent == []
    assert pipe.last_answer.question.startswith("Quantités livrées")  # the trace of the question is kept


def test_the_budget_of_tokens_follows_the_template_unless_given() -> None:
    """Revue de code : le gabarit « raisonnement » garde 1 024 jetons sans qu'on les redonne."""
    reasoning = pipeline.Pipeline(
        "arctic", EXAMPLES, client=FakeClient([]), run=runner(), template=prompts.REASONING
    )
    assert reasoning.num_predict == llm.NUM_PREDICT_REASONING
    assert pipeline.Pipeline("m", EXAMPLES, client=FakeClient([]), run=runner()).num_predict == 384
    given = pipeline.Pipeline("m", EXAMPLES, client=FakeClient([]), run=runner(), num_predict=4096)
    assert given.num_predict == 4096


# --- Suite S10 de QR2 (SEC-06) : le message d'erreur envoyé à une API ---------

VALUE = "Chaise de bureau FURN_7777"  # une valeur de la vue, que PostgreSQL cite dans son message
DATA_ERROR = f'invalid input syntax for type integer: "{VALUE}"'
CAST = "```sql\nselect article::int from v_stock_niveau\n```"


class RecordingApi(llm.ApiClient):
    """An API client whose sends stay in memory: each payload, serialized as the provider would receive it."""

    def __init__(self, text: str, journal: llm.Journal) -> None:
        super().__init__(llm.GROQ, mode="api", key="cle-de-test", journal=journal)
        self.text = text
        self.sent: list[str] = []

    def _post(self, key, payload):
        self.sent.append(json.dumps(payload, ensure_ascii=False))
        choice = {"message": {"content": self.text}, "finish_reason": "stop"}
        return 200, {"model": llm.GROQ.model, "choices": [choice], "usage": {}}, {}


def refusing(message: str, sqlstate: str | None, rule=sandbox.Rule.DATABASE):
    """A fake sandbox whose every query is refused as PostgreSQL (or the analysis) would refuse it."""

    def run(sql, companies):
        raise sandbox.Refused(rule, message, sqlstate=sqlstate)

    return run


@pytest.mark.parametrize(
    ("message", "sqlstate"),
    [
        (DATA_ERROR, "22P02"),
        (f'date/time field value out of range: "{VALUE}"', "22008"),
        (f"Key (reference)=({VALUE}) already exists.", "23505"),
        (f"date too large (after year 10K): '{VALUE}'", "22000"),  # raised by psycopg itself
    ],
)
def test_in_api_mode_a_data_error_is_sent_as_its_sqlstate_only(message, sqlstate) -> None:
    """``select article::int``: no value of the view leaves, neither in the sends nor in the journal."""
    journal = llm.Journal()
    client = RecordingApi(CAST, journal)
    pipe = pipeline.Pipeline(
        llm.GROQ.model, EXAMPLES, client=client, run=refusing(message, sqlstate), descriptions=DESCRIPTIONS
    )
    assert pipe.answer("Stock en main de chaque article, en entier", [1]) is None
    assert len(client.sent) == 3  # the query, then two corrections
    for sent in client.sent:
        assert VALUE not in sent and message not in sent
    generic = f"database: SQLSTATE {sqlstate} : une valeur lue ne convient pas à la requête"
    assert all(generic in sent for sent in client.sent[1:])
    assert VALUE not in json.dumps(journal.entries, ensure_ascii=False)
    assert [part["nature"] for part in journal.entries[-1]["parties"]][-1] == "message d'erreur (correction)"


@pytest.mark.parametrize(
    ("rule", "message", "sqlstate"),
    [
        (sandbox.Rule.DATABASE, 'column "inexistante" does not exist', "42703"),
        (sandbox.Rule.DATABASE, "canceling statement due to statement timeout", "57014"),
        (sandbox.Rule.COLUMN, "Unknown column: inexistante", None),  # a refusal of the analysis
    ],
)
def test_in_api_mode_any_other_error_keeps_its_message(rule, message, sqlstate) -> None:
    client = RecordingApi("```sql\nselect inexistante from v_stock_niveau\n```", llm.Journal())
    pipe = pipeline.Pipeline(
        llm.GROQ.model,
        EXAMPLES,
        client=client,
        run=refusing(message, sqlstate, rule),
        descriptions=DESCRIPTIONS,
    )
    pipe.answer("Stock en main", [1])
    assert all(
        json.dumps(f"Erreur : {rule}: {message}", ensure_ascii=False)[1:-1] in sent
        for sent in client.sent[1:]
    )


@pytest.mark.parametrize(
    ("message", "sqlstate"),
    [(DATA_ERROR, "22P02"), ('column "inexistante" does not exist', "42703")],
)
def test_in_local_mode_the_error_keeps_its_message(message, sqlstate) -> None:
    """Local mode does not change: the message goes as today, to the model of the station."""
    client = FakeClient([CAST] * 3)
    pipe = pipeline.Pipeline(
        "m", EXAMPLES, client=client, run=refusing(message, sqlstate), descriptions=DESCRIPTIONS
    )
    pipe.answer("Stock en main de chaque article, en entier", [1])
    refusal = str(sandbox.Refused(sandbox.Rule.DATABASE, message))
    expected = prompts.correction_messages(
        client.calls[0], faulty_sql="select article::int from v_stock_niveau", error=refusal
    )
    assert client.calls[1] == expected
