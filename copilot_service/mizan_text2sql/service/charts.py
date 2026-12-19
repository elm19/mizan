"""Suggestion of a chart for an answer (CP-03, plan HITL-02-CP-06, decision 9): a fixed rule, without a model.

- A line if the first column is a date or a period and at least one other column is numeric, on 2 rows at
  least: the first column on the x axis, each numeric column a series.
- Otherwise bars for a column of text and at least one numeric column, on 2 to 50 rows: the first column of
  text labels the bars, each numeric column a series.
- Otherwise no chart.

A column is read from its values, the empty ones left out, and needs one value at least: numeric if each is
an integer, a decimal or a float (never a boolean); a period if each is a date or a timestamp, or if each is a
text that writes a month (``AAAA-MM``) or a day (``AAAA-MM-JJ``); text if each is a text. A column of mixed
values is none of these. The add-on draws the chart with Chart.js (plan of ``mizan_copilot``).
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

LINE = "line"
BAR = "bar"
MAX_BARS = 50
_PERIOD = re.compile(r"[0-9]{4}-[0-9]{2}(-[0-9]{2})?")


@dataclass(frozen=True)
class Chart:
    """A chart suggested for a result.

    Attributes:
        type: ``line`` or ``bar``.
        x: The column of the x axis, or of the labels of the bars.
        y: The numeric columns, one series each, in the order of the result.
    """

    type: str
    x: str
    y: tuple[str, ...]


def _values(rows: Sequence[Sequence], index: int) -> list:
    return [row[index] for row in rows if row[index] is not None]


def _numeric(values: list) -> bool:
    return bool(values) and all(
        isinstance(value, int | float | Decimal) and not isinstance(value, bool) for value in values
    )


def _period(values: list) -> bool:
    if not values:
        return False
    return all(isinstance(value, date) for value in values) or all(
        isinstance(value, str) and _PERIOD.fullmatch(value) for value in values
    )


def _text(values: list) -> bool:
    return bool(values) and all(isinstance(value, str) for value in values)


def suggest(columns: Sequence[str], rows: Sequence[Sequence]) -> Chart | None:
    """The chart of decision 9 for a result of ``columns`` and ``rows``, or None."""
    values = [_values(rows, index) for index in range(len(columns))]
    numeric = [index for index in range(len(columns)) if _numeric(values[index])]
    if len(rows) >= 2 and columns and _period(values[0]):
        series = tuple(columns[index] for index in numeric if index != 0)
        if series:
            return Chart(LINE, columns[0], series)
    if 2 <= len(rows) <= MAX_BARS:
        labels = [index for index in range(len(columns)) if _text(values[index])]
        if labels and numeric:
            return Chart(BAR, columns[labels[0]], tuple(columns[index] for index in numeric))
    return None
