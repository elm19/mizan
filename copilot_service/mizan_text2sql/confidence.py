"""Confidence by execution consistency of CP-04 (plan CP-02, lot 3, decisions 8 and 6).

Decision 8. A copilot answers a question with N independent draws of the pipeline (temperature 0.7, seeds
1..N, correction included). The executed results are grouped by equality
(``evaluation.same_result(…, ordered=False)``); the confidence is the size of the majority group over N, and
the answer is the query of the first draw by seed in that group. A failed draw counts in N without joining a
group. Under a threshold τ, tuned on the development set for the cost of decision 8, the system abstains, with
an explicit message. The calibration on the development set is reported too: accuracy by confidence value, the
expected calibration error (ECE), the Brier score and the area under the risk–coverage curve (AURC).

Nothing here reaches PostgreSQL or a model: it works on the draws a pipeline produced.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from mizan_text2sql import evaluation

DEFAULT_N = 5  # draws by default (cahier); decision 6 also reads the confidence at N = 3 on the first 3
DEFAULT_TEMPERATURE = 0.7  # decision 4: fixed a priori, the development set being too small to tune it

# Cost of decision 8 (τ so that the system answers only if its estimated precision passes 2/3).
COST_WRONG = 1.0  # a wrong answer
COST_ABSTAIN_ANSWERABLE = 0.5  # an abstention on a question with an answer
COST_ANSWER_UNANSWERABLE = 1.0  # an answer given to a question without one
COST_RIGHT = 0.0  # a right answer
COST_ABSTAIN_UNANSWERABLE = 0.0  # a right abstention


@dataclass(frozen=True)
class Draw:
    """One draw of the pipeline: its seed, the SQL it produced and the result it ran, or None on a failure."""

    seed: int
    sql: str | None
    result: object  # a ``sandbox.Result``, or None when the draw failed (no SQL, a refusal or an error)


@dataclass(frozen=True)
class ConfidenceResult:
    """The confidence of a question over its draws (decision 8).

    Attributes:
        sql: The query of the majority group, by the smallest seed, or None if no draw succeeded.
        confidence: Size of the majority group over N.
        n: The number of draws, failures included.
        groups: The seeds of each group, the majority first, each group's seeds sorted.
        answer_seed: The seed of the answer, or None.
    """

    sql: str | None
    confidence: float
    n: int
    groups: tuple[tuple[int, ...], ...]
    answer_seed: int | None


def group_draws(draws: Sequence[Draw]) -> list[list[Draw]]:
    """Group the successful draws by equal result (``same_result`` ordered=False, decision 8).

    A draw with no result (a failure) joins no group. The first draw of a group, by the order given, is its
    representative for the equality test.
    """
    groups: list[list[Draw]] = []
    for draw in draws:
        if draw.result is None:
            continue
        for group in groups:
            if evaluation.same_result(group[0].result, draw.result, ordered=False):
                group.append(draw)
                break
        else:
            groups.append([draw])
    return groups


def confidence(draws: Sequence[Draw]) -> ConfidenceResult:
    """The confidence of a question over its draws (decision 8).

    Confidence is the size of the majority group over N. Between two groups of the same size, the one with the
    smallest seed wins. The answer is the query of the first draw, by seed, in the majority group. Confidence
    is 0 and the answer None when no draw succeeds.
    """
    draws = list(draws)
    n = len(draws)
    groups = group_draws(draws)
    if not groups:
        return ConfidenceResult(None, 0.0, n, (), None)
    groups.sort(key=lambda group: (-len(group), min(draw.seed for draw in group)))
    best = groups[0]
    answer = min(best, key=lambda draw: draw.seed)
    group_seeds = tuple(tuple(sorted(draw.seed for draw in group)) for group in groups)
    return ConfidenceResult(answer.sql, len(best) / n if n else 0.0, n, group_seeds, answer.seed)


def abstention_message(confidence_value: float, tau: float) -> str:
    """The explicit abstention message: it gives the confidence and the threshold (decision 8)."""
    return (
        f"Je préfère ne pas répondre : ma confiance est de {confidence_value:.0%}, "
        f"sous le seuil de {tau:.0%}. Reformulez ou précisez la question."
    )


class Copilot:
    """A copilot system of CP-04: N draws of a pipeline, a confidence and an abstention under τ (decision 8).

    Built from nothing by ``systemes_text2sql.py``; ``answer(question, companies)`` gives the SQL of the
    answer or None (an abstention). ``last_confidence`` is read by the evaluator (decision 11).

    Attributes:
        pipeline: A pipeline whose ``draw(question, companies, seed, temperature)`` gives a trace, a result.
        n: Number of draws (5 by default).
        tau: Abstention threshold, tuned on the development set (decision 8).
        temperature: Sampling temperature of the draws (0.7).
        provider: The provider label kept in the trace, when the model is served by an API (decision 9).
    """

    def __init__(
        self,
        pipeline,
        *,
        n: int = DEFAULT_N,
        tau: float = 0.0,
        temperature: float = DEFAULT_TEMPERATURE,
        provider: str | None = None,
    ) -> None:
        self.pipeline = pipeline
        self.n = n
        self.tau = tau
        self.temperature = temperature
        self.provider = provider
        self.last_confidence: float | None = None
        self.last_result: ConfidenceResult | None = None
        self.last_message: str | None = None
        self.last_draws: list[Draw] = []
        self.last_majority_sql: str | None = None  # the majority query, even under τ; read by the evaluator

    def draws(self, question: str, companies: list[int]) -> list[Draw]:
        """N independent draws, seeds 1..N, at the system temperature (decision 8); no draw beyond N."""
        drawn = []
        for seed in range(1, self.n + 1):
            trace, result = self.pipeline.draw(question, companies, seed=seed, temperature=self.temperature)
            drawn.append(Draw(seed=seed, sql=trace.sql, result=result))
        return drawn

    def answer(self, question: str, companies: list[int]) -> str | None:
        """Give the SQL of the majority answer above τ, or None (an abstention) under it (decision 8)."""
        self.last_draws = self.draws(question, companies)
        result = confidence(self.last_draws)
        self.last_result = result
        self.last_confidence = result.confidence
        self.last_majority_sql = result.sql  # the majority query, kept even when abstaining (decision 11)
        if result.sql is None or result.confidence < self.tau:
            self.last_message = abstention_message(result.confidence, self.tau)
            return None
        self.last_message = None
        return result.sql


# --- Tuning of τ (decision 8) -----------------------------------------------


@dataclass(frozen=True)
class TauRecord:
    """One question's outcome, for the tuning of τ (decision 8).

    Attributes:
        confidence: The confidence the copilot reached on the question.
        right: Whether the majority answer is right (meaningful only for an answerable question).
        answerable: Whether the question has an answer.
    """

    confidence: float
    right: bool
    answerable: bool = True


def answers(confidence_value: float, tau: float) -> bool:
    """Whether a copilot answers: it has a majority (confidence > 0) and its confidence reaches ``tau``."""
    return confidence_value > 0 and confidence_value >= tau


def record_cost(record: TauRecord, tau: float) -> float:
    """The cost of one question at threshold ``tau`` (decision 8).

    The system answers when it has a majority (confidence > 0) and the confidence reaches ``tau``.
    """
    answered = answers(record.confidence, tau)
    if record.answerable:
        if answered:
            return COST_RIGHT if record.right else COST_WRONG
        return COST_ABSTAIN_ANSWERABLE
    return COST_ANSWER_UNANSWERABLE if answered else COST_ABSTAIN_UNANSWERABLE


def total_cost(records: Sequence[TauRecord], tau: float) -> float:
    """The total cost of ``records`` at threshold ``tau`` (decision 8)."""
    return sum(record_cost(record, tau) for record in records)


def tau_candidates(n: int) -> list[float]:
    """The candidate thresholds ``0, 1/n, …, 1`` (decision 8)."""
    return [index / n for index in range(n + 1)]


def tune_tau(records: Sequence[TauRecord], n: int) -> float:
    """The threshold of minimal total cost; the smallest τ wins a tie (decision 8)."""
    best_tau, best_cost = 0.0, None
    for tau in tau_candidates(n):  # ascending, so a strict improvement keeps the smallest τ of minimal cost
        cost = total_cost(records, tau)
        if best_cost is None or cost < best_cost:
            best_tau, best_cost = tau, cost
    return best_tau


# --- Calibration (decision 8) -----------------------------------------------

# A calibration pair is (confidence, correct): the confidence of a question and whether its answer is right.


def accuracy_by_confidence(pairs: Sequence[tuple[float, bool]]) -> dict[float, tuple[int, int]]:
    """Accuracy by confidence value: ``{confidence: (right, total)}``, sorted by confidence (decision 8)."""
    buckets: dict[float, list[int]] = {}
    for conf, correct in pairs:
        bucket = buckets.setdefault(conf, [0, 0])
        bucket[0] += int(bool(correct))
        bucket[1] += 1
    return {conf: (right, total) for conf, (right, total) in sorted(buckets.items())}


def ece(pairs: Sequence[tuple[float, bool]]) -> float:
    """Expected calibration error: mean gap between confidence and accuracy, binned by value (decision 8)."""
    n = len(pairs)
    if not n:
        return 0.0
    return sum(
        (total / n) * abs(right / total - conf)
        for conf, (right, total) in accuracy_by_confidence(pairs).items()
    )


def brier(pairs: Sequence[tuple[float, bool]]) -> float:
    """Brier score: the mean of ``(confidence − outcome)²`` (decision 8)."""
    if not pairs:
        return 0.0
    return sum((conf - int(bool(correct))) ** 2 for conf, correct in pairs) / len(pairs)


def risk_coverage(pairs: Sequence[tuple[float, bool]]) -> list[tuple[float, float]]:
    """The risk–coverage curve: ``(coverage, selective risk)`` at each confidence-tie boundary (decision 8).

    The pairs are read from the most confident; a group of equal confidence advances coverage by its size,
    and the risk at that coverage is the error rate over everything covered so far.
    """
    if not pairs:
        return []
    n = len(pairs)
    ordered = sorted(pairs, key=lambda pair: -pair[0])
    points: list[tuple[float, float]] = []
    covered = errors = index = 0
    while index < len(ordered):
        conf = ordered[index][0]
        while index < len(ordered) and ordered[index][0] == conf:  # consume the whole tie group
            covered += 1
            errors += 0 if bool(ordered[index][1]) else 1
            index += 1
        points.append((covered / n, errors / covered))
    return points


def aurc(pairs: Sequence[tuple[float, bool]]) -> float:
    """Area under the risk–coverage curve, a Riemann sum over the confidence groups (decision 8)."""
    area = previous = 0.0
    for coverage, risk in risk_coverage(pairs):
        area += risk * (coverage - previous)
        previous = coverage
    return area
