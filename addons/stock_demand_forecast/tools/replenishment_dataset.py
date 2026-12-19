"""What an agent is allowed to learn from, cut out of the data of a product.

The only door to the trainings: what is sold or received from the start of the held-out period on
is dropped here first, before anything is computed. In pure Python, for Odoo to use it even
without the libraries of the trainings. The held-out months only come back in `add_holdout`, for
the final evaluation of what is already learnt.

    history                                                             today
    |--- warm-up ---|------------ training ------------|-- validation --|-- held out --|
                                                                        ^ holdout_start
"""
import math
from datetime import date as Date, timedelta
from statistics import fmean, pstdev

from dateutil.relativedelta import relativedelta

from . import linear_regression
from .rl_q_learning import fit as fit_q_learning, formula_levels

HOLDOUT_MONTHS = 6
VALIDATION_DAYS = 182
# The first days only serve to know the recent demand of the following ones.
WARMUP_DAYS = 28
MIN_TRAINING_DAYS = 200
MIN_HOLDOUT_DAYS = 28
# Days between two fits of the forecast.
REFIT_DAYS = 14
# As for the lead times shown in Odoo: with fewer receipts, the configured delay is used.
MIN_RECEIPTS = 5
# Order sizes the agent chooses from, as multiples of the economic order quantity.
ORDER_MULTIPLES = (0.25, 0.5, 0.75, 1, 1.25, 1.5, 2)
# Days of demand that the economic quantity may cover: a free order or a free storage has none.
ORDER_DAYS = (1, 180)


# Stressed scenario of the evaluation: how much further from their average the delays are, and the
# orders (one in so many) that take one average delay more.
STRESS_SPREAD = 2
STRESS_INCIDENTS = 10


class NotEnoughData(ValueError):
    """The history of the product does not allow a training."""


def get_holdout_start(last_sale):
    """The first of the last `HOLDOUT_MONTHS` months of demand, `last_sale` being the last day."""
    return last_sale + timedelta(days=1) - relativedelta(months=HOLDOUT_MONTHS)


def get_outlook(quantities, start, lead_days, only_last=False, first_day=0):
    """Daily demand expected while waiting for an order, as it could be predicted each day.

    The value of a day only comes from the days before it. It is the average of the last 4 weeks
    until a yearly cycle can be told apart from a trend, then the average of the predictions for
    the next `lead_days` days, made by a regression (trend, season, weekdays) fitted again every
    `REFIT_DAYS` days. There is one more value than `quantities`: that of the following day.

    :param only_last: return that last value alone, from a regression fitted on everything
    :param first_day: the days before are not needed, and get 0
    """
    outlook = [0.0] * first_day
    window = max(round(lead_days), 7)
    first_fit = linear_regression.MIN_DAYS_FOR_YEARLY_CYCLE + 1
    model = None
    for day in range(len(quantities) if only_last else first_day, len(quantities) + 1):
        if day < first_fit:
            recent = quantities[max(day - 28, 0):day]
            outlook.append(fmean(recent) if recent else 0.0)
            continue
        if model is None or (day - first_fit) % REFIT_DAYS == 0:
            model = linear_regression.fit(
                [(start + timedelta(days=i), quantity) for i, quantity in enumerate(quantities[:day])], 'day')
            rates = {}
        for later in range(day, day + window):
            if later not in rates:
                reasons = linear_regression.explain(model, start + timedelta(days=later), 'day')
                rates[later] = max(sum(reasons.values()), 0.0)
        outlook.append(fmean(rates[later] for later in range(day, day + window)))
    return outlook[-1] if only_last else outlook


def get_order_quantities(daily_demand, costs, min_quantity):
    """The quantities an agent may order, 0 included. The others respect the minimum of the vendor."""
    holding, order = costs['holding_per_unit_day'], costs['per_order']
    economic = math.sqrt(2 * order * daily_demand / holding) if holding else math.inf
    economic = min(max(economic, ORDER_DAYS[0] * daily_demand), ORDER_DAYS[1] * daily_demand)
    return [0, *sorted({
        math.ceil(round(max(multiple * economic, min_quantity, 1), 6)) for multiple in ORDER_MULTIPLES})]


def build_dataset(data, holdout_start, cycle_days=30, service_level=0.95):
    """Turn the result of `_get_replenishment_data` into the dataset of the simulator.

    :param holdout_start: date from which nothing is used
    :param cycle_days, service_level: settings of the usual Min-Max, computed for comparison
    :raise NotEnoughData: there is not enough to train an agent
    """
    if not data['vendor']:
        raise NotEnoughData("The product has no vendor: there is nothing to order.")
    if not data['demand']['start']:
        raise NotEnoughData("The product has no demand.")
    start = Date.fromisoformat(data['demand']['start'])
    # From here on, nothing comes from the held-out period.
    demand = data['demand']['quantities'][:max((holdout_start - start).days, 0)]
    receipts = [
        (Date.fromisoformat(day), delay)
        for day, delay in zip(data['lead_time']['observed_on'], data['lead_time']['observed_days'])
        if Date.fromisoformat(day) < holdout_start
    ]

    split = len(demand) - VALIDATION_DAYS
    if split - WARMUP_DAYS < MIN_TRAINING_DAYS:
        raise NotEnoughData(
            f"The product has {len(demand)} days of demand before the held-out months, and at least "
            f"{WARMUP_DAYS + MIN_TRAINING_DAYS + VALIDATION_DAYS} are needed.")
    learnt = demand[:split]
    # The last year: the size of the orders has to suit the present demand.
    daily_demand = fmean(learnt[-365:])
    if not daily_demand:
        raise NotEnoughData("The product has had no demand for a year.")
    split_date = start + timedelta(days=split)

    def get_delays(before):
        delays = [delay for day, delay in receipts if day < before]
        return delays if len(delays) >= MIN_RECEIPTS else [data['lead_time']['configured_days']]

    lead_times = get_delays(split_date)
    costs = {name: data['costs'][name] for name in ('holding_per_unit_day', 'stockout_per_unit', 'per_order')}
    return {
        'product': data['product'],
        'currency': data['currency'],
        'start': start.isoformat(),
        'holdout_start': holdout_start.isoformat(),
        'training': [WARMUP_DAYS, split],
        'validation': [split, len(demand)],
        'demand': demand,
        'forecast': get_outlook(demand, start, fmean(lead_times)),
        'daily_demand': daily_demand,
        'lead_times': {'training': lead_times, 'validation': get_delays(holdout_start)},
        'quantities': get_order_quantities(daily_demand, costs, data['vendor']['min_quantity']),
        'min_quantity': data['vendor']['min_quantity'],
        'costs': costs,
        'baselines': get_baselines(
            learnt, get_protection_days(data), cycle_days, service_level, data['product']['id']),
    }


def get_protection_days(data):
    """Days that the usual Min-Max is protected for: the promise of the vendor, and one day for the
    scheduler to run."""
    return math.ceil(data['lead_time']['configured_days']) + 1


def get_baselines(learnt, protection_days, cycle_days, service_level, seed=0):
    """The static levels (Min, Max) that are known without simulating the costs: the usual formula,
    and those of the tabular agent. They promise the delay agreed on with the vendor, as Odoo does."""
    recent = learnt[-365:]
    rate = fmean(recent)
    levels = {'formula': formula_levels(recent, protection_days, cycle_days, service_level)}
    policy = fit_q_learning([day / rate for day in recent], protection_days, cycle_days, service_level, seed=seed)
    levels['q_learning'] = policy['min_days'] * rate, policy['max_days'] * rate
    return {name: [math.ceil(low), math.ceil(high)] for name, (low, high) in levels.items()}


def add_holdout(dataset, data):
    """Return a copy of a dataset already learnt from, with the months that were held out.

    It has two more periods, with the same real demand: `holdout`, whose delays are those of the
    receipts of these months, and `stressed`, where they are more irregular. Nothing that comes
    from the training changes: scaling, quantities, costs, baselines, and the delays that the
    policies expect.

    :param data: the present result of `_get_replenishment_data`
    :raise NotEnoughData: nothing to evaluate on, or the history is not the one that was learnt
    """
    start = Date.fromisoformat(dataset['start'])
    holdout_start = Date.fromisoformat(dataset['holdout_start'])
    if not data['demand']['start']:
        raise NotEnoughData("The product has no demand.")
    present_start = Date.fromisoformat(data['demand']['start'])
    quantities = {
        present_start + timedelta(days=offset): quantity
        for offset, quantity in enumerate(data['demand']['quantities'])}
    if any(
        abs(quantities.get(day, 0.0) - quantity) > 1e-6
        for offset, quantity in enumerate(dataset['demand'])
        if (day := start + timedelta(days=offset)) >= present_start
    ):
        raise NotEnoughData(
            "The past demand is no longer the one that the agent has learnt: train it again first.")
    last_sale = max((day for day, quantity in quantities.items() if quantity), default=start)
    days = (last_sale - holdout_start).days + 1
    if days < MIN_HOLDOUT_DAYS:
        raise NotEnoughData(
            f"There are {max(days, 0)} days of demand after the training of the agent, and at least "
            f"{MIN_HOLDOUT_DAYS} are needed.")
    learnt = len(dataset['demand'])
    demand = dataset['demand'] + [
        quantities.get(holdout_start + timedelta(days=offset), 0.0) for offset in range(days)]
    observed = [
        (Date.fromisoformat(day), delay)
        for day, delay in zip(data['lead_time']['observed_on'], data['lead_time']['observed_days'])]
    delays = [delay for day, delay in observed if day >= holdout_start]
    if len(delays) < MIN_RECEIPTS:
        delays = [delay for _day, delay in observed]
    if len(delays) < MIN_RECEIPTS:
        delays = [data['lead_time']['configured_days']]
    period = [learnt, len(demand)]
    return {
        **dataset,
        'demand': demand,
        'forecast': get_outlook(demand, start, fmean(dataset['lead_times']['training'])),
        'holdout': period,
        'stressed': period,
        'lead_times': {**dataset['lead_times'], 'holdout': delays, 'stressed': stress_delays(delays)},
    }


def build_estimate_dataset(data, supply, learnt=None, days=180):
    """The last days of demand, to estimate what today's settings would cost.

    It has one period, `estimate`. Nothing is held out: it is no proof that a method is good.

    :param data: the result of `_get_replenishment_data`
    :param supply: the one of `_get_supply`: its delays are those of the vendor, or of the production
    :param learnt: the dataset of the agent to play too. What its network was made for is kept:
        scaling and quantities. `forecast` is then left to the process, since it takes seconds.
    :raise NotEnoughData: there is not enough demand to play
    """
    quantities = data['demand']['quantities']
    sold = [day for day, quantity in enumerate(quantities) if quantity]
    if not sold:
        raise NotEnoughData("the product has had no demand.")
    demand = quantities[:sold[-1] + 1]
    first = max(len(demand) - days, min(WARMUP_DAYS, sold[0]))
    if len(demand) - first < MIN_HOLDOUT_DAYS:
        raise NotEnoughData(
            f"the product has {len(demand) - first} days of demand, and at least {MIN_HOLDOUT_DAYS} are needed.")
    if supply['kind'] == 'buy' and supply['source'] == 'observed':
        # What the route adds to the delay of the vendor.
        others = round(supply['mean_days'] - supply['vendor_days'])
        delays = [delay + others for delay in data['lead_time']['observed_days']]
    else:
        delays = [math.ceil(round(supply['mean_days'], 6))]
    costs = {name: data['costs'][name] for name in ('holding_per_unit_day', 'stockout_per_unit', 'per_order')}
    daily_demand = fmean(demand[-365:])
    common = {
        'product': data['product'],
        'start': data['demand']['start'],
        'demand': demand,
        'estimate': [first, len(demand)],
        'costs': costs,
        'min_quantity': supply['min_quantity'],
    }
    if learnt:
        return {**learnt, **common, 'lead_times': {**learnt['lead_times'], 'estimate': delays}}
    return {
        **common,
        'forecast': [0.0] * (len(demand) + 1),  # only the agents look at it
        'daily_demand': daily_demand,
        'quantities': get_order_quantities(daily_demand, costs, supply['min_quantity']),
        'lead_times': {'training': delays, 'estimate': delays},
    }


def build_tuning_dataset(evaluation, day, delays, configured_days, window=365):
    """What the Min-Max can be tuned on again as of `day`: the `window` days before it.

    :param evaluation: the dataset with the months to play. Nothing from `day` on is kept
    :param delays: those of the receipts before that day
    :param configured_days: the promise of the vendor, for want of enough receipts
    """
    demand = evaluation['demand'][:day]
    daily_demand = fmean(demand[-365:])
    return {
        'product': evaluation['product'],
        'start': evaluation['start'],
        'demand': demand,
        'forecast': [],
        'training': [max(day - window, WARMUP_DAYS), day],
        'daily_demand': daily_demand,
        'quantities': get_order_quantities(daily_demand, evaluation['costs'], evaluation['min_quantity']),
        'min_quantity': evaluation['min_quantity'],
        'lead_times': {'training': delays if len(delays) >= MIN_RECEIPTS else [configured_days]},
        'costs': evaluation['costs'],
    }


def stress_delays(delays):
    """The same delays, more irregular: further from their average, and sometimes much longer."""
    mean = fmean(delays)
    spread = [max(round(mean + STRESS_SPREAD * (delay - mean)), 1) for delay in delays]
    return spread * (STRESS_INCIDENTS - 1) + [delay + round(mean) for delay in spread]


def get_current_state(data, dataset):
    """The real situation of the product today, for `ReplenishmentEnv.observe`.

    Unlike the trainings, a decision of today may rely on everything that happened until now.
    """
    today = Date.fromisoformat(data['date'])
    start = Date.fromisoformat(data['demand']['start'])
    demand = data['demand']['quantities'][:(today - start).days]
    demand = demand + [0.0] * ((today - start).days - len(demand))
    delays = data['lead_time']['observed_days']
    if len(delays) < MIN_RECEIPTS:
        delays = [data['lead_time']['configured_days']]
    lead_mean = fmean(delays)
    incoming = []
    for line in data['incoming']:
        expected = Date.fromisoformat(line['date'])
        if line['ordered_on']:
            # What the agent knows of an order is the average delay of the vendor, not the promise.
            expected = Date.fromisoformat(line['ordered_on']) + timedelta(days=round(lead_mean))
        elif not line.get('confirmed', True):
            # A request for quotation: at best, the vendor gets the order today.
            expected = today + timedelta(days=round(lead_mean))
        incoming.append([(expected - today).days, line['quantity']])
    return {
        'date': today.isoformat(),
        'stock': max(data['on_hand'], 0.0),
        'incoming': incoming,
        'recent_demand': demand[-28:],
        'forecast': get_outlook(demand, start, fmean(dataset['lead_times']['training']), only_last=True),
        'lead_mean': lead_mean,
        'lead_deviation': pstdev(delays),
    }
