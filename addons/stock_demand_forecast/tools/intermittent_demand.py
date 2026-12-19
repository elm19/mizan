"""Croston's method as revised by Teunter, Syntetos and Babai (TSB), for products sold once in a
while: how often they sell and how much they sell are learnt apart."""
from itertools import product

from .periods import period_days


def _smooth(rates, size_step, chance_step):
    busy = [rate for rate in rates if rate > 0]
    chance = len(busy) / len(rates)
    size = sum(busy) / len(busy) if busy else 0.0
    expected = []
    for rate in rates:
        expected.append(chance * size)
        if rate > 0:
            size += size_step * (rate - size)
            chance += chance_step * (1 - chance)
        else:
            chance -= chance_step * chance
    return expected, size, chance


def fit(series, grain):
    rates = [quantity / period_days(date, grain) for date, quantity in series]
    steps = (0.02, 0.05, 0.1, 0.2)
    size_step, chance_step = min(product(steps, steps), key=lambda pair: sum(
        (e - r) ** 2 for e, r in zip(_smooth(rates, *pair)[0], rates)))
    _expected, size, chance = _smooth(rates, size_step, chance_step)
    return {
        'sale_chance': chance,
        'sale_size_per_day': size,
        'size_step': size_step,
        'chance_step': chance_step,
        'busy_periods': sum(rate > 0 for rate in rates),
        'period_count': len(rates),
    }


def fitted(state, series, grain):
    rates = [quantity / period_days(date, grain) for date, quantity in series]
    expected = _smooth(rates, state['size_step'], state['chance_step'])[0]
    return [rate * period_days(date, grain) for rate, (date, _quantity) in zip(expected, series)]


def explain(state, date, grain):
    return {'chance_times_size': state['sale_chance'] * state['sale_size_per_day']}
