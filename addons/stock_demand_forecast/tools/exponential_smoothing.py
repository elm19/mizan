"""Holt-Winters exponential smoothing: additive, with a damped trend."""
from datetime import date as Date
from itertools import product

from .periods import period_days, period_index

SEASON = {'day': 7, 'week': 52, 'month': 12}
DAMPING = 0.9


def _smooth(rates, season, alpha, beta, gamma):
    """Go through `rates` and return the one-step expectations and the final state."""
    start = season or min(len(rates), 4)
    level = sum(rates[:start]) / start
    trend = 0.0
    seasonal = [0.0]
    if season:
        # Averaged over the complete seasons, so that one odd period does not become a habit.
        seasonal = [0.0] * season
        seasons = len(rates) // season
        for index in range(seasons):
            chunk = rates[index * season:(index + 1) * season]
            mean = sum(chunk) / season
            for phase, rate in enumerate(chunk):
                seasonal[phase] += (rate - mean) / seasons
    size = len(seasonal)
    expected = []
    for index, rate in enumerate(rates):
        phase = index % size
        guess = level + DAMPING * trend
        expected.append(guess + seasonal[phase])
        previous = level
        level = alpha * (rate - seasonal[phase]) + (1 - alpha) * guess
        trend = beta * (level - previous) + (1 - beta) * DAMPING * trend
        if season:
            seasonal[phase] += gamma * (rate - level - seasonal[phase])
    return expected, level, trend, seasonal


def fit(series, grain, trend=True, seasonality=True):
    """Fit the daily demand rate of `series`, a list of (period start, quantity)."""
    rates = [quantity / period_days(date, grain) for date, quantity in series]
    season = SEASON[grain] if seasonality and len(rates) >= 2 * SEASON[grain] else 0
    best = None
    for alpha, beta, gamma in product(
        (0.05, 0.1, 0.2, 0.35, 0.5), (0.0, 0.05, 0.15) if trend else (0.0,), (0.05, 0.15, 0.3) if season else (0.0,),
    ):
        expected = _smooth(rates, season, alpha, beta, gamma)[0]
        error = sum((e - r) ** 2 for e, r in zip(expected, rates))
        if best is None or error < best[0] * 0.999:
            best = error, alpha, beta, gamma
    _error, alpha, beta, gamma = best
    _expected, level, slope, seasonal = _smooth(rates, season, alpha, beta, gamma)
    return {
        'last_period': series[-1][0].isoformat(),
        'period_count': len(rates),
        'season_length': season,
        'alpha': alpha, 'beta': beta, 'gamma': gamma, 'damping': DAMPING,
        'level': level, 'trend': slope, 'seasonal': seasonal,
    }


def fitted(state, series, grain):
    """Return what was expected for each period of `series`, knowing only the previous ones."""
    rates = [quantity / period_days(date, grain) for date, quantity in series]
    expected = _smooth(rates, state['season_length'], state['alpha'], state['beta'], state['gamma'])[0]
    return [rate * period_days(date, grain) for rate, (date, _quantity) in zip(expected, series)]


def explain(state, date, grain):
    """Return what makes the daily rate expected in the period of `date`, as `{reason: rate}`."""
    ahead = max(period_index(Date.fromisoformat(state['last_period']), date, grain), 1)
    damping = state['damping']
    reasons = {'level': state['level']}
    if state['beta']:
        reasons['trend'] = state['trend'] * damping * (1 - damping ** ahead) / (1 - damping)
    if state['season_length']:
        phase = (state['period_count'] - 1 + ahead) % state['season_length']
        reasons['weekday' if grain == 'day' else 'season'] = state['seasonal'][phase]
    return reasons
