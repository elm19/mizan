"""The Text-to-SQL systems ``jeu_text2sql.py evaluer`` can evaluate (CP-05, plan CP-05, decision 13).

Each system is built from nothing, then ``answer(question, companies)`` gives the SQL of its answer, or None
to abstain. The oracle, which reads the references of the set, stays in the evaluator. This file is out of the
code whose hash ``attendus.json`` keeps (second review of lot 3): adding a system here does not call for the
verifier again.

Lot 1 of plan CP-02 adds the skeletons ``squelette-<modèle>-<gabarit>`` (decision 12): the baseline of the
pipeline, with every view, no example and no correction (method 2 of ``CLAUDE.md``). Each one asks a local
model served by Ollama, greedily, and reads back the last ```sql block of the answer. ``last_reply`` keeps the
tokens and durations of the last call, which ``mesure_text2sql.py`` reads for its measurements.

Lot 2 adds the pipeline ``pipeline-qwen7b`` and its three ablations (decision 12), on the reference model of
decision 6 (``qwen2.5-coder:7b-instruct-q4_K_M``, SQL only): the full pipeline selects the views and the
examples by similarity and corrects on a run error; the ablations drop the examples, keep every view, or drop
the correction. Their examples come from ``dev.jsonl`` only (never ``test.jsonl``), and they run their queries
on ``mizan20_hist`` through the read-only sandbox, as the evaluator judges them. ``last_answer`` keeps the
trace of the last question.

Lot 5 of plan CP-05 adds the systems of the shared catalogue of fixed queries (decisions 2 and 3):
``catalogue-oracle`` answers each development question the catalogue covers by its call of
``eval/catalogue/couverture-dev.json`` and abstains on the others, the ceiling of A and B; ``regex`` is the
baseline A; ``fonctions-qwen7b`` is B, the reference model calling a function of the catalogue, five draws
and a confidence. Each is built from nothing; the lexicon is read at the first question, as ``HistSandbox``
connects.

Lot 1 of the protocol QR2 adds two systems: ``pipeline-arctic`` (C-local-2, decision 4), the pipeline of
CP-02 with Arctic-Text2SQL-R1-7B, the template « reasoning then SQL » and 1 024 tokens, one greedy query
without confidence; and ``hybride-qwen7b`` (D, decision 6), B first at τ_B^D, then C-local at τ_C^D, both on
the reference model, local only. ``HYBRID_TAU`` holds the pair tuned on the development set.

Lot 2 of QR2 adds the two systems of CP-09 (decisions 5 and 6): ``copilote-qwen7b-brut`` (C-brut), the
pipeline of C-local on the raw schema of ``eval/text2sql/schema-brut.json``, without examples, its queries run
in the raw sandbox as ``mizan_copilot_brut`` (``RAW_SYSTEMS``); and its witness, C-local without examples on
the views, ``copilote-qwen7b-sans-exemples``. ``catalogue-oracle`` reads the coverage of the set asked
(decision 14).

Lot 3 of QR2 (decision of Marc, 24 November 2026): ``copilote-groq`` and ``copilote-mistral`` take a
``WaitingApiClient``, which waits on a 429 of every key instead of failing the question.

Plan CP-01 (decision 6) adds ``fonctions-qwen7b-propositions``, the engine served by default: B, its settings
and its prompt, with the two queries on the proposals besides its 15 functions. It is measured on the
development set only.
"""

import json
import sys
import time
from collections.abc import Callable
from pathlib import Path

from mizan_text2sql import (
    baseline_regex,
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
    systems,
)
from mizan_text2sql.systems import HYBRID_TAU, N_DRAWS, REFERENCE_MODEL, TAU, dev_examples
from psycopg.conninfo import make_conninfo


class Abstention:
    """Never answers: 0 % on the questions with an answer, 100 % on those without (decision 13)."""

    def answer(self, question: str, companies: list[int]) -> str | None:
        return None


class Squelette:
    """A skeleton system: all views, no example, no correction (decision 12, method 2 of ``CLAUDE.md``).

    Attributes:
        model: The Ollama model name, with its tag.
        template: ``prompts.SQL_ONLY`` or ``prompts.REASONING``.
        last_reply: The :class:`llm.Reply` of the last call, or None before the first.
    """

    def __init__(
        self, model: str, template: str, *, host: str = llm.DEFAULT_HOST, timeout: float = llm.DEFAULT_TIMEOUT
    ) -> None:
        self.model = model
        self.template = template
        self.client = llm.Client(host, timeout=timeout)
        self.num_predict = llm.NUM_PREDICT_REASONING if template == prompts.REASONING else llm.NUM_PREDICT_SQL
        self.descriptions = prompts.view_descriptions()  # read once: the migrations do not change mid-run
        self.last_reply: llm.Reply | None = None

    def generate(self, question: str, *, options: llm.Options) -> tuple[str | None, llm.Reply]:
        """Ask ``question`` with ``options`` and return the SQL read back and the whole reply."""
        messages = prompts.build_messages(question, template=self.template, descriptions=self.descriptions)
        reply = self.client.chat(self.model, messages, options=options)
        self.last_reply = reply
        return prompts.extract_sql(reply.text), reply

    def answer(self, question: str, companies: list[int]) -> str | None:
        """Greedily (temperature 0, seed 0) give the SQL of the answer, or None without a readable query."""
        options = llm.Options(num_predict=self.num_predict, temperature=0.0, seed=0)
        sql, _ = self.generate(question, options=options)
        return sql


# The four models of decision 2, with the templates each is measured on and whether it is tried on function
# calling (decision 14): only the Qwen models are. OmniSQL and Arctic also get a "reasoning then SQL" one.
MODELS: tuple[tuple[str, str, tuple[str, ...], bool], ...] = (
    ("qwen7b", "qwen2.5-coder:7b-instruct-q4_K_M", (prompts.SQL_ONLY,), True),
    ("qwen3b", "qwen2.5-coder:3b-instruct-q4_K_M", (prompts.SQL_ONLY,), True),
    ("omnisql", "hf.co/mradermacher/OmniSQL-7B-GGUF:Q4_K_M", (prompts.SQL_ONLY, prompts.REASONING), False),
    (
        "arctic",
        "hf.co/mradermacher/Arctic-Text2SQL-R1-7B-GGUF:Q4_K_M",
        (prompts.SQL_ONLY, prompts.REASONING),
        False,
    ),
)
GABARIT_LABEL = {prompts.SQL_ONLY: "sql", prompts.REASONING: "raisonnement"}


def _skeletons() -> dict[str, Callable[[], object]]:
    """The six skeleton systems, named ``squelette-<modèle>-<gabarit>`` (decision 12)."""
    built: dict[str, Callable[[], object]] = {}
    for label, model, templates, _ in MODELS:
        for template in templates:
            name = f"squelette-{label}-{GABARIT_LABEL[template]}"
            built[name] = lambda model=model, template=template: Squelette(model, template)
    return built


# Pipeline of lot 2 (decision 6: qwen7b, SQL only), evaluated on mizan20_hist. The reference model, N, the
# thresholds τ and the examples (``dev_examples``, the answerable questions of dev.jsonl, read once) are in
# mizan_text2sql/systems.py, which the service reads too (plan HITL-02-CP-06, decision 3).
_ROOT = Path(__file__).resolve().parents[2]
_DEV = systems.DEV
BASE_HIST = "mizan20_hist"  # decision 1 of plan CP-05: the base attendus.json is computed on


class HistSandbox:
    """Run a query on ``mizan20_hist`` through the read-only sandbox; the DSN is resolved on first use.

    The build of a system stays free of ``.env`` and of any connection: only answering a question, which needs
    a live model, reaches the base. The password never leaves ``copilot_dsn``; it is not printed.
    """

    def __init__(self) -> None:
        self._dsn: str | None = None

    def __call__(self, sql: str, companies) -> sandbox.Result:
        if self._dsn is None:
            self._dsn = make_conninfo(sandbox.copilot_dsn(), dbname=BASE_HIST)
        return sandbox.run(sql, list(companies), dsn=self._dsn)


def _pipeline(**ablation) -> pipeline.Pipeline:
    """Build the reference pipeline, or an ablation of it (decision 6, étape 2.2)."""
    return pipeline.Pipeline(
        REFERENCE_MODEL, dev_examples(), client=llm.Client(), run=HistSandbox(), **ablation
    )


def _pipelines() -> dict[str, Callable[[], object]]:
    """The reference pipeline ``pipeline-qwen7b`` and its three ablations (décision 12, étape 2.2)."""
    return {
        "pipeline-qwen7b": _pipeline,
        "pipeline-qwen7b-sans-exemples": lambda: _pipeline(use_examples=False),
        "pipeline-qwen7b-toutes-vues": lambda: _pipeline(all_views=True),
        "pipeline-qwen7b-sans-correction": lambda: _pipeline(correct=False),
    }


# Copilote systems of lot 3 (decision 12): the pipeline of lot 2, wrapped in N draws, a confidence and an
# abstention under τ (decision 8). ``copilote-qwen7b`` keeps the local reference model; ``copilote-mistral``
# and ``copilote-groq`` each pin one API couple, in API mode, with no fallback (decision of Marc 2026-11-16:
# the fallback is for the service, never a measurement campaign). Each API send is journalled for SEC-06.
# N_DRAWS (5) and TAU, with how each τ was tuned, are in mizan_text2sql/systems.py.
SEC06_JOURNAL = (
    _ROOT / "docs" / "resultats" / "cp04-sec06-journal.jsonl"
)  # working file, summarised by report
# Lot 3 of QR2 (decision of Marc, 24 November 2026): the bounds of the waits of an API copilot on a 429.
API_MAX_REFUSALS = 10  # the tenth 429 in a row is an outage
API_MAX_WAIT = 15 * 60  # seconds: a longer delay is an outage, never waited


class WaitingApiClient(llm.ApiClient):
    """An API client that waits on a 429 of every key, then sends the same call again (lot 3 of QR2).

    ``llm.ApiClient`` raises ``RateLimited`` when every key waits: evaluated as it is, the question would
    count as an error of the system. This client sleeps the delay left, writes each wait on stderr with its
    number and its delay, and sends the same call again. A call that succeeds sets the count of refusals back
    to zero. The tenth 429 in a row, or a delay over 15 minutes, raises ``llm.LlmUnavailable``: an outage,
    which leaves the journal of the evaluation unfinished; ``--reprendre`` asks the question again once the
    delay is over. The waits are inside the duration of the question that the evaluator measures.

    Being an ``llm.ApiClient``, it is still known to ``meter``, ``model_ids`` and ``_journal_api_sends`` of
    the evaluator; ``llm.py`` does not change.

    Attributes:
        refusals: The 429 in a row since the last call that succeeded.
        waits: The waits of this client, all its calls together.
        waited: Their seconds.
    """

    def __init__(
        self, provider: llm.Provider, *, sleep: Callable[[float], None] = time.sleep, **settings
    ) -> None:
        super().__init__(provider, **settings)
        self._sleep = sleep
        self.refusals = 0
        self.waits = 0
        self.waited = 0.0

    def chat(
        self, model: str, messages: list[dict], *, options: llm.Options, tools: list[dict] | None = None
    ) -> llm.Reply:
        """The reply of ``llm.ApiClient.chat``, each 429 of every key waited (see the class).

        Raises:
            llm.LlmUnavailable: at the tenth 429 in a row, or for a delay over 15 minutes, with the delay.
            Any other error of ``llm.ApiClient.chat``, as it is.
        """
        while True:
            try:
                reply = super().chat(model, messages, options=options, tools=tools)
            except llm.RateLimited as refusal:
                self.refusals += 1
                delay = refusal.retry_after
                if self.refusals >= API_MAX_REFUSALS or delay > API_MAX_WAIT:
                    raise llm.LlmUnavailable(
                        f"{self.provider.name} : {self.refusals} refus 429 de suite, délai demandé "
                        f"{delay:g} s (au plus 10 refus de suite et 15 min d'attente) : "
                        "--reprendre une fois le délai passé"
                    ) from None
                self.waits += 1
                self.waited += delay
                print(
                    f"{self.provider.name} : 429 sur toutes les clés, attente n° {self.waits} "
                    f"({self.refusals} de suite) : {delay:.1f} s",
                    file=sys.stderr,
                    flush=True,
                )
                self._sleep(delay)
                continue
            self.refusals = 0
            return reply


def _copilot(
    client, model: str, label: str, num_predict: int, tau: float | None = None
) -> confidence.Copilot:
    """A copilot: the reference pipeline on ``client``, wrapped in N draws with a confidence (decision 8).

    Its threshold is ``TAU[label]``, or ``tau`` when given (C-local inside D, decision 6 of QR2).
    """
    examples = dev_examples()
    pipe = pipeline.Pipeline(model, examples, client=client, run=HistSandbox(), num_predict=num_predict)
    tau = TAU[label] if tau is None else tau
    return confidence.Copilot(pipe, n=N_DRAWS, tau=tau, provider=label)


def _copilotes() -> dict[str, Callable[[], object]]:
    """The three copilote systems ``copilote-<modèle>`` (décision 12, lot 3)."""
    return {
        "copilote-qwen7b": lambda: _copilot(llm.Client(), REFERENCE_MODEL, "qwen7b", llm.NUM_PREDICT_SQL),
        "copilote-mistral": lambda: _copilot(
            WaitingApiClient(llm.MISTRAL, mode="api", journal=llm.Journal(SEC06_JOURNAL)),
            llm.MISTRAL.model,
            "mistral",
            llm.NUM_PREDICT_API,
        ),
        "copilote-groq": lambda: _copilot(
            WaitingApiClient(llm.GROQ, mode="api", journal=llm.Journal(SEC06_JOURNAL)),
            llm.GROQ.model,
            "groq",
            llm.NUM_PREDICT_API,
        ),
    }


# Systems of lot 5 of plan CP-05: the catalogue oracle, A and B (decisions 2, 3, 5 and 6).
COVERAGE_DEV = _ROOT / "eval" / "catalogue" / "couverture-dev.json"
# The coverage of each set and its questions: couverture-test.json is written at lot 3 of QR2 (decision 6 of
# lot 3), once every evaluation of the test is done; catalogue-oracle reads that of the set asked (lot 2,
# decision 14).
COVERAGE = {"dev": COVERAGE_DEV, "test": COVERAGE_DEV.with_name("couverture-test.json")}
QUESTIONS = {"dev": _DEV, "test": _DEV.with_name("test.jsonl")}


class CatalogueOracle:
    """The ceiling of A and B on a set (decision 3 of lot 5 of CP-05, decision 14 of lot 2 of QR2).

    A question of the set ``jeu`` covered by its coverage file gets the query of its call; any other
    question, of the set or not, gets an abstention. The files are read at the first question. ``coverage``
    and ``dev`` replace the files of the set, for a test.

    Raises:
        ValueError: for a set other than ``dev`` and ``test``.
    """

    def __init__(
        self, coverage: Path | None = None, dev: Path | None = None, *, lexicon=None, jeu: str = "dev"
    ) -> None:
        if jeu not in COVERAGE:
            raise ValueError(f"jeu inconnu : {jeu!r} ; connus : {', '.join(COVERAGE)}")
        self.coverage = Path(coverage) if coverage is not None else COVERAGE[jeu]
        self.dev = Path(dev) if dev is not None else QUESTIONS[jeu]
        self.lexicon = lexicon if lexicon is not None else catalog.LazyLexicon(HistSandbox())
        self._calls: dict[str, dict] | None = None

    def answer(self, question: str, companies: list[int]) -> str | None:
        if self._calls is None:
            calls = json.loads(self.coverage.read_bytes().decode("utf-8"))
            ids = {item.question: item.id for item in evaluation.load_questions(self.dev)}
            self._calls = {text: calls[qid] for text, qid in ids.items() if qid in calls}
        call = self._calls.get(question)
        if call is None:
            return None
        return catalog.render(catalog.Call(call["fonction"], call["arguments"]), self.lexicon.get())


def _functions(
    tau: float | None = None, entries: tuple[catalog.Entry, ...] = catalog.ENTRIES
) -> confidence.Copilot:
    """B: the reference model, local only, calling the catalogue; five draws and τ_B (decision 6)."""
    run = HistSandbox()
    calling = function_calling.FunctionCalling(
        REFERENCE_MODEL, client=llm.Client(), run=run, lexicon=catalog.LazyLexicon(run), entries=entries
    )
    tau = TAU["fonctions-qwen7b"] if tau is None else tau
    return confidence.Copilot(calling, n=N_DRAWS, tau=tau, provider="qwen7b")


# Systems of lot 1 of the protocol QR2 (decisions 4 and 6).
ARCTIC_MODEL = next(model for label, model, *_ in MODELS if label == "arctic")  # C-local-2, decision 4
# HYBRID_TAU, the pair (τ_B^D, τ_C^D) of D and how it was tuned, is in mizan_text2sql/systems.py.


def _arctic() -> pipeline.Pipeline:
    """C-local-2: the pipeline of CP-02 with Arctic, reasoning first, 1 024 tokens, N = 1 (decision 4)."""
    return pipeline.Pipeline(
        ARCTIC_MODEL,
        dev_examples(),
        client=llm.Client(),
        run=HistSandbox(),
        template=prompts.REASONING,
        num_predict=llm.NUM_PREDICT_REASONING,
    )


def _hybrid() -> hybrid.Hybrid:
    """D: B at τ_B^D, else C-local at τ_C^D, else an abstention; five draws each, local only (decision 6)."""
    local = _copilot(llm.Client(), REFERENCE_MODEL, "qwen7b", llm.NUM_PREDICT_SQL, HYBRID_TAU["c"])
    return hybrid.Hybrid(_functions(HYBRID_TAU["b"]), local)


# Systems of lot 2 of the protocol QR2: C-brut and the witness of CP-09 (decisions 5 and 6).
SCHEMA_BRUT = _ROOT / "eval" / "text2sql" / "schema-brut.json"
# The systems whose queries run in the raw sandbox, on Odoo's tables: the evaluator judges them there.
RAW_SYSTEMS = frozenset({"copilote-qwen7b-brut"})


class RawSandbox:
    """Run a query in the raw sandbox, as ``mizan_copilot_brut`` on ``mizan20_hist``; the DSN read once.

    The companies are not passed: Odoo's tables do not filter them (decision 2), the prompt names them.
    """

    def __init__(self) -> None:
        self._dsn: str | None = None

    def __call__(self, sql: str, companies) -> sandbox.Result:
        if self._dsn is None:
            self._dsn = sandbox.raw_dsn()
        return sandbox.run_raw(sql, self._dsn)


def _raw() -> confidence.Copilot:
    """C-brut: the model, five draws, correction and τ of C-local, on the raw schema, without examples."""
    schema = json.loads(SCHEMA_BRUT.read_bytes().decode("utf-8"))["tables"]
    raw = brut.RawPipeline(
        REFERENCE_MODEL, schema, client=llm.Client(), run=RawSandbox(), num_predict=llm.NUM_PREDICT_SQL
    )
    return confidence.Copilot(raw, n=N_DRAWS, tau=TAU["qwen7b"], provider="qwen7b")


def _without_examples() -> confidence.Copilot:
    """The witness of CP-09: C-local without examples, on the views, everything else equal (decision 6)."""
    pipe = pipeline.Pipeline(
        REFERENCE_MODEL,
        dev_examples(),
        client=llm.Client(),
        run=HistSandbox(),
        num_predict=llm.NUM_PREDICT_SQL,
        use_examples=False,
    )
    return confidence.Copilot(pipe, n=N_DRAWS, tau=TAU["qwen7b"], provider="qwen7b")


SYSTEMS: dict[str, Callable[[], object]] = {
    "abstention": Abstention,
    **_skeletons(),
    **_pipelines(),
    **_copilotes(),
    "catalogue-oracle": CatalogueOracle,
    "regex": lambda: baseline_regex.RegexBaseline(catalog.LazyLexicon(HistSandbox())),
    "fonctions-qwen7b": _functions,
    "fonctions-qwen7b-propositions": lambda: _functions(
        entries=(*catalog.ENTRIES, *catalog.PROPOSAL_ENTRIES)
    ),
    "pipeline-arctic": _arctic,
    "hybride-qwen7b": _hybrid,
    "copilote-qwen7b-brut": _raw,
    "copilote-qwen7b-sans-exemples": _without_examples,
}
