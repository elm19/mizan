"""Regex baseline, system A of QR2 (plan CP-05, decision 12 and lot 5, decision 5).

Without a base: the lexicon comes from the fake sandbox of ``conftest.py``. Every question here is made up for
the test, never taken from the set. A pattern links a normalized question to an entry of the shared catalogue,
its slots filled from the question; without a pattern, A abstains.
"""

from datetime import date

import pytest
from mizan_text2sql import baseline_regex, catalog
from mizan_text2sql.baseline_regex import Period
from mizan_text2sql.catalog import Call


@pytest.fixture
def a(lexicon):
    return baseline_regex.RegexBaseline(lexicon)


# --- Slots: periods (decision 12) --------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Livré en mars 2026 ?", [Period(date(2026, 3, 1), date(2026, 4, 1))]),
        ("en décembre 2025", [Period(date(2025, 12, 1), date(2026, 1, 1))]),
        ("au troisième trimestre 2025", [Period(date(2025, 7, 1), date(2025, 10, 1))]),
        ("au 4e trimestre 2024", [Period(date(2024, 10, 1), date(2025, 1, 1))]),
        ("au premier semestre 2026", [Period(date(2026, 1, 1), date(2026, 7, 1))]),
        ("au second semestre 2024", [Period(date(2024, 7, 1), date(2025, 1, 1))]),
        ("entre février 2025 et avril 2025", [Period(date(2025, 2, 1), date(2025, 5, 1))]),
        ("entre janvier et juin 2026", [Period(date(2026, 1, 1), date(2026, 7, 1))]),
        ("en 2025", [Period(date(2025, 1, 1), date(2026, 1, 1))]),
        ("sur l'ensemble de l'année 2024", [Period(date(2024, 1, 1), date(2025, 1, 1))]),
        ("du 3 au 9 mai 2026", [Period(date(2026, 5, 3), date(2026, 5, 10))]),
        ("le 25 octobre 2026", [Period(date(2026, 10, 25), date(2026, 10, 26))]),
        (
            "entre le premier et le deuxième trimestre 2026",
            [Period(date(2026, 1, 1), date(2026, 4, 1)), Period(date(2026, 4, 1), date(2026, 7, 1))],
        ),
        (
            "entre le premier semestre 2025 et le premier semestre 2026",
            [Period(date(2025, 1, 1), date(2025, 7, 1)), Period(date(2026, 1, 1), date(2026, 7, 1))],
        ),
        ("sans période", []),
    ],
)
def test_the_periods_of_a_question(text, expected):
    assert baseline_regex.periods(text) == expected


def test_the_normalization_is_that_of_the_catalogue(a):
    """A and B share the normalization (decision 4): the same question in capitals gives the same query."""
    question = "Combien de chaises de conférence ont été livrées en mars 2026 ?"
    shouted = "COMBIEN DE CHAISES DE CONFÉRENCE ONT ÉTÉ LIVRÉES EN MARS 2026 ?"
    assert a.answer(question, [1]) is not None
    assert a.answer(shouted, [1]) == a.answer(question, [1])


# --- Patterns on made-up questions --------------------------------------------

PATTERNS = [
    (  # a name, a month in words
        "Combien d'armoires avec portes ont été livrées en mars 2026 ?",
        "ventes_total",
        {"mesure": "quantite_livree", "debut": "2026-03-01", "fin": "2026-04-01", "articles": ["E-COM11"]},
    ),
    (  # a reference, a quarter, an amount
        "Quel montant hors taxes ont rapporté les lampes de bureau (FURN_8888) au deuxième trimestre 2025 ?",
        "ventes_total",
        {"mesure": "montant_ht", "debut": "2025-04-01", "fin": "2025-07-01", "articles": ["FURN_8888"]},
    ),
    (  # a reference given with a name of two variants: the reference
        "Combien de chaises de conférence E-COM13 ont été livrées en 2025 ?",
        "ventes_total",
        {"mesure": "quantite_livree", "debut": "2025-01-01", "fin": "2026-01-01", "articles": ["E-COM13"]},
    ),
    (  # a ranking, a number in words, a semester
        "Quels sont les quatre articles les plus livrés au premier semestre 2026 ?",
        "classement_ventes",
        {"mesure": "quantite_livree", "n": 4, "debut": "2026-01-01", "fin": "2026-07-01"},
    ),
    (  # « entre … et … »
        "Combien de lampes de bureau ont été livrées entre janvier 2026 et mars 2026 ?",
        "ventes_total",
        {"mesure": "quantite_livree", "debut": "2026-01-01", "fin": "2026-04-01", "articles": ["FURN_8888"]},
    ),
    (  # a supplier by the start of its name, a year alone
        "Quel est le retard moyen des commandes passées chez Gemini en 2025 ?",
        "achats_total",
        {"mesure": "retard_moyen", "debut": "2025-01-01", "fin": "2026-01-01", "fournisseur": "Gemini"},
    ),
    (  # a supplier, month by month
        "Comment a évolué le taux de ponctualité de Wood Corner, mois par mois, "
        "entre février 2025 et mai 2025 ?",
        "performance_fournisseur",
        {
            "indicateur": "taux_ponctualite",
            "pas": "mois",
            "debut": "2025-02-01",
            "fin": "2025-06-01",
            "fournisseur": "Wood Corner",
        },
    ),
    (  # an order in progress
        "Quelle quantité de chaises de bureau noires reste-t-il à livrer aux clients ?",
        "commandes_en_cours",
        {"type": "vente", "forme": "quantite_restante", "articles": ["FURN_0269"]},
    ),
    (  # the stock, today
        "Quel est le stock en main de tiroirs noirs ?",
        "stock",
        {"mesure": "stock_en_main", "forme": "total", "articles": ["FURN_8900"]},
    ),
]


@pytest.mark.parametrize(("question", "name", "arguments"), PATTERNS)
def test_a_pattern_gives_the_right_query(question, name, arguments, a, lexicon):
    assert a.answer(question, [1, 3]) == catalog.render(Call(name, arguments), lexicon)


@pytest.mark.parametrize(
    "question",
    [
        "Bonjour, comment vas-tu ?",
        "Quelle est la couleur préférée des clients ?",
        "Quel commercial a le plus vendu en 2025 ?",
        "Comment détecter une fraude dans un tableau de chiffres ?",
        "Combien de licornes ont été livrées en mars 2026 ?",  # an unknown article
    ],
)
def test_without_a_pattern_a_abstains(question, a):
    assert a.call(question) is None
    assert a.answer(question, [1]) is None


def test_a_is_deterministic_and_has_no_confidence(a):
    question = "Quels sont les quatre articles les plus livrés au premier semestre 2026 ?"
    assert a.answer(question, [1]) == a.answer(question, [1])
    assert not hasattr(a, "last_confidence")


def test_a_reads_its_lexicon_lazily(fake_run):
    calls = []
    lazy = baseline_regex.RegexBaseline(catalog.LazyLexicon(fake_run(calls)))
    assert calls == []
    assert lazy.answer("Quel est le stock en main de tiroirs noirs ?", [1]) is not None
    assert calls


# --- Corrections of the code review (step 5.2) ---------------------------------


def test_the_earlier_period_is_the_first_whatever_the_order_of_the_question(a, lexicon):
    question = "Quels articles ont vu leurs livraisons augmenter en 2026 par rapport à 2025 ?"
    arguments = {
        "mesure": "quantite_livree",
        "sens": "hausse",
        "debut_avant": "2025-01-01",
        "fin_avant": "2026-01-01",
        "debut_apres": "2026-01-01",
        "fin_apres": "2027-01-01",
    }
    assert a.answer(question, [1]) == catalog.render(Call("evolution_ventes", arguments), lexicon)


def test_the_end_of_a_month_is_a_state_date(a):
    assert baseline_regex.periods("à la fin d'avril 2026") == []
    assert baseline_regex.periods("fin d'août 2026") == []
    assert (
        a.call("Quel est le stock en main de tiroirs noirs à la fin d'avril 2026 ?") is None
    )  # a past state


def test_a_ranking_reads_its_number_before_a_superlative(a, lexicon):
    expected = {"mesure": "quantite_livree", "n": 3, "debut": "2025-01-01", "fin": "2026-01-01"}
    question = "Quels sont les trois plus gros articles livrés en 2025 ?"
    assert a.answer(question, [1]) == catalog.render(Call("classement_ventes", expected), lexicon)


def test_an_impossible_date_gives_no_period(a):
    assert baseline_regex.periods("livrées le 31 février 2026") == []
    assert a.call("Combien de lampes de bureau ont été livrées le 31 février 2026 ?") is None


# --- Guards of A missing at the review of lot 5 (suite 5), taken up at lot 1 of QR2 --------


def test_a_question_on_the_purchases_never_reaches_the_rules_of_the_sales(a):
    """No purchase rule reads it, and a ranking of the sales would: A abstains."""
    assert a.call("Quels articles ont été achetés le plus en 2025 ?") is None


@pytest.mark.parametrize(
    "question",
    [
        "Combien de lampes de bureau ont été livrées en mars 2026 et quelle est la marge ?",
        "Combien de lampes de bureau ont été livrées en mars 2026, et pour quelles raisons ?",
        "Quel vendeur a livré le plus d'articles en 2025 ?",
        "Quels articles ont été livrés en mars 2026 en quantité supérieure à la moyenne ?",
    ],
)
def test_a_word_out_of_the_domain_makes_a_abstain(question, a):
    """Each would be read by a rule of the sales without its out-of-domain word."""
    assert a.call(question) is None


def test_several_suppliers_make_a_abstain(a):
    assert a.call("Quel est le montant des achats chez Acme Corporation et Wood Corner en 2025 ?") is None
    assert a.call("Quel est le montant des achats chez Wood Corner en 2025 ?") is not None


def test_a_promised_date_makes_a_abstain_on_the_orders_in_progress(a):
    """v_commandes_en_cours gives no promised date: no entry answers."""
    assert a.call("Quelles commandes d'achat en cours ont dépassé leur date promise ?") is None
    assert a.call("Quelles commandes d'achat sont en cours ?") is not None


def test_a_call_refused_by_the_catalogue_is_an_abstention_not_an_error(a):
    """« du 5 au 3 mars 2026 » is an empty period: the call is refused, A abstains."""
    question = "Combien de lampes de bureau ont été livrées du 5 au 3 mars 2026 ?"
    assert a.call(question) is not None
    assert a.answer(question, [1]) is None
