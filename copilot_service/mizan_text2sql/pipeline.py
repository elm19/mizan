"""Text-to-SQL pipeline of CP-02: lexical selection, generation, execution and correction (plan CP-02, lot 2).

Decision 7. The pipeline picks the views and the examples closest to the question by a BM25 written here, on a
normalised text (lower case, accents stripped, French stop words removed); no embedding model, so nothing more
to download and a deterministic score. It keeps the ``k`` closest views, plus any view read by a retained
example, and the three closest examples (``dev.jsonl`` only, never the asked question itself). It builds the
prompt (``prompts.build_pipeline_messages``), generates the query, runs it in the sandbox with the companies
of the question, and on a refusal of the sandbox or a PostgreSQL error feeds the faulty query and the error
to the model, twice at most; an empty result is no error. After three failures ``answer`` returns None. Every
question leaves an :class:`Answer` trace: the views, the examples, each attempt and the final SQL. The
template is "SQL only" by default; ``pipeline-arctic`` asks Arctic to reason first (plan QR2, lot 1,
decision 4).

The pipeline never passes a line of result to the model: the prompt holds the views, the examples and, on a
correction, the faulty query and the error message, nothing executed. Sent to an API, an error of PostgreSQL
whose message may quote a value read goes as its SQLSTATE only (``correction_error``, suite S10 of QR2).
"""

import math
import re
import time
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from mizan_text2sql import llm, prompts, sandbox

# Lexical selection (decision 7).
K1 = 1.5
B = 0.75
DEFAULT_K = 2  # views kept by default; tuned on the view recall of the development set
N_EXAMPLES = 3  # examples kept
MAX_CORRECTIONS = 2  # corrections at most, so three queries at most (decision 7)
# French stop words removed before scoring: articles, pronouns, common verbs and the interrogatives of the
# set, plus the one-letter elisions (``l'``, ``d'``…). Accents are already stripped before this set is read.
_STOPWORDS = (
    "a au aux avec ce ces dans de des du elle en et eux il ils je la le les leur lui ma mais me meme mes moi "
    "mon ne nos notre nous on ou par pas pour qu que qui sa se ses son sur ta te tes toi ton tu un une vos "
    "votre vous c d j l m n s t y est ont ete etre ceci cela sont quel quelle quels quelles combien comment "
    "quand dont"
)
STOPWORDS = frozenset(_STOPWORDS.split())
_WORD = re.compile(r"[a-z0-9]+")


def normalize_text(text: str) -> list[str]:
    """Tokenise ``text`` for BM25: fold case, strip accents, keep words, drop stop words (decision 7)."""
    folded = unicodedata.normalize("NFKD", text.casefold())
    without_accents = "".join(char for char in folded if not unicodedata.combining(char))
    return [token for token in _WORD.findall(without_accents) if token not in STOPWORDS]


class Bm25:
    """A BM25 index over documents given as raw text, tokenised by :func:`normalize_text`.

    ``idf(t) = ln(1 + (N - df + 0.5) / (df + 0.5))`` stays positive; ``k1`` and ``b`` are the usual defaults.
    """

    def __init__(self, documents: Sequence[str], *, k1: float = K1, b: float = B) -> None:
        self.k1, self.b = k1, b
        self.documents = [normalize_text(document) for document in documents]
        self.lengths = [len(tokens) for tokens in self.documents]
        self.count = len(self.documents)
        self.avg_length = sum(self.lengths) / self.count if self.count else 0.0
        self.frequency: dict[str, int] = {}
        for tokens in self.documents:
            for token in set(tokens):
                self.frequency[token] = self.frequency.get(token, 0) + 1

    def _idf(self, token: str) -> float:
        df = self.frequency.get(token, 0)
        return math.log(1 + (self.count - df + 0.5) / (df + 0.5)) if df else 0.0

    def scores(self, query: str) -> list[float]:
        """The BM25 score of each document for ``query``, in document order."""
        terms = normalize_text(query)
        scores = []
        for index, tokens in enumerate(self.documents):
            length_norm = (
                1 - self.b + self.b * self.lengths[index] / self.avg_length if self.avg_length else 1
            )
            score = 0.0
            for term in terms:
                tf = tokens.count(term)
                if tf:
                    score += self._idf(term) * tf * (self.k1 + 1) / (tf + self.k1 * length_norm)
            scores.append(score)
        return scores

    def top(self, query: str, n: int) -> list[int]:
        """The indexes of the ``n`` best documents for ``query``; equal scores keep document order."""
        scores = self.scores(query)
        return sorted(range(self.count), key=lambda index: -scores[index])[:n]


@dataclass(frozen=True)
class Example:
    """A question→SQL example of the development set, with the views its query reads (decision 7)."""

    question: str
    sql: str
    views: tuple[str, ...]


@dataclass
class Attempt:
    """One generation and its run: the SQL, the error if it failed, and the tokens and time of the reply."""

    sql: str | None
    error: str | None
    prompt_tokens: int = 0
    eval_tokens: int = 0
    duration: float = 0.0


@dataclass
class Answer:
    """The trace a pipeline keeps for one question (decision 7).

    ``duration`` is the end-to-end time of ``answer`` on the wall clock (selection, generation and the sandbox
    runs of every attempt), the measure of PERF-01 from lot 2 on (remark 1 of the review). It does not count
    the extra run the evaluator does to judge the final query.
    """

    question: str
    views: tuple[str, ...]
    examples: tuple[Example, ...]
    attempts: list[Attempt] = field(default_factory=list)
    sql: str | None = None
    duration: float = 0.0


class ViewIndex:
    """BM25 over the views, each described by its name and the comments of the view and of its columns.

    The views are those of ``prompts.PROMPT_VIEWS``: another document would move the weights of BM25, hence
    the selection of the systems QR2 measured (plan CP-01, decision 4).
    """

    def __init__(self, descriptions: dict[str, prompts.ViewDescription] | None = None) -> None:
        self.descriptions = prompts.view_descriptions() if descriptions is None else descriptions
        documents = [
            " ".join([view, self.descriptions[view].comment, *self.descriptions[view].columns.values()])
            for view in prompts.PROMPT_VIEWS
        ]
        self.index = Bm25(documents)

    def select(self, question: str, k: int, *, extra: Iterable[str] = ()) -> list[str]:
        """The ``k`` closest views, plus ``extra`` (views of the examples), in ``PROMPT_VIEWS`` order."""
        chosen = {prompts.PROMPT_VIEWS[index] for index in self.index.top(question, k)}
        chosen |= set(extra)
        return [view for view in prompts.PROMPT_VIEWS if view in chosen]


class ExampleIndex:
    """BM25 over the text of the examples, excluding the asked question itself (leave-one-out, decision 7)."""

    def __init__(self, examples: Sequence[Example]) -> None:
        self.examples = list(examples)
        self.index = Bm25([example.question for example in self.examples])

    def select(self, question: str, n: int) -> list[Example]:
        """The ``n`` closest examples to ``question``, never the asked question itself."""
        chosen = []
        for index in self.index.top(question, len(self.examples)):
            example = self.examples[index]
            if example.question != question:
                chosen.append(example)
            if len(chosen) == n:
                break
        return chosen


# Suite S10 of QR2 (SEC-06): the classes of SQLSTATE whose message may quote a value read, 22 (a data
# exception: ``invalid input syntax for type integer: "…"``) and 23 (an integrity constraint violation).
DATA_CLASSES = ("22", "23")


def sends_out(client) -> bool:
    """Whether ``client`` sends to an API, out of the station (SEC-06), not to the local Ollama."""
    return isinstance(client, llm.ApiClient | llm.ServiceClient)


def correction_error(refusal: sandbox.Refused, *, api: bool) -> str:
    """The error a correction gives the model (decision 7), from ``refusal`` (suite S10 of QR2, SEC-06).

    In local mode, the refusal as it is: nothing leaves the station. In API mode, an error of PostgreSQL of
    class 22 or 23 goes as its SQLSTATE and a generic message only; any other keeps its message, which quotes
    only the query the model wrote (a syntax, an unknown column, the timeout, a refusal of the analysis).
    """
    if api and refusal.sqlstate and refusal.sqlstate[:2] in DATA_CLASSES:
        return (
            f"{refusal.rule}: SQLSTATE {refusal.sqlstate} : une valeur lue ne convient pas à la requête "
            "(conversion, calcul ou contrainte)"
        )
    return str(refusal)


def view_recall(
    questions: Iterable[object],
    view_index: ViewIndex,
    example_index: ExampleIndex,
    k: int,
    *,
    n_examples: int = N_EXAMPLES,
) -> float:
    """The mean recall of the required views over ``questions`` at depth ``k`` (étape 2.2 measures k=1,2,3).

    Each question exposes ``question`` and ``views``; the selected views are the ``k`` closest plus the views
    of the retained examples (decision 7).
    """
    questions = list(questions)
    if not questions:
        return 0.0
    total = 0.0
    for question in questions:
        examples = example_index.select(question.question, n_examples)
        extra = {view for example in examples for view in example.views}
        selected = set(view_index.select(question.question, k, extra=extra))
        required = set(question.views)
        total += len(selected & required) / len(required) if required else 1.0
    return total / len(questions)


class Pipeline:
    """The Text-to-SQL pipeline of CP-02 (decision 7), and its ablations.

    Built from nothing by ``systemes_text2sql.py`` for the evaluation; ``answer(question, companies)`` gives
    the SQL of the answer or None. ``last_answer`` keeps the trace of the last question.

    Attributes:
        model: The Ollama model name, with its tag.
        examples: The example corpus (``dev.jsonl`` only).
        use_examples, all_views, correct: The three ablations of étape 2.2 (off one step each).
        template: ``prompts.SQL_ONLY`` (default) or ``prompts.REASONING``.
        extra_rules: Rules added to the prompt by the service, none in the systems evaluated.
        num_predict: The tokens generated; by default 384 for SQL only, 1 024 to reason first (decision 4).
    """

    def __init__(
        self,
        model: str,
        examples: Sequence[Example],
        *,
        client,
        run: Callable[[str, Sequence[int]], sandbox.Result],
        descriptions: dict[str, prompts.ViewDescription] | None = None,
        k: int = DEFAULT_K,
        n_examples: int = N_EXAMPLES,
        use_examples: bool = True,
        all_views: bool = False,
        correct: bool = True,
        max_corrections: int = MAX_CORRECTIONS,
        num_predict: int | None = None,
        template: str = prompts.SQL_ONLY,
        extra_rules: Sequence[str] = (),
    ) -> None:
        if template not in prompts.TEMPLATES:
            raise ValueError(f"gabarit inconnu : {template!r}")
        if num_predict is None:  # the budget of the template: 1 024 tokens to reason first, 384 for SQL only
            num_predict = llm.NUM_PREDICT_REASONING if template == prompts.REASONING else llm.NUM_PREDICT_SQL
        self.model = model
        self.examples = list(examples)
        self.client = client
        self.run = run
        self.descriptions = prompts.view_descriptions() if descriptions is None else descriptions
        self.k = k
        self.n_examples = n_examples
        self.use_examples = use_examples
        self.all_views = all_views
        self.correct = correct
        self.max_corrections = max_corrections
        self.num_predict = num_predict
        self.template = template
        self.extra_rules = tuple(extra_rules)
        self.view_index = ViewIndex(self.descriptions)
        self.example_index = ExampleIndex(self.examples)
        self.last_answer: Answer | None = None

    def _select(self, question: str) -> tuple[list[str], list[Example]]:
        """The views and the examples for ``question``, honouring the ablations (decision 7, étape 2.2)."""
        examples = self.example_index.select(question, self.n_examples) if self.use_examples else []
        if self.all_views:
            views = list(prompts.PROMPT_VIEWS)
        else:
            extra = {view for example in examples for view in example.views}
            views = self.view_index.select(question, self.k, extra=extra)
        return views, examples

    def _run(
        self, question: str, companies: list[int], *, options: llm.Options
    ) -> tuple[Answer, sandbox.Result | None]:
        """One run of the pipeline with ``options``: generate, execute and correct (decision 7).

        Returns the :class:`Answer` trace and the executed result of the successful attempt, or None if every
        attempt failed. A reply with no readable query is terminal: a retry would repeat it (review of lot 2,
        suite 1). A failure of the model (``llm.LlmError``) is not caught here: it rises as for the skeletons
        of lot 1, so the evaluator records it as a system error, not a model abstention.
        """
        views, examples = self._select(question)
        messages = prompts.build_pipeline_messages(
            question,
            views=views,
            examples=[(example.question, example.sql) for example in examples],
            descriptions=self.descriptions,
            template=self.template,
            extra_rules=self.extra_rules,
        )
        trace = Answer(question, tuple(views), tuple(examples))
        self.last_answer = (
            trace  # set before the model calls, so a model error leaves the current trace (point 2)
        )
        result: sandbox.Result | None = None
        start = time.perf_counter()
        try:
            for index in range(self.max_corrections + 1):
                reply = self.client.chat(self.model, messages, options=options)
                sql = prompts.extract_sql(reply.text)
                fields = {
                    "prompt_tokens": reply.prompt_tokens,
                    "eval_tokens": reply.eval_tokens,
                    "duration": reply.total_duration,
                }
                if sql is None:  # a reply with no readable query is terminal: a retry would repeat it
                    trace.attempts.append(Attempt(None, "pas de requête SQL lisible", **fields))
                    break
                try:
                    result = self.run(
                        sql, companies
                    )  # an empty result is a success, not an error (decision 7)
                except sandbox.Refused as refusal:
                    result = None
                    trace.attempts.append(Attempt(sql, str(refusal), **fields))
                    if not self.correct or index == self.max_corrections:
                        break
                    error = correction_error(refusal, api=sends_out(self.client))
                    messages = prompts.correction_messages(messages, faulty_sql=sql, error=error)
                    continue
                trace.attempts.append(Attempt(sql, None, **fields))
                trace.sql = sql
                break
        finally:
            trace.duration = time.perf_counter() - start
        return trace, result

    def answer(self, question: str, companies: list[int]) -> str | None:
        """Greedily (temperature 0, seed 0) give the SQL of the answer, or None after three failures."""
        options = llm.Options(num_predict=self.num_predict, temperature=0.0, seed=0)
        trace, _ = self._run(question, companies, options=options)  # ``_run`` sets ``last_answer`` (point 2)
        return trace.sql

    def draw(
        self, question: str, companies: list[int], *, seed: int, temperature: float
    ) -> tuple[Answer, sandbox.Result | None]:
        """One draw of the pipeline at a given seed and temperature, for the confidence of CP-04 (decision 8).

        Returns the trace and the executed result (None on a persistent failure), so the caller can group the
        draws by equal result and compute the confidence.
        """
        options = llm.Options(num_predict=self.num_predict, temperature=temperature, seed=seed)
        trace, result = self._run(question, companies, options=options)  # ``_run`` sets ``last_answer``
        return trace, result
