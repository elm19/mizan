"""System B of QR2: the model calls a function of the shared catalogue (plan CP-05, lot 5, decision 6).

Without a base and without a model: a fake client gives scripted replies, a fake executor runs the rendered
SQL. The call is read in ``tool_calls`` or in the content of the message, as Ollama 0.40.2 returns it. A
refused call, an anchoring missed or ``aucune_fonction`` gives a null draw, which keeps its reason, joins no
group of ``confidence.Copilot``.
"""

import json

import pytest
from mizan_text2sql import catalog, confidence, evaluation, function_calling, llm, sandbox, systems
from mizan_text2sql.function_calling import FunctionCalling

QUESTION = "Combien d'armoires avec portes (E-COM11) ont été livrées en mars 2026 ?"
CALL = {
    "name": "ventes_total",
    "arguments": {
        "mesure": "quantite_livree",
        "debut": "2026-03-01",
        "fin": "2026-04-01",
        "articles": ["E-COM11"],
    },
}
OTHER = {
    "name": "ventes_total",
    "arguments": {
        "mesure": "montant_ht",
        "debut": "2026-03-01",
        "fin": "2026-04-01",
        "articles": ["E-COM11"],
    },
}


def reply(text: str = "", tool_calls=(), prompt_tokens: int = 1500) -> llm.Reply:
    return llm.Reply(
        text=text,
        tool_calls=tuple(tool_calls),
        prompt_tokens=prompt_tokens,
        eval_tokens=40,
        total_duration=0.5,
        load_duration=0.0,
        prompt_eval_duration=0.2,
        eval_duration=0.3,
        model="m",
        done_reason="stop",
    )


def as_json(call: dict) -> str:
    return json.dumps(call, ensure_ascii=False)


class FakeModel:
    """Gives the reply scripted for each seed, and keeps what each call sent."""

    def __init__(self, replies):
        self.replies = replies  # {seed: Reply} or a single Reply for every seed
        self.sent: list[dict] = []

    def chat(self, model, messages, *, options, tools=None):
        self.sent.append({"model": model, "messages": messages, "options": options, "tools": tools})
        if isinstance(self.replies, llm.Reply):
            return self.replies
        return self.replies[options.seed]


def executor(log=None):
    """A fake sandbox: one row that depends on the SQL, so that equal calls give equal results."""

    def run(sql, companies):
        if log is not None:
            log.append((sql, list(companies)))
        return sandbox.Result(["valeur"], [(len(sql),)], sql, 0.01, False)

    return run


def system(lexicon, replies, log=None) -> FunctionCalling:
    return FunctionCalling("qwen", client=FakeModel(replies), run=executor(log), lexicon=lexicon)


# --- Reading the call (decision 6) --------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        reply(tool_calls=[llm.ToolCall(CALL["name"], CALL["arguments"])]),
        reply(as_json(CALL)),  # a JSON object alone in the content, as Ollama 0.40.2 returns it
        reply(f"```json\n{as_json(CALL)}\n```"),
        reply(f"<tool_call>\n{as_json(CALL)}\n</tool_call>"),
        reply(
            as_json({"name": CALL["name"], "arguments": json.dumps(CALL["arguments"])})
        ),  # arguments as text
        reply(
            f"<tool_call>{as_json(CALL)}</tool_call>\n<tool_call>{as_json(CALL)}</tool_call>"
        ),  # same twice
    ],
)
def test_the_call_is_read_in_tool_calls_or_in_the_content(answer):
    call, reason = function_calling.read_call(answer)
    assert reason is None
    assert (call.name, call.arguments) == (CALL["name"], CALL["arguments"])


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (reply("Je ne sais pas."), function_calling.UNREADABLE),
        (reply("{pas du json"), function_calling.UNREADABLE),
        (reply(as_json({"arguments": {}})), function_calling.UNREADABLE),
        (
            reply(f"<tool_call>{as_json(CALL)}</tool_call>\n<tool_call>{as_json(OTHER)}</tool_call>"),
            function_calling.SEVERAL,
        ),
        (
            reply(tool_calls=[llm.ToolCall(CALL["name"], CALL["arguments"]), llm.ToolCall("stock", {})]),
            function_calling.SEVERAL,
        ),
        (reply(as_json({"name": catalog.NO_FUNCTION, "arguments": {}})), catalog.NO_FUNCTION),
    ],
)
def test_no_call_several_calls_or_no_function_give_their_reason(answer, reason):
    call, found = function_calling.read_call(answer)
    assert call is None and found == reason


# --- Draws (decision 6) -------------------------------------------------------


def test_a_valid_call_is_rendered_and_run_with_the_companies(lexicon):
    log = []
    fc = system(lexicon, reply(as_json(CALL)), log)
    trace, result = fc.draw(QUESTION, [1, 3], seed=1, temperature=0.7)
    expected = catalog.render(catalog.Call(CALL["name"], CALL["arguments"]), lexicon)
    assert trace.sql == expected and trace.reason is None
    assert log == [(expected, [1, 3])]
    assert result.rows == [(len(expected),)]
    assert trace.attempts[0].prompt_tokens == 1500
    assert trace.duration >= 0


@pytest.mark.parametrize(
    ("arguments", "question", "reason"),
    [
        ({**CALL["arguments"], "fin": "2026-02-01"}, QUESTION, catalog.PERIOD),  # a call refused
        ({**CALL["arguments"], "articles": ["FURN_8888"]}, QUESTION, catalog.ANCHOR),  # an anchoring missed
        (CALL["arguments"], "Combien de lampes de bureau en mars 2026 ?", catalog.ANCHOR),
        ({**CALL["arguments"], "articles": ["Zorglub"]}, QUESTION, catalog.UNRESOLVED),
    ],
)
def test_a_refused_call_or_a_missed_anchoring_is_a_null_draw_with_its_reason(
    arguments, question, reason, lexicon
):
    log = []
    fc = system(lexicon, reply(as_json({"name": CALL["name"], "arguments": arguments})), log)
    trace, result = fc.draw(question, [1], seed=1, temperature=0.7)
    assert (trace.sql, result, trace.reason) == (None, None, reason)
    assert log == []  # nothing runs


def test_no_function_is_a_null_draw(lexicon):
    fc = system(lexicon, reply(as_json({"name": catalog.NO_FUNCTION, "arguments": {}})))
    trace, result = fc.draw(QUESTION, [1], seed=1, temperature=0.7)
    assert (trace.sql, result, trace.reason) == (None, None, catalog.NO_FUNCTION)


def test_a_refusal_of_the_sandbox_is_a_null_draw(lexicon):
    def refusing(sql, companies):
        raise sandbox.Refused(sandbox.Rule.DATABASE, "canceling statement due to statement timeout")

    fc = FunctionCalling("qwen", client=FakeModel(reply(as_json(CALL))), run=refusing, lexicon=lexicon)
    trace, result = fc.draw(QUESTION, [1], seed=1, temperature=0.7)
    assert (result, trace.reason) == (None, function_calling.SANDBOX)


def test_the_reason_of_each_null_draw_is_kept_for_the_question(lexicon):
    replies = {
        1: reply(as_json(CALL)),
        2: reply("rien"),
        3: reply(as_json({"name": catalog.NO_FUNCTION, "arguments": {}})),
        4: reply(as_json(CALL)),
        5: reply(as_json({**CALL, "arguments": {**CALL["arguments"], "articles": ["FURN_8888"]}})),
    }
    fc = system(lexicon, replies)
    copilot = confidence.Copilot(fc, n=5, tau=0.0)
    copilot.answer(QUESTION, [1])
    assert [trace.reason for trace in fc.last_traces] == [
        None,
        function_calling.UNREADABLE,
        catalog.NO_FUNCTION,
        None,
        catalog.ANCHOR,
    ]
    copilot.answer(QUESTION, [1])
    assert len(fc.last_traces) == 5  # a new question starts a new list


def test_the_model_is_asked_with_the_tools_the_seed_and_256_tokens(lexicon):
    model = FakeModel(reply(as_json(CALL)))
    fc = FunctionCalling("qwen-local", client=model, run=executor(), lexicon=lexicon)
    fc.draw(QUESTION, [1], seed=4, temperature=0.7)
    sent = model.sent[0]
    assert sent["model"] == "qwen-local"
    measured = [entry.name for entry in catalog.ENTRIES]
    assert [tool["function"]["name"] for tool in sent["tools"]] == [*measured, catalog.NO_FUNCTION]
    assert (sent["options"].seed, sent["options"].temperature, sent["options"].num_predict) == (4, 0.7, 256)
    assert sent["options"].num_ctx == 4096
    assert sent["messages"][-1] == {"role": "user", "content": QUESTION}


# --- The entries offered (plan CP-01, decision 4) ------------------------------

PROPOSALS = {"name": "propositions", "arguments": {"etat": "rejetee", "articles": ["E-COM11"]}}
PROPOSALS_QUESTION = "Quelles propositions ont été rejetées pour les armoires avec portes (E-COM11) ?"
WITH_PROPOSALS = (*catalog.ENTRIES, *catalog.PROPOSAL_ENTRIES)


def test_b_measured_refuses_a_call_of_an_entry_it_does_not_offer(lexicon):
    """B keeps its 15 functions: a query on the proposals, though in the catalogue, is unknown to it."""
    log = []
    fc = system(lexicon, reply(as_json(PROPOSALS)), log)
    trace, result = fc.draw(PROPOSALS_QUESTION, [1], seed=1, temperature=0.7)
    assert (trace.sql, trace.reason, result, log) == (None, catalog.UNKNOWN, None, [])


def test_b_with_the_proposals_offers_17_functions_and_renders_them(lexicon):
    model, log = FakeModel(reply(as_json(PROPOSALS))), []
    fc = FunctionCalling("qwen", client=model, run=executor(log), lexicon=lexicon, entries=WITH_PROPOSALS)
    trace, result = fc.draw(PROPOSALS_QUESTION, [1], seed=1, temperature=0.7)
    names = [tool["function"]["name"] for tool in model.sent[0]["tools"]]
    assert names == [*(entry.name for entry in WITH_PROPOSALS), catalog.NO_FUNCTION] and len(names) == 18
    assert model.sent[0]["messages"] == function_calling.build_messages(PROPOSALS_QUESTION)  # prompt of B
    assert trace.reason is None and result is not None
    assert log == [(trace.sql, [1])] and "v_propositions" in trace.sql


# --- Majority and abstention by confidence.Copilot (decision 6) ---------------


def _copilot(lexicon, replies, tau):
    return confidence.Copilot(system(lexicon, replies), n=5, tau=tau)


def test_the_majority_answers_above_tau_and_abstains_under_it(lexicon):
    replies = {
        1: reply(as_json(OTHER)),
        2: reply(as_json(CALL)),
        3: reply(as_json(CALL)),
        4: reply(as_json(CALL)),
        5: reply("illisible"),
    }
    expected = catalog.render(catalog.Call(CALL["name"], CALL["arguments"]), lexicon)
    answering = _copilot(lexicon, replies, tau=0.6)
    assert answering.answer(QUESTION, [1]) == expected
    assert answering.last_confidence == pytest.approx(0.6)
    abstaining = _copilot(lexicon, replies, tau=0.8)
    assert abstaining.answer(QUESTION, [1]) is None
    assert abstaining.last_majority_sql == expected  # kept for the calibration of the evaluator
    assert "60%" in abstaining.last_message and "80%" in abstaining.last_message


def test_only_null_draws_give_an_abstention(lexicon):
    copilot = _copilot(lexicon, reply(as_json({"name": catalog.NO_FUNCTION, "arguments": {}})), tau=0.0)
    assert copilot.answer(QUESTION, [1]) is None
    assert copilot.last_confidence == 0.0


# --- The prompt (decision 6) ------------------------------------------------------


def test_the_prompt_holds_no_value_of_the_lexicon_nor_any_result_row(lexicon, lexicon_values):
    model = FakeModel(reply(as_json(CALL)))
    fc = FunctionCalling("qwen", client=model, run=executor(), lexicon=lexicon, entries=WITH_PROPOSALS)
    fc.draw(QUESTION, [1], seed=1, temperature=0.7)
    fc.draw("Quel est le stock en main ?", [1], seed=2, temperature=0.7)  # after a result has been read
    second = model.sent[1]
    sent = json.dumps([second["messages"], second["tools"]], ensure_ascii=False).casefold()
    for value in lexicon_values:
        assert value.casefold() not in sent, value
    result_value = str(len(catalog.render(catalog.Call(CALL["name"], CALL["arguments"]), lexicon)))
    assert f'"{result_value}"' not in sent and f" {result_value} " not in sent
    assert "Combien d'armoires" not in json.dumps(second["messages"], ensure_ascii=False)


def test_b_runs_in_local_mode_only(lexicon):
    for client in (
        llm.ApiClient(llm.GROQ, mode="api"),
        llm.ServiceClient([llm.ApiClient(llm.MISTRAL, mode="api")]),
    ):
        with pytest.raises(ValueError, match="local"):
            FunctionCalling("m", client=client, run=executor(), lexicon=lexicon)


def test_the_real_catalogue_fits_in_the_context():
    """The messages of a long question, the tools and 256 generated tokens fit in num_ctx = 4096."""
    question = "Quels sont les articles " + "très " * 60 + "livrés en mars 2026 ?"
    messages = function_calling.build_messages(question)
    estimate = llm.estimate_tokens(messages, catalog.tool_schemas())
    assert estimate + function_calling.NUM_PREDICT_CALL <= llm.NUM_CTX


def test_every_development_question_fits_with_the_queries_on_the_proposals():
    """Plan CP-01: the engine served offers its 17 functions for each question it is measured on."""
    questions = [question.question for question in evaluation.load_questions(systems.DEV)]
    assert len(questions) == 88
    tools = catalog.tool_schemas(WITH_PROPOSALS)
    for question in questions:
        estimate = llm.estimate_tokens(function_calling.build_messages(question), tools)
        assert estimate + function_calling.NUM_PREDICT_CALL <= llm.NUM_CTX


def test_a_question_too_long_for_the_17_functions_is_asked_with_the_15_of_b(lexicon):
    """The API takes 1 000 characters: such a question is answered as by B, never refused for its length."""
    question = (QUESTION + " " + "très " * 200)[:1000]
    model = FakeModel(reply(as_json(CALL)))
    fc = FunctionCalling("qwen", client=model, run=executor(), lexicon=lexicon, entries=WITH_PROPOSALS)
    trace, result = fc.draw(question, [1], seed=1, temperature=0.7)
    (sent,) = model.sent
    assert sent["tools"] == catalog.tool_schemas() and trace.sql and result is not None
    estimate = llm.estimate_tokens(sent["messages"], sent["tools"])
    assert estimate + function_calling.NUM_PREDICT_CALL <= llm.NUM_CTX  # what the real client checks
    fc.client = FakeModel(reply(as_json({"name": "bilan_propositions", "arguments": {}})))
    trace, _ = fc.draw(question, [1], seed=2, temperature=0.7)
    assert trace.reason == catalog.UNKNOWN  # not offered for this question


class FullModel(FakeModel):
    """A model whose real count passes the context with more tools than the 15 of B, as Ollama truncates."""

    def __init__(self, replies, most: int):
        super().__init__(replies)
        self.most = most

    def chat(self, model, messages, *, options, tools=None):
        answer = super().chat(model, messages, options=options, tools=tools)
        if len(tools) > self.most:
            raise llm.Truncated("prompt_eval_count=3841 plus num_predict=256 dépasse num_ctx=4096")
        return answer


def test_a_prompt_the_estimate_let_pass_but_truncated_is_asked_again_with_the_15_of_b(lexicon):
    """The estimate counts 4 characters a token: Ollama can count more. B would have answered: so does it."""
    fifteen = len(catalog.tool_schemas())
    model = FullModel(reply(as_json(CALL)), fifteen)
    fc = FunctionCalling("qwen", client=model, run=executor(), lexicon=lexicon, entries=WITH_PROPOSALS)
    trace, result = fc.draw(QUESTION, [1], seed=3, temperature=0.7)
    assert [len(sent["tools"]) for sent in model.sent] == [fifteen + 2, fifteen]
    assert model.sent[1]["tools"] == catalog.tool_schemas() and model.sent[1]["options"].seed == 3
    assert trace.sql and result is not None and len(trace.attempts) == 1


def test_a_truncation_with_the_15_of_b_stays_an_error(lexicon):
    """B as measured is unchanged: nothing is asked twice, the error rises."""
    for entries, asked in ((catalog.ENTRIES, 1), (WITH_PROPOSALS, 2)):
        model = FullModel(reply(as_json(CALL)), 0)
        fc = FunctionCalling("qwen", client=model, run=executor(), lexicon=lexicon, entries=entries)
        with pytest.raises(llm.Truncated):
            fc.draw(QUESTION, [1], seed=1, temperature=0.7)
        assert len(model.sent) == asked


def test_a_lexicon_that_cannot_be_read_is_an_error_not_a_null_draw():
    """An infrastructure fault must not pass for a weakness of the model (review of step 5.2)."""

    def refusing(sql, companies):
        raise sandbox.Refused(sandbox.Rule.DATABASE, "canceling statement due to statement timeout")

    fc = FunctionCalling("qwen", client=FakeModel(reply(as_json(CALL))), run=refusing)
    with pytest.raises(sandbox.Refused):
        fc.draw(QUESTION, [1], seed=1, temperature=0.7)


# --- Test missing at the review of lot 5 (suite 5), taken up at lot 1 of QR2 --------------


@pytest.mark.parametrize(
    "text",
    [
        f"<tool_call>{as_json(CALL)}</tool_call>\n<tool_call>{{pas du json</tool_call>",
        f"```json\n{as_json(CALL)}\n```\n```json\n{{oups\n```",
    ],
)
def test_an_unreadable_block_among_several_gives_an_unreadable_draw(text):
    call, reason = function_calling.read_call(reply(text))
    assert call is None and reason == function_calling.UNREADABLE
