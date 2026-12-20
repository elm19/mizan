"""The engines of the copilot service, built as QR2 evaluated them (plan HITL-02-CP-06, decisions 2, 5 and 6).

Decision 2. The default engine is ``fonctions-qwen7b-propositions``, which is B, the system QR2 chose, with
its settings (τ = 0.6) and two more queries, on the proposals (plan CP-01, decision 6). ``fonctions-qwen7b``
(B as measured), ``copilote-local`` (C-local), ``copilote-api`` (C-API, Groq) and ``hybride`` (D) are chosen
by the configuration, or by a question. Each is built here with the settings of ``mizan_text2sql.systems``
and the classes the evaluation uses (``confidence.Copilot``, ``function_calling.FunctionCalling``,
``pipeline.Pipeline``, ``hybrid.Hybrid``): the same model, N, temperature, τ and examples. The service only
adds the reviewed corrections to the examples of C and D (``examples``, plan HITL-04, decision 6).

Plan CP-02/ODO-08, decisions 5 and 7. A question may name an engine and a local model, which
``service/offer.py`` checks first. ``Kept`` builds the engine of this couple at its first use and keeps it.
Another local model takes N, the temperature, τ and the examples of the reference: none of them ever comes
from a request.

Decision 5. B reads its lexicon under the companies of the question, keeps it by set of companies and reads
it again after 10 minutes: an article of another company is never resolved. A lexicon over the 1 000 rows of
the sandbox makes the engine unavailable.

Decision 6. The GPU serves one model at a time and the engines keep the traces of the last question on
themselves: ``Turn`` gives the engine to one question at a time; a question that waits more than the timeout
is refused with a delay to retry after. The answer of an engine is the result of its majority draw, already
run under the companies of the question: nothing runs again.
"""

import logging
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

from mizan_text2sql import catalog, confidence, function_calling, hybrid, llm, pipeline, sandbox, systems

logger = logging.getLogger(__name__)

# The engines and the system of eval/scripts/systemes_text2sql.py each one serves, as QR2 evaluated it.
ENGINES = {
    "fonctions-qwen7b-propositions": "fonctions-qwen7b-propositions",  # B and the proposals (default)
    "fonctions-qwen7b": "fonctions-qwen7b",  # B, the system QR2 chose, as measured
    "copilote-local": "copilote-qwen7b",  # C-local
    "copilote-api": "copilote-groq",  # C-API, Groq, in API mode only
    "hybride": "hybride-qwen7b",  # D
}
DEFAULT_ENGINE = "fonctions-qwen7b-propositions"  # plan CP-01, decisions 6 and 10
API_ENGINES = frozenset({"copilote-api"})  # the engines that send to an API, refused in local mode
# B and D offer functions to the local model, which must be able to call them (plan CP-02/ODO-08, decision 5).
FUNCTION_ENGINES = frozenset({"fonctions-qwen7b-propositions", "fonctions-qwen7b", "hybride"})
# Added to the prompt of the engine by API: the answer is written from the rows, which must hold what it names
# and what it measures. The draws also agree more often when they give the same columns.
ANSWER_RULES = (
    "Quand la question demande un ou plusieurs articles, renvoie dans cet ordre : article, reference, puis la mesure "
    "demandée ou celle qui les classe (quantité, montant, taux). Pour un fournisseur ou un client : son nom, puis "
    "la mesure. Aucune autre colonne.",
    "Une question au singulier sur un maximum ou un minimum (« quel est le plus… », « what is the best… ») attend "
    "une seule ligne : order by … limit 1. L'article le plus vendu est celui dont la somme de quantite_livree est "
    "la plus grande.",
)
MAX_KEPT = 8  # couples (engine, local model) kept (plan CP-02/ODO-08, decision 7)
LEXICON_TTL = 600.0  # seconds a lexicon is kept before it is read again (decision 5)
BUSY_RETRY_AFTER = 30  # seconds a question refused for want of a turn is told to wait (decision 6)


class PatientApiClient(llm.ApiClient):
    """An API client that waits out a short 429, then sends the same call again (``MIZAN_COPILOT_API_WAIT``).

    A question makes five calls, which nearly use up the tokens per minute of a free offer: the last ones are
    often refused for a few seconds. Without this wait, the whole question is lost.

    Args:
        max_wait: The seconds one call may wait in all; a longer delay raises ``llm.RateLimited`` at once.
        sleep: How to wait, for a test.
    """

    def __init__(
        self, provider: llm.Provider, *, max_wait: float, sleep: Callable[[float], None] = time.sleep, **settings
    ) -> None:
        super().__init__(provider, **settings)
        self.max_wait = max_wait
        self._sleep = sleep

    def chat(self, model, messages, *, options, tools=None) -> llm.Reply:
        left = self.max_wait
        while True:
            try:
                return super().chat(model, messages, options=options, tools=tools)
            except llm.RateLimited as refusal:
                delay = refusal.retry_after + 0.5  # a margin: the delays of the API are rounded
                if delay > left:
                    raise
                left -= delay
                self._sleep(delay)


class Unavailable(Exception):
    """The engine cannot answer for now: its lexicon is over the rows of the sandbox (decision 5)."""


class Busy(Exception):
    """A question waited for its turn beyond the timeout (decision 6).

    Attributes:
        retry_after: The seconds to wait before asking again.
    """

    def __init__(self, retry_after: int = BUSY_RETRY_AFTER) -> None:
        super().__init__(f"le copilote répond à une autre question : réessayer dans {retry_after} s")
        self.retry_after = retry_after


class Sandbox:
    """The sandbox of the views on the base of the service, as ``mizan_copilot`` (decision 4).

    Its ``repr`` never shows the connection, which holds the password.
    """

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def __call__(self, sql: str, companies: Sequence[int]) -> sandbox.Result:
        return sandbox.run(sql, list(companies), dsn=self._dsn)

    def __repr__(self) -> str:
        return "Sandbox(mizan_copilot)"


class Lexicons:
    """The lexicons of B, one by set of companies, read again after ``ttl`` seconds (decision 5).

    Keeping a lexicon drops those older than ``ttl``: the memory holds the sets of companies asked lately.

    Args:
        run: ``run(sql, companies)``, the sandbox of the service.
        ttl: Seconds a lexicon is kept.
        clock: The clock that dates each reading, for a test.
    """

    def __init__(
        self,
        run: Callable[[str, Sequence[int]], sandbox.Result],
        *,
        ttl: float = LEXICON_TTL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.run = run
        self.ttl = ttl
        self._clock = clock
        self._kept: dict[tuple[int, ...], tuple[float, catalog.Lexicon]] = {}

    def get(self, companies: Sequence[int]) -> catalog.Lexicon:
        """The lexicon of ``companies``, read under them if it is not kept or older than ``ttl``.

        Raises:
            Unavailable: if a query of the lexicon is over the rows of the sandbox.
        """
        key = tuple(sorted(set(companies)))
        now = self._clock()
        kept = self._kept.get(key)
        if kept is not None and now - kept[0] < self.ttl:
            return kept[1]
        try:
            lexicon = catalog.Lexicon.read(self.run, companies=key)
        except catalog.TruncatedLexicon:
            raise Unavailable(
                f"lexique de plus de {sandbox.MAX_ROWS} lignes par requête : moteur indisponible"
            ) from None
        self._kept = {kept: entry for kept, entry in self._kept.items() if now - entry[0] < self.ttl}
        self._kept[key] = (now, lexicon)
        return lexicon


class _QuestionLexicon:
    """The lexicon B reads: that of the companies of the question being answered (decision 5)."""

    def __init__(self, lexicons: Lexicons) -> None:
        self.lexicons = lexicons
        self.companies: list[int] = []

    def get(self) -> catalog.Lexicon:
        return self.lexicons.get(self.companies)


@dataclass(frozen=True)
class Answer:
    """What an engine answers to one question.

    Attributes:
        result: The result of the majority draw, run under the companies of the question; None on an
            abstention.
        majority_sql: The query of the majority, as the model or the catalogue wrote it, even under τ.
        confidence: The size of the majority group over N.
        message: The abstention message of CP-04, None for an answer.
        draws: N, the draws of the copilot that answered, as it holds it (plan ERG-01, decision 1); None
            without the model, for a reviewed query or a question pré-remplie.
        model: The model that wrote the query; None without the model.
    """

    result: sandbox.Result | None
    majority_sql: str | None
    confidence: float
    message: str | None
    draws: int | None = None
    model: str | None = None

    @property
    def abstained(self) -> bool:
        return self.result is None


class Engine:
    """One engine of the service: a system as QR2 evaluated it, its name and its model.

    Call :meth:`answer` within :meth:`Turn.hold` only: the system keeps the traces of its last question.

    Attributes:
        name: The name of the engine (a key of ``ENGINES``).
        model: The model it asks.
        system: A ``confidence.Copilot`` (B, C-local, C-API) or a ``hybrid.Hybrid`` (D).
        backups: The couples (model, system) that answer in turn when ``model`` is at its limit, by API only. Each
            makes all the draws itself: the confidence compares the draws of one model.
    """

    def __init__(
        self,
        name: str,
        model: str,
        system,
        lexicon: _QuestionLexicon | None = None,
        backups: Sequence[tuple[str, confidence.Copilot]] = (),
    ) -> None:
        self.name = name
        self.model = model
        self.system = system
        self._lexicon = lexicon
        self.backups = tuple(backups)

    def answer(self, question: str, companies: Sequence[int]) -> Answer:
        """The answer of the system to ``question`` under ``companies``, from its majority draw.

        Raises:
            Unavailable: if the lexicon of B cannot be read whole.
            llm.LlmError: for a failure of the model, as the system raises it; with backups, when all are at their
                limit or fail, ``llm.RateLimited`` with the shortest delay.
        """
        companies = list(companies)
        if self._lexicon is not None:
            self._lexicon.companies = companies
        try:
            return self._answer(self.model, self.system, question, companies)
        except llm.RateLimited as limited:
            delay = limited.retry_after
        for model, system in self.backups:
            logger.warning("%s à sa limite : %s répond", self.model, model)
            try:
                return self._answer(model, system, question, companies)
            except llm.RateLimited as limited:
                delay = min(delay, limited.retry_after)
            except llm.LlmError as error:
                logger.warning("%s en échec : %s", model, type(error).__name__)
        raise llm.RateLimited(delay)

    def _answer(self, model: str, system, question: str, companies: list[int]) -> Answer:
        sql = system.answer(question, companies)
        branch = self._branch(system)
        if sql is None:
            return Answer(
                None,
                branch.last_majority_sql,
                branch.last_confidence,
                branch.last_message,
                draws=branch.n,
                model=model,
            )
        seed = branch.last_result.answer_seed
        draw = next(draw for draw in branch.last_draws if draw.seed == seed)
        return Answer(draw.result, sql, branch.last_confidence, None, draws=branch.n, model=model)

    @staticmethod
    def _branch(system) -> confidence.Copilot:
        """The copilot whose draws give the answer: the system, or for D the branch that answered, or C."""
        if isinstance(system, hybrid.Hybrid):
            return system.first if system.last_trace.branch == hybrid.BRANCH_B else system.second
        return system


def _functions(
    client, run, lexicon, model: str, tau: float, entries: Sequence[catalog.Entry] = catalog.ENTRIES
) -> confidence.Copilot:
    """B: the local model calling the catalogue, local only, five draws (as ``_functions`` of QR2).

    ``entries`` are the functions it offers: the 15 measured, or those with the proposals (plan CP-01).
    """
    calling = function_calling.FunctionCalling(
        model, client=client, run=run, lexicon=lexicon, entries=entries
    )
    return confidence.Copilot(calling, n=systems.N_DRAWS, tau=tau, provider="qwen7b")


def _copilot(
    client,
    run,
    examples: Sequence[pipeline.Example],
    model: str,
    label: str,
    num_predict: int,
    tau: float,
    extra_rules: Sequence[str] = (),
) -> confidence.Copilot:
    """C: the pipeline of CP-02 with ``examples``, five draws (as ``_copilot`` of QR2, without ``extra_rules``)."""
    pipe = pipeline.Pipeline(
        model, examples, client=client, run=run, num_predict=num_predict, extra_rules=extra_rules
    )
    return confidence.Copilot(pipe, n=systems.N_DRAWS, tau=tau, provider=label)


def build_engine(
    name: str,
    *,
    run: Callable[[str, Sequence[int]], sandbox.Result],
    local_client,
    api_client: llm.ApiClient | None = None,
    lexicons: Lexicons | None = None,
    examples: Sequence[pipeline.Example] | None = None,
    local_model: str = systems.REFERENCE_MODEL,
    backup_clients: Mapping[str, llm.ApiClient] | None = None,
) -> Engine:
    """Build the engine ``name`` with the settings QR2 evaluated (decision 2).

    Args:
        name: A key of ``ENGINES``.
        run: The sandbox of the service, ``run(sql, companies)``.
        local_client: The client of Ollama, for B, C-local and D.
        api_client: The client of Groq in API mode, for ``copilote-api`` only.
        lexicons: The lexicons of B by set of companies; by default, read through ``run``.
        examples: The examples of C and D; by default those QR2 measured, the development questions. The
            service adds the reviewed corrections (plan HITL-04, decision 6).
        local_model: The model of Ollama B, C-local and D ask; without effect on ``copilote-api``.
        backup_clients: The other models of the API and their clients, for ``copilote-api`` at its limit. QR2 did
            not evaluate them: their answers say so (``evaluated``).

    Raises:
        ValueError: for an unknown engine, or ``copilote-api`` without its client.
    """
    if name not in ENGINES:
        raise ValueError(f"moteur inconnu : {name!r} ; connus : {', '.join(ENGINES)}")
    lexicons = lexicons if lexicons is not None else Lexicons(run)
    examples = examples if examples is not None else systems.dev_examples()
    tau = systems.TAU
    if name in ("fonctions-qwen7b", "fonctions-qwen7b-propositions"):
        lexicon = _QuestionLexicon(lexicons)
        entries = catalog.ENTRIES
        if name == "fonctions-qwen7b-propositions":
            entries = (*catalog.ENTRIES, *catalog.PROPOSAL_ENTRIES)
        system = _functions(local_client, run, lexicon, local_model, tau["fonctions-qwen7b"], entries)
        return Engine(name, local_model, system, lexicon)
    if name == "copilote-local":
        system = _copilot(
            local_client, run, examples, local_model, "qwen7b", llm.NUM_PREDICT_SQL, tau["qwen7b"]
        )
        return Engine(name, local_model, system)
    if name == "copilote-api":
        if api_client is None:
            raise ValueError("copilote-api demande un client de l'API de Groq, en mode api")

        def by_api(client, model: str) -> confidence.Copilot:
            return _copilot(
                client, run, examples, model, "groq", llm.NUM_PREDICT_API, tau["groq"], extra_rules=ANSWER_RULES
            )

        backups = [(model, by_api(client, model)) for model, client in (backup_clients or {}).items()]
        return Engine(name, llm.GROQ.model, by_api(api_client, llm.GROQ.model), backups=backups)
    lexicon = _QuestionLexicon(lexicons)
    first = _functions(local_client, run, lexicon, local_model, systems.HYBRID_TAU["b"])
    second = _copilot(
        local_client, run, examples, local_model, "qwen7b", llm.NUM_PREDICT_SQL, systems.HYBRID_TAU["c"]
    )
    return Engine(name, local_model, hybrid.Hybrid(first, second), lexicon)


def evaluated(name: str, model: str | None) -> bool | None:
    """Whether QR2 evaluated ``model`` in the engine ``name``; None without a model (plan CP-02/ODO-08,
    decision 8): the reference model and that of the API are; no other local model is, nor a backup of the API."""
    if model is None:
        return None
    return model == (llm.GROQ.model if name in API_ENGINES else systems.REFERENCE_MODEL)


class Kept:
    """The engines built, one by couple (engine, local model) (plan CP-02/ODO-08, decision 7).

    Each is built at its first use, then kept; beyond ``MAX_KEPT`` couples, the one built first leaves. An
    engine that leaves while it answers ends its answer: its question holds it. ``Turn`` stays the same for
    all of them.

    Args:
        build: ``build(name, local_model)``, the engine of a couple.
    """

    def __init__(self, build: Callable[[str, str], Engine]) -> None:
        self._build = build
        self._engines: dict[tuple[str, str], Engine] = {}
        self._lock = threading.Lock()  # two questions at once build the engine of a couple once

    def __len__(self) -> int:
        return len(self._engines)

    def get(self, name: str, local_model: str) -> Engine:
        """The engine ``name`` with ``local_model``, built if it is not kept."""
        couple = (name, local_model)
        with self._lock:
            if couple not in self._engines:
                self._engines[couple] = self._build(name, local_model)
                if len(self._engines) > MAX_KEPT:
                    del self._engines[next(iter(self._engines))]  # a dict keeps the order of the builds
            return self._engines[couple]


class Turn:
    """One question at a time on the engine (decision 6): a lock, taken within ``timeout`` seconds or refused.

    The lock lives in memory: the service runs in one uvicorn process.
    """

    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        self._lock = threading.Lock()

    @contextmanager
    def hold(self) -> Iterator[None]:
        """Hold the engine for one question.

        Raises:
            Busy: if the engine is still held after ``timeout`` seconds.
        """
        if not self._lock.acquire(timeout=self.timeout):
            raise Busy()
        try:
            yield
        finally:
            self._lock.release()
