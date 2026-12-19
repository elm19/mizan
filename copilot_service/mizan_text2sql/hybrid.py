"""System D of QR2: B first, C-local when no function fits (plan QR2, lot 1, decision 6).

D asks B (the reference model calling a function of the shared catalogue, five draws at seeds 1 to 5) and
gives its answer when its confidence reaches τ_B^D. Otherwise, under that threshold or when every draw of B
is null, it asks C-local (the pipeline of CP-02 writing free SQL, five draws at seeds 1 to 5) and gives its
answer when its confidence reaches τ_C^D. Otherwise D abstains. Both run locally, through
``confidence.Copilot``: D never sends a question to an API. Its confidence is that of the branch that
answers, or that of C when D abstains; its trace keeps the branch followed and the reasons of the null draws
of B.

The pair (τ_B^D, τ_C^D) is tuned on the grid k/N × k/N with the cost of CP-04 (a wrong answer 1, an abstention
on a question with an answer 0.5, an answer to a question without one 1), from the campaigns of B and of
C-local on the development set. Between two pairs of equal cost, the larger coverage wins, then the smaller
τ_B^D, then the smaller τ_C^D (protocol QR2, § 2).
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from mizan_text2sql import confidence, llm

BRANCH_B = "B"
BRANCH_C = "C"
ABSTENTION = "abstention"


@dataclass(frozen=True)
class HybridTrace:
    """What D did on a question.

    Attributes:
        branch: ``B`` or ``C``, the branch that answered, or ``abstention``.
        confidence_b: The confidence of B.
        confidence_c: The confidence of C, or None when C was not asked.
        reasons_b: The null draws of B, ``seed:reason`` each, in the order of the seeds.
    """

    branch: str
    confidence_b: float
    confidence_c: float | None
    reasons_b: tuple[str, ...]


class Hybrid:
    """System D: B at τ_B^D, else C-local at τ_C^D, else an abstention (decision 6).

    Built from nothing by ``systemes_text2sql.py``; ``answer(question, companies)`` gives the SQL of the
    answer or None. ``last_confidence`` and ``last_majority_sql`` are read by the evaluator (decision 11 of
    CP-02 and CP-04).

    Args:
        first: B, a ``confidence.Copilot`` whose ``tau`` is τ_B^D.
        second: C-local, a ``confidence.Copilot`` whose ``tau`` is τ_C^D.

    Raises:
        ValueError: if either branch is served by an API: D runs in local mode only.
    """

    def __init__(self, first: confidence.Copilot, second: confidence.Copilot) -> None:
        for branch in (first, second):
            if isinstance(branch.pipeline.client, llm.ApiClient | llm.ServiceClient):
                raise ValueError("D tourne en mode local seulement : un client Ollama est attendu")
        self.first = first
        self.second = second
        self.last_confidence: float | None = None
        self.last_majority_sql: str | None = None
        self.last_message: str | None = None
        self.last_trace: HybridTrace | None = None

    def answer(self, question: str, companies: list[int]) -> str | None:
        """B if it reaches τ_B^D, else C if it reaches τ_C^D, else None (an abstention)."""
        sql = self.first.answer(question, companies)
        traces = getattr(self.first.pipeline, "last_traces", ())
        reasons = tuple(f"{trace.seed}:{trace.reason}" for trace in traces if trace.reason)
        if sql is not None:  # C is never asked
            self._keep(self.first, HybridTrace(BRANCH_B, self.first.last_confidence, None, reasons))
            return sql
        sql = self.second.answer(question, companies)
        branch = BRANCH_C if sql is not None else ABSTENTION
        trace = HybridTrace(branch, self.first.last_confidence, self.second.last_confidence, reasons)
        self._keep(self.second, trace)
        return sql

    def _keep(self, branch: confidence.Copilot, trace: HybridTrace) -> None:
        """The confidence, majority query and message of ``branch``, the one that answered or C."""
        self.last_confidence = branch.last_confidence
        self.last_majority_sql = branch.last_majority_sql
        self.last_message = branch.last_message
        self.last_trace = trace


# --- Tuning of the pair (decision 6) ---------------------------------------------


@dataclass(frozen=True)
class PairRecord:
    """One question, as the campaigns of B and of C-local saw it.

    Attributes:
        answerable: Whether the question has an answer.
        confidence_b, right_b: The confidence of B and whether its majority is right.
        confidence_c, right_c: The same for C-local.
    """

    answerable: bool
    confidence_b: float
    right_b: bool
    confidence_c: float
    right_c: bool


@dataclass(frozen=True)
class PairScore:
    """The total cost of a pair over the records, and its coverage: the questions D answers."""

    tau_b: float
    tau_c: float
    cost: float
    coverage: int


def outcome(record: PairRecord, tau_b: float, tau_c: float) -> tuple[bool, bool]:
    """Whether D answers ``record`` at the pair, and whether its answer is right."""
    if confidence.answers(record.confidence_b, tau_b):
        return True, record.right_b
    if confidence.answers(record.confidence_c, tau_c):
        return True, record.right_c
    return False, False


def record_cost(record: PairRecord, tau_b: float, tau_c: float) -> float:
    """The cost of CP-04 of one question for D at the pair: that of the branch that answers, or of C.

    D answers by B when B answers at τ_B^D; otherwise its answer, or its abstention, is that of C at τ_C^D.
    The cost is then ``confidence.record_cost`` of that branch, so that D is tuned on the cost of τ_B and τ_C.
    """
    if confidence.answers(record.confidence_b, tau_b):
        branch, tau = confidence.TauRecord(record.confidence_b, record.right_b, record.answerable), tau_b
    else:
        branch, tau = confidence.TauRecord(record.confidence_c, record.right_c, record.answerable), tau_c
    return confidence.record_cost(branch, tau)


def pair_scores(records: Sequence[PairRecord], n: int) -> list[PairScore]:
    """The cost and coverage of each pair of the grid k/n × k/n, τ_B^D first."""
    scores = []
    for tau_b in confidence.tau_candidates(n):
        for tau_c in confidence.tau_candidates(n):
            cost = sum(record_cost(record, tau_b, tau_c) for record in records)
            coverage = sum(outcome(record, tau_b, tau_c)[0] for record in records)
            scores.append(PairScore(tau_b, tau_c, cost, coverage))
    return scores


def best_pair(scores: Iterable[PairScore]) -> PairScore:
    """The least cost; then the larger coverage, the smaller τ_B^D, the smaller τ_C^D (protocol, § 2)."""
    return min(scores, key=lambda score: (score.cost, -score.coverage, score.tau_b, score.tau_c))


def tune_pair(records: Sequence[PairRecord], n: int) -> PairScore:
    """The pair (τ_B^D, τ_C^D) tuned on ``records``, with its cost and coverage (decision 6)."""
    return best_pair(pair_scores(records, n))


def verdicts(records: Sequence[PairRecord], tau_b: float, tau_c: float) -> list[bool]:
    """The strict verdict of D on each record: a right answer, or an abstention on a question without one."""
    found = []
    for record in records:
        answered, right = outcome(record, tau_b, tau_c)
        found.append(answered and right if record.answerable else not answered)
    return found
