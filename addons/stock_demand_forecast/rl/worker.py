"""The process that Odoo starts to train an agent or to ask for decisions.

    python3 -m rl.worker train DIRECTORY
    python3 -m rl.worker decide DIRECTORY
    python3 -m rl.worker evaluate DIRECTORY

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


def main(command, directory):
    try:
        os.nice(10)  # the users of Odoo come first
    except (AttributeError, OSError):
        pass
    directory = Path(directory)
    try:
        job = json.loads((directory / 'job.json').read_text(encoding='utf-8'))
        result = {'train': train, 'decide': decide, 'evaluate': evaluate}[command](directory, job)
    except BaseException as error:
        traceback.print_exc()
        write_json(directory / 'result.json', {'error': f"{type(error).__name__}: {error}"})
        raise
    write_json(directory / 'result.json', result)


if __name__ == '__main__':
    main(*sys.argv[1:])
