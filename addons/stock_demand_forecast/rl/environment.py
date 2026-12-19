"""Simulation of the replenishment of one product, day after day, as a Gymnasium environment.

A day, for the simulator:

1. the agent sees the state, and chooses how much to order, possibly nothing;
2. what arrives that day is received. The delay of an order is drawn from the observed ones, so
   that it may be late, or arrive before an order placed earlier;
3. the demand is served from the stock. What is missing is **lost**: it costs the penalty once, and
   is not delivered later;
4. the costs of the day are charged: storage of what is left, missing units, order placed.

Why lost sales rather than backorders: the cost recorded in Odoo is a penalty for each missing
unit, whatever the time it is missing for, which is what a lost unit costs. With backorders, once
the penalty is paid, delivering late would cost nothing more, and nothing would push the agent to
do it. The price of the goods is not in the costs: every policy has to buy what is consumed.

The quantities of the state are relative to the demand of the training period, for the agents to
see numbers of the same size whatever the product.
"""
import math
from datetime import date as Date, timedelta
from functools import cache
from operator import mul

import gymnasium
import numpy as np

# Upper bounds, in days from now, of the groups of expected orders. Those before are overdue.
ARRIVAL_DAYS = (3, 7, 14, 21)
# Receipts of the vendor that an episode is made of: its average delay changes between episodes.
EPISODE_RECEIPTS = 12
# The demand of a day is the real one of the same weekday, up to 4 weeks before or after.
SHUFFLE_WEEKS = 4
MAX_RATIO = 5.0

STATE = [
    'stock', 'overdue',
    *(f'arriving_within_{days}_days' for days in ARRIVAL_DAYS), 'arriving_later',
    'position', 'cover',
    'demand_7_days', 'demand_28_days', 'demand_variability', 'forecast',
    'lead_time_mean', 'lead_time_deviation',
    'weekday_sin', 'weekday_cos', 'season_sin', 'season_cos',
]


@cache
def _calendar(date):
    weekday = 2 * math.pi * date.weekday() / 7
    season = 2 * math.pi * date.timetuple().tm_yday / 365.25
    return math.sin(weekday), math.cos(weekday), math.sin(season), math.cos(season)


class ReplenishmentEnv(gymnasium.Env):
    """
    :param dataset: plain data made by `tools/replenishment_dataset.py`
    :param period: 'training' or 'validation', the days of the dataset to play
    :param episode_days: length of an episode, the whole period by default
    :param replay: play the real demand from the first day of the period, rather than a shuffled
        one from a random day. Always the case outside of the training.
    :param reward_scale: multiplies the reward, for the algorithms that need small numbers
    :param observe: False for the policies that only look at the stock: the state is not computed,
        which takes most of the time. It changes nothing else.
    """
    metadata = {'render_modes': []}

    def __init__(self, dataset, period='training', episode_days=None, replay=None, reward_scale=1.0, observe=True):
        self.dataset = dataset
        self.period = period
        self.replay = period != 'training' if replay is None else replay
        self.first_day, self.end_day = dataset[period]
        self.episode_days = min(episode_days or self.end_day - self.first_day, self.end_day - self.first_day)
        self.reward_scale = reward_scale
        self.is_observed = observe
        self.quantities = dataset['quantities']
        self.scale = dataset['daily_demand']
        self.holding_cost = dataset['costs']['holding_per_unit_day']
        self.stockout_cost = dataset['costs']['stockout_per_unit']
        self.order_cost = dataset['costs']['per_order']
        known = np.asarray(dataset['lead_times']['training'], dtype=float)
        self.known_lead = float(known.mean()), float(known.std())
        self.delays = np.asarray(dataset['lead_times'][period], dtype=int)
        # What is expected to be consumed while waiting for an order: the unit of the stocks.
        self.lead_demand = self.scale * max(self.known_lead[0], 1.0)
        # More than the biggest order on top of the longest wait: the agent has nothing to tell apart above.
        self.max_stock = float(known.max()) * self.scale + self.quantities[-1]
        # Enough to wait for the first order, however late it is: no policy has to pay for the start.
        self.sufficient_stock = (float(self.delays.max()) + 7) * self.scale
        self.start_date = Date.fromisoformat(dataset['start'])

        high = np.full(len(STATE), MAX_RATIO, dtype=np.float32)
        high[:8] = math.ceil(1.5 * self.max_stock / self.lead_demand)
        high[-4:] = 1.0
        low = np.zeros(len(STATE), dtype=np.float32)
        low[-4:] = -1.0
        self.observation_space = gymnasium.spaces.Box(low, high, dtype=np.float32)
        self.action_space = gymnasium.spaces.Discrete(len(self.quantities))
        self._bounds = low.tolist(), high.tolist()

    # === Gymnasium === #

    def reset(self, *, seed=None, options=None):
        """:param options: `start` (day of the dataset) and `stock` impose the first state."""
        super().reset(seed=seed)
        options = options or {}
        rng = self.np_random
        start = options.get('start')
        if start is None:
            latest = self.end_day - self.episode_days
            start = self.first_day if self.replay else int(rng.integers(self.first_day, latest + 1))
        self.day = start
        self.last_day = min(start + self.episode_days, self.end_day)
        self.demands = self._draw_demands(start, self.last_day)
        delays = self.delays
        if self.replay:
            self.lead_mean, self.lead_deviation = self.known_lead
        else:
            delays = rng.choice(delays, EPISODE_RECEIPTS)
            self.lead_mean, self.lead_deviation = float(delays.mean()), float(delays.std())
        # Drawn beforehand: whatever the policy, an order placed on the same day takes as long.
        self.order_delays = rng.choice(delays, self.last_day - start).tolist()

        self.stock = options.get('stock')
        if self.stock is None:
            # The trainings start from anything, an empty stock included.
            self.stock = self.sufficient_stock if self.replay else rng.uniform(0, self.max_stock)
        self.stock = float(self.stock)
        self.orders = []  # [day of receipt, expected day, quantity]
        self.recent = [float(quantity) for quantity in self.dataset['demand'][max(start - 28, 0):start]]
        return self._observe_today(), {}

    def step(self, action):
        return self.advance(self.quantities[int(action)])

    def advance(self, quantity):
        """Play the day with any quantity, for the policies that are not limited to the actions."""
        offset = self.day - self.last_day  # negative: from the end of what was drawn
        if quantity > 0:
            self.orders.append([
                self.day + self.order_delays[offset], self.day + round(self.lead_mean), float(quantity)])
        received = sum(order[2] for order in self.orders if order[0] <= self.day)
        if received:
            self.orders = [order for order in self.orders if order[0] > self.day]
            self.stock += received
        demand = self.demands[offset]
        missing = max(demand - self.stock, 0.0)
        self.stock = max(self.stock - demand, 0.0)
        costs = {
            'holding': self.holding_cost * self.stock,
            'stockout': self.stockout_cost * missing,
            'ordering': self.order_cost if quantity > 0 else 0.0,
        }
        cost = sum(costs.values())
        self.recent = [*self.recent[-27:], demand]
        self.day += 1
        info = {
            'cost': cost, **costs, 'ordered': quantity, 'received': received, 'demand': demand,
            'missing': missing, 'stock': self.stock,
        }
        return self._observe_today(), -cost * self.reward_scale, False, self.day >= self.last_day, info

    # === State === #

    def _draw_demands(self, start, end):
        history = self.dataset['demand']
        if self.replay:
            return [float(quantity) for quantity in history[start:end]]
        days = np.arange(start, end)
        drawn = days + 7 * self.np_random.integers(-SHUFFLE_WEEKS, SHUFFLE_WEEKS + 1, len(days))
        # Never out of the training period.
        drawn = np.where((drawn >= self.first_day) & (drawn < self.end_day), drawn, days)
        return [float(history[day]) for day in drawn]

    @property
    def position(self):
        """In stock and on order."""
        return self.stock + sum(order[2] for order in self.orders)

    def _observe_today(self):
        if not self.is_observed:
            return None
        return self.observe({
            'date': self.start_date + timedelta(days=self.day),
            'stock': self.stock,
            'incoming': [(order[1] - self.day, order[2]) for order in self.orders],
            'recent_demand': self.recent,
            'forecast': self.dataset['forecast'][self.day],
            'lead_mean': self.lead_mean,
            'lead_deviation': self.lead_deviation,
        })

    def observe(self, state):
        """Return the normalised observation of a state, simulated or real."""
        scale, unit = self.scale, self.lead_demand
        incoming = [0.0] * (len(ARRIVAL_DAYS) + 2)
        for days, quantity in state['incoming']:
            group = 0 if days < 0 else 1 + sum(days >= limit for limit in ARRIVAL_DAYS)
            incoming[group] += quantity / unit
        position = state['stock'] / unit + sum(incoming)
        recent = state['recent_demand'] or [0.0]
        week = recent[-7:]
        mean = sum(recent) / len(recent)
        deviation = math.sqrt(max(sum(map(mul, recent, recent)) / len(recent) - mean ** 2, 0.0))
        date = state['date'] if isinstance(state['date'], Date) else Date.fromisoformat(state['date'])
        forecast = state['forecast'] / scale
        lead_days = max(state['lead_mean'], 1.0)
        values = [
            state['stock'] / unit, *incoming, position,
            # Same, relative to what is expected now rather than on average.
            position * max(self.known_lead[0], 1.0) / (max(forecast, 0.1) * lead_days),
            sum(week) / len(week) / scale, mean / scale, deviation / scale, forecast,
            state['lead_mean'] / 30, state['lead_deviation'] / 30,
            *_calendar(date),
        ]
        low, high = self._bounds
        return np.array(
            [floor if value < floor else top if value > top else value
             for value, floor, top in zip(values, low, high)], dtype=np.float32)
