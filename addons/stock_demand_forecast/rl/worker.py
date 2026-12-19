"""The process that Odoo starts to train an agent or to ask for decisions.

    python3 -m rl.worker train DIRECTORY
    python3 -m rl.worker decide DIRECTORY
    python3 -m rl.worker evaluate DIRECTORY
    python3 -m rl.worker compare DIRECTORY
    python3 -m rl.worker estimate DIRECTORY

It reads `job.json` in the directory, and writes there:

* `progress.json`, as the training or the evaluation goes: `{progress, curve}`;
* `model.pt`, the weights of the agent, after a training;
* `result.json` at the end, even after an error: `{error}`, or the results.

It knows neither Odoo nor the database: a training holds no transaction, and it can neither slow
down nor take down the server.
"""
import json
import os
import sys
import time
import traceback
from pathlib import Path


def write_json(path, value):
    """Never leaves a half-written file to the reader."""
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value), encoding='utf-8')
    os.replace(temporary, path)


def train(directory, job):
    from .policies import agent_policy, evaluate, min_max_policy, tune_min_max
    from .training import dump_model, train

    started = time.monotonic()
    dataset = job['dataset']

    def report(progress, curve):
        # The comparison below takes the last hundredths.
        write_json(directory / 'progress.json', {'progress': round(progress * 0.97, 3), 'curve': curve})

    model, history = train(job['algorithm'], dataset, job['settings'], job['seed'], report)
    (directory / 'model.pt').write_bytes(dump_model(model))

    policies = {'agent': agent_policy(model)}
    levels = {**dataset['baselines']}
    if job.get('tune', True):
        levels['tuned'] = tune_min_max(dataset)
    policies.update({
        name: min_max_policy(low, high, dataset['min_quantity']) for name, (low, high) in levels.items()})
    runs = job.get('comparison_runs', 100)
    results = {name: evaluate(dataset, policy, runs=runs) for name, policy in policies.items()}
    for name, values in levels.items():
        results[name]['levels'] = values
    return {**history, 'results': results, 'duration': time.monotonic() - started}


def decide(directory, jobs):
    from .environment import ReplenishmentEnv
    from .policies import orders_when_empty
    from .training import load_model

    decisions = []
    for job in jobs:
        dataset = job['dataset']
        try:
            model = load_model((directory / job['model']).read_bytes(), job['algorithm'], dataset, job['settings'])
            env = ReplenishmentEnv(dataset)
            action, _state = model.predict(env.observe(job['state']), deterministic=True)
            decisions.append({
                'action': int(action),
                'quantity': dataset['quantities'][int(action)],
                'reliable': orders_when_empty(model, env, job['state']),
            })
        except Exception as error:  # noqa: BLE001 - one faulty agent must not block the others
            traceback.print_exc()
            decisions.append({'error': f"{type(error).__name__}: {error}"})
    return {'decisions': decisions}


def evaluate(directory, job):
    import torch

    from .evaluation import evaluate_policies

    started = time.monotonic()
    torch.set_num_threads(1)
    lines = evaluate_policies(
        job, {algorithm: (directory / f'{algorithm}.pt').read_bytes() for algorithm in job['agents']},
        lambda progress: write_json(directory / 'progress.json', {'progress': round(progress * 0.97, 3)}))
    return {'lines': lines, 'duration': time.monotonic() - started}


def compare(directory, job):
    from .comparison import compare_schedules

    started = time.monotonic()
    result = compare_schedules(
        job, lambda progress: write_json(directory / 'progress.json', {'progress': round(progress * 0.97, 3)}))
    return {**result, 'duration': time.monotonic() - started}


def estimate(directory, job):
    """Play every method of some products. For a product, they all meet the same demand and delays:
    same dataset, same seed."""
    from datetime import date
    from statistics import fmean

    from .policies import evaluate, min_max_policy, supervised_agent_policy

    started = time.monotonic()

    def play(dataset, method):
        minimum = dataset['min_quantity']
        if 'model' in method:
            # Only here: they take seconds to load, and most products have no agent.
            import torch
            from tools.replenishment_dataset import get_outlook

            from .training import load_model

            torch.set_num_threads(1)
            first, _end = dataset['estimate']
            dataset['forecast'] = get_outlook(
                dataset['demand'], date.fromisoformat(dataset['start']), fmean(dataset['lead_times']['training']),
                first_day=first)
            model = load_model(
                (directory / method['model']).read_bytes(), method['algorithm'], dataset, method['settings'])
            policy = supervised_agent_policy(model, method['levels'], minimum)
        else:
            policy = min_max_policy(*method['levels'], minimum)
        return evaluate(
            dataset, policy, 'estimate', job['runs'], replay=False, observe='model' in method)

    products = []
    for index, product in enumerate(job['products']):
        results = []
        for method in product['methods']:
            if 'reason' in method:
                results.append({})
                continue
            try:
                results.append(play(product['dataset'], method))
            except Exception as error:  # noqa: BLE001 - the other methods have nothing to do with it
                traceback.print_exc()
                results.append({'error': f"{type(error).__name__}: {error}"})
        products.append(results)
        write_json(directory / 'progress.json', {'progress': round((index + 1) / len(job['products']), 3)})
    return {'products': products, 'duration': time.monotonic() - started}


def main(command, directory):
    try:
        os.nice(10)  # the users of Odoo come first
    except (AttributeError, OSError):
        pass
    directory = Path(directory)
    try:
        job = json.loads((directory / 'job.json').read_text(encoding='utf-8'))
        commands = {'train': train, 'decide': decide, 'evaluate': evaluate, 'compare': compare, 'estimate': estimate}
        result = commands[command](directory, job)
    except BaseException as error:
        traceback.print_exc()
        write_json(directory / 'result.json', {'error': f"{type(error).__name__}: {error}"})
        raise
    write_json(directory / 'result.json', result)


if __name__ == '__main__':
    main(*sys.argv[1:])
