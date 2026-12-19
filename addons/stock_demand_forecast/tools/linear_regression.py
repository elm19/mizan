"""Ordinary least squares in pure Python: the official Odoo image ships without numpy."""
import math
from datetime import date as Date

from .periods import period_days

# Under 18 months, a yearly cycle cannot be told apart from a trend.
MIN_DAYS_FOR_YEARLY_CYCLE = 540


def _features(date, grain, origin, columns):
    middle = date.toordinal() + period_days(date, grain) / 2
    values = []
    for column in columns:
        if column == 'intercept':
            values.append(1.0)
        elif column == 'trend':
            values.append((middle - origin) / 365.25)
        elif column == 'year_sin':
            values.append(math.sin(2 * math.pi * middle / 365.25))
        elif column == 'year_cos':
            values.append(math.cos(2 * math.pi * middle / 365.25))
        else:  # weekday_1 .. weekday_6, Monday being the reference
            values.append(float(date.weekday() == int(column[-1])))
    return values


def _solve(matrix, vector):
    """Gaussian elimination with partial pivoting."""
    size = len(vector)
    rows = [[*row, value] for row, value in zip(matrix, vector)]
    for pivot in range(size):
        best = max(range(pivot, size), key=lambda i: abs(rows[i][pivot]))
        rows[pivot], rows[best] = rows[best], rows[pivot]
        for i in range(pivot + 1, size):
            ratio = rows[i][pivot] / rows[pivot][pivot]
            for j in range(pivot, size + 1):
                rows[i][j] -= ratio * rows[pivot][j]
    solution = [0.0] * size
    for i in reversed(range(size)):
        known = sum(rows[i][j] * solution[j] for j in range(i + 1, size))
        solution[i] = (rows[i][size] - known) / rows[i][i]
    return solution


def fit(series, grain, trend=True, seasonality=True):
    """Fit the daily demand rate of `series`, a list of (period start, quantity)."""
    origin = series[0][0].toordinal()
    columns = ['intercept']
    if trend:
        columns.append('trend')
    if seasonality:
        if series[-1][0].toordinal() - origin >= MIN_DAYS_FOR_YEARLY_CYCLE:
            columns += ['year_sin', 'year_cos']
        if grain == 'day':
            columns += [f'weekday_{day}' for day in range(1, 7)]
    rows = [_features(date, grain, origin, columns) for date, _qty in series]
    rates = [qty / period_days(date, grain) for date, qty in series]
    size = len(columns)
    gram = [[sum(row[i] * row[j] for row in rows) for j in range(size)] for i in range(size)]
    for i in range(size):
        gram[i][i] += 1e-8 * len(rows)  # keeps collinear features solvable
    moments = [sum(row[i] * rate for row, rate in zip(rows, rates)) for i in range(size)]
    return {
        'origin': series[0][0].isoformat(),
        'columns': columns,
        'coefficients': _solve(gram, moments),
    }


def yearly_peak(state):
    """Return a date at the top of the yearly cycle, and the height of that cycle."""
    learnt = dict(zip(state['columns'], state['coefficients']))
    angle = math.atan2(learnt['year_sin'], learnt['year_cos'])
    start = Date(2024, 1, 1).toordinal()
    offset = (angle / (2 * math.pi) * 365.25 - start) % 365.25
    return Date.fromordinal(start + int(offset)), math.hypot(learnt['year_sin'], learnt['year_cos'])


def explain(state, date, grain):
    """Return what makes the daily rate expected in the period of `date`, as `{reason: rate}`."""
    origin = Date.fromisoformat(state['origin']).toordinal()
    features = _features(date, grain, origin, state['columns'])
    reasons = {}
    weekdays = 0.0
    for column, coefficient, value in zip(state['columns'], state['coefficients'], features):
        if column.startswith('weekday'):
            weekdays += coefficient  # relative to Monday, shown relative to the average day
            reasons['weekday'] = reasons.get('weekday', 0.0) + coefficient * value
        else:
            reason = {'intercept': 'base', 'trend': 'trend'}.get(column, 'season')
            reasons[reason] = reasons.get(reason, 0.0) + coefficient * value
    if 'weekday' in reasons:
        reasons['base'] += weekdays / 7
        reasons['weekday'] -= weekdays / 7
    return reasons


def predict(state, periods, grain):
    """Return the quantity expected in each of `periods`."""
    return [period_days(date, grain) * sum(explain(state, date, grain).values()) for date in periods]
