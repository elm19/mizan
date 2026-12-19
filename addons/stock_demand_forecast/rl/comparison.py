"""The methods of Odoo, recalculated every month, on the months of the first evaluation.

See "Protocol of the additional comparison" in `docs/PROGRESS.md`. The agents are not played again:
the gaps to the same reference, on the same simulations, can be compared with theirs.
"""
from .evaluation import EVALUATION_SEED, PRODUCT_SEEDS, REFERENCE
from .policies import (
    get_daily_costs, min_max_policy, scheduled_min_max_policy, simulate, summarise, tune_static,
)


def compare_schedules(job, report=lambda progress: None):
    """
    :param job: `evaluation`, the dataset with the periods to play; `reference`, the levels of the
        Min-Max tuned once; `schedules`, by policy, a list of `[first day, [min, max]]`;
        `tunings`, a list of `{day, dataset}` to tune the Min-Max again; `scenarios`, `runs` and
        `tuning_runs`
    :return: the results of each policy in each scenario, and the schedules
    """
    evaluation, runs = job['evaluation'], job['runs']
    minimum = evaluation['min_quantity']
    first_run = EVALUATION_SEED + PRODUCT_SEEDS * evaluation['product']['id']

    tuned = []
    for index, tuning in enumerate(job['tunings']):
        low, size = tune_static(tuning['dataset'], 's_s', job['tuning_runs'], observe=False)
        tuned.append([tuning['day'], [low, low + size]])
        report(0.9 * (index + 1) / len(job['tunings']))
    schedules = {**job['schedules'], 's_s_monthly': tuned}

    policies = {REFERENCE: min_max_policy(*job['reference'], minimum)}
    policies.update({name: scheduled_min_max_policy(schedule, minimum) for name, schedule in schedules.items()})
    lines = []
    for scenario in job['scenarios']:
        played = {
            name: simulate(evaluation, policy, scenario, runs, first_run, observe=False)
            for name, policy in policies.items()}
        reference = get_daily_costs(*played[REFERENCE])
        for name, result in played.items():
            costs = get_daily_costs(*result)
            # Run by run, since they share their delays.
            gap = costs - reference
            lines.append({
                'scenario': scenario,
                'policy': name,
                **summarise(*result),
                'seed_costs': [float(costs.mean())],
                'seed_deviation': 0.0,
                'gap': float(gap.mean()),
                'gap_interval': 1.96 * float(gap.std(ddof=1)) / runs ** 0.5 if runs > 1 else 0.0,
                'wins': int(gap.mean() < 0),
                'blind': 0.0,
            })
    return {'lines': lines, 'schedules': schedules}
