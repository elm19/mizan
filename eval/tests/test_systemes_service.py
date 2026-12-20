"""The service builds the systems QR2 evaluated (plan HITL-02-CP-06, lot 2, decision 3).

For each engine of the service, the system of ``systemes_text2sql.py`` it serves: the same model, N,
temperature, τ, examples, generation budget and provider; and, the same question asked of both with the same
fake model and the same fake sandbox, the same messages, options and tools sent, correction included. The
constants are those of ``mizan_text2sql.systems``, with the values QR2 tuned. Without a base and without a
model.
"""

import importlib.util
import json
from pathlib import Path

import pytest
from mizan_text2sql import catalog, confidence, function_calling, hybrid, llm, pipeline, sandbox, systems
from mizan_text2sql.service import engines

EVAL = Path(__file__).resolve().parents[1]
QUESTION = "Combien d'armoires avec portes (E-COM11) ont été livrées en mars 2026 ?"
LEXICON_ROWS = {
    catalog.LEXICON_QUERIES["articles"]: (
        ["article_id", "reference", "article"],
        [(1, "E-COM11", "Armoire")],
    ),
    catalog.LEXICON_QUERIES["fournisseurs"]: (["fournisseur"], [("Wood Corner",)]),
    catalog.LEXICON_QUERIES["partenaires"]: (["partenaire"], [("Lumber Inc",)]),
    catalog.LEXICON_QUERIES["entrepots"]: (["entrepot"], [("YourCompany",)]),
}


def load_systemes():
    path = EVAL / "scripts" / "systemes_text2sql.py"
    spec = importlib.util.spec_from_file_location("systemes_text2sql", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


systemes = load_systemes()


def test_the_constants_of_the_evaluation_come_from_systems_with_their_values():
    assert systemes.TAU is systems.TAU and systemes.HYBRID_TAU is systems.HYBRID_TAU
    assert systemes.dev_examples is systems.dev_examples
    assert systems.TAU == {"qwen7b": 1.0, "mistral": 0.0, "groq": 0.8, "fonctions-qwen7b": 0.6}
    assert systems.HYBRID_TAU == {"b": 0.6, "c": 1.0}
    assert systemes.REFERENCE_MODEL == systems.REFERENCE_MODEL == "qwen2.5-coder:7b-instruct-q4_K_M"
    assert systemes.N_DRAWS == systems.N_DRAWS == 5
    assert systems.DEV == EVAL / "text2sql" / "dev.jsonl"
    assert len(systems.dev_examples()) == 72  # the answerable development questions, never the test


def settings(system) -> dict:
    """What decides the answers of a system: its model, draws, threshold, examples, budget and client."""
    if isinstance(system, hybrid.Hybrid):
        return {"B": settings(system.first), "C": settings(system.second)}
    assert isinstance(system, confidence.Copilot)
    pipe = system.pipeline
    found = {
        "kind": type(pipe).__name__,
        "model": pipe.model,
        "n": system.n,
        "temperature": system.temperature,
        "tau": system.tau,
        "provider": system.provider,
        "num_predict": pipe.num_predict,
    }
    if isinstance(pipe, pipeline.Pipeline):
        found |= {
            "examples": [(example.question, example.sql, example.views) for example in pipe.examples],
            "k": pipe.k,
            "n_examples": pipe.n_examples,
            "switches": (pipe.use_examples, pipe.all_views, pipe.correct, pipe.max_corrections),
            "template": pipe.template,
            "descriptions": pipe.descriptions,
        }
    else:
        found["tools"] = pipe.tools
    client = pipe.client
    if isinstance(client, llm.ApiClient):
        found["client"] = ("api", client.provider, client.mode)
    else:
        found["client"] = ("ollama", type(client), client.host)
    return found


def service_engine(name: str, *, run=None, local_client=None, api_client=None) -> engines.Engine:
    run = run or (lambda sql, companies: pytest.fail("aucune requête à la construction"))
    return engines.build_engine(
        name,
        run=run,
        local_client=local_client or llm.Client(),
        api_client=api_client or llm.ApiClient(llm.GROQ, mode="api"),
        lexicons=engines.Lexicons(run),
    )


@pytest.mark.parametrize(("engine", "evaluated"), engines.ENGINES.items())
def test_each_engine_is_the_system_evaluated(engine, evaluated):
    served = settings(service_engine(engine).system)
    assert served == settings(systemes.SYSTEMS[evaluated]())
    branches = [served["B"], served["C"]] if engine == "hybride" else [served]
    for branch in branches:
        assert (branch["n"], branch["temperature"]) == (5, 0.7)
        if "examples" in branch:
            assert len(branch["examples"]) == 72


def test_the_engines_are_those_of_the_plan():
    assert engines.ENGINES == {
        "fonctions-qwen7b-propositions": "fonctions-qwen7b-propositions",  # plan CP-01, decision 6
        "fonctions-qwen7b": "fonctions-qwen7b",
        "copilote-local": "copilote-qwen7b",
        "copilote-api": "copilote-groq",
        "hybride": "hybride-qwen7b",
    }
    taus = {name: settings(service_engine(name).system) for name in engines.ENGINES}
    assert taus["fonctions-qwen7b"]["tau"] == taus["fonctions-qwen7b-propositions"]["tau"] == 0.6
    assert taus["copilote-local"]["tau"] == 1.0
    assert taus["copilote-api"]["tau"] == 0.8 and taus["copilote-api"]["model"] == "openai/gpt-oss-120b"
    assert (taus["hybride"]["B"]["tau"], taus["hybride"]["C"]["tau"]) == (0.6, 1.0)


def test_b_measured_keeps_its_tools_beside_the_system_with_the_proposals():
    """Plan CP-01, decisions 4 and 6: the new system is B, its settings and its tools, plus two tools."""
    measured = settings(systemes.SYSTEMS["fonctions-qwen7b"]())
    served = settings(systemes.SYSTEMS["fonctions-qwen7b-propositions"]())
    added = [tool for tool in served["tools"] if tool not in measured["tools"]]
    assert [tool["function"]["name"] for tool in added] == ["propositions", "bilan_propositions"]
    assert len(measured["tools"]) == 16  # its 15 functions and aucune_fonction
    assert {**served, "tools": measured["tools"]} == measured
    branch = settings(systemes.SYSTEMS["hybride-qwen7b"]())["B"]  # B inside D does not change either
    assert branch["tools"] == measured["tools"]


# --- The same messages sent ----------------------------------------------------------


def reply(text: str = "", tool_calls=()) -> llm.Reply:
    return llm.Reply(text, tuple(tool_calls), 1500, 40, 0.5, 0.0, 0.2, 0.3, "m", "stop")


def record(sent: list, model, messages, options, tools) -> llm.Reply:
    """Keep a send, then reply: no function for B, a query for C."""
    sent.append(
        (model, json.dumps(messages, ensure_ascii=False), options, json.dumps(tools, ensure_ascii=False))
    )
    if tools is not None:
        return reply(tool_calls=[llm.ToolCall(catalog.NO_FUNCTION, {})])
    return reply("```sql\nselect article::int from v_stock_niveau\n```")


class Ollama:
    def __init__(self) -> None:
        self.sent: list = []

    def chat(self, model, messages, *, options, tools=None):
        return record(self.sent, model, messages, options, tools)


class Api(llm.ApiClient):
    """A client of the API that sends nothing out: ``sends_out`` holds for it, as for the real one."""

    def __init__(self) -> None:
        super().__init__(llm.GROQ, mode="api")
        self.sent: list = []

    def chat(self, model, messages, *, options, tools=None):
        return record(self.sent, model, messages, options, tools)


class Base:
    """The lexicon, and for any other query a data error of PostgreSQL every other run (a correction)."""

    def __init__(self) -> None:
        self.runs = 0

    def __call__(self, sql, companies):
        if sql in LEXICON_ROWS:
            columns, rows = LEXICON_ROWS[sql]
            return sandbox.Result(columns, rows, sql, 0.0, False)
        self.runs += 1
        if self.runs % 2:
            message = 'invalid input syntax for type integer: "Armoire"'
            raise sandbox.Refused(sandbox.Rule.DATABASE, message, sqlstate="22P02")
        return sandbox.Result(["n"], [(1,)], sql, 0.0, False)


def wire(system, client, run) -> None:
    """Give an evaluated system the fake model and the fake sandbox, as the service is given them."""
    if isinstance(system, hybrid.Hybrid):
        wire(system.first, client, run)
        wire(system.second, client, run)
        return
    system.pipeline.client = client
    system.pipeline.run = run
    if isinstance(system.pipeline, function_calling.FunctionCalling):
        system.pipeline.lexicon = catalog.Lexicon.read(run, companies=[1])


def without_answer_rules(sent):
    """``sent`` without the rules the service adds to ``copilote-api``, each found once in every prompt."""
    stripped = []
    for model, messages, *rest in sent:
        for rule in engines.ANSWER_RULES:
            line = json.dumps(f"{rule}\n", ensure_ascii=False)[1:-1]
            assert messages.count(line) == 1
            messages = messages.replace(line, "")
        stripped.append((model, messages, *rest))
    return stripped


@pytest.mark.parametrize(("engine", "evaluated"), engines.ENGINES.items())
def test_each_engine_sends_what_the_system_evaluated_sends(engine, evaluated):
    fake = Api if engine == "copilote-api" else Ollama
    served_client, evaluated_client = fake(), fake()
    served = service_engine(
        engine, run=Base(), local_client=served_client, api_client=served_client if fake is Api else None
    )
    served.answer(QUESTION, [1])
    system = systemes.SYSTEMS[evaluated]()
    wire(system, evaluated_client, Base())
    system.answer(QUESTION, [1])
    sent = served_client.sent
    if engine == "copilote-api":  # the only difference: the rules that make the rows name what the answer says
        sent = without_answer_rules(sent)
    assert sent == evaluated_client.sent
    assert len(served_client.sent) >= 5
    if not engine.startswith("fonctions-qwen7b"):
        corrections = [
            messages for _, messages, _, _ in served_client.sent if "invalid input syntax" in messages
        ]
        api = engine == "copilote-api"
        assert bool(corrections) is not api  # in API mode, a data error goes as its SQLSTATE only (S10)
        assert any("SQLSTATE 22P02" in messages for _, messages, _, _ in served_client.sent) is api
