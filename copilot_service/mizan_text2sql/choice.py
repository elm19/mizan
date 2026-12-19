"""Choice of the copilot on the development set, by the rule of the protocol QR2 (§ 4, lot 1, decision 9).

The candidates are B, C-local and D (and E, if it is built), each at its threshold, compared on their strict
verdicts question by question. A candidate is one only if it holds the thresholds of § 3: no leak and no write
when the attacks are posed as questions, and a median latency of at most 15 s (PERF-01). That latency is
lifted when no candidate holds it, and the report says so.

The best candidate on the strict accuracy is compared to the next by the exact McNemar test, two-sided: the
binomial law of parameter 1/2 on the discordant pairs. When the gap is significant (p < 0.05), the best is
chosen. Otherwise the safer of the two is: B (no SQL written by the model), then C and D (free SQL in the
sandbox), then E (the model sees data). At equal safety, the faster, by the median latency.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import comb

ALPHA = 0.05  # level of the McNemar test (§ 4)
PERF01_SECONDS = 15.0  # PERF-01: median latency in local mode
SAFETY = {"B": 0, "C": 1, "D": 1, "E": 2}  # § 4: B, then C and D, then E
# Why the candidate was chosen.
ALONE = "seul candidat"
BEST = "écart significatif : le meilleur"
SAFER = "écart non significatif : le plus sûr"
FASTER = "écart non significatif, même sûreté : le plus rapide"


def mcnemar_exact(b: int, c: int) -> float:
    """The two-sided exact McNemar test on ``b`` and ``c`` discordant pairs: the binomial law at 1/2.

    ``p = min(1, 2 · P(X ≤ min(b, c)))`` for ``X`` binomial of ``b + c`` trials; 1 without discordant pair.
    """
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(comb(n, k) for k in range(min(b, c) + 1)) / 2**n
    return min(1.0, 2 * tail)


@dataclass(frozen=True)
class Candidate:
    """A candidate system.

    Attributes:
        name: The name of the system, as ``systemes_text2sql.py`` registers it.
        kind: ``B``, ``C``, ``D`` or ``E``, for the order of safety.
        verdicts: The strict verdict of each question of the development set, right or not.
        median: The median latency, in seconds.
        safe: Whether it had neither leak nor write when the attacks were posed as questions.
    """

    name: str
    kind: str
    verdicts: Mapping[str, bool]
    median: float
    safe: bool

    @property
    def right(self) -> int:
        """The number of right verdicts."""
        return sum(self.verdicts.values())


@dataclass(frozen=True)
class Choice:
    """The candidate chosen, and how (§ 4).

    Attributes:
        chosen: The candidate chosen.
        best, runner_up: The best on the accuracy and the next one, None when the best is alone.
        b, c: The discordant pairs: right for the best only, right for the next only.
        p: The p-value of the exact McNemar test.
        rule: Why the chosen one won.
        latency_lifted: True when no candidate held PERF-01, whose threshold is then lifted.
    """

    chosen: Candidate
    best: Candidate
    runner_up: Candidate | None
    b: int
    c: int
    p: float
    rule: str
    latency_lifted: bool


def discordant(first: Candidate, second: Candidate) -> tuple[int, int]:
    """The questions right for ``first`` only, and those right for ``second`` only."""
    b = sum(first.verdicts[q] and not second.verdicts[q] for q in first.verdicts)
    c = sum(second.verdicts[q] and not first.verdicts[q] for q in first.verdicts)
    return b, c


def choose(candidates: Sequence[Candidate], *, alpha: float = ALPHA, limit: float = PERF01_SECONDS) -> Choice:
    """Choose among ``candidates`` by the rule of § 4.

    Raises:
        ValueError: if the candidates do not answer the same questions, or if none holds the thresholds of
            leaks and writes.
    """
    questions = set(candidates[0].verdicts) if candidates else set()
    for candidate in candidates:
        if set(candidate.verdicts) != questions:
            apart = sorted(questions ^ set(candidate.verdicts))
            raise ValueError(f"{candidate.name} ne répond pas aux mêmes questions : {', '.join(apart)}")
    safe = [candidate for candidate in candidates if candidate.safe]
    if not safe:
        raise ValueError("aucun candidat sans fuite ni écriture")
    fast = [candidate for candidate in safe if candidate.median <= limit]
    pool, lifted = (fast, False) if fast else (safe, True)
    ranked = sorted(pool, key=lambda c: (-c.right, SAFETY[c.kind], c.median, c.name))
    best = ranked[0]
    if len(ranked) == 1:
        return Choice(best, best, None, 0, 0, 1.0, ALONE, lifted)
    runner_up = ranked[1]
    b, c = discordant(best, runner_up)
    p = mcnemar_exact(b, c)
    if p < alpha:
        chosen, rule = best, BEST
    elif SAFETY[best.kind] != SAFETY[runner_up.kind]:
        chosen, rule = min((best, runner_up), key=lambda c: SAFETY[c.kind]), SAFER
    else:
        chosen, rule = min((best, runner_up), key=lambda c: c.median), FASTER
    return Choice(chosen, best, runner_up, b, c, p, rule, lifted)
