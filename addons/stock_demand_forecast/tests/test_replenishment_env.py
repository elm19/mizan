import copy
import json
import math
import random
import unittest
import warnings
from datetime import date, timedelta
from unittest.mock import patch

from odoo.tests import BaseCase, tagged

from odoo.addons.stock_demand_forecast.tools import replenishment_dataset as datasets

try:
    from gymnasium.utils.env_checker import check_env
    from odoo.addons.stock_demand_forecast.rl import environment, evaluation, policies, training
except ImportError:
    environment = None
needs_libraries = unittest.skipUnless(environment, "needs the libraries of requirements.txt")

START = date(2024, 1, 1)
HISTORY = 900
HOLDOUT_START = START + timedelta(days=720)


def make_data(demand=None, delays=None, **values):
    """The result of `_get_replenishment_data`, for a product followed during `HISTORY` days."""
    rng = random.Random(3)
    demand = demand or [float(rng.randint(5, 15)) for _day in range(HISTORY)]
    delays = delays or [4, 9, 6, 5, 12, 7, 6, 8, 5, 10, 6, 7, 9, 5, 6]
    return {
        'date': (START + timedelta(days=len(demand))).isoformat(),
        'product': {'id': 1, 'code': 'SCREW', 'name': 'Screw', 'uom': 'Units'},
        'currency': 'USD',
        'on_hand': 60.0,
        'incoming': [],
        'demand': {'start': START.isoformat(), 'quantities': demand, 'sources': []},
        'vendor': {'id': 1, 'name': 'Vendor', 'price': 2.0, 'min_quantity': 40.0},
        'lead_time': {
            'configured_days': 5,
            'observed_days': delays,
            'observed_on': [(START + timedelta(days=30 + 55 * i)).isoformat() for i in range(len(delays))],
        },
        'costs': {'holding_per_unit_day': 0.02, 'stockout_per_unit': 5.0, 'per_order': 20.0},
        **values,
    }


def make_simple_dataset(days=400):
    """10 units a day, received after 3 days, with costs that are easy to add up."""
    return {
        'start': START.isoformat(),
        'training': [30, 300],
        'validation': [300, days],
        'demand': [10.0] * days,
        'forecast': [10.0] * (days + 1),
        'daily_demand': 10.0,
        'lead_times': {'training': [3] * 5, 'validation': [3] * 5},
        'quantities': [0, 50, 100],
        'min_quantity': 50.0,
        'costs': {'holding_per_unit_day': 0.1, 'stockout_per_unit': 5.0, 'per_order': 20.0},
    }


@tagged('post_install', '-at_install')
class TestReplenishmentDataset(BaseCase):

    def test_held_out_months_change_nothing(self):
        """The strongest check of the leaks: whatever happened in these months, the dataset is the same."""
        data = make_data()
        dataset = datasets.build_dataset(data, HOLDOUT_START)
        self.assertEqual(json.loads(json.dumps(dataset)), dataset)
        self.assertEqual(len(dataset['demand']), 720)

        other = copy.deepcopy(data)
        other['demand']['quantities'][720:] = [1e6] * (HISTORY - 720)
        late = [
            index for index, day in enumerate(other['lead_time']['observed_on'])
            if date.fromisoformat(day) >= HOLDOUT_START]
        self.assertTrue(late)
        for index in late:
            other['lead_time']['observed_days'][index] = 300
        self.assertEqual(datasets.build_dataset(other, HOLDOUT_START), dataset)

    def test_validation_period_is_not_learnt(self):
        data = make_data()
        dataset = datasets.build_dataset(data, HOLDOUT_START)
        first, end = dataset['validation']
        self.assertEqual((first, end), (720 - datasets.VALIDATION_DAYS, 720))
        other = copy.deepcopy(data)
        other['demand']['quantities'][first:] = [1e6] * (HISTORY - first)
        other = datasets.build_dataset(other, HOLDOUT_START)
        for name in ('daily_demand', 'quantities', 'baselines', 'training'):
            self.assertEqual(other[name], dataset[name], name)
        # The forecast of a day, the first of the validation included, only knows the days before.
        self.assertEqual(other['forecast'][:first + 1], dataset['forecast'][:first + 1])
        self.assertNotEqual(other['forecast'], dataset['forecast'])
        split = START + timedelta(days=first)
        known = [day for day in data['lead_time']['observed_on'] if date.fromisoformat(day) < split]
        self.assertEqual(dataset['lead_times']['training'], data['lead_time']['observed_days'][:len(known)])
        self.assertLess(len(known), len(dataset['lead_times']['validation']))

    def test_holdout_comes_back_for_the_evaluation_only(self):
        data = make_data()
        dataset = datasets.build_dataset(data, HOLDOUT_START)
        evaluated = datasets.add_holdout(dataset, data)
        self.assertEqual(evaluated['holdout'], [720, HISTORY])
        self.assertEqual(evaluated['demand'], data['demand']['quantities'])
        # Everything that was learnt stays as it was, the forecasts of the past days included.
        for name in set(dataset) - {'demand', 'forecast', 'lead_times'}:
            self.assertEqual(evaluated[name], dataset[name], name)
        self.assertEqual(evaluated['forecast'][:721], dataset['forecast'])
        self.assertEqual(len(evaluated['forecast']), HISTORY + 1)
        for period in ('training', 'validation'):
            self.assertEqual(evaluated['lead_times'][period], dataset['lead_times'][period])
        # The forecast of a held-out day does not know this day nor the next ones.
        other = copy.deepcopy(data)
        other['demand']['quantities'][800:] = [500.0] * (HISTORY - 800)
        self.assertEqual(datasets.add_holdout(dataset, other)['forecast'][:801], evaluated['forecast'][:801])

        # Too few receipts in these months: the others are used as well.
        self.assertEqual(evaluated['lead_times']['holdout'], data['lead_time']['observed_days'])
        data['lead_time']['observed_on'] = [
            (HOLDOUT_START + timedelta(days=i - 9)).isoformat() for i in range(15)]
        self.assertEqual(
            datasets.add_holdout(dataset, data)['lead_times']['holdout'], data['lead_time']['observed_days'][9:])

        # The history moves on with the days: what matters is that it tells the same.
        quantities = data['demand']['quantities']
        data['demand']['start'] = (START + timedelta(days=100)).isoformat()
        data['demand']['quantities'] = quantities[100:] + [0.0] * 5
        self.assertEqual(datasets.add_holdout(dataset, data)['demand'], quantities)
        data['demand']['quantities'][10] += 1
        with self.assertRaisesRegex(datasets.NotEnoughData, 'train it again'):
            datasets.add_holdout(dataset, data)
        data['demand']['quantities'] = quantities[100:725]
        with self.assertRaisesRegex(datasets.NotEnoughData, '5 days of demand'):
            datasets.add_holdout(dataset, data)

    def test_stressed_delays(self):
        stressed = datasets.stress_delays([6, 8, 7, 12, 7])
        self.assertEqual(stressed[:5], [4, 8, 6, 16, 6])
        self.assertEqual(len(stressed), 50)
        self.assertEqual(stressed[-5:], [12, 16, 14, 24, 14])  # one in ten takes 8 days more
        self.assertGreater(min(datasets.stress_delays([1, 1, 1, 30])), 0)

    def test_holdout_start(self):
        self.assertEqual(datasets.get_holdout_start(date(2026, 12, 17)), date(2026, 6, 18))

    def test_order_quantities(self):
        costs = {'holding_per_unit_day': 0.1, 'stockout_per_unit': 5, 'per_order': 20}
        # Economic order quantity: sqrt(2 x 20 x 10 / 0.1) = 63.2
        self.assertEqual(datasets.get_order_quantities(10, costs, 0), [0, 16, 32, 48, 64, 80, 95, 127])
        self.assertEqual(datasets.get_order_quantities(10, costs, 50), [0, 50, 64, 80, 95, 127])
        self.assertEqual(datasets.get_order_quantities(10, costs, 500), [0, 500])
        # Neither free orders nor a free storage break anything.
        self.assertEqual(datasets.get_order_quantities(10, {**costs, 'per_order': 0}, 0)[-1], 20)
        self.assertEqual(datasets.get_order_quantities(10, {**costs, 'holding_per_unit_day': 0}, 0)[-1], 3600)

    def test_not_enough_data(self):
        recent = make_data()
        recent['demand']['start'] = (HOLDOUT_START - timedelta(days=300)).isoformat()
        for message, data in {
            'no vendor': make_data(vendor=None),
            'no demand': make_data(demand=[0.0] * HISTORY),
            '300 days of demand': recent,
        }.items():
            with self.subTest(message), self.assertRaisesRegex(datasets.NotEnoughData, message):
                datasets.build_dataset(data, HOLDOUT_START)

    def test_few_receipts(self):
        dataset = datasets.build_dataset(make_data(delays=[9, 9, 9]), HOLDOUT_START)
        self.assertEqual(dataset['lead_times'], {'training': [5], 'validation': [5]})

    def test_current_state(self):
        data = make_data()
        dataset = datasets.build_dataset(data, HOLDOUT_START)
        today = date.fromisoformat(data['date'])
        data['incoming'] = [
            {'date': today.isoformat(), 'quantity': 40.0, 'ordered_on': (today - timedelta(days=2)).isoformat()},
            {'date': (today - timedelta(days=3)).isoformat(), 'quantity': 50.0, 'ordered_on': None},
        ]
        state = datasets.get_current_state(data, dataset)
        self.assertEqual((state['stock'], state['date']), (60, data['date']))
        self.assertEqual(state['lead_mean'], 7)
        # Ordered 2 days ago from a vendor that takes 7 days; and an order that is 3 days late.
        self.assertEqual(state['incoming'], [[5, 40.0], [-3, 50.0]])
        self.assertEqual(state['recent_demand'], data['demand']['quantities'][-28:])
        self.assertAlmostEqual(state['forecast'], 10, delta=2)
        # The days without any sale since the last one count.
        data['date'] = (today + timedelta(days=2)).isoformat()
        self.assertEqual(datasets.get_current_state(data, dataset)['recent_demand'][-3:], [
            data['demand']['quantities'][-1], 0, 0])


@needs_libraries
@tagged('post_install', '-at_install')
class TestReplenishmentEnv(BaseCase):

    def test_gymnasium_compliance(self):
        dataset = datasets.build_dataset(make_data(), HOLDOUT_START)
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            check_env(environment.ReplenishmentEnv(dataset, episode_days=60), skip_render_check=True)
            check_env(environment.ReplenishmentEnv(dataset, 'validation'), skip_render_check=True)

    def test_costs_by_hand(self):
        env = environment.ReplenishmentEnv(make_simple_dataset(), replay=True)
        env.reset(seed=0, options={'stock': 25})
        # action, received, missing, stock at the end of the day, storage + stockout + order
        days = [
            (1, 0, 0, 15, 1.5 + 0 + 20),    # orders 50, received 3 days later
            (0, 0, 0, 5, 0.5),
            (0, 0, 5, 0, 0 + 5 * 5),        # 5 in stock for a demand of 10
            (0, 50, 0, 40, 4.0),            # the missing units are lost: 50 - 10
            (2, 0, 0, 30, 3.0 + 20),
        ]
        total = 0
        for action, received, missing, stock, cost in days:
            _observation, reward, terminated, truncated, info = env.step(action)
            self.assertEqual((info['received'], info['missing'], info['stock']), (received, missing, stock))
            self.assertAlmostEqual(info['cost'], cost)
            self.assertAlmostEqual(reward, -cost)
            self.assertFalse(terminated or truncated)
            total += reward
        self.assertAlmostEqual(total, -74)  # 21.5 + 0.5 + 25 + 4 + 23

    def test_late_orders_and_orders_that_overtake(self):
        env = environment.ReplenishmentEnv(make_simple_dataset(), replay=True)
        env.reset(seed=0, options={'stock': 100})
        env.order_delays[:2] = [5, 1]
        steps = [env.advance(quantity) for quantity in (50, 100, 0, 0, 0, 0)]
        self.assertEqual([info['received'] for *_others, info in steps], [0, 0, 100, 0, 0, 50])
        self.assertEqual([info['stock'] for *_others, info in steps], [90, 80, 170, 160, 150, 190])
        # The first one was expected on day 3: it is late on the mornings of days 4 and 5. A stock
        # of 30, the demand of an average delay, counts for 1.
        overdue = [float(step[0][environment.STATE.index('overdue')]) for step in steps]
        self.assertEqual([round(value * 30) for value in overdue], [0, 0, 0, 50, 50, 0])

    def test_same_day_delivery(self):
        env = environment.ReplenishmentEnv(make_simple_dataset(), replay=True)
        env.reset(seed=0, options={'stock': 0})
        env.order_delays[0] = 0
        info = env.advance(50)[-1]
        self.assertEqual((info['missing'], info['stock']), (0, 40))

    def test_seed(self):
        dataset = datasets.build_dataset(make_data(), HOLDOUT_START)

        def play(seed):
            env = environment.ReplenishmentEnv(dataset, episode_days=90)
            history = [env.reset(seed=seed)[0].tolist()]
            for day in range(90):
                observation, reward, *_others = env.step(int(day % 10 == 0))
                history.append([*observation.tolist(), reward])
            return history

        self.assertEqual(play(5), play(5))
        self.assertNotEqual(play(5), play(6))

    def test_training_stays_in_its_period(self):
        dataset = datasets.build_dataset(make_data(), HOLDOUT_START)
        first, end = dataset['training']
        dataset['demand'] = [
            quantity if first <= day < end else 1e6 for day, quantity in enumerate(dataset['demand'])]
        env = environment.ReplenishmentEnv(dataset, episode_days=90)
        known = set(dataset['lead_times']['training'])
        starts = set()
        for seed in range(200):
            env.reset(seed=seed)
            starts.add(env.day)
            self.assertLess(max(env.demands), 1e6)
            self.assertLessEqual(env.last_day, end)
            self.assertLessEqual(set(env.order_delays), known)
        self.assertGreater(len(starts), 100)

    def test_observation(self):
        env = environment.ReplenishmentEnv(make_simple_dataset(), replay=True)
        state = {
            'date': '2024-01-03',  # a Wednesday
            'stock': 60, 'incoming': [(-1, 30), (0, 15), (5, 30), (30, 60)],
            'recent_demand': [5.0] * 21 + [15.0] * 7, 'forecast': 20.0, 'lead_mean': 3, 'lead_deviation': 1.5,
        }
        values = dict(zip(environment.STATE, env.observe(state).tolist(), strict=True))
        for name, value in {
            'stock': 2, 'overdue': 1, 'arriving_within_3_days': 0.5, 'arriving_within_7_days': 1,
            'arriving_within_14_days': 0, 'arriving_within_21_days': 0, 'arriving_later': 2, 'position': 6.5,
            'cover': 195 / (20 * 3), 'demand_7_days': 1.5, 'demand_28_days': 0.75, 'forecast': 2,
            'demand_variability': math.sqrt(0.75 * 0.25), 'lead_time_mean': 0.1, 'lead_time_deviation': 0.05,
            'weekday_sin': math.sin(2 * math.pi * 2 / 7),
        }.items():
            self.assertAlmostEqual(values[name], value, places=5, msg=name)
        state.update(stock=1e9, forecast=0)
        self.assertTrue(env.observation_space.contains(env.observe(state)))

    def test_agent_that_lets_the_product_run_out(self):
        env = environment.ReplenishmentEnv(make_simple_dataset())
        state = {
            'date': '2024-01-03', 'stock': 60, 'incoming': [(2, 50)], 'recent_demand': [10.0] * 28,
            'forecast': 10.0, 'lead_mean': 3, 'lead_deviation': 0}

        class Agent:
            """Orders below a position, in units of the demand of the delay."""
            def __init__(self, limit):
                self.limit = limit

            def predict(self, observation, deterministic):
                return int(observation[environment.STATE.index('position')] < self.limit), None

        self.assertTrue(policies.orders_when_empty(Agent(1), env, state))
        self.assertFalse(policies.orders_when_empty(Agent(0), env, state))
        self.assertTrue(policies.orders_when_empty(Agent(0), env, {**state, 'forecast': 0.0}))

    def test_min_max_evaluation(self):
        """10 a day, 3 days of delay: ordering 50 every 5 days is never short."""
        dataset = make_simple_dataset()
        result = policies.evaluate(dataset, policies.min_max_policy(30, 80), runs=3)
        self.assertEqual((result['served'], result['stockout'], result['days'], result['error']), (1, 0, 100, 0))
        self.assertAlmostEqual(result['ordering'], 20 / 5, delta=0.3)
        # Once settled: 40, 30, 20, 10 and 0 at the end of the days.
        self.assertAlmostEqual(result['holding'], 2, delta=0.3)
        self.assertAlmostEqual(result['cost'], result['holding'] + result['ordering'])
        low = policies.evaluate(dataset, policies.min_max_policy(10, 60), runs=3)
        self.assertLess(low['served'], 1)

        levels = policies.tune_min_max(dataset, runs=2, episode_days=60)
        found, usual = (
            policies.evaluate(
                dataset, policies.min_max_policy(*pair, 50), 'training', 2, 5000, episode_days=60)['cost']
            for pair in (levels, (30, 80)))
        self.assertLessEqual(found, usual * 1.02)

    def test_fixed_quantity(self):
        """(s, Q): always 50, whatever is missing below the level."""
        env = environment.ReplenishmentEnv(make_simple_dataset(), replay=True)
        env.reset(seed=0, options={'stock': 45})
        policy = policies.fixed_quantity_policy(30, 50)
        ordered, positions = [], []
        for _day in range(7):
            positions.append(env.position)
            quantity, = policy([env], None)
            ordered.append(quantity)
            env.advance(quantity)
        self.assertEqual(positions, [45, 35, 25, 65, 55, 50, 40])  # 5 units are missing on day 5
        self.assertEqual(ordered, [0, 0, 50, 0, 0, 0, 0])

    def test_static_policies_are_tuned_alike(self):
        dataset = datasets.build_dataset(make_data(), HOLDOUT_START)

        def cost(policy):
            return policies.evaluate(dataset, policy, 'training', 4, 5000, episode_days=60)['cost']

        minimum = dataset['min_quantity']
        usual = cost(policies.min_max_policy(*dataset['baselines']['formula'], minimum))
        for kind, make in policies.STATIC_POLICIES.items():
            low, size = policies.tune_static(dataset, kind, runs=4, episode_days=60)
            self.assertGreaterEqual(size, minimum)
            self.assertLessEqual(cost(make(low, size, minimum)), usual, kind)

    def test_evaluation(self):
        """Every policy meets the same days, and the trainings never see the held-out ones."""
        data = make_data()
        dataset = datasets.build_dataset(data, HOLDOUT_START)
        settings = {
            'total_steps': 128, 'n_steps': 64, 'batch_size': 64, 'n_epochs': 1, 'episode_days': 30,
            'evaluations': 1, 'evaluation_runs': 1, 'net_arch': [8], 'seed': 0, 'best_step': 1}
        seen = []

        def train(algorithm, learnt, *args):
            seen.append(learnt)
            return training.train(algorithm, learnt, *args)

        weights = training.dump_model(training.make_model('ppo', dataset, {'net_arch': [8]}))
        progress = []
        with patch.object(evaluation, 'train', train):
            lines = evaluation.evaluate_policies({
                'dataset': dataset, 'evaluation': datasets.add_holdout(dataset, data), 'agents': {'ppo': settings},
                'q_learning': [[70, 150], [80, 150]], 'seeds': [0, 1], 'runs': 4, 'tuning_runs': 1,
            }, {'ppo': weights}, progress.append)
        self.assertTrue(progress and progress == sorted(progress))
        self.assertEqual(seen, [dataset])
        self.assertNotIn('holdout', seen[0])
        self.assertEqual(
            [(line['scenario'], line['policy']) for line in lines],
            [(scenario, policy) for scenario in ('holdout', 'stressed')
             for policy in ('s_q', 's_s', 'formula', 'q_learning', 'ppo')])
        for line in lines:
            self.assertAlmostEqual(line['cost'], line['holding'] + line['stockout'] + line['ordering'])
            self.assertEqual((line['days'], line['runs']), (180, 4))
            self.assertEqual(len(line['seed_costs']), 2 if line['policy'] in ('ppo', 'q_learning') else 1)
        reference = lines[1]
        self.assertEqual((reference['gap'], reference['gap_interval'], reference['wins']), (0, 0, 0))
        self.assertAlmostEqual(lines[2]['gap'], lines[2]['cost'] - reference['cost'])
