"""Reinforcement learning, as a policy gradient (REINFORCE).

The agent looks at the situation on a past date (recent sales, sales of the past year, momentum,
time of the year, weekday) and answers with a quantity. It tries a bit more and a bit less than
what it believes, sees which one earned the best reward, and moves its policy that way. The reward
grows as the answer gets closer to the sales, and one-off peaks are prevented from dominating it.
"""
import math
import random
from datetime import date as Date

from .linear_regression import MIN_DAYS_FOR_YEARLY_CYCLE
from .periods import period_days
from .rl_bandit import RECENT, YEAR, _History

UPDATES = 2400
BATCH = 16
NOISE = 0.3
LEARNING_RATE = 0.02


def _situation(history, now, scale, columns):
    """The part of what the agent observes that depends on the decision date."""
    size = RECENT[history.grain]
    recent = history.mean(now - size, now) / scale
    observed = {
        'base': 1.0,
        'recent': recent - 1,
        'long': history.mean(now - YEAR[history.grain], now) / scale - 1,
    }
    if 'momentum' in columns:
        observed['momentum'] = recent - history.mean(now - 2 * size, now - size) / scale if now > size else 0.0
    return observed


def _observe(situation, date, grain, columns):
    """Complete the situation with what depends on the period to answer for."""
    angle = 2 * math.pi * (date.toordinal() + period_days(date, grain) / 2) / 365.25
    values = []
    for column in columns:
        if column == 'year_sin':
            values.append(math.sin(angle))
        elif column == 'year_cos':
            values.append(math.cos(angle))
        elif column.startswith('weekday'):
            values.append(float(date.weekday() == int(column[-1])) - 1 / 7)
        else:
            values.append(situation[column])
    return values


def fit(series, grain, trend=True, seasonality=True, seed=0):
    rng = random.Random(seed)
    rates = [quantity / period_days(date, grain) for date, quantity in series]
    history = _History(rates, grain)
    scale = history.mean(0, len(rates)) or 1.0
    columns = ['base', 'recent', 'long']
    if trend:
        columns.append('momentum')
    if seasonality:
        if (series[-1][0] - series[0][0]).days >= MIN_DAYS_FOR_YEARLY_CYCLE:
            columns += ['year_sin', 'year_cos']
        if grain == 'day':
            columns += [f'weekday_{day}' for day in range(7)]

    horizon = RECENT[grain]
    situations = {
        now: _situation(history, now, scale, columns) for now in range(min(horizon, len(rates) - 1), len(rates))}
    targets = [rate / scale for rate in rates]
    spread = math.sqrt(sum((target - 1) ** 2 for target in targets) / len(targets)) or 1.0
    limit = 3 * spread  # beyond, the reward decreases linearly: a peak is a peak

    def reward(answer, target):
        miss = abs(answer - target)
        return -(miss ** 2 if miss <= limit else limit * (2 * miss - limit))

    size = len(columns)
    policy = [0.0] * size
    first, second = [0.0] * size, [0.0] * size
    averaged, averaged_count = [0.0] * size, 0
    dates = list(situations)
    curve, earned = [], 0.0
    every = UPDATES // 40
    for update in range(1, UPDATES + 1):
        gradient = [0.0] * size
        for _sample in range(BATCH):
            now = rng.choice(dates)
            period = min(now + rng.randrange(horizon), len(rates) - 1)
            observed = _observe(situations[now], series[period][0], grain, columns)
            believed = sum(weight * value for weight, value in zip(policy, observed))
            attempt = rng.gauss(0, 1)
            target = targets[period]
            more = reward(believed + NOISE * attempt, target)
            less = reward(believed - NOISE * attempt, target)
            earned += (more + less) / 2
            advantage = (more - less) / (2 * NOISE) * attempt
            for i, value in enumerate(observed):
                gradient[i] += advantage * value / BATCH
        # Adam, with a step that shrinks as the policy settles.
        rate = LEARNING_RATE * (1 - 0.9 * update / UPDATES)
        for i, slope in enumerate(gradient):
            first[i] = 0.9 * first[i] + 0.1 * slope
            second[i] = 0.99 * second[i] + 0.01 * slope ** 2
            step = first[i] / (1 - 0.9 ** update)
            policy[i] += rate * step / (math.sqrt(second[i] / (1 - 0.99 ** update)) + 1e-8)
        if update > UPDATES * 0.7:
            averaged_count += 1
            averaged = [a + (p - a) / averaged_count for a, p in zip(averaged, policy)]
        if not update % every:
            # The noise of the attempts costs its own square, whatever the policy.
            curve.append([update, math.sqrt(max(-earned / (every * BATCH) - NOISE ** 2, 0.0))])
            earned = 0.0
    return {
        'columns': columns,
        'policy': averaged,
        'scale': scale,
        'situation': _situation(history, len(rates), scale, columns),
        'attempts': 2 * UPDATES * BATCH,
        'learning_curve': curve,
    }


def _reasons(state, situation, date, grain):
    observed = _observe(situation, date, grain, state['columns'])
    reasons = {}
    for column, weight, value in zip(state['columns'], state['policy'], observed):
        reason = 'season' if column.startswith('year') else 'weekday' if column.startswith('weekday') else column
        reasons[reason] = reasons.get(reason, 0.0) + weight * value * state['scale']
    return reasons


def fitted(state, series, grain):
    rates = [quantity / period_days(date, grain) for date, quantity in series]
    history = _History(rates, grain)
    result = []
    for now, (date, _quantity) in enumerate(series):
        situation = _situation(history, max(now, 1), state['scale'], state['columns'])
        result.append(sum(_reasons(state, situation, date, grain).values()) * period_days(date, grain))
    return result


def explain(state, date, grain):
    return _reasons(state, state['situation'], date, grain)
