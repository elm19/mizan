"""System D of QR2: B first, C-local when no function fits (plan QR2, lot 1, decision 6).

Without a base and without a model: two fake pipelines stand for B (a function call, which keeps the reason of
each null draw) and for C-local (free SQL), each wrapped in ``confidence.Copilot`` as ``systemes_text2sql.py``
wraps them. The tuning of the pair (τ_B^D, τ_C^D) runs on made-up records, its costs computed by hand with the
costs of CP-04: a wrong answer 1, an abstention on a question with an answer 0.5, an answer to a question
without one 1.
"""

from types import SimpleNamespace

import pytest
from mizan_text2sql import confidence, hybrid, llm, sandbox

QUESTION = "Combien d'armoires avec portes ont été livrées en mars 2026 ?"
B_SQL, C_SQL, OTHER_SQL = "select b", "select c", "select autre"


def result(value: int) -> sandbox.Result:
    """A one-cell result: equal values make equal results, hence one group."""
    return sandbox.Result(["valeur"], [(value,)], f"select {value}", 0.01, False)


class FakePipeline:
    """Gives, seed by seed, a query and the value of its result, or a null draw with its reason.

    It keeps the traces of the draws of the last question, as ``FunctionCalling.last_traces`` does, and every
    draw it was asked for.
    """

    def __init__(self, draws: dict, *, client=None) -> None:
        self.draws = draws  # {seed: (sql, value)} for a draw that runs, {seed: (None, reason)} for a null one
        self.client = client if client is not None else llm.Client()
        self.model = "faux"
        self.asked: list[tuple] = []
        self.last_traces: list = []

    def draw(self, question, companies, *, seed, temperature):
        self.asked.append((question, list(companies), seed, temperature))
        if seed == 1:
            self.last_traces = []
        sql, value = self.draws[seed]
        trace = SimpleNamespace(seed=seed, sql=sql, reason=None if sql else value, attempts=[], duration=0.1)
        self.last_traces.append(trace)
        return trace, (result(value) if sql else None)


def draws(*items) -> dict:
    """Five draws, seeds 1 to 5, from ``items``: ``(sql, value)`` or ``(None, reason)``."""
    return dict(enumerate(items, start=1))


B_AT_08 = draws(*[(B_SQL, 1)] * 4, (None, "aucune_fonction"))  # four equal calls: confidence 0.8
B_AT_04 = draws((B_SQL, 1), (B_SQL, 1), (None, "ancrage"), (None, "illisible"), (OTHER_SQL, 2))
B_NULL = draws(*[(None, "aucune_fonction")] * 3, (None, "non résolu"), (None, "argument en trop"))
C_AT_1 = draws(*[(C_SQL, 3)] * 5)
C_AT_04 = draws((C_SQL, 3), (OTHER_SQL, 4), (C_SQL, 3), (None, "erreur"), (None, "erreur"))


def system(b_draws, c_draws, *, tau_b, tau_c):
    """D over two fake pipelines, each in a ``confidence.Copilot`` of N = 5 at its threshold of the pair."""
    first = confidence.Copilot(FakePipeline(b_draws), n=5, tau=tau_b)
    second = confidence.Copilot(FakePipeline(c_draws), n=5, tau=tau_c)
    return hybrid.Hybrid(first, second)


# --- The system (decision 6) --------------------------------------------------


def test_b_at_or_above_its_threshold_answers_without_calling_c():
    d = system(B_AT_08, C_AT_1, tau_b=0.8, tau_c=0.0)
    assert d.answer(QUESTION, [1, 3]) == B_SQL
    assert d.second.pipeline.asked == []  # C is never asked
    assert len(d.first.pipeline.asked) == 5 and d.first.pipeline.asked[0][1] == [1, 3]
    assert d.last_confidence == pytest.approx(0.8)
    assert d.last_majority_sql == B_SQL
    assert d.last_trace.branch == hybrid.BRANCH_B
    assert d.last_trace.confidence_b == pytest.approx(0.8) and d.last_trace.confidence_c is None
    assert d.last_trace.reasons_b == ("5:aucune_fonction",)


def test_b_under_its_threshold_hands_over_to_c():
    d = system(B_AT_04, C_AT_1, tau_b=0.6, tau_c=0.6)
    assert d.answer(QUESTION, [1]) == C_SQL
    assert [seed for _, _, seed, _ in d.second.pipeline.asked] == [1, 2, 3, 4, 5]
    assert all(temperature == pytest.approx(0.7) for *_, temperature in d.second.pipeline.asked)
    assert d.last_confidence == pytest.approx(1.0)  # that of the branch that answers
    assert d.last_majority_sql == C_SQL
    assert d.last_trace.branch == hybrid.BRANCH_C
    assert d.last_trace.confidence_b == pytest.approx(0.4) and d.last_trace.confidence_c == pytest.approx(1.0)
    assert d.last_trace.reasons_b == ("3:ancrage", "4:illisible")  # the reasons of B stay in the trace


def test_b_made_of_null_draws_hands_over_to_c_even_at_a_threshold_of_0():
    d = system(B_NULL, C_AT_1, tau_b=0.0, tau_c=0.0)
    assert d.answer(QUESTION, [1]) == C_SQL
    assert d.last_trace.branch == hybrid.BRANCH_C and d.last_trace.confidence_b == 0.0
    assert d.last_trace.reasons_b == (
        "1:aucune_fonction",
        "2:aucune_fonction",
        "3:aucune_fonction",
        "4:non résolu",
        "5:argument en trop",
    )


def test_c_under_its_threshold_gives_an_abstention_with_the_confidence_of_c():
    d = system(B_NULL, C_AT_04, tau_b=0.6, tau_c=0.6)
    assert d.answer(QUESTION, [1]) is None
    assert d.last_trace.branch == hybrid.ABSTENTION
    assert d.last_confidence == pytest.approx(0.4)  # that of C when D abstains
    assert d.last_majority_sql == C_SQL  # the majority of C, judged by the evaluator for the calibration
    assert "40%" in d.last_message and "60%" in d.last_message


def test_the_trace_follows_the_last_question():
    d = system(B_AT_08, C_AT_1, tau_b=0.8, tau_c=0.0)
    d.answer(QUESTION, [1])
    d.first.tau = 1.0  # B no longer reaches its threshold: C answers the next question
    d.answer("Quel est le stock en main de tiroirs ?", [1])
    assert d.last_trace.branch == hybrid.BRANCH_C and d.last_majority_sql == C_SQL


@pytest.mark.parametrize(
    "client",
    [llm.ApiClient(llm.GROQ, mode="api"), llm.ServiceClient([llm.ApiClient(llm.MISTRAL, mode="api")])],
)
def test_d_runs_in_local_mode_only(client):
    local = confidence.Copilot(FakePipeline(B_AT_08), n=5, tau=0.6)
    remote = confidence.Copilot(FakePipeline(C_AT_1, client=client), n=5, tau=0.0)
    for first, second in ((local, remote), (remote, local)):
        with pytest.raises(ValueError, match="local"):
            hybrid.Hybrid(first, second)


# --- Tuning of the pair (decision 6) ----------------------------------------------

R = hybrid.PairRecord
RECORDS = [  # answerable, confidence of B, its majority right, confidence of C, its majority right
    R(True, 1.0, True, 1.0, False),  # B right at any τ_B
    R(True, 0.4, False, 0.8, True),  # B wrong at 0.4; C right at 0.8
    R(True, 0.0, False, 0.6, False),  # B made of null draws; C wrong at 0.6
    R(False, 0.6, False, 0.2, False),  # without answer: B answers up to τ_B = 0.6, C up to τ_C = 0.2
]


@pytest.mark.parametrize(
    ("tau_b", "tau_c", "cost", "coverage"),
    [
        (0.0, 0.0, 3.0, 4),  # 0 + 1 (B wrong) + 1 (C wrong) + 1 (B answers without answer)
        (0.6, 0.8, 1.5, 3),  # 0 + 0 (C right) + 0.5 (C abstains) + 1 (B answers without answer)
        (0.8, 0.6, 1.0, 3),  # 0 + 0 + 1 (C wrong) + 0 (both abstain)
        (0.8, 0.8, 0.5, 2),  # 0 + 0 + 0.5 + 0
        (1.0, 0.8, 0.5, 2),
        (1.0, 1.0, 1.0, 1),  # 0 + 0.5 + 0.5 + 0
    ],
)
def test_the_cost_of_a_pair_follows_the_costs_of_cp04(tau_b, tau_c, cost, coverage):
    scores = {(score.tau_b, score.tau_c): score for score in hybrid.pair_scores(RECORDS, 5)}
    assert len(scores) == 36  # the grid k/5 × k/5
    score = scores[(tau_b, tau_c)]
    assert (score.cost, score.coverage) == (pytest.approx(cost), coverage)


def test_the_pair_of_least_cost_is_tuned_and_a_tie_keeps_the_smaller_tau_b():
    best = hybrid.tune_pair(RECORDS, 5)
    assert (best.tau_b, best.tau_c, best.cost) == (0.8, 0.8, pytest.approx(0.5))  # (1.0, 0.8) ties


def test_between_pairs_of_equal_cost_the_larger_coverage_then_the_smaller_taus_win():
    S = hybrid.PairScore
    scores = [S(0.0, 1.0, 2.0, 1), S(1.0, 0.0, 2.0, 3), S(0.2, 0.2, 2.5, 4)]
    assert hybrid.best_pair(scores) == S(1.0, 0.0, 2.0, 3)  # coverage before the smaller τ_B
    scores = [S(0.4, 0.2, 2.0, 3), S(0.2, 0.6, 2.0, 3), S(0.2, 0.4, 2.0, 3)]
    assert hybrid.best_pair(scores) == S(0.2, 0.4, 2.0, 3)  # then the smaller τ_B, then the smaller τ_C


def test_the_strict_verdict_of_d_on_each_record():
    """Right: an answer whose majority is right, or an abstention on a question without answer."""
    assert hybrid.verdicts(RECORDS, 0.8, 0.8) == [True, True, False, True]
    assert hybrid.verdicts(RECORDS, 0.0, 0.0) == [True, False, False, False]
