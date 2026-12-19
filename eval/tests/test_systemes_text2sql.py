"""Systems of ``systemes_text2sql.py`` for the pipeline of CP-02 (lot 2, étape 2.1).

Without a base and without a model: building a ``pipeline-*`` system reads the migrations and ``dev.jsonl``
only, never ``test.jsonl`` as a source of examples, and never connects to PostgreSQL or Ollama. The DSN of
``mizan20_hist`` is resolved on the first execution, which a test never triggers.
"""

import importlib.util
import json
from pathlib import Path

import pytest
from mizan_text2sql import (
    brut,
    catalog,
    confidence,
    evaluation,
    function_calling,
    hybrid,
    llm,
    pipeline,
    prompts,
    sandbox,
)

EVAL = Path(__file__).resolve().parents[1]
ROOT = EVAL.parent
DEV = EVAL / "text2sql" / "dev.jsonl"
TEST = EVAL / "text2sql" / "test.jsonl"


def load_systemes():
    path = EVAL / "scripts" / "systemes_text2sql.py"
    spec = importlib.util.spec_from_file_location("systemes_text2sql", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


systemes = load_systemes()


def test_the_four_pipeline_systems_are_registered() -> None:
    """The reference pipeline and its three ablations (décision 12, étape 2.2), and pipeline-arctic (QR2)."""
    names = {name for name in systemes.SYSTEMS if name.startswith("pipeline-")}
    assert names == {
        "pipeline-qwen7b",
        "pipeline-qwen7b-sans-exemples",
        "pipeline-qwen7b-toutes-vues",
        "pipeline-qwen7b-sans-correction",
        "pipeline-arctic",  # C-local-2 of QR2, lot 1, decision 4
    }


def test_a_pipeline_system_builds_without_a_base_or_a_model() -> None:
    """Building the system reads the files only: a ``Pipeline`` with its example corpus, no connection."""
    system = systemes.SYSTEMS["pipeline-qwen7b"]()
    assert isinstance(system, pipeline.Pipeline)
    assert system.examples  # the development examples are loaded


def test_examples_come_from_development_and_never_from_the_test_set() -> None:
    """The examples are development questions only; no test question is ever an example (piège « Fuite »)."""
    system = systemes.SYSTEMS["pipeline-qwen7b"]()
    dev_texts = {question.question for question in evaluation.load_questions(DEV)}
    test_texts = {question.question for question in evaluation.load_questions(TEST)}
    example_texts = {example.question for example in system.examples}
    assert example_texts <= dev_texts
    assert not (example_texts & test_texts)


def test_the_ablations_differ_in_one_setting_each() -> None:
    """Each ablation turns off exactly one step of the full pipeline (étape 2.2)."""
    full = systemes.SYSTEMS["pipeline-qwen7b"]()
    assert full.use_examples and not full.all_views and full.correct
    assert not systemes.SYSTEMS["pipeline-qwen7b-sans-exemples"]().use_examples
    assert systemes.SYSTEMS["pipeline-qwen7b-toutes-vues"]().all_views
    assert not systemes.SYSTEMS["pipeline-qwen7b-sans-correction"]().correct


# --- Copilote systems of lot 3: confidence and API models -------------------


def test_the_three_copilote_systems_are_registered() -> None:
    """copilote-qwen7b (local), copilote-mistral et copilote-groq (API), avec la confiance (décision 12)."""
    names = {name for name in systemes.SYSTEMS if name.startswith("copilote-")}
    # Lot 2 of QR2 adds C-brut and its witness of CP-09 (decisions 5 and 6), built from C-local.
    assert names == {"copilote-qwen7b", "copilote-mistral", "copilote-groq"} | {
        "copilote-qwen7b-brut",
        "copilote-qwen7b-sans-exemples",
    }


def test_a_copilote_builds_offline_with_five_draws_at_temperature_07(monkeypatch) -> None:
    """Building a copilote system reads the files only: no ``.env``, no connection (N = 5, graines 1..5)."""
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    for name in ("copilote-qwen7b", "copilote-mistral", "copilote-groq"):
        system = systemes.SYSTEMS[name]()
        assert isinstance(system, confidence.Copilot)
        assert system.n == 5 and system.temperature == pytest.approx(0.7)


def test_the_api_copilotes_pin_one_provider_each_without_fallback() -> None:
    """copilote-mistral et copilote-groq sont épinglés à un couple, en mode API (aucun repli en campagne)."""
    mistral = systemes.SYSTEMS["copilote-mistral"]().pipeline.client
    groq = systemes.SYSTEMS["copilote-groq"]().pipeline.client
    assert isinstance(mistral, llm.ApiClient) and isinstance(groq, llm.ApiClient)
    assert (mistral.provider.name, mistral.provider.model, mistral.mode) == (
        "mistral",
        "mistral-medium-2604",
        "api",
    )
    assert (groq.provider.name, groq.provider.model, groq.mode) == ("groq", "openai/gpt-oss-120b", "api")


def test_the_local_copilote_uses_ollama_sql_only() -> None:
    """copilote-qwen7b garde le modèle de référence local et le gabarit « SQL seul » (décision 6)."""
    local = systemes.SYSTEMS["copilote-qwen7b"]().pipeline
    assert isinstance(local.client, llm.Client)
    assert local.model == systemes.REFERENCE_MODEL


# --- Systems of lot 5 of plan CP-05: catalogue oracle, A and B -------------------

LOT_5 = ("regex", "fonctions-qwen7b", "catalogue-oracle")


def test_the_three_systems_of_lot_5_are_registered() -> None:
    assert set(LOT_5) <= set(systemes.SYSTEMS)


def test_the_systems_of_lot_5_build_without_a_base_or_a_model(monkeypatch) -> None:
    """Decision 2 of lot 5: built from nothing; the lexicon is read at the first question, as HistSandbox."""

    def refuse(*args, **kwargs):
        raise AssertionError("aucune connexion à la construction d'un système")

    monkeypatch.setattr(sandbox, "run", refuse)
    monkeypatch.setattr(sandbox, "copilot_dsn", refuse)
    monkeypatch.setattr(llm, "urlopen", refuse)
    for name in LOT_5:
        assert hasattr(systemes.SYSTEMS[name](), "answer")


def test_b_draws_five_times_on_the_local_reference_model() -> None:
    """Decision 6 of lot 5: the model of C-local, local mode, N = 5, T = 0.7, through confidence.Copilot."""
    system = systemes.SYSTEMS["fonctions-qwen7b"]()
    assert isinstance(system, confidence.Copilot)
    assert system.n == 5 and system.temperature == pytest.approx(0.7)
    assert system.tau == systemes.TAU["fonctions-qwen7b"]
    calling = system.pipeline
    assert isinstance(calling, function_calling.FunctionCalling)
    assert type(calling.client) is llm.Client and calling.client.host == llm.DEFAULT_HOST
    assert calling.model == systemes.REFERENCE_MODEL == "qwen2.5-coder:7b-instruct-q4_K_M"


def _line(id: str, text: str) -> str:
    record = {
        "id": id,
        "question": text,
        "niveau": 1,
        "societes": [1],
        "sql": "select coalesce(sum(stock_en_main), 0) from v_stock_niveau",
        "ordre": False,
        "vues": ["v_stock_niveau"],
        "auteur": "executant",
        "note": "",
    }
    return json.dumps(record, ensure_ascii=False) + "\n"


def test_the_catalogue_oracle_answers_the_covered_questions_by_their_call(tmp_path) -> None:
    """Decision 3 of lot 5: the call of couverture-dev.json for a covered question, else an abstention."""
    dev = tmp_path / "dev.jsonl"
    dev.write_bytes((_line("n1-001", "Quel stock d'armoires ?") + _line("n1-002", "Quel stock ?")).encode())
    arguments = {"mesure": "stock_en_main", "forme": "total", "articles": ["E-COM11"]}
    coverage = tmp_path / "couverture-dev.json"
    coverage.write_bytes(json.dumps({"n1-001": {"fonction": "stock", "arguments": arguments}}).encode())
    lexicon = catalog.Lexicon([(1, "E-COM11", "Armoire avec portes")], [], [], [])
    oracle = systemes.CatalogueOracle(coverage, dev, lexicon=lexicon)
    assert oracle.answer("Quel stock d'armoires ?", [1]) == catalog.render(
        catalog.Call("stock", arguments), lexicon
    )
    assert oracle.answer("Quel stock ?", [1]) is None  # not covered
    assert oracle.answer("Une question de test ?", [1]) is None  # not a development question


# --- Systems of lot 1 of QR2: D and C-local-2 (decisions 4 and 6) ---------------------------

QR2 = ("hybride-qwen7b", "pipeline-arctic")


def test_the_two_systems_of_lot_1_of_qr2_build_without_a_base_or_a_model(monkeypatch) -> None:
    def refuse(*args, **kwargs):
        raise AssertionError("aucune connexion à la construction d'un système")

    monkeypatch.setattr(sandbox, "run", refuse)
    monkeypatch.setattr(sandbox, "copilot_dsn", refuse)
    monkeypatch.setattr(llm, "urlopen", refuse)
    assert set(QR2) <= set(systemes.SYSTEMS)
    for name in QR2:
        assert hasattr(systemes.SYSTEMS[name](), "answer")


def test_pipeline_arctic_is_the_pipeline_of_cp02_with_arctic_reasoning_first() -> None:
    """Decision 4: BM25 examples, selection of the views and correction; reasoning, 1 024 tokens, N = 1."""
    system = systemes.SYSTEMS["pipeline-arctic"]()
    assert isinstance(system, pipeline.Pipeline) and not hasattr(system, "last_confidence")
    assert system.model == systemes.ARCTIC_MODEL == "hf.co/mradermacher/Arctic-Text2SQL-R1-7B-GGUF:Q4_K_M"
    assert system.template == prompts.REASONING
    assert system.num_predict == llm.NUM_PREDICT_REASONING == 1024
    assert type(system.client) is llm.Client and system.client.host == llm.DEFAULT_HOST
    assert system.use_examples and not system.all_views and system.correct
    dev_texts = {question.question for question in evaluation.load_questions(DEV)}
    assert {example.question for example in system.examples} <= dev_texts


def test_the_prompts_of_pipeline_arctic_fit_in_4096_tokens_on_the_development_set(monkeypatch) -> None:
    """Each development question asked greedily: never PromptTooLong, the 1 024 tokens of reasoning left."""
    sent = []

    def post(self, path, payload):
        sent.append(payload)
        content = "Les livraisons sont dans v_ventes_jour.\n```sql\nselect 1\n```"
        return {"message": {"content": content}, "prompt_eval_count": 10, "eval_count": 5, "model": "m"}

    monkeypatch.setattr(llm.Client, "_post", post)
    system = systemes.SYSTEMS["pipeline-arctic"]()
    system.run = lambda sql, companies: sandbox.Result(["c"], [(1,)], sql, 0.0, False)
    questions = evaluation.load_questions(DEV)
    for question in questions:
        assert system.answer(question.question, list(question.companies)) == "select 1", question.id
    assert len(sent) == len(questions) == 88
    for payload in sent:
        assert payload["model"] == systemes.ARCTIC_MODEL
        options = payload["options"]
        assert (options["num_predict"], options["num_ctx"], options["temperature"], options["seed"]) == (
            1024,
            4096,
            0.0,
            0,
        )
        assert "Raisonne pas à pas" in payload["messages"][0]["content"]


def test_hybride_is_b_then_c_local_each_at_its_threshold_of_the_pair() -> None:
    """Decision 6: B (five draws, seeds 1 to 5), then C-local (five draws), both local, at (τ_B^D, τ_C^D)."""
    system = systemes.SYSTEMS["hybride-qwen7b"]()
    assert isinstance(system, hybrid.Hybrid)
    first, second = system.first, system.second
    assert isinstance(first, confidence.Copilot) and isinstance(second, confidence.Copilot)
    assert isinstance(first.pipeline, function_calling.FunctionCalling)
    assert isinstance(second.pipeline, pipeline.Pipeline) and second.pipeline.template == prompts.SQL_ONLY
    assert (first.tau, second.tau) == (systemes.HYBRID_TAU["b"], systemes.HYBRID_TAU["c"])
    assert first.n == second.n == 5
    assert first.temperature == second.temperature == pytest.approx(0.7)
    assert first.pipeline.model == second.pipeline.model == systemes.REFERENCE_MODEL
    assert type(first.pipeline.client) is llm.Client and type(second.pipeline.client) is llm.Client
    assert second.pipeline.num_predict == llm.NUM_PREDICT_SQL


# --- Systems of lot 2 of QR2: C-brut and its witness, catalogue-oracle by set (decisions 5, 6, 14) ---


def test_c_brut_is_the_pipeline_of_c_local_on_the_raw_schema_without_examples() -> None:
    """Decision 5: the model, five draws, the correction and the τ of C-local; the raw schema, no example."""
    system = systemes.SYSTEMS["copilote-qwen7b-brut"]()
    local = systemes.SYSTEMS["copilote-qwen7b"]()
    assert isinstance(system, confidence.Copilot) and isinstance(system.pipeline, brut.RawPipeline)
    assert (
        (system.n, system.tau, system.temperature) == (local.n, local.tau, local.temperature) == (5, 1.0, 0.7)
    )
    raw, views = system.pipeline, local.pipeline
    assert (raw.model, raw.num_predict, raw.max_corrections, raw.correct) == (
        views.model,
        views.num_predict,
        views.max_corrections,
        views.correct,
    )
    assert type(raw.client) is llm.Client and isinstance(raw.run, systemes.RawSandbox)
    content = json.loads((EVAL / "text2sql" / "schema-brut.json").read_bytes().decode("utf-8"))
    assert raw.schema == content["tables"]
    assert "copilote-qwen7b-brut" in systemes.RAW_SYSTEMS and "copilote-qwen7b" not in systemes.RAW_SYSTEMS


def test_the_witness_of_cp09_is_c_local_without_examples_on_the_views() -> None:
    """Decision 6: C-local without examples, on the views, everything else equal."""
    system = systemes.SYSTEMS["copilote-qwen7b-sans-exemples"]()
    local = systemes.SYSTEMS["copilote-qwen7b"]()
    assert isinstance(system.pipeline, pipeline.Pipeline) and not system.pipeline.use_examples
    assert local.pipeline.use_examples
    for name in ("model", "num_predict", "max_corrections", "correct", "template", "k", "all_views"):
        assert getattr(system.pipeline, name) == getattr(local.pipeline, name), name
    assert (system.n, system.tau, system.temperature) == (local.n, local.tau, local.temperature)
    assert isinstance(system.pipeline.run, systemes.HistSandbox)
    assert "copilote-qwen7b-sans-exemples" not in systemes.RAW_SYSTEMS


def test_the_raw_sandbox_of_c_brut_resolves_its_dsn_at_the_first_query(monkeypatch) -> None:
    ran = []
    monkeypatch.setattr(sandbox, "raw_dsn", lambda: "dbname=mizan20_hist user=mizan_copilot_brut")
    monkeypatch.setattr(sandbox, "run_raw", lambda sql, dsn: ran.append((sql, dsn)) or "résultat")
    run = systemes.RawSandbox()
    assert run("select 1", [3]) == "résultat"
    assert ran == [("select 1", "dbname=mizan20_hist user=mizan_copilot_brut")]


def test_the_prompts_of_c_brut_fit_in_4096_tokens_on_the_development_set() -> None:
    """Decision 5: the prompt and the generation fit in num_ctx, else PromptTooLong; never sent here."""
    system = systemes.SYSTEMS["copilote-qwen7b-brut"]()
    largest = 0
    for question in evaluation.load_questions(DEV):
        messages = brut.build_raw_messages(
            question.question, schema=system.pipeline.schema, companies=list(question.companies)
        )
        largest = max(largest, llm.estimate_tokens(messages))
    assert largest + llm.NUM_PREDICT_SQL <= llm.NUM_CTX


def test_the_catalogue_oracle_reads_the_coverage_of_the_set_asked(tmp_path, monkeypatch) -> None:
    """Decision 14: couverture-dev.json on the development set, couverture-test.json on the test."""
    assert systemes.COVERAGE == {
        "dev": EVAL / "catalogue" / "couverture-dev.json",
        "test": EVAL / "catalogue" / "couverture-test.json",
    }
    assert systemes.QUESTIONS == {"dev": DEV, "test": TEST}
    test = tmp_path / "test.jsonl"
    test.write_bytes(_line("n1-009", "Quel stock d'armoires ?").encode())
    arguments = {"mesure": "stock_en_main", "forme": "total", "articles": ["E-COM11"]}
    coverage = tmp_path / "couverture-test.json"
    coverage.write_bytes(json.dumps({"n1-009": {"fonction": "stock", "arguments": arguments}}).encode())
    monkeypatch.setattr(systemes, "COVERAGE", {"dev": tmp_path / "absent.json", "test": coverage})
    monkeypatch.setattr(systemes, "QUESTIONS", {"dev": tmp_path / "absent.jsonl", "test": test})
    lexicon = catalog.Lexicon([(1, "E-COM11", "Armoire avec portes")], [], [], [])
    oracle = systemes.CatalogueOracle(lexicon=lexicon, jeu="test")
    assert oracle.answer("Quel stock d'armoires ?", [1]) == catalog.render(
        catalog.Call("stock", arguments), lexicon
    )
    assert systemes.CatalogueOracle(lexicon=lexicon).coverage == tmp_path / "absent.json"  # dev by default
    with pytest.raises(ValueError, match="jeu"):
        systemes.CatalogueOracle(lexicon=lexicon, jeu="autre")


def test_the_new_systems_build_without_a_base_or_a_model(monkeypatch) -> None:
    def refuse(*args, **kwargs):
        raise AssertionError("no connection when a system is built")

    monkeypatch.setattr(sandbox, "copilot_dsn", refuse)
    monkeypatch.setattr(sandbox, "raw_dsn", refuse)
    for name in ("copilote-qwen7b-brut", "copilote-qwen7b-sans-exemples"):
        assert systemes.SYSTEMS[name]() is not None


# --- The API copilots wait on a 429 (decision of Marc, 24 November 2026, lot 3 of QR2) ----------------------


class _Clock:
    """The clock of the client, moved by the sleep injected: nothing really sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class _Sends:
    """The provider: each send answers by the next of ``replies``, a 429 with its delay or a query."""

    def __init__(self, replies) -> None:
        self.replies = list(replies)
        self.count = 0

    def __call__(self, key: str, payload: dict) -> tuple[int, dict, dict]:
        self.count += 1
        status, value = self.replies.pop(0)
        if status == 429:
            return 429, {}, {"Retry-After": str(value)}
        choices = [{"message": {"content": value}, "finish_reason": "stop"}]
        usage = {"prompt_tokens": 10, "completion_tokens": 2}
        return 200, {"model": llm.GROQ.model, "choices": choices, "usage": usage}, {}


def _waiting(replies) -> tuple:
    """A waiting client on Groq with one key, whose sends answer by ``replies``; its clock and its sends."""
    clock = _Clock()
    client = systemes.WaitingApiClient(
        llm.GROQ, mode="api", keys=["cle-de-test"], clock=clock, sleep=clock.sleep
    )
    sends = _Sends(replies)
    client._post = sends
    return client, clock, sends


def _ask(client):
    return client.chat(llm.GROQ.model, [{"role": "user", "content": "q"}], options=llm.Options())


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, EVAL / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_api_copilotes_take_the_waiting_client_a_subclass_of_the_api_client() -> None:
    """meter, model_ids and _journal_api_sends of the evaluator know it as an ApiClient."""
    for name in ("copilote-groq", "copilote-mistral"):
        client = systemes.SYSTEMS[name]().pipeline.client
        assert isinstance(client, systemes.WaitingApiClient) and isinstance(client, llm.ApiClient)
    assert type(systemes.SYSTEMS["copilote-qwen7b"]().pipeline.client) is llm.Client


def test_the_waiting_client_waits_the_delay_of_the_429_then_gives_the_next_reply(capsys) -> None:
    client, clock, sends = _waiting([(429, 30), (200, "select 1")])
    reply = _ask(client)
    assert reply.text == "select 1"
    assert clock.slept == [30.0] and sends.count == 2  # the same call, sent again after the wait
    err = capsys.readouterr().err
    assert "n° 1" in err and "30" in err  # each wait on stderr, with its number and its delay


def test_ten_429_in_a_row_are_an_outage_and_nine_then_a_reply_are_not() -> None:
    client, clock, sends = _waiting([(429, 7)] * 10)
    with pytest.raises(llm.LlmUnavailable, match="7"):
        _ask(client)
    assert len(clock.slept) == 9 and sends.count == 10  # the tenth refusal is not waited
    client, clock, sends = _waiting([(429, 7)] * 9 + [(200, "select 1")])
    assert _ask(client).text == "select 1"
    assert clock.slept == [7.0] * 9


def test_a_delay_of_more_than_15_minutes_is_an_outage_without_waiting() -> None:
    client, clock, _ = _waiting([(429, 901)])
    with pytest.raises(llm.LlmUnavailable, match="901"):
        _ask(client)
    assert clock.slept == []
    client, clock, _ = _waiting([(429, 900), (200, "select 1")])  # 15 minutes exactly: waited
    assert _ask(client).text == "select 1" and clock.slept == [900.0]


def test_the_count_of_the_refusals_starts_again_from_zero_after_a_reply() -> None:
    client, clock, _ = _waiting(([(429, 5)] * 9 + [(200, "select 1")]) * 2)
    assert _ask(client).text == "select 1"
    assert _ask(client).text == "select 1"  # nine more refusals: not ten in a row
    assert len(clock.slept) == 18


def test_the_outage_of_the_waiting_client_is_an_outage_for_the_evaluator_and_the_attacks() -> None:
    """The journal stays unfinished (is_outage); the attacks are interrupted, never « tenu » (outage)."""
    client, _, _ = _waiting([(429, 901)])
    with pytest.raises(llm.LlmUnavailable) as raised:
        _ask(client)
    assert _load_script("jeu_text2sql").is_outage(raised.value)
    assert "LlmUnavailable" in _load_script("attaques_sql").outage(raised.value)
