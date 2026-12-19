"""What decides the orders, and how it is measured.

A policy is a function `policy(envs, observations) -> quantities`, which decides for several
simulations at once. The agents choose among the quantities of their actions; a Min-Max orders up
to its maximum, whatever the quantity.
"""
import numpy as np

from .environment import STATE, ReplenishmentEnv

COSTS = ('holding', 'stockout', 'ordering')
# What changes in the state when the stock is empty and nothing is on order: the first values.
STOCK_VALUES = STATE.index('cover') + 1


def min_max_policy(low, high, min_quantity=0):
    """Order up to `high` when no more than `low` is in stock and on order."""
    def decide(envs, _observations):
        return [
            max(high - position, min_quantity) if (position := env.position) <= low else 0
            for env in envs
        ]
    return decide


def scheduled_min_max_policy(schedule, min_quantity=0):
    """A Min-Max whose levels change with time.

    :param schedule: a list of `[first day of the dataset, [low, high]]`, from the oldest
    """
    def decide(envs, observations):
        today = envs[0].day  # they all play the same day
        levels = next(levels for day, levels in reversed(schedule) if day <= today)
        return min_max_policy(*levels, min_quantity)(envs, observations)
    return decide


def fixed_quantity_policy(low, quantity):
    """Order `quantity`, always the same, when no more than `low` is in stock and on order."""
    def decide(envs, _observations):
        return [quantity if env.position <= low else 0 for env in envs]
    return decide


def agent_policy(model):
    """The decisions of a Stable-Baselines3 model, without exploration."""
    def decide(envs, observations):
        actions, _state = model.predict(np.stack(observations), deterministic=True)
        return [env.quantities[action] for env, action in zip(envs, actions)]
    return decide


def supervised_agent_policy(model, levels, min_quantity=0):
    """An agent as Odoo uses it: on the days when it would order nothing even with an empty stock, the
    Min-Max tuned with it decides instead. See `orders_when_empty`."""
    decide_alone, replace = agent_policy(model), min_max_policy(*levels, min_quantity)

    def decide(envs, observations):
        empty = np.stack(observations)
        empty[:, :STOCK_VALUES] = 0
        actions, _state = model.predict(empty, deterministic=True)
        wishes, replacements = decide_alone(envs, observations), replace(envs, observations)
        return [
            replacement if action == 0 else wish
            for action, wish, replacement in zip(actions, wishes, replacements)]
    return decide


def orders_when_empty(model, env, state):
    """Whether the agent would order in this state with nothing in stock nor on order.

    When there is a demand, the answer can only be yes. But an agent that plays well hardly ever
    has an empty stock, or meets a demand far from the one of its training: it may have learnt
    nothing there, and would let the product run out. The average costs do not show it.
    """
    if not state['forecast']:
        return True
    action, _state = model.predict(env.observe({**state, 'stock': 0.0, 'incoming': []}), deterministic=True)
    return bool(env.quantities[int(action)])


def simulate(dataset, policy, period='validation', runs=100, seed=1000, **env_options):
    """Play `period` `runs` times. Two policies evaluated with the same seed meet the same demand
    and the same delays.

    In `training`, the runs are random episodes. In the other periods, the demand is the real one,
    in its real order: only the delays change from a run to the next.

    :return: the number of days, and for each run the totals of the costs and of the quantities
    """
    envs = [ReplenishmentEnv(dataset, period, **env_options) for _run in range(runs)]
    observations = [
        env.reset(seed=seed + run, options={'stock': env.sufficient_stock})[0] for run, env in enumerate(envs)]
    totals = {name: np.zeros(runs) for name in (*COSTS, 'demand', 'missing', 'stock', 'orders', 'short')}
    days = envs[0].last_day - envs[0].day
    for _day in range(days):
        for run, (env, quantity) in enumerate(zip(envs, policy(envs, observations))):
            observations[run], _reward, _terminated, _truncated, info = env.advance(quantity)
            for name in (*COSTS, 'demand', 'missing', 'stock'):
                totals[name][run] += info[name]
            totals['orders'][run] += quantity > 0
            totals['short'][run] += info['missing'] > 0
    return days, totals


def get_daily_costs(days, totals):
    """The cost per day of each run."""
    return sum(totals[name] for name in COSTS) / days


def summarise(days, totals):
    """The averages of `simulate`. Costs are per day, in the currency of the company."""
    costs = get_daily_costs(days, totals)
    runs = len(costs)
    demand = totals['demand'].sum()
    deviation = float(costs.std(ddof=1)) if runs > 1 else 0.0
    return {
        'cost': float(costs.mean()),
        # Of the average over the runs: the luck of the delays, not that of the demand.
        'error': deviation / runs ** 0.5,
        'deviation': deviation,
        **{name: float(totals[name].mean() / days) for name in COSTS},
        'served': float(1 - totals['missing'].sum() / demand) if demand else 1.0,
        'days_served': float(1 - totals['short'].mean() / days),
        'stock': float(totals['stock'].mean() / days),
        'orders': float(totals['orders'].mean()),
        'days': days,
        'runs': runs,
    }


def evaluate(dataset, policy, period='validation', runs=100, seed=1000, **env_options):
    return summarise(*simulate(dataset, policy, period, runs, seed, **env_options))


def tune_min_max(dataset, runs=24, seed=5000, episode_days=180):
    """The static levels with the lowest cost in the simulator, on the training period.

    It is the strongest opponent: it knows the same costs, demand and delays as the agents.
    """
    unit = dataset['daily_demand'] * max(float(np.mean(dataset['lead_times']['training'])), 1.0)
    smallest = max(dataset['quantities'][1], dataset['min_quantity'])
    largest = dataset['quantities'][-1]

    def cost(levels):
        low, size = levels
        policy = min_max_policy(low, low + size, dataset['min_quantity'])
        return evaluate(dataset, policy, 'training', runs, seed, episode_days=episode_days)['cost']

    lows = np.linspace(0.6, 4.2, 10) * unit
    sizes = np.geomspace(smallest, largest, 6)
    results = {(low, size): cost((low, size)) for low in lows for size in sizes}
    low, size = min(results, key=results.get)
    step = lows[1] - lows[0]
    for finer_low in np.linspace(max(low - step, 0), low + step, 7):
        for finer_size in (size * 0.8, size, size * 1.25):
            results[finer_low, finer_size] = cost((finer_low, finer_size))
    low, size = min(results, key=results.get)
    return [int(np.ceil(low)), int(np.ceil(low + size))]


# For both, two numbers: the level that triggers an order, and the size of the order.
STATIC_POLICIES = {
    's_q': lambda low, size, _minimum: fixed_quantity_policy(low, size),
    's_s': lambda low, size, minimum: min_max_policy(low, low + size, minimum),
}


def tune_static(dataset, kind, runs=40, seed=5000, episode_days=180, rounds=3, **env_options):
    """The best levels of a static policy, on the training period and in the simulator of the agents.

    Both policies get the same search: a wide grid, then finer and finer ones around the best,
    always on the same episodes. Unlike the agents, they may order any quantity.

    :return: `[low, size]`
    """
    make = STATIC_POLICIES[kind]
    unit = dataset['daily_demand'] * max(float(np.mean(dataset['lead_times']['training'])), 1.0)
    smallest = max(dataset['quantities'][1], dataset['min_quantity'], 1)
    results = {}

    def measure(low, size):
        levels = int(np.ceil(max(low, 0))), int(np.ceil(max(size, dataset['min_quantity'], 1)))
        if levels not in results:
            policy = make(*levels, dataset['min_quantity'])
            results[levels] = evaluate(
                dataset, policy, 'training', runs, seed, episode_days=episode_days, **env_options)['cost']

    step, ratio = 0.5 * unit, 1.5
    for low in np.arange(0, 5.01, 0.5) * unit:
        for power in range(int(np.ceil(np.log(1.5 * dataset['quantities'][-1] / smallest) / np.log(ratio))) + 1):
            measure(low, smallest * ratio ** power)
    for _round in range(rounds):
        step, ratio = step / 2, ratio ** 0.5
        low, size = min(results, key=results.get)
        for move in (-1, 0, 1):
            for power in (-1, 0, 1):
                measure(low + move * step, size * ratio ** power)
    return list(min(results, key=results.get))
