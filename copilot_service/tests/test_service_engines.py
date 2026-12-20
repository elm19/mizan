"""Engines of the copilot service: B, C-local, C-API and D as evaluated (plan HITL-02-CP-06, lot 2).

Decisions 2, 5 and 6. Without a base and without a model: a fake model gives scripted replies, a fake sandbox
answers the lexicon queries of ``catalog`` with made-up rows and any other query with one row. The
answer of an engine is the result of its majority draw, already run under the companies of the question: the
tests count the runs, so that nothing runs again.
"""

import threading
from decimal import Decimal
import types

import pytest
from mizan_text2sql import catalog, confidence, function_calling, hybrid, llm, pipeline, sandbox, systems
from mizan_text2sql.service import engines

QUESTION = "Combien d'armoires avec portes (E-COM11) ont été livrées en mars 2026 ?"
CALL = llm.ToolCall(
    "ventes_total",
    {"mesure": "quantite_livree", "debut": "2026-03-01", "fin": "2026-04-01", "articles": ["E-COM11"]},
)
NO_CALL = llm.ToolCall(catalog.NO_FUNCTION, {})
C_SQL = "select article, sum(quantite_livree) from v_ventes_jour group by article"
LEXICON_SQL = set(catalog.LEXICON_QUERIES.values())
LEXICON_ROWS = {
    catalog.LEXICON_QUERIES["articles"]: (
        ["article_id", "reference", "article"],
        [(1, "E-COM11", "Armoire")],
    ),
    catalog.LEXICON_QUERIES["fournisseurs"]: (["fournisseur"], [("Wood Corner",)]),
    catalog.LEXICON_QUERIES["partenaires"]: (["partenaire"], [("Lumber Inc",)]),
    catalog.LEXICON_QUERIES["entrepots"]: (["entrepot"], [("YourCompany",)]),
}


def reply(text: str = "", tool_calls=()) -> llm.Reply:
    return llm.Reply(text, tuple(tool_calls), 1500, 40, 0.5, 0.0, 0.2, 0.3, "m", "stop")


class Model:
    """A fake Ollama: B gets ``calls[seed]`` (``aucune_fonction`` by default), C a query in a block."""

    def __init__(self, calls: dict | None = None) -> None:
        self.calls = calls or {}
        self.sent: list[tuple] = []

    def chat(self, model, messages, *, options, tools=None):
        self.sent.append((model, options.seed, tools is not None))
        if tools is not None:
            return reply(tool_calls=[self.calls.get(options.seed, NO_CALL)])
        return reply(f"```sql\n{C_SQL}\n```")


class Base:
    """A fake sandbox: a lexicon of one article, and one row for any other query, regenerated."""

    def __init__(self, *, truncated: bool = False) -> None:
        self.truncated = truncated
        self.lexicon_reads: list[list[int]] = []
        self.runs: list[tuple[str, list[int]]] = []
        self.results: list[sandbox.Result] = []

    def __call__(self, sql, companies):
        if sql in LEXICON_SQL:
            self.lexicon_reads.append(list(companies))
            columns, rows = LEXICON_ROWS[sql]
            return sandbox.Result(columns, rows, sql, 0.0, self.truncated)
        self.runs.append((sql, list(companies)))
        result = sandbox.Result(["valeur"], [(Decimal("12.50"),)], f"/* régénérée */ {sql}", 0.01, False)
        self.results.append(result)
        return result


def engine(name: str, model: Model, base: Base, **settings) -> engines.Engine:
    return engines.build_engine(
        name, run=base, local_client=model, lexicons=engines.Lexicons(base, **settings), api_client=None
    )


PROPOSALS_CALL = llm.ToolCall("propositions", {"etat": "rejetee"})
PROPOSALS_QUESTION = "Quelles propositions ont été rejetées ?"


# --- B with the queries on the proposals (plan CP-01, decisions 4 and 6) --------


def test_the_default_engine_is_b_with_the_queries_on_the_proposals():
    assert engines.DEFAULT_ENGINE == "fonctions-qwen7b-propositions"
    assert list(engines.ENGINES)[:2] == ["fonctions-qwen7b-propositions", "fonctions-qwen7b"]


def test_b_with_the_proposals_answers_on_them_and_b_as_measured_never_does():
    calls = dict.fromkeys(range(1, 6), PROPOSALS_CALL)
    base = Base()
    found = engine("fonctions-qwen7b-propositions", Model(calls), base).answer(PROPOSALS_QUESTION, [1])
    assert not found.abstained and found.confidence == 1.0
    assert "v_propositions" in found.majority_sql and len(base.runs) == 5
    measured = Base()
    found = engine("fonctions-qwen7b", Model(calls), measured).answer(PROPOSALS_QUESTION, [1])
    assert found.abstained and found.confidence == 0.0 and measured.runs == []


def test_b_with_the_proposals_keeps_every_setting_of_b():
    """The model, the prompt, N, the temperature, τ and the 15 tools of B, and 2 tools more."""
    base = Base()
    b, served = (
        engine(name, Model(), base).system for name in ("fonctions-qwen7b", "fonctions-qwen7b-propositions")
    )
    for name in ("n", "temperature", "tau", "provider"):
        assert getattr(served, name) == getattr(b, name), name
    assert (served.tau, served.n, served.temperature) == (0.6, 5, 0.7)
    assert served.pipeline.model == b.pipeline.model == systems.REFERENCE_MODEL
    assert served.pipeline.num_predict == b.pipeline.num_predict
    assert [tool for tool in served.pipeline.tools if tool in b.pipeline.tools] == b.pipeline.tools
    assert (len(b.pipeline.tools), len(served.pipeline.tools)) == (16, 18)  # aucune_fonction included


# --- B (decision 2) ------------------------------------------------------------


def test_b_answers_with_the_result_of_its_majority_draw_without_running_it_again():
    base = Base()
    calls = {seed: CALL for seed in (1, 2, 3, 4)}  # four equal calls, one aucune_fonction: 0.8 ≥ τ_B = 0.6
    found = engine("fonctions-qwen7b", Model(calls), base).answer(QUESTION, [1])
    assert not found.abstained and found.message is None
    assert found.confidence == pytest.approx(0.8)
    assert len(base.runs) == 4  # one run per call, none after the answer
    assert found.result is base.results[0]  # the draw of seed 1, the smallest of the majority
    assert found.result.sql.startswith("/* régénérée */")
    assert found.majority_sql == base.runs[0][0]
    assert all(companies == [1] for _, companies in base.runs)


def test_b_abstains_with_the_message_of_cp04_and_no_result():
    base = Base()
    found = engine("fonctions-qwen7b", Model(), base).answer(QUESTION, [1, 3])
    assert found.abstained and found.result is None
    assert found.confidence == 0.0
    assert found.message == confidence.abstention_message(0.0, systems.TAU["fonctions-qwen7b"])
    assert base.runs == []


def test_b_reads_its_lexicon_under_the_companies_of_the_question_and_keeps_it_by_set():
    base = Base()
    b = engine("fonctions-qwen7b", Model({1: CALL}), base)
    b.answer(QUESTION, [3, 1])
    assert base.lexicon_reads == [[1, 3]] * len(
        LEXICON_SQL
    )  # under the companies of the question, never 1 to 3
    b.answer(QUESTION, [1, 3])
    assert len(base.lexicon_reads) == len(LEXICON_SQL)  # the same set: kept
    b.answer(QUESTION, [1])
    assert base.lexicon_reads[len(LEXICON_SQL) :] == [[1]] * len(LEXICON_SQL)  # another set: read again


# --- The lexicon by set of companies (decision 5) ----------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_the_lexicon_is_read_again_after_ten_minutes():
    base, clock = Base(), Clock()
    lexicons = engines.Lexicons(base, clock=clock)
    first = lexicons.get([1])
    assert lexicons.get([1]) is first
    clock.now += engines.LEXICON_TTL - 1
    assert lexicons.get([1]) is first and len(base.lexicon_reads) == len(LEXICON_SQL)
    clock.now += 1
    assert lexicons.get([1]) is not first
    assert len(base.lexicon_reads) == 2 * len(LEXICON_SQL)
    assert engines.LEXICON_TTL == 600


def test_the_lexicons_out_of_date_are_dropped_when_another_is_kept():
    base, clock = Base(), Clock()
    lexicons = engines.Lexicons(base, clock=clock)
    lexicons.get([1])
    clock.now += engines.LEXICON_TTL
    lexicons.get([3])
    assert set(lexicons._kept) == {(3,)}


def test_a_lexicon_over_the_rows_of_the_sandbox_makes_the_engine_unavailable():
    base = Base(truncated=True)
    with pytest.raises(engines.Unavailable, match="1000"):
        engines.Lexicons(base).get([1])
    with pytest.raises(engines.Unavailable):
        engine("fonctions-qwen7b", Model({1: CALL}), base).answer(QUESTION, [1])


def test_the_lexicon_of_the_evaluation_is_still_read_under_companies_1_to_3(fake_run):
    calls: list = []
    catalog.Lexicon.read(fake_run(calls))
    assert {tuple(companies) for _, companies in calls} == {(1, 2, 3)}
    calls.clear()
    catalog.Lexicon.read(fake_run(calls), companies=[2])
    assert {tuple(companies) for _, companies in calls} == {(2,)}


def test_a_truncated_lexicon_still_raises_a_runtime_error_for_the_evaluation():
    def truncated(sql, companies):
        return sandbox.Result([], [], sql, 0.0, True)

    with pytest.raises(RuntimeError, match="lexique tronqué"):
        catalog.Lexicon.read(truncated)
    assert issubclass(catalog.TruncatedLexicon, RuntimeError)


# --- C-local, C-API and D (decision 2) ------------------------------------------


def test_c_local_answers_with_its_majority_result():
    base = Base()
    found = engine("copilote-local", Model(), base).answer(QUESTION, [1])
    assert not found.abstained and found.confidence == 1.0  # five equal draws, τ = 1.0
    assert found.result is base.results[0] and found.majority_sql == C_SQL
    assert len(base.runs) == 5


def test_d_answers_by_b_when_b_reaches_its_threshold():
    base = Base()
    model = Model({seed: CALL for seed in (1, 2, 3)})
    found = engine("hybride", model, base).answer(QUESTION, [1])
    assert found.confidence == pytest.approx(0.6) and found.result is base.results[0]
    assert all(with_tools for _, _, with_tools in model.sent)  # C is never asked


def test_d_answers_by_c_when_b_has_no_function():
    base = Base()
    found = engine("hybride", Model(), base).answer(QUESTION, [1])
    assert found.confidence == 1.0 and found.majority_sql == C_SQL
    assert found.result is base.results[0]  # the first result of C: B ran nothing


def test_the_engines_are_built_as_evaluated():
    base = Base()
    api = llm.ApiClient(llm.GROQ, mode="api", key="cle-de-test")
    built = {
        name: engines.build_engine(
            name, run=base, local_client=llm.Client(), api_client=api, lexicons=engines.Lexicons(base)
        )
        for name in engines.ENGINES
    }
    b, local, remote, d = (
        built[name] for name in ("fonctions-qwen7b", "copilote-local", "copilote-api", "hybride")
    )
    assert isinstance(b.system.pipeline, function_calling.FunctionCalling) and b.system.tau == 0.6
    assert isinstance(local.system.pipeline, pipeline.Pipeline) and local.system.tau == 1.0
    assert remote.system.pipeline.client is api and remote.system.tau == 0.8
    assert isinstance(d.system, hybrid.Hybrid) and (d.system.first.tau, d.system.second.tau) == (0.6, 1.0)
    assert {name: found.model for name, found in built.items()} == {
        "fonctions-qwen7b-propositions": systems.REFERENCE_MODEL,
        "fonctions-qwen7b": systems.REFERENCE_MODEL,
        "copilote-local": systems.REFERENCE_MODEL,
        "copilote-api": llm.GROQ.model,
        "hybride": systems.REFERENCE_MODEL,
    }


@pytest.mark.parametrize("name", ["copilote-local", "copilote-api", "hybride"])
def test_the_engines_that_read_examples_take_those_of_the_service(name):
    """Plan HITL-04, decision 6: the corrections join them; without them, the systems QR2 measured."""
    given = [*systems.dev_examples(), pipeline.Example("Une question relue ?", "select 1", ())]
    for examples in (None, given):
        built = engines.build_engine(
            name,
            run=Base(),
            local_client=llm.Client(),
            api_client=llm.ApiClient(llm.GROQ, mode="api"),
            examples=examples,
        )
        copilot = built.system.second if name == "hybride" else built.system
        assert copilot.pipeline.examples == (examples or systems.dev_examples())


def test_only_the_client_of_copilote_api_sends_out():
    """Suite of the review of lot 1: sends_out holds for ServiceClient and for the client of copilote-api."""
    assert pipeline.sends_out(llm.ServiceClient([llm.ApiClient(llm.GROQ, mode="api", key="k")]))
    assert pipeline.sends_out(llm.ServiceClient([]))
    base = Base()
    api = llm.ApiClient(llm.GROQ, mode="api", key="cle-de-test")
    remote = engines.build_engine("copilote-api", run=base, local_client=llm.Client(), api_client=api)
    assert pipeline.sends_out(remote.system.pipeline.client)
    for name in ("fonctions-qwen7b-propositions", "fonctions-qwen7b", "copilote-local"):
        local = engines.build_engine(
            name, run=base, local_client=llm.Client(), lexicons=engines.Lexicons(base)
        )
        assert not pipeline.sends_out(local.system.pipeline.client)


def test_an_unknown_engine_or_copilote_api_without_its_client_is_refused():
    base = Base()
    with pytest.raises(ValueError, match="moteur inconnu"):
        engines.build_engine("copilote-qwen7b", run=base, local_client=llm.Client())
    with pytest.raises(ValueError, match="client"):
        engines.build_engine("copilote-api", run=base, local_client=llm.Client())


# --- One question at a time (decision 6) ------------------------------------------


def test_the_turn_is_given_to_one_question_at_a_time_and_refused_after_the_timeout():
    turn = engines.Turn(0.05)
    with turn.hold(), pytest.raises(engines.Busy) as busy, turn.hold():
        pass
    assert busy.value.retry_after == engines.BUSY_RETRY_AFTER
    with turn.hold():  # released after a refusal and after an answer
        pass


def test_the_turn_waits_for_the_question_before_it():
    turn, order = engines.Turn(5.0), []
    held = threading.Event()

    def first():
        with turn.hold():
            held.set()
            threading.Event().wait(0.1)
            order.append("première")

    thread = threading.Thread(target=first)
    thread.start()
    held.wait(1)
    with turn.hold():
        order.append("seconde")
    thread.join()
    assert order == ["première", "seconde"]


# --- The rows of the majority draw (suite of the review of lot 2) -----------------------------


class Trace:
    def __init__(self, sql):
        self.sql = sql


class Draws:
    """A fake pipeline: seed 1 gives other rows than seeds 2 to 4, which agree; seed 5 fails."""

    client = None  # a local model, as D requires

    def __init__(self) -> None:
        self.first = sandbox.Result(["valeur"], [("tirage-1",)], "SELECT 'tirage-1'", 0.0, False)
        self.majority = {
            seed: sandbox.Result(["valeur"], [("majorité",)], f"SELECT 'majorité' /* {seed} */", 0.0, False)
            for seed in (2, 3, 4)
        }

    def draw(self, question, companies, *, seed, temperature):
        if seed == 1:
            return Trace("select 'tirage-1'"), self.first
        if seed in self.majority:
            return Trace(f"select 'majorité' -- {seed}"), self.majority[seed]
        return Trace(None), None


def test_the_answer_gives_the_rows_of_the_draw_of_the_answer_seed_not_those_of_the_first_draw():
    draws = Draws()
    system = confidence.Copilot(draws, n=systems.N_DRAWS, tau=0.6)
    found = engines.Engine("fonctions-qwen7b", systems.REFERENCE_MODEL, system).answer(QUESTION, [1])
    assert system.last_result.answer_seed == 2 and found.confidence == pytest.approx(0.6)
    assert found.result is draws.majority[2]  # the draw of answer_seed, never that of seed 1
    assert found.result.rows == [("majorité",)] and found.majority_sql == "select 'majorité' -- 2"


def test_d_gives_the_rows_of_the_draw_of_the_answer_seed_of_the_branch_that_answered():
    first = confidence.Copilot(Draws(), n=systems.N_DRAWS, tau=1.0)  # 0.6 < 1.0: B abstains
    second_draws = Draws()
    second = confidence.Copilot(second_draws, n=systems.N_DRAWS, tau=0.6)
    found = engines.Engine("hybride", systems.REFERENCE_MODEL, hybrid.Hybrid(first, second)).answer(
        QUESTION, [1]
    )
    assert found.result is second_draws.majority[2]


def test_the_draws_of_an_answer_are_read_on_the_copilot_that_answered():
    """Plan ERG-01, decision 1: the number of draws comes from the system (``Copilot.n``), never in hard;
    for D, from the branch that answered. A reviewed query or a question pré-remplie has none."""
    found = engines.Engine("fonctions-qwen7b", "m", confidence.Copilot(Draws(), n=4, tau=0.5)).answer(
        QUESTION, [1]
    )
    assert (found.abstained, found.draws) == (False, 4)
    found = engines.Engine("fonctions-qwen7b", "m", confidence.Copilot(Draws(), n=7, tau=1.0)).answer(
        QUESTION, [1]
    )
    assert (found.abstained, found.draws) == (True, 7)
    first = confidence.Copilot(Draws(), n=systems.N_DRAWS, tau=1.0)  # B abstains: C answers
    second = confidence.Copilot(Draws(), n=3, tau=0.6)
    found = engines.Engine("hybride", "m", hybrid.Hybrid(first, second)).answer(QUESTION, [1])
    assert (found.abstained, found.draws) == (False, 3)
    assert engines.Answer(None, None, 1.0, None).draws is None
    assert engine("fonctions-qwen7b", Model(), Base()).answer(QUESTION, [1]).draws == systems.N_DRAWS == 5


@pytest.mark.parametrize(
    ("refusals", "max_wait", "waited"),
    [([], 30, []), ([4.0], 30, [4.5]), ([4.0, 9.0], 30, [4.5, 9.5]), ([4.0], 0, None), ([20.0, 20.0], 30, None)],
)
def test_a_short_limit_of_the_api_is_waited_and_a_long_one_is_raised(monkeypatch, refusals, max_wait, waited):
    left, slept = list(refusals), []

    def chat(self, model, messages, *, options, tools=None):
        if left:
            raise llm.RateLimited(left.pop(0))
        return "reply"

    monkeypatch.setattr(llm.ApiClient, "chat", chat)
    client = engines.PatientApiClient(llm.GROQ, max_wait=max_wait, sleep=slept.append, mode="api", key="k")
    if waited is None:
        with pytest.raises(llm.RateLimited):
            client.chat("m", [], options=None)
    else:
        assert client.chat("m", [], options=None) == "reply" and slept == waited

# --- The backups of the API at its limit ------------------------------------------------------------


class Limited:
    """A fake copilot: it answers ``sql``, abstains, or raises ``error``."""

    n = 5

    def __init__(self, sql=None, error=None):
        self.sql, self.error, self.asked = sql, error, 0

    def answer(self, question, companies):
        self.asked += 1
        if self.error is not None:
            raise self.error
        self.last_majority_sql, self.last_confidence = self.sql, 1.0 if self.sql else 0.2
        self.last_message = None if self.sql else "abstention"
        self.last_result = types.SimpleNamespace(answer_seed=1)
        self.last_draws = [types.SimpleNamespace(seed=1, result=self.sql)]
        return self.sql


def test_a_backup_answers_at_the_limit_of_the_model_only():
    main, first, second = Limited("a"), Limited("b"), Limited("c")
    engine = engines.Engine("copilote-api", "main", main, backups=[("first", first), ("second", second)])
    assert (engine.answer("?", [1]).model, first.asked) == ("main", 0)
    main.sql = None  # an abstention is an answer: no other model is asked until one agrees
    assert (engine.answer("?", [1]).abstained, first.asked) == (True, 0)
    main.error = llm.RateLimited(864.0)
    assert engine.answer("?", [1]).model == "first"
    first.error = llm.ServerError("x")
    assert (engine.answer("?", [1]).model, second.asked) == ("second", 1)
    main.error = llm.ServerError("x")
    with pytest.raises(llm.ServerError):
        engine.answer("?", [1])


def test_every_model_at_its_limit_gives_the_shortest_delay():
    backups = [("first", Limited(error=llm.RateLimited(60.0))), ("second", Limited(error=llm.RateLimited(300.0)))]
    engine = engines.Engine("copilote-api", "main", Limited(error=llm.RateLimited(864.0)), backups=backups)
    with pytest.raises(llm.RateLimited) as limited:
        engine.answer("?", [1])
    assert limited.value.retry_after == 60.0


def test_a_backup_is_said_not_evaluated():
    assert engines.evaluated("copilote-api", llm.GROQ.model) is True
    assert engines.evaluated("copilote-api", "openai/gpt-oss-20b") is False
