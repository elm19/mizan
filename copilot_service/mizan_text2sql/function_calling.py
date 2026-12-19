"""System B of QR2: a local model calls a function of the shared catalogue (plan CP-05, lot 5, decision 6).

The model of C-local (``qwen2.5-coder:7b-instruct-q4_K_M``, served by Ollama in its container) receives one
tool per entry of ``catalog``, plus ``aucune_fonction`` without argument, and the question; it never writes
SQL, and its prompt holds no line of result nor any value read by the lexicon. Its call is read in
``tool_calls``, else in the content of the message, as Ollama 0.40.2 returns it: a JSON object alone, a
```json block or ``<tool_call>`` tags. Several different calls give a null draw.

A call is checked by ``catalog.render``: a known function, its required arguments present, none in excess,
each of the right type and resolved by the lexicon, ``debut`` before ``fin``, and each article, supplier or
partner mentioned in the question (anchoring: the model cannot invent a reference). The query rendered runs
in the sandbox with the companies of the question. ``aucune_fonction``, a refused call, an unreadable reply or
a refusal of the sandbox give a null draw, which keeps its reason (system D will need it) and joins no group
of ``confidence.Copilot``, which draws N = 5 times at T = 0.7 and abstains under τ_B (decision 6).

B measured by QR2 offers the 15 entries of ``catalog.ENTRIES``; the engine served also offers the two entries
on the proposals (plan CP-01, decisions 4 and 6). A call of an entry not offered is an unknown function. A
question too long for the prompt to hold the 17 entries gets the 15 measured: it is then answered as by B.
"""

import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from mizan_text2sql import catalog, llm, pipeline, sandbox

NUM_PREDICT_CALL = 256  # tokens generated for one call (decision 6)
# Reasons of a null draw, beside those of catalog.render.
UNREADABLE = "illisible"
SEVERAL = "plusieurs appels"
SANDBOX = "refus du bac à sable"

_TAG = re.compile(r"<tool_call>(.*?)</tool_call>", re.DOTALL)
_BLOCK = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)

SYSTEM = "\n".join(
    [
        "Tu réponds à une question sur les données d'une entreprise de mobilier en appelant une seule "
        "fonction du catalogue ; chaque fonction exécute une requête figée.",
        "- Choisis la fonction qui répond exactement à la question, et remplis ses arguments à partir de la "
        "question seulement.",
        "- Si aucune fonction ne répond exactement, ou si la question sort des données (clients, "
        "commerciaux, marges, prévisions, état à une date passée, méthodes générales), appelle "
        "aucune_fonction.",
        "- Articles : recopie la référence seule si la question l'écrit (« ZX-12 » plutôt que « tables de "
        "référence ZX-12 »), sinon le nom tel qu'il est écrit. N'invente aucune référence, aucun article, "
        "fournisseur ou partenaire.",
        "- Dates AAAA-MM-JJ : debut inclus, fin exclue, le lendemain du dernier jour (mars 2026 : debut "
        "2026-03-01, fin 2026-04-01 ; l'année 2025 : debut 2025-01-01, fin 2026-01-01). L'historique va du "
        "2024-11-01 au 2026-10-31. Le stock et les commandes en cours sont l'état actuel, sans date.",
        "- fournisseur et partenaire : seulement le nom d'une entreprise tierce que la question écrit ; "
        "sinon, ne les passe pas. Les sociétés et les villes de la question sont déjà filtrées : aucun "
        "argument ne les reçoit.",
    ]
)


def build_messages(question: str) -> list[dict]:
    """The messages of B: the rules, then the question word for word; never a result, never the lexicon."""
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": question}]


def _parse(text: str) -> catalog.Call | None:
    """A call written as a JSON object ``{"name": …, "arguments": {…}}``, the arguments maybe as a text."""
    try:
        data = json.loads(text.strip())
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        return None
    arguments = data.get("arguments") or {}
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return None
    return catalog.Call(data["name"], arguments)


def read_call(reply: llm.Reply) -> tuple[catalog.Call | None, str | None]:
    """The call of a reply, and None; or None and the reason of a null draw (decision 6).

    ``tool_calls`` first; else the content: ``<tool_call>`` tags, ```json blocks, or a JSON object alone.
    The same call given twice is one call; different calls give ``SEVERAL``; ``aucune_fonction`` gives its
    own name as the reason.
    """
    if reply.tool_calls:
        calls = [catalog.Call(call.name, call.arguments) for call in reply.tool_calls]
    else:
        texts = _TAG.findall(reply.text) or _BLOCK.findall(reply.text) or [reply.text]
        calls = [_parse(text) for text in texts]
        if not calls or None in calls:
            return None, UNREADABLE
    distinct = {json.dumps([call.name, call.arguments], sort_keys=True): call for call in calls}
    if len(distinct) > 1:
        return None, SEVERAL
    call = next(iter(distinct.values()))
    if call.name == catalog.NO_FUNCTION:
        return None, catalog.NO_FUNCTION
    return call, None


@dataclass
class CallTrace:
    """What one draw of B did: the reply, the call read, the SQL rendered, or the reason of a null draw.

    ``attempts`` holds one :class:`pipeline.Attempt`, with the tokens of the reply, as the campaign of CP-04
    reads them; ``duration`` is the end-to-end time of the draw, model, rendering and sandbox.
    """

    question: str
    seed: int
    text: str = ""
    call: catalog.Call | None = None
    sql: str | None = None
    reason: str | None = None
    attempts: list[pipeline.Attempt] = field(default_factory=list)
    duration: float = 0.0


class FunctionCalling:
    """The draws of B, wrapped by ``confidence.Copilot`` (decision 6).

    Attributes:
        model: The Ollama model, with its tag.
        client: A local :class:`llm.Client`: B runs in local mode only.
        run: ``run(sql, companies)``, the sandbox on ``mizan20_hist``.
        lexicon: A lexicon, or a :class:`catalog.LazyLexicon` read at the first question.
        entries: The entries offered, by name: the only ones a call may name.
        tools: These entries as tools, then ``aucune_fonction``.
        last_traces: The traces of the draws of the last question, seed by seed.
    """

    def __init__(
        self,
        model: str,
        *,
        client,
        run: Callable[[str, Sequence[int]], sandbox.Result],
        lexicon=None,
        num_predict: int = NUM_PREDICT_CALL,
        entries: Sequence[catalog.Entry] = catalog.ENTRIES,
    ) -> None:
        if isinstance(client, llm.ApiClient | llm.ServiceClient):
            raise ValueError("B tourne en mode local seulement (décision 6) : un client Ollama est attendu")
        self.model = model
        self.client = client
        self.run = run
        self.lexicon = lexicon if lexicon is not None else catalog.LazyLexicon(run)
        self.num_predict = num_predict
        self.entries = {entry.name: entry for entry in entries}
        self.tools = catalog.tool_schemas(entries)
        self._measured = ({entry.name: entry for entry in catalog.ENTRIES}, catalog.tool_schemas())
        self.last_traces: list[CallTrace] = []

    def offered(self, messages: list[dict], num_ctx: int) -> tuple[dict[str, catalog.Entry], list[dict]]:
        """The entries offered with ``messages``, and their tools: all of them, or the 15 measured (CP-01).

        The client refuses a prompt that would not fit in ``num_ctx`` (``llm.PromptTooLong``): with the
        entries on the proposals, a question of about 300 characters would be refused, which B answers.
        """
        if llm.estimate_tokens(messages, self.tools) + self.num_predict <= num_ctx:
            return self.entries, self.tools
        return self._measured

    def _ask(self, messages: list[dict], options: llm.Options) -> tuple[dict[str, catalog.Entry], llm.Reply]:
        """The reply of the model, and the entries it was offered.

        The estimate of :meth:`offered` counts 4 characters a token: when Ollama counts more and truncates
        the prompt, the question is asked again with the 15 entries measured. With those, the error rises.
        """
        entries, tools = self.offered(messages, options.num_ctx)
        try:
            return entries, self.client.chat(self.model, messages, options=options, tools=tools)
        except llm.Truncated:
            measured, fewer = self._measured
            if tools == fewer:
                raise
            return measured, self.client.chat(self.model, messages, options=options, tools=fewer)

    def draw(
        self, question: str, companies: list[int], *, seed: int, temperature: float
    ) -> tuple[CallTrace, sandbox.Result | None]:
        """One draw: ask the model, read and check its call, run the query; None for a null draw."""
        previous = self.last_traces[-1] if self.last_traces else None
        if previous is None or previous.question != question or seed <= previous.seed:
            self.last_traces = []  # a new question, or its draws again
        trace = CallTrace(question, seed)
        self.last_traces.append(trace)
        start = time.perf_counter()
        result = None
        try:
            lexicon = self.lexicon.get()  # read first: a fault of the base is an error, never a null draw
            options = llm.Options(num_predict=self.num_predict, temperature=temperature, seed=seed)
            entries, reply = self._ask(build_messages(question), options)
            trace.text = reply.text
            trace.call, trace.reason = read_call(reply)
            if trace.call is not None:
                try:
                    sql = catalog.render(trace.call, lexicon, question=question, entries=entries)
                    result = self.run(sql, companies)
                    trace.sql = sql
                except catalog.CallRefused as refused:
                    trace.reason = refused.reason
                except sandbox.Refused:
                    trace.reason = SANDBOX
            trace.attempts.append(
                pipeline.Attempt(
                    trace.sql, trace.reason, reply.prompt_tokens, reply.eval_tokens, reply.total_duration
                )
            )
        finally:
            trace.duration = time.perf_counter() - start
        return trace, result
