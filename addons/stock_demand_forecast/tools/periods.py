"""Calendar periods (day, ISO week, month) used to bucket the demand."""
from datetime import timedelta

from dateutil.relativedelta import relativedelta

GRAINS = [('day', 'Daily'), ('week', 'Weekly'), ('month', 'Monthly')]


def period_start(date, grain):
    if grain == 'month':
        return date.replace(day=1)
    if grain == 'week':
        return date - timedelta(days=date.weekday())
    return date


def next_period(date, grain):
    return date + relativedelta(**{f'{grain}s': 1})


def period_days(date, grain):
    return (next_period(date, grain) - date).days


def period_index(origin, date, grain):
    """Return how many periods separate `origin` from `date`, both being period starts."""
    if grain == 'month':
        return (date.year - origin.year) * 12 + date.month - origin.month
    return (date - origin).days // (7 if grain == 'week' else 1)


def iter_periods(start, end, grain):
    """Yield the start of every period from the one holding `start` up to `end` (excluded)."""
    date = period_start(start, grain)
    while date < end:
        yield date
        date = next_period(date, grain)


def quantity_between(quantities, grain, start, end):
    """Sum `quantities` ({period start: quantity}) over [start, end), pro rata of the days."""
    total = 0.0
    for date, quantity in quantities.items():
        overlap = (min(end, next_period(date, grain)) - max(start, date)).days
        if overlap > 0:
            total += quantity * overlap / period_days(date, grain)
    return total
