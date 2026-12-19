"""The final comparison of the policies, on the months that nothing was learnt from.

Every policy meets the same demand, the same delays and the same costs. The static policies are
tuned, and the agents trained, on the training period only: see `docs/PROGRESS.md` for the protocol.
"""
from statistics import fmean, stdev

import numpy as np

from .environment import STATE
from .policies import (
    STATIC_POLICIES, agent_policy, get_daily_costs, min_max_policy, simulate, summarise, tune_static,
)
from .training import load_model, train

SCENARIOS = ('holdout', 'stressed')
REFERENCE = 's_s'
EVALUATION_SEED = 20_000
# Between the seeds of two products: otherwise those of one vendor would all be lucky together.
PRODUCT_SEEDS = 10_000
# What changes when the stock is empty and nothing is on order.
STOCK_VALUES = STATE.index('cover') + 1
# Student's factor of a 95% interval, by number of values.
T95 = {2: 12.71, 3: 4.30, 4: 3.18, 5: 2.78, 6: 2.57, 7: 2.45, 8: 2.36, 9: 2.31, 10: 2.26}


class _Watched:
    """A policy of an agent, that counts the days when it would order nothing even with an empty
    stock: see `orders_when_empty`. In Odoo, its decision is then replaced by the Min-Max."""

    def __init__(self, model):
        self.model = model
        self.decide = agent_policy(model)
        self.days = self.blind = 0

    def __call__(self, envs, observations):
        empty = np.stack(observations)
        empty[:, :STOCK_VALUES] = 0
        actions, _state = self.model.predict(empty, deterministic=True)
        self.days += len(envs)
        self.blind += int((actions == 0).sum())
        return self.decide(envs, observations)


def _average(summaries):
    return {name: fmean(summary[name] for summary in summaries) for name in summaries[0]}


def _get_interval(values):
    """Half-width of the 95% interval of the average of a few values."""
    return T95.get(len(values), 1.96) * stdev(values) / len(values) ** 0.5


def evaluate_policies(job, models, report=lambda progress: None):
    """
    :param job: `dataset`, as it was learnt; `evaluation`, the same with the periods to play;
        `agents`, by algorithm, the `settings` of the trainings; `q_learning`, the levels learnt
        with each seed; `seeds`, `runs` and `tuning_runs`
    :param models: by algorithm, the weights of the agent in use: it is the first seed
    :return: a list of results, one per scenario and policy
    """
    dataset, evaluation = job['dataset'], job['evaluation']
    runs, scenarios = job['runs'], job.get('scenarios', SCENARIOS)
    trainings = len(job['agents']) * (len(job['seeds']) - 1)
    steps, done = trainings + 1, 0
    minimum = dataset['min_quantity']
    first_run = EVALUATION_SEED + PRODUCT_SEEDS * dataset['product']['id']

    # Name of the policy: one `(policy, levels)` per seed. The held-out months are not read yet.
    policies = {}
    for kind, make in STATIC_POLICIES.items():
        low, size = tune_static(dataset, kind, job['tuning_runs'])
        policies[kind] = [(make(low, size, minimum), [low, size if kind == 's_q' else low + size])]
        report(0.5 * len(policies) / steps)
    done = 1
    policies['formula'] = [(min_max_policy(*dataset['baselines']['formula'], minimum), dataset['baselines']['formula'])]
    policies['q_learning'] = [(min_max_policy(*levels, minimum), levels) for levels in job['q_learning']]
    for algorithm, saved in job['agents'].items():
        # The settings saved with an agent also tell how its own training went.
        settings = {name: value for name, value in saved.items() if name not in ('seed', 'best_step')}
        agents = [load_model(models[algorithm], algorithm, dataset, {'net_arch': settings['net_arch']})]
        for seed in job['seeds'][1:]:
            model, _history = train(
                algorithm, dataset, settings, seed,
                lambda progress, _curve, done=done: report((done + progress) / steps))
            agents.append(model)
            done += 1
        policies[algorithm] = [(_Watched(model), None) for model in agents]

    lines = []
    for scenario in scenarios:
        costs, results = {}, {}
        for name, variants in policies.items():
            played = []
            for policy, _levels in variants:
                if isinstance(policy, _Watched):
                    policy.days = policy.blind = 0
                played.append(simulate(evaluation, policy, scenario, runs, first_run))
            costs[name] = [get_daily_costs(*result) for result in played]
            results[name] = _average([summarise(*result) for result in played])
        reference = costs[REFERENCE][0]
        for name, variants in policies.items():
            seeds = [float(values.mean()) for values in costs[name]]
            # Run by run, since they share their delays.
            gaps = [values - reference for values in costs[name]]
            # The luck of the delays, then that of the trainings.
            interval = 1.96 * fmean(float(gap.std(ddof=1)) for gap in gaps) / runs ** 0.5 if runs > 1 else 0.0
            if len(seeds) > 1:
                interval = (interval ** 2 + _get_interval([float(gap.mean()) for gap in gaps]) ** 2) ** 0.5
            lines.append({
                'scenario': scenario,
                'policy': name,
                **results[name],
                'seed_costs': seeds,
                'seed_deviation': stdev(seeds) if len(seeds) > 1 else 0.0,
                'gap': fmean(float(gap.mean()) for gap in gaps),
                'gap_interval': interval,
                'wins': sum(float(gap.mean()) < 0 for gap in gaps),
                'levels': variants[0][1],
                'blind': fmean(policy.blind / policy.days for policy, _levels in variants)
                if isinstance(variants[0][0], _Watched) else 0.0,
            })
    return lines
