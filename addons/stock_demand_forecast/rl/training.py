"""Training of the DQN and PPO agents with Stable-Baselines3."""
import copy
import io
import math

import gymnasium
import torch
from stable_baselines3 import DQN, PPO
from stable_baselines3.common.callbacks import BaseCallback
from stable_baselines3.common.vec_env import DummyVecEnv

from .environment import ReplenishmentEnv
from .policies import agent_policy, evaluate

ALGORITHMS = {'dqn': DQN, 'ppo': PPO}
# Settings that are not those of the algorithm.
COMMON = (
    'total_steps', 'episode_days', 'env_count', 'evaluations', 'evaluation_runs', 'net_arch', 'order_rate',
    'final_rate', 'usual_reward')


def get_reward_scale(dataset, usual_reward):
    """Bring the costs of any product to the same size: `usual_reward` is the reward of a day at
    the lowest cost that the economic order quantity allows, without any stockout.

    Scaling the rewards by a constant does not change which policy is the best, but a stockout
    costs a hundred usual days. With big numbers, PPO would spend its limited steps on the critic
    alone, and the loss of DQN, linear for the big errors, would overlook the rare stockouts.
    """
    costs, demand = dataset['costs'], dataset['daily_demand']
    usual = math.sqrt(2 * costs['per_order'] * costs['holding_per_unit_day'] * demand)
    return usual_reward / (usual or max(costs['stockout_per_unit'] * demand / 100, 1e-6))


class _VecEnv(DummyVecEnv):
    def step_wait(self):
        """As the original, without the deep copy of the details of each day: they are not changed
        afterwards, and it took a third of the training."""
        for index, env in enumerate(self.envs):
            observation, reward, terminated, truncated, info = env.step(self.actions[index])
            self.buf_rews[index] = reward
            self.buf_dones[index] = terminated or truncated
            info['TimeLimit.truncated'] = truncated and not terminated
            if self.buf_dones[index]:
                info['terminal_observation'] = observation
                observation, self.reset_infos[index] = env.reset()
            self.buf_infos[index] = info
            self._save_obs(index, observation)
        return self._obs_from_buf(), self.buf_rews.copy(), self.buf_dones.copy(), self.buf_infos.copy()


class _PatientActions(gymnasium.spaces.Discrete):
    """The random actions of DQN: an order from time to time, rather than nearly every day."""

    def __init__(self, count, order_rate):
        super().__init__(count)
        self.order_rate = order_rate

    def sample(self, *args, **kwargs):
        if self.np_random.random() >= self.order_rate:
            return self.start
        return self.np_random.integers(1, self.n)


def get_order_rate(dataset):
    """Orders a day, when ordering the economic quantity each time."""
    economic = dataset['quantities'][len(dataset['quantities']) // 2]
    return min(dataset['daily_demand'] / economic, 0.5)


def make_model(algorithm, dataset, settings, seed=0):
    common = {
        'episode_days': 180, 'env_count': 1, 'net_arch': [64, 64], 'order_rate': 1.0, 'usual_reward': 0.01, **settings}
    scale = get_reward_scale(dataset, common['usual_reward'])
    env = _VecEnv([
        lambda: ReplenishmentEnv(dataset, 'training', common['episode_days'], reward_scale=scale)
        for _env in range(common['env_count'])])
    parameters = {name: value for name, value in settings.items() if name not in COMMON}
    if 'learning_rate' in settings:
        # Slower and slower, down to `final_rate` times the first rate: the last days refine.
        first, final = settings['learning_rate'], settings.get('final_rate', 1.0)
        parameters['learning_rate'] = lambda remaining: first * (final + (1 - final) * remaining)
    model = ALGORITHMS[algorithm](
        'MlpPolicy', env, seed=seed, device='cpu', policy_kwargs={'net_arch': common['net_arch']}, **parameters)
    # An agent that does not know anything yet would order nearly every day. Drowned in stock, it
    # would first learn to never order, and lose half of the training there. It starts with a
    # sensible number of random orders instead, and learns when and how much.
    rate = min(common['order_rate'] * get_order_rate(dataset), 0.5)
    if algorithm == 'ppo':
        with torch.no_grad():
            model.policy.action_net.bias[0] += math.log((1 / rate - 1) * (env.action_space.n - 1))
    else:
        model.action_space = _PatientActions(env.action_space.n, rate)
        model.action_space.seed(seed)
    return model


def dump_model(model):
    """The weights only: unlike the archives of Stable-Baselines3, reading them back cannot run code."""
    buffer = io.BytesIO()
    torch.save(model.policy.state_dict(), buffer)
    return buffer.getvalue()


def load_model(content, algorithm, dataset, settings):
    # Nothing is learnt with it: a small memory is enough.
    small = {'buffer_size': 1} if algorithm == 'dqn' else {}
    model = make_model(algorithm, dataset, {**settings, 'env_count': 1, **small})
    model.policy.load_state_dict(torch.load(io.BytesIO(content), weights_only=True))
    return model


class _Progress(BaseCallback):
    """Measures the agent from time to time, and remembers the best one.

    The best is chosen in the simulator of the training, on the same episodes each time. Choosing
    it on the validation period would keep the version that is lucky with one sequence of sales,
    and would leave nothing to compare the agent with the Min-Max fairly.
    """

    def __init__(self, dataset, settings, report):
        super().__init__()
        self.dataset = dataset
        self.runs = settings.get('evaluation_runs', 30)
        self.total = settings['total_steps']
        self.interval = max(self.total // settings.get('evaluations', 25), 1)
        self.report = report
        self.curve = []
        self.best = None
        self.next_evaluation = 0

    def measure(self):
        policy = agent_policy(self.model)
        simulated = evaluate(
            self.dataset, policy, 'training', self.runs, seed=3000, episode_days=self.model.env.envs[0].episode_days)
        validation = evaluate(self.dataset, policy, runs=max(self.runs // 3, 1), seed=3000)
        self.curve.append([self.num_timesteps, round(simulated['cost'], 4), round(validation['cost'], 4)])
        if self.best is None or simulated['cost'] < self.best[0]:
            self.best = simulated['cost'], self.num_timesteps, copy.deepcopy(self.model.policy.state_dict())
        self.next_evaluation = self.num_timesteps + self.interval
        self.report(min(self.num_timesteps / self.total, 1.0), self.curve)

    def _on_training_start(self):
        self.measure()

    def _on_step(self):
        # For PPO, the policy only changes between the rollouts.
        if isinstance(self.model, DQN) and self.num_timesteps >= self.next_evaluation:
            self.measure()
        return True

    def _on_rollout_start(self):
        if isinstance(self.model, PPO) and self.num_timesteps >= self.next_evaluation:
            self.measure()

    def _on_training_end(self):
        self.measure()


def train(algorithm, dataset, settings, seed=0, report=lambda progress, curve: None):
    """Train an agent, and keep the version that did best in the simulator.

    :param report: called as the training goes, with the share done and the learning curve
    :return: the model, and `{curve, best_step}`. The points of the curve are the days played, and
        the daily cost in the simulator and on the validation period.
    """
    torch.set_num_threads(1)  # faster than several, for networks of this size
    model = make_model(algorithm, dataset, settings, seed)
    progress = _Progress(dataset, settings, report)
    model.learn(settings['total_steps'], callback=progress)
    _cost, best_step, weights = progress.best
    model.policy.load_state_dict(weights)
    return model, {'curve': progress.curve, 'best_step': best_step}
