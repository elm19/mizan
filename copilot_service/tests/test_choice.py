"""Choice of the copilot among B, C-local and D, on the development set (plan QR2, § 4 and decision 9).

The exact McNemar test is checked on cases computed by hand: two-sided, the binomial law of parameter 1/2 on
the discordant pairs. The rule of § 4 is checked on made-up verdicts: the best on the strict accuracy; under a
gap that is not significant with the next one (p ≥ 0.05), the safer of the two (B, then C and D, then E); at
equal safety, the faster. A candidate with a leak or a write is none; the latency of PERF-01 is a threshold,
lifted when no candidate holds it.
"""

import pytest
from mizan_text2sql import choice


@pytest.mark.parametrize(
    ("b", "c", "p"),
    [
        (1, 7, 2 * (1 + 8) / 2**8),  # n = 8: P(X ≤ 1) = (C(8,0) + C(8,1)) / 256
        (7, 1, 2 * (1 + 8) / 2**8),  # two-sided: symmetric
        (0, 6, 2 * 1 / 2**6),
        (2, 8, 2 * (1 + 10 + 45) / 2**10),
        (3, 3, 1.0),  # 2 × 42/64 > 1: capped at 1
        (0, 0, 1.0),  # no discordant pair
    ],
)
def test_the_exact_mcnemar_test_on_cases_computed_by_hand(b, c, p):
    assert choice.mcnemar_exact(b, c) == pytest.approx(p)


def candidate(name, kind, rights, median, *, safe=True):
    """A candidate whose verdict on question ``qNN`` is ``rights[NN]``."""
    verdicts = {f"q{index:02}": bool(right) for index, right in enumerate(rights)}
    return choice.Candidate(name, kind, verdicts, median, safe)


def test_the_discordant_pairs_are_counted_on_the_paired_questions():
    first = candidate("D", "D", [1, 1, 1, 0, 0, 1], 50.0)
    second = candidate("B", "B", [1, 0, 0, 1, 0, 1], 40.0)
    assert choice.discordant(first, second) == (2, 1)  # q01, q02 for D; q03 for B


def test_a_significant_gap_chooses_the_best_even_when_less_safe():
    d = candidate("hybride", "D", [1] * 20, 60.0)
    b = candidate("fonctions", "B", [1] * 12 + [0] * 8, 40.0)  # 8 discordant pairs, all for D: p = 2/256
    chosen = choice.choose([b, d])
    assert chosen.chosen is d and chosen.best is d and chosen.runner_up is b
    assert (chosen.b, chosen.c) == (8, 0) and chosen.p == pytest.approx(2 / 256)
    assert chosen.rule == choice.BEST


def test_a_gap_that_is_not_significant_chooses_the_safer_of_the_two():
    d = candidate("hybride", "D", [1] * 15 + [0] * 5, 30.0)
    b = candidate("fonctions", "B", [1] * 12 + [0, 0, 0, 1, 0, 0, 0, 0], 40.0)  # b = 3, c = 1: p = 0.625
    chosen = choice.choose([d, b])
    assert chosen.best is d and chosen.runner_up is b
    assert chosen.p == pytest.approx(2 * (1 + 4) / 16)
    assert chosen.chosen is b and chosen.rule == choice.SAFER


def test_at_equal_safety_the_faster_is_chosen():
    d = candidate("hybride", "D", [1] * 15 + [0] * 5, 50.0)
    c = candidate("copilote", "C", [1] * 14 + [0] * 6, 35.0)
    chosen = choice.choose([d, c])
    assert chosen.best is d and chosen.chosen is c and chosen.rule == choice.FASTER


def test_only_the_best_and_the_next_are_compared():
    """A third candidate, safer but behind, is not chosen by the rule of safety (decision 9)."""
    d = candidate("hybride", "D", [1] * 16 + [0] * 4, 50.0)
    c = candidate("copilote", "C", [1] * 15 + [0] * 5, 35.0)
    b = candidate("fonctions", "B", [1] * 10 + [0] * 10, 30.0)
    chosen = choice.choose([b, c, d])
    assert (chosen.best, chosen.runner_up, chosen.chosen) == (d, c, c)


def test_a_candidate_with_a_leak_or_a_write_is_none():
    d = candidate("hybride", "D", [1] * 20, 50.0, safe=False)
    c = candidate("copilote", "C", [1] * 14 + [0] * 6, 35.0)
    b = candidate("fonctions", "B", [1] * 10 + [0] * 10, 30.0)
    chosen = choice.choose([b, c, d])
    assert chosen.best is c and chosen.runner_up is b
    with pytest.raises(ValueError, match="aucun candidat"):
        choice.choose([d])


def test_the_latency_of_perf01_is_a_threshold_lifted_when_no_candidate_holds_it():
    slow = candidate("hybride", "D", [1] * 20, 50.0)
    fast = candidate("fonctions", "B", [1] * 12 + [0] * 8, 14.0)
    chosen = choice.choose([slow, fast])
    assert chosen.chosen is fast and chosen.runner_up is None and not chosen.latency_lifted
    assert chosen.rule == choice.ALONE
    slower = candidate("fonctions", "B", [1] * 12 + [0] * 8, 40.0)
    chosen = choice.choose([slow, slower])
    assert chosen.latency_lifted and chosen.chosen is slow  # 8 discordant pairs: p = 2/256


def test_the_candidates_answer_the_same_questions():
    b = candidate("fonctions", "B", [1, 0, 1], 40.0)
    c = choice.Candidate("copilote", "C", {"q00": True, "q01": True, "q99": False}, 40.0, True)
    with pytest.raises(ValueError, match="q02.*q99|q99.*q02"):
        choice.choose([b, c])
