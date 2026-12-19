"""Confiance par cohérence d'exécution de CP-04 (``confidence.py``) — plan CP-02, lot 3, décisions 8 et 6.

Sans base et sans modèle : des résultats fabriqués tiennent lieu de l'exécution dans le bac à sable, et un
faux pipeline tient lieu du modèle. Les confiances, le coût du réglage de τ et les statistiques de calibration
sont calculés à la main. Rien ici ne touche PostgreSQL ni Ollama.
"""

from types import SimpleNamespace

import pytest
from mizan_text2sql import confidence, sandbox

# --- Résultats fabriqués ----------------------------------------------------


def _result(columns, rows, *, truncated=False):
    """A sandbox-like result for the grouping (decision 8 compares by ``same_result``)."""
    return sandbox.Result(list(columns), [tuple(r) for r in rows], "select …", 0.0, truncated)


def _draw(seed, sql, result):
    return confidence.Draw(seed=seed, sql=sql, result=result)


A = _result(["c"], [(1,)])
B = _result(["c"], [(2,)])


# --- Groupes et confiance (étape 3.1) ---------------------------------------


def test_majority_group_gives_the_confidence_and_the_answer() -> None:
    """Confiance = taille du groupe majoritaire / N ; réponse = premier tirage par graine (décision 8)."""
    draws = [
        _draw(1, "select 1", A),
        _draw(2, "select 1", A),
        _draw(3, "select 2", B),
        _draw(4, None, None),  # échec : compte dans N, rejoint aucun groupe
        _draw(5, "select 1", A),
    ]
    result = confidence.confidence(draws)
    assert result.n == 5
    assert result.confidence == pytest.approx(3 / 5)
    assert result.sql == "select 1"
    assert result.answer_seed == 1


def test_a_failed_draw_counts_in_n_without_joining_a_group() -> None:
    """Un tirage en échec reste dans N mais n'entre dans aucun groupe (décision 8)."""
    draws = [_draw(1, "select 1", A), _draw(2, None, None), _draw(3, None, None)]
    result = confidence.confidence(draws)
    assert result.n == 3
    assert result.confidence == pytest.approx(1 / 3)


def test_a_tie_is_broken_by_the_smallest_seed() -> None:
    """Deux groupes de même taille : celui qui contient la plus petite graine l'emporte (décision 8)."""
    draws = [_draw(1, "a", A), _draw(2, "b", B), _draw(3, "a", A), _draw(4, "b", B)]
    result = confidence.confidence(draws)
    assert result.confidence == pytest.approx(0.5)
    assert result.sql == "a"
    assert result.answer_seed == 1


def test_confidence_is_zero_without_any_success() -> None:
    """Aucun tirage n'aboutit : confiance 0 et aucune requête (décision 8)."""
    draws = [_draw(1, None, None), _draw(2, None, None)]
    result = confidence.confidence(draws)
    assert result.confidence == 0.0
    assert result.sql is None


def test_permuted_columns_stay_in_the_same_group() -> None:
    """Deux résultats aux colonnes permutées se regroupent (``same_result`` ordered=False, décision 8)."""
    left = _result(["a", "b"], [(1, 2), (3, 4)])
    right = _result(["b", "a"], [(2, 1), (4, 3)])
    draws = [_draw(1, "gauche", left), _draw(2, "droite", right)]
    result = confidence.confidence(draws)
    assert result.confidence == pytest.approx(1.0)
    assert result.sql == "gauche"


# --- Abstention et message (étape 3.1) --------------------------------------


class FakePipeline:
    """Returns a scripted ``(sql, result)`` per seed, and records the draws it is asked for."""

    def __init__(self, per_seed):
        self.per_seed = dict(per_seed)
        self.calls: list[tuple[int, float]] = []

    def draw(self, question, companies, *, seed, temperature):
        self.calls.append((seed, temperature))
        sql, result = self.per_seed[seed]
        trace = SimpleNamespace(sql=sql, duration=0.1, attempts=[], views=(), examples=())
        return trace, result


FIVE_MAJORITY = {
    1: ("select 1", A),
    2: ("select 1", A),
    3: ("select 2", B),
    4: (None, None),
    5: ("select 1", A),
}


def test_abstains_under_tau_with_an_explicit_message() -> None:
    """Sous τ, ``answer`` rend None et le message donne la confiance et le seuil (décision 8)."""
    copilot = confidence.Copilot(FakePipeline(FIVE_MAJORITY), n=5, tau=0.8)
    assert copilot.answer("q", [1]) is None  # confiance 0,6 < 0,8
    assert copilot.last_confidence == pytest.approx(0.6)
    assert "60" in copilot.last_message and "80" in copilot.last_message


def test_answers_above_tau() -> None:
    """Au-dessus de τ, ``answer`` rend la requête du groupe majoritaire (décision 8)."""
    copilot = confidence.Copilot(FakePipeline(FIVE_MAJORITY), n=5, tau=0.5)
    assert copilot.answer("q", [1]) == "select 1"
    assert copilot.last_confidence == pytest.approx(0.6)
    assert copilot.last_message is None


# --- Tirages N, et le sous-ensemble N = 3 sans tirage de plus (décision 6) ---


def test_copilot_draws_n_seeds_at_temperature_07() -> None:
    """N tirages indépendants, graines 1..N, température 0,7 (décision 8)."""
    pipe = FakePipeline(FIVE_MAJORITY)
    copilot = confidence.Copilot(pipe, n=5, tau=0.0)
    draws = copilot.draws("q", [1])
    assert [d.seed for d in draws] == [1, 2, 3, 4, 5]
    assert all(temperature == pytest.approx(0.7) for _, temperature in pipe.calls)


def test_confidence_at_n3_uses_the_first_three_draws_only() -> None:
    """La confiance à N = 3 se calcule sur les 3 premiers tirages, sans tirage de plus (décision 6)."""
    pipe = FakePipeline(FIVE_MAJORITY)
    copilot = confidence.Copilot(pipe, n=5, tau=0.0)
    draws = copilot.draws("q", [1])
    assert len(pipe.calls) == 5  # exactement N tirages, pas 8
    at_three = confidence.confidence(draws[:3])
    assert at_three.n == 3
    assert at_three.confidence == pytest.approx(2 / 3)  # graines 1,2 majoritaires sur 3
    assert at_three.sql == "select 1"


# --- Réglage de τ, coût de la décision 8 (étape 3.1) ------------------------


def _record(conf, right, answerable=True):
    return confidence.TauRecord(confidence=conf, right=right, answerable=answerable)


TAU_SET = [
    _record(1.0, True),  # répondre juste, haute confiance
    _record(0.4, False),  # répondre faux si on répond
    _record(0.4, False),
    _record(0.4, False, answerable=False),  # sans réponse : répondre coûte 1
]


def test_tau_cost_is_the_cost_of_decision_8() -> None:
    """Coût total à un τ donné (réponse fausse 1, abstention à réponse 0,5, réponse à sans-réponse 1)."""
    # τ=0,4 : R1 juste 0 ; R2,R3 répondent faux 1+1 ; R4 répond à une sans-réponse 1 → 3,0.
    assert confidence.total_cost(TAU_SET, 0.4) == pytest.approx(3.0)
    # τ=0,6 : R1 répond 0 ; R2,R3 s'abstiennent 0,5+0,5 ; R4 s'abstient 0 → 1,0.
    assert confidence.total_cost(TAU_SET, 0.6) == pytest.approx(1.0)


def test_tune_tau_picks_the_smallest_tau_of_minimal_cost() -> None:
    """τ réglé pour un coût minimal ; le plus petit τ l'emporte en cas d'égalité (décision 8)."""
    # Coût minimal 1,0 atteint à τ ∈ {0,6 ; 0,8 ; 1,0} ; le plus petit est 0,6.
    assert confidence.tune_tau(TAU_SET, 5) == pytest.approx(0.6)


# --- Calibration : ECE, Brier, AURC (étape 3.1) -----------------------------

PERFECT = [(1.0, True), (1.0, True), (0.5, True), (0.5, False), (0.0, False), (0.0, False)]
CONSTANT = [(0.8, True), (0.8, True), (0.8, False), (0.8, False)]


def test_accuracy_by_confidence_bins_by_value() -> None:
    """Exactitude par valeur de confiance (décision 8)."""
    assert confidence.accuracy_by_confidence(PERFECT) == {0.0: (0, 2), 0.5: (1, 2), 1.0: (2, 2)}


def test_ece_is_zero_for_a_perfectly_calibrated_set() -> None:
    """Une calibration parfaite (exactitude = confiance dans chaque groupe) a une ECE nulle."""
    assert confidence.ece(PERFECT) == pytest.approx(0.0)


def test_ece_for_a_constant_confidence_is_the_gap_to_accuracy() -> None:
    """Confiance constante 0,8, exactitude 0,5 : ECE = |0,5 − 0,8| = 0,3."""
    assert confidence.ece(CONSTANT) == pytest.approx(0.3)


def test_brier_score_on_known_cases() -> None:
    """Score de Brier = moyenne des (confiance − issue)²."""
    assert confidence.brier(PERFECT) == pytest.approx(0.5 / 6)
    assert confidence.brier(CONSTANT) == pytest.approx(0.34)


def test_aurc_on_known_cases() -> None:
    """Aire sous la courbe risque–couverture (somme de Riemann sur les groupes de confiance)."""
    assert confidence.aurc(PERFECT) == pytest.approx(0.25)
    # Confiance constante : la courbe n'a qu'un point à couverture 1, de risque = taux d'erreur global.
    assert confidence.aurc(CONSTANT) == pytest.approx(0.5)


def test_risk_coverage_curve_is_monotone_in_coverage() -> None:
    """La couverture croît le long de la courbe risque–couverture."""
    points = confidence.risk_coverage(PERFECT)
    coverages = [coverage for coverage, _ in points]
    assert coverages == sorted(coverages)
    assert coverages[-1] == pytest.approx(1.0)


# --- Corrections de la revue (lot 3) ----------------------------------------


def test_copilot_exposes_the_majority_sql_even_under_tau() -> None:
    """La requête majoritaire est gardée (`last_majority_sql`) même quand on s'abstient (point 1)."""
    copilot = confidence.Copilot(FakePipeline(FIVE_MAJORITY), n=5, tau=0.8)
    assert copilot.answer("q", [1]) is None  # abstention : 0,6 < 0,8
    assert copilot.last_majority_sql == "select 1"  # la requête du groupe majoritaire, même sous τ


def test_copilot_majority_sql_is_none_without_any_group() -> None:
    """Sans aucun groupe (tous les tirages en échec), `last_majority_sql` est None (point 1)."""
    pipe = FakePipeline({seed: (None, None) for seed in range(1, 6)})
    copilot = confidence.Copilot(pipe, n=5, tau=0.0)
    assert copilot.answer("q", [1]) is None
    assert copilot.last_majority_sql is None


def test_answers_when_confidence_equals_tau() -> None:
    """L'abstention est seulement STRICTEMENT sous τ : confiance = τ répond (mutant 3a)."""
    copilot = confidence.Copilot(FakePipeline(FIVE_MAJORITY), n=5, tau=0.6)  # confiance exactement 0,6
    assert copilot.answer("q", [1]) == "select 1"


def test_same_rows_in_a_different_order_are_one_group() -> None:
    """Deux tirages aux mêmes lignes dans un autre ordre : un seul groupe (ordered=False, mutant 3b)."""
    left = _result(["c"], [(1,), (2,)])
    right = _result(["c"], [(2,), (1,)])  # mêmes lignes, ordre différent
    result = confidence.confidence([_draw(1, "a", left), _draw(2, "b", right)])
    assert result.confidence == pytest.approx(1.0)
    assert result.sql == "a"


def test_confidence_zero_counts_as_an_abstention_at_tau_zero() -> None:
    """Confiance 0 à τ = 0 compte comme une abstention (0,5), pas comme une réponse (mutant 3c)."""
    record = confidence.TauRecord(0.0, False, answerable=True)
    assert confidence.record_cost(record, 0.0) == pytest.approx(0.5)


def test_ece_weights_groups_by_their_size() -> None:
    """L'ECE pondère chaque groupe de confiance par sa taille (mutant 3d)."""
    pairs = [(1.0, True), (1.0, True), (1.0, False), (0.0, False)]  # conf 1,0 : 2/3 ; conf 0,0 : 0/1
    # ECE = (3/4)·|2/3 − 1| + (1/4)·|0 − 0| = (3/4)·(1/3) = 0,25.
    assert confidence.ece(pairs) == pytest.approx(0.25)


def test_n3_reads_the_first_three_draws_not_the_last() -> None:
    """N = 3 se lit sur les trois PREMIERS tirages (mutant 3j) : graines 1-2 → A, 3-5 → B."""
    draws = [_draw(1, "a", A), _draw(2, "a", A), _draw(3, "b", B), _draw(4, "b", B), _draw(5, "b", B)]
    at_five = confidence.confidence(draws)
    assert at_five.confidence == pytest.approx(0.6) and at_five.sql == "b"  # B majoritaire 3/5
    at_three = confidence.confidence(draws[:3])
    assert (
        at_three.confidence == pytest.approx(2 / 3) and at_three.sql == "a"
    )  # A majoritaire sur les 3 premiers
