"""Reinforcement learning of a stock policy, with Q-learning.

The agent runs a simulated warehouse, whose demand is drawn from the real sales of the product. At
each step it knows how much is in stock or on order, and chooses how much to order. It pays for
every unit kept, for every unit missing, and for every order. Playing again and again, it learns
the value of each stock level, hence when ordering is worth it (Min) and up to where (Max).

Quantities are in days of average demand, so that the policy follows the demand when it changes.
What is learnt is Q(stock, order up to y) = order cost + V(y): the value only depends on the level
reached, which needs far fewer trials than a full table of stocks and orders.

The costs come from the settings of the reordering rule:
* a missing unit costs service / (1 - service) times a unit kept for a day, the ratio at which
  running out with a probability of 1 - service is worth it. The stock only gets low once per
  replenishment cycle, while a higher Min is kept all the time: the cost grows with the cycle, as
  otherwise being out of stock would be cheaper than ordering;
* an order costs what makes ordering once per replenishment cycle the cheapest rhythm.
"""
import math
import random
from itertools import accumulate
from statistics import NormalDist

BINS = 80
GAMES = 4000
DISCOUNT = 0.97
# Most is learnt early: that is where the progress is measured the most often.
CHECKPOINTS = {5, 10, 20, 35, 60, 100, 170, 300, 500, 900, 1500, 2500, GAMES}


def _windows(ratios, length):
    sums = [0.0, *accumulate(ratios)]
    return [sums[i + length] - sums[i] for i in range(len(ratios) - length + 1)]


def _policy(values, order_cost):
    top = min(range(len(values)), key=values.__getitem__)
    low = next((level for level in range(top + 1) if values[level] <= order_cost + values[top]), top)
    return low, top


def fit(ratios, protection_days, cycle_days, service_level, seed=0):
    """Learn the levels for `ratios`, daily sales divided by the sales expected that day."""
    rng = random.Random(seed)
    protection_days = min(protection_days, max(len(ratios) // 2, 1))
    step_days = max(1, min(cycle_days // 10, len(ratios) // 4))
    while_waiting = _windows(ratios, protection_days)
    per_step = _windows(ratios, step_days)
    starts = min(len(while_waiting), len(per_step))
    missing_cost = service_level / (1 - service_level) * max(cycle_days / step_days, 1)
    order_cost = cycle_days ** 2 / 2

    peak = sorted(while_waiting)[int(0.995 * (len(while_waiting) - 1))]
    highest = 1.25 * peak + 2 * cycle_days
    width = highest / (BINS - 1)
    values = [0.0] * BINS

    def cost(level, demand):
        left = level * width - demand
        return step_days * (left if left >= 0 else -left * missing_cost)

    def average_cost(low, high):
        """Cost per day of ordering up to `high` whenever the stock is at or below `low`."""
        trial = random.Random(1)
        level, total = high, 0.0
        for _step in range(1500):
            start = trial.randrange(starts)
            total += cost(level, while_waiting[start])
            level = int(max(level - per_step[start] / width, 0) + trial.random())
            if level < low:
                level = high
                total += order_cost
        return total / (1500 * step_days)

    curve = []
    days = []
    for game in range(1, GAMES + 1):
        if not days:
            # Every day of sales is played as often as the others, in a random order.
            days = rng.sample(range(starts), starts)
        start = days.pop()
        rate = 1 / game ** 0.7
        # The same day is played from every level: they are compared on equal terms, which tells
        # the good ones apart much faster than luck would.
        top = min(range(BINS), key=values.__getitem__)
        reorder = order_cost + values[top]
        learnt = []
        for level in range(BINS):
            following = int(max(level - per_step[start] / width, 0.0) + rng.random())
            future = min(values[following], reorder) if following < top else values[min(following, BINS - 1)]
            learnt.append(cost(level, while_waiting[start]) + DISCOUNT * future)
        for level, value in enumerate(learnt):
            values[level] += rate * (value - values[level])
        if game in CHECKPOINTS:
            curve.append([game, average_cost(*_policy(values, order_cost))])

    low, top = _policy(values, order_cost)
    return {
        'min_days': low * width,
        'max_days': max(top, low) * width,
        'protection_days': protection_days,
        'cycle_days': cycle_days,
        'service_level': service_level,
        'missing_cost': missing_cost,
        'order_cost': order_cost,
        'decisions': GAMES * BINS,
        'learning_curve': curve,
    }


def replay(ratios, protection_days, low, high):
    """Run the real sequence of sales with a Min and a Max. Orders arrive after the lead time.

    :return: share of the demand served from stock, average stock in days, number of orders
    """
    stock, arriving = high, {}
    served = kept = orders = 0
    for day, demand in enumerate(ratios):
        stock += arriving.pop(day, 0.0)
        available = max(stock, 0.0)
        served += min(available, demand)
        stock -= demand
        kept += max(stock, 0.0)
        position = stock + sum(arriving.values())
        if position < low:
            arriving[day + protection_days] = high - position
            orders += 1
    total = sum(ratios)
    return {
        'served': served / total if total else 1.0,
        'average_stock_days': kept / len(ratios),
        'orders': orders,
    }


def formula_levels(ratios, protection_days, cycle_days, service_level):
    """The usual levels: average demand, plus a safety stock for normally distributed errors."""
    mean = sum(ratios) / len(ratios)
    deviation = math.sqrt(sum((ratio - mean) ** 2 for ratio in ratios) / len(ratios))
    low = mean * protection_days + NormalDist().inv_cdf(service_level) * deviation * math.sqrt(protection_days)
    return low, low + mean * cycle_days
