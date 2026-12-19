"""Reinforcement learning, as a multi-armed bandit.

The agent does not predict by itself: it chooses among simple forecasting strategies. It goes back
to every past date, picks a strategy with only what was known then, and is rewarded according to
how close the strategy was to the sales that followed. Picks are random at first (exploration),
then go more and more to the strategies that earned the most (exploitation).
"""
import math
import random
from datetime import date as Date
from itertools import accumulate

from .periods import period_days, period_index

# Number of periods of the windows, per grain.
LATEST = {'day': 7, 'week': 1, 'month': 1}
RECENT = {'day': 28, 'week': 8, 'month': 3}
YEAR = {'day': 364, 'week': 52, 'month': 12}
MARGIN = {'day': 10, 'week': 2, 'month': 0}
WEEKDAY_HISTORY = 84
PASSES = 40
LEARNING_STEP = 0.1
TEMPERATURE = 0.03


class _History:
    def __init__(self, rates, grain):
        self.rates = rates
        self.grain = grain
        self.sums = [0.0, *accumulate(rates)]

    def mean(self, start, end):
        start, end = max(start, 0), min(end, len(self.rates))
        return (self.sums[end] - self.sums[start]) / (end - start) if end > start else 0.0

    def last_year(self, now, ahead):
        """Rate one year before the period `ahead` periods after the ones known at `now`."""
        year, margin = YEAR[self.grain], MARGIN[self.grain]
        index = now - 1 + ahead - year
        while index + margin >= now:
            index -= year
        return self.mean(index - margin, index + margin + 1)

    def strategies(self, now):
        """Return the daily rate expected by each strategy, knowing the first `now` periods."""
        latest, recent_size = LATEST[self.grain], RECENT[self.grain]
        year = YEAR[self.grain]
        recent = self.mean(now - recent_size, now)
        result = {
            'latest': self.mean(now - latest, now),
            'recent': recent,
            'long': self.mean(now - year, now),
        }
        if now >= 2 * recent_size:
            previous = self.mean(now - 2 * recent_size, now - recent_size)
            result['momentum'] = min(max(recent + (recent - previous), 0.0), 2 * recent)
        if now >= year + recent_size:
            before = self.mean(now - recent_size - year, now - year)
            result['last_year'] = min(max(recent / before, 0.5), 2.0) if before else 1.0
        return result


def _weekday_factors(series):
    sold = [0.0] * 7
    for date, quantity in series[-WEEKDAY_HISTORY:]:
        sold[date.weekday()] += quantity
    total = sum(sold)
    return [7 * quantity / total for quantity in sold] if total else [1.0] * 7


def fit(series, grain, seed=0):
    rng = random.Random(seed)
    rates = [quantity / period_days(date, grain) for date, quantity in series]
    history = _History(rates, grain)
    scale = history.mean(0, len(rates)) or 1.0
    horizon = RECENT[grain]

    # What each strategy earns at each decision date: minus its relative error on what follows.
    episodes = []
    for now in range(horizon, len(rates)):
        ahead = min(horizon, len(rates) - now)
        actual = history.mean(now, now + ahead)
        rewards = {}
        for name, rate in history.strategies(now).items():
            if name == 'last_year':
                rate *= sum(history.last_year(now, step) for step in range(1, ahead + 1)) / ahead
            rewards[name] = -abs(rate - actual) / scale
        episodes.append(rewards)

    names = list(history.strategies(len(rates)))
    values = dict.fromkeys(names, 0.0)
    tried = dict.fromkeys(names, 0)
    curve = []
    for index in range(PASSES):
        exploration = max(0.05, 1 - index / (PASSES * 0.6))
        earned = 0.0
        for rewards in episodes:
            available = [name for name in names if name in rewards]
            if rng.random() < exploration:
                choice = rng.choice(available)
            else:
                choice = max(available, key=values.__getitem__)
            tried[choice] += 1
            values[choice] += LEARNING_STEP * (rewards[choice] - values[choice])
            earned += rewards[choice]
        curve.append([index + 1, -earned / len(episodes)])

    # A strategy that could never be tried must not win for lack of bad memories.
    known = [name for name in names if tried[name]]
    best = max(values[name] for name in known)
    weights = {name: math.exp((values[name] - best) / TEMPERATURE) for name in known}
    total = sum(weights.values())
    strategies = history.strategies(len(rates))
    state = {
        'last_period': series[-1][0].isoformat(),
        'weights': {name: weight / total for name, weight in weights.items()},
        'average_error': {name: -values[name] for name in known},
        'rates': {name: strategies[name] for name in known},
        'decisions': len(episodes),
        'passes': PASSES,
        'learning_curve': curve,
    }
    if 'last_year' in known:
        state['last_year_rates'] = [
            history.last_year(len(rates), step) for step in range(1, YEAR[grain] + 1, 7 if grain == 'day' else 1)]
    if grain == 'day':
        state['weekday_factors'] = _weekday_factors(series)
    return state


def fitted(state, series, grain):
    """Return what the strategies, weighted as learnt, expected for each period of `series`."""
    rates = [quantity / period_days(date, grain) for date, quantity in series]
    history = _History(rates, grain)
    factors = state.get('weekday_factors')
    result = []
    for now, (date, _quantity) in enumerate(series):
        if not now:
            result.append(rates[0] * period_days(date, grain))
            continue
        strategies = history.strategies(now)
        if 'last_year' in strategies:
            strategies['last_year'] *= history.last_year(now, 1)
        weights = {name: state['weights'].get(name, 0.0) for name in strategies}
        total = sum(weights.values())
        rate = sum(weights[name] * strategies[name] for name in strategies) / total if total > 1e-9 \
            else strategies['recent']
        result.append(rate * period_days(date, grain) * (factors[date.weekday()] if factors else 1))
    return result


def explain(state, date, grain):
    ahead = max(period_index(Date.fromisoformat(state['last_period']), date, grain), 1)
    reasons = {}
    for name, weight in state['weights'].items():
        rate = state['rates'][name]
        if name == 'last_year':
            table = state['last_year_rates']
            rate *= table[(ahead - 1) // (7 if grain == 'day' else 1) % len(table)]
        reasons[name] = weight * rate
    if 'weekday_factors' in state:
        reasons['weekday'] = sum(reasons.values()) * (state['weekday_factors'][date.weekday()] - 1)
    return reasons
