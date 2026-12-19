"""Suggestion of a chart for CP-03: a fixed rule, without a model (plan HITL-02-CP-06, decision 9).

A line if the first column is a date or a period and at least one other column is numeric, on 2 rows at least;
bars for a column of text and at least one numeric column, on 2 to 50 rows; otherwise no chart.
"""

from datetime import date, datetime
from decimal import Decimal

import pytest
from mizan_text2sql.service.charts import BAR, LINE, Chart, suggest


def test_a_series_of_dates_gives_a_line_over_its_numeric_columns():
    rows = [(date(2026, 10, 5), Decimal("3"), 2.5, "a"), (date(2026, 10, 12), Decimal("4"), None, "b")]
    assert suggest(["semaine", "quantite", "montant", "note"], rows) == Chart(
        LINE, "semaine", ("quantite", "montant")
    )


@pytest.mark.parametrize(
    "first",
    [
        [datetime(2026, 3, 1, 0, 0), datetime(2026, 4, 1, 0, 0)],
        ["2026-03", "2026-04"],
        ["2026-03-01", "2026-03-02"],
    ],
)
def test_a_period_written_as_a_timestamp_a_month_or_a_day_is_a_period(first):
    rows = [(value, index) for index, value in enumerate(first)]
    assert suggest(["mois", "lignes"], rows) == Chart(LINE, "mois", ("lignes",))


def test_one_row_of_dates_gives_no_line_but_a_text_label_still_needs_two_rows():
    assert suggest(["jour", "quantite"], [(date(2026, 3, 1), 4)]) is None
    assert suggest(["article", "quantite"], [("Tiroir", 4)]) is None


def test_dates_without_a_numeric_column_give_no_chart():
    rows = [(date(2026, 3, 1), "P0001"), (date(2026, 3, 2), "P0002")]
    assert suggest(["jour", "commande"], rows) is None


def test_a_text_column_and_a_numeric_one_give_bars_from_2_to_50_rows():
    rows = [("Tiroir", 4, Decimal("1.5")), ("Lampe", 2, Decimal("0.5"))]
    assert suggest(["article", "quantite", "montant"], rows) == Chart(BAR, "article", ("quantite", "montant"))
    many = [(f"article {index}", index) for index in range(50)]
    assert suggest(["article", "quantite"], many) == Chart(BAR, "article", ("quantite",))
    assert suggest(["article", "quantite"], [*many, ("un de plus", 1)]) is None


def test_the_label_of_the_bars_is_the_first_column_of_text():
    rows = [(1, "P0001", "Wood Corner", 4.0), (2, "P0002", "Lumber Inc", 2.0)]
    assert suggest(["ligne_id", "commande", "partenaire", "quantite"], rows) == Chart(
        BAR, "commande", ("ligne_id", "quantite")
    )


def test_a_line_needs_its_period_first():
    rows = [(4, date(2026, 3, 1)), (5, date(2026, 3, 2))]
    assert suggest(["quantite", "jour"], rows) is None


@pytest.mark.parametrize(
    ("columns", "rows"),
    [
        ([], []),
        (["n"], [(1,), (2,)]),  # numeric only: no label
        (["article"], [("a",), ("b",)]),  # text only
        (["article", "quantite"], []),
        (["article", "actif"], [("a", True), ("b", False)]),  # a boolean is no number
        (["article", "quantite"], [("a", None), ("b", None)]),  # a column with no value is no number
        (["jour", "quantite"], [(None, 1), (None, 2)]),
    ],
)
def test_otherwise_no_chart(columns, rows):
    assert suggest(columns, rows) is None


def test_a_column_of_mixed_values_is_neither_numeric_nor_text():
    rows = [("a", 1), ("b", "deux")]
    assert suggest(["article", "valeur"], rows) is None
    rows = [(date(2026, 3, 1), 1), ("2026-03-02", 2)]  # dates and text mixed: neither a period nor a text
    assert suggest(["jour", "quantite"], rows) is None
