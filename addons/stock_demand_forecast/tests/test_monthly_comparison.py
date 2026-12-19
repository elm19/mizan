"""The additional comparison: the methods recalculated every month, on the months of the agents."""
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import BaseCase, tagged
from odoo.tools import mute_logger

from odoo.addons.stock_demand_forecast.models.replenishment_monthly import get_recalculation_dates, recommend
from odoo.addons.stock_demand_forecast.tests.test_purchasing import PurchasingCommon
from odoo.addons.stock_demand_forecast.tests.test_replenishment_agent import LOGGER, AgentCommon
from odoo.addons.stock_demand_forecast.tests.test_replenishment_env import (
    make_simple_dataset, needs_libraries,
)
from odoo.addons.stock_demand_forecast.tests.test_replenishment_evaluation import make_line
from odoo.addons.stock_demand_forecast.tools import replenishment_dataset as datasets

try:
    from odoo.addons.stock_demand_forecast.rl import comparison, evaluation as evaluations, policies
except ImportError:
    comparison = evaluations = policies = None


@tagged('post_install', '-at_install')
class TestMonthlyRules(BaseCase):
    """The rules of the protocol. Nothing here reads the database."""

    def test_dates(self):
        self.assertEqual(get_recalculation_dates(date(2026, 6, 18), date(2026, 9, 1)), [
            date(2026, 6, 18), date(2026, 7, 1), date(2026, 8, 1)])
        self.assertEqual(get_recalculation_dates(date(2026, 12, 1), date(2027, 1, 2)), [
            date(2026, 12, 1), date(2027, 1, 1)])

    def test_recommend(self):
        self.assertEqual(recommend({}), (False, False))
        self.assertEqual(recommend({'s_s': (0.1, 0)}), (False, False), "A yardstick is not a method.")
        # Clearly cheaper.
        self.assertEqual(recommend({'history': (5, 0.1), 'ppo': (1, 0.1)}), ('ppo', 'ppo'))
        # The intervals overlap: 1.5 is not more than sqrt(1.2^2 + 1^2).
        self.assertEqual(recommend({'history': (11.5, 1.2), 'ppo': (10, 1)}), ('history', 'ppo'))
        # Certain, but less than 5%.
        self.assertEqual(recommend({'history': (10.4, 0), 'ppo': (10, 0)}), ('history', 'ppo'))
        self.assertEqual(recommend({'history': (10.6, 0), 'ppo': (10, 0)}), ('ppo', 'ppo'))
        # The first of those that are close enough, not only the first of all.
        costs = {'history': (20, 0), 'history_costs': (10.2, 0), 'forecast': (10.1, 0), 'dqn': (10, 0)}
        self.assertEqual(recommend(costs), ('history_costs', 'dqn'))
        # The two agents are as complex as each other.
        self.assertEqual(recommend({'history': (20, 0), 'dqn': (10.1, 0), 'ppo': (10, 0)}), ('ppo', 'ppo'))

    def test_tuning_only_knows_the_past(self):
        dataset = {**make_simple_dataset(), 'product': {'id': 1}, 'demand': [2.0] * 500}
        usual = datasets.build_tuning_dataset(dataset, 430, [3] * 5, 9)
        self.assertEqual((usual['training'], len(usual['demand'])), ([65, 430], 430))
        self.assertEqual(usual['lead_times']['training'], [3] * 5)
        other = {**dataset, 'demand': [2.0] * 430 + [900.0] * 70}
        self.assertEqual(datasets.build_tuning_dataset(other, 430, [3] * 5, 9), usual)
        # Too few receipts: the promise of the vendor.
        self.assertEqual(datasets.build_tuning_dataset(dataset, 430, [3] * 4, 9)['lead_times']['training'], [9])


@needs_libraries
@tagged('post_install', '-at_install')
class TestMonthlySimulator(BaseCase):

    def test_schedule(self):
        policy = policies.scheduled_min_max_policy([[10, [5, 8]], [20, [1, 4]]])
        calls = []
        with patch.object(policies, 'min_max_policy', lambda *levels: lambda envs, obs: calls.append(levels) or [0]):
            for day in (10, 19, 20, 35):
                policy([SimpleNamespace(day=day)], [None])
        self.assertEqual([levels[:2] for levels in calls], [(5, 8), (5, 8), (1, 4), (1, 4)])

    def test_compare(self):
        dataset = {**make_simple_dataset(), 'product': {'id': 1}}
        first, _end = dataset['validation']
        tuning = datasets.build_tuning_dataset(dataset, first, [3] * 5, 3)
        job = {
            'evaluation': dataset, 'runs': 4, 'tuning_runs': 1, 'scenarios': ['validation'], 'reference': [12, 30],
            'schedules': {'history': [[first, [12, 30]]], 'forecast': [[first, [0, 1]]]},
            'tunings': [{'day': first, 'dataset': tuning}],
        }
        result = comparison.compare_schedules(job)
        lines = {line['policy']: line for line in result['lines']}
        self.assertEqual(set(lines), {'s_s', 'history', 'forecast', 's_s_monthly'})
        # The same levels cost the same, to the cent: they meet the same days.
        self.assertEqual(lines['history']['cost'], lines['s_s']['cost'])
        self.assertEqual((lines['history']['gap'], lines['history']['gap_interval']), (0, 0))
        self.assertGreater(lines['forecast']['gap'], 0)
        # And what the first evaluation calls the Min-Max is the same policy on the same days.
        first_run = evaluations.EVALUATION_SEED + evaluations.PRODUCT_SEEDS * dataset['product']['id']
        usual = policies.summarise(*policies.simulate(
            dataset, policies.min_max_policy(12, 30, dataset['min_quantity']), 'validation', 4, first_run))
        self.assertAlmostEqual(lines['s_s']['cost'], usual['cost'], 9)
        self.assertEqual(result['schedules']['s_s_monthly'][0][0], first)


@tagged('post_install', '-at_install')
class TestMonthlyLevels(PurchasingCommon):
    """The levels that would have been calculated on a past day."""

    def _get_levels(self, on):
        evaluation = self.env['replenishment.evaluation'].create({
            'product_id': self.screw.id, 'warehouse_id': self.warehouse.id})
        levels = evaluation._get_monthly_levels([on], [0])
        return {policy: schedule[0][1] for policy, schedule in levels.items()}

    def test_no_look_ahead_and_nothing_written(self):
        self.company.planning_model_id = self.model
        buy = self.env.ref('purchase_stock.route_warehouse0_buy')
        buy.product_selectable = True
        self.screw.route_ids = [(4, buy.id)]
        on = self.today.replace(day=1) - timedelta(days=70)
        self._sell_monthly(self.screw, 20, lambda index: 5 + index % 4)
        self._buy(self.vendor, [10, 20, 12, 18, 15])  # 300 days ago: before `on`
        rule = self._create_rule(self.screw, planning_mode='history', planning_frequency='month')
        self._run(rule)
        before = rule.product_min_qty, rule.product_max_qty, rule.planning_explanation, rule.planning_updated_on
        forecasts = self.env['demand.forecast'].search_count([])

        levels = self._get_levels(on)
        self.assertEqual(set(levels), {'history', 'history_costs', 'forecast', 'forecast_costs'})
        self.assertNotEqual(levels['history'], levels['history_costs'])

        # Nothing was written.
        self.env.invalidate_all()
        self.assertEqual(
            (rule.product_min_qty, rule.product_max_qty, rule.planning_explanation, rule.planning_updated_on), before)
        self.assertEqual(self.env['demand.forecast'].search_count([]), forecasts)
        self.assertEqual(len(self.screw.with_context(active_test=False).orderpoint_ids), 1)

        # What happened from that day on was not known: a huge sale, and receipts that took 50 days.
        for days in (0, 1, 40):
            self._sell(self.screw, 5000, on + timedelta(days=days))
        for days in (0, 5, 9):
            self._receive(self._order(self.vendor, 10, on + timedelta(days=days - 50)), on + timedelta(days=days))
        self.env.invalidate_all()
        self.assertEqual(self._get_levels(on), levels)
        # A month later, it was.
        self.assertGreater(self._get_levels(on + timedelta(days=62))['history'][0], levels['history'][0])


@tagged('post_install', '-at_install')
class TestMonthlyComparison(AgentCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.startClassPatcher(patch.object(
            cls.registry['replenishment.agent'], '_check_libraries', lambda self: None))

    def _create_evaluation(self, lines, **values):
        evaluation = self.env['replenishment.evaluation'].create({
            'product_id': self.screw.id, 'warehouse_id': self.warehouse.id})
        evaluation.write({
            'state': 'done', 'runs': 10, 'seeds': 5, 'date_from': '2026-01-01', 'date_to': '2026-06-30',
            'line_ids': [(0, 0, line) for line in lines], **values})
        return evaluation

    def _make_monthly_line(self, policy, cost):
        return {**make_line('s_s', cost), 'policy': policy, 'gap': cost - 2, 'sequence': 10}

    def _create_both(self, costs, agent=2.5):
        original = self._create_evaluation([make_line('s_s', 2), make_line('ppo', agent), make_line('dqn', 9)])
        monthly = self._create_evaluation(
            [make_line('s_s', 2), *(self._make_monthly_line(*item) for item in costs.items())], original_id=original.id)
        return original, monthly

    def test_recommendation(self):
        _original, monthly = self._create_both({'history': 8, 'history_costs': 3, 'forecast': 9, 'forecast_costs': 2.9})
        self.assertEqual(monthly.recommended_policy, 'ppo')
        self.assertIn('clearly less than every simpler method', monthly.recommendation)
        self.assertIn('2.90', monthly.recommendation)

        monthly.line_ids.filtered(lambda line: line.policy == 'history_costs').cost = 2.55
        self.assertEqual(monthly.recommended_policy, 'history_costs')
        self.assertIn('the simplest is preferred', monthly.recommendation)
        self.assertEqual(self.screw.planning_recommended_policy, 'Sales History + Costs and Real Delays')

        # It is only a recommendation.
        rule = self._create_rule(self.screw, planning_mode='history')
        self.screw.invalidate_recordset()
        self.assertFalse(self.screw.planning_follows_recommendation)
        Overview = self.env['demand.overview'].with_user(self.user)
        self.assertIn('recommended', [point['key'] for point in Overview.get_data()['attention']])
        self.assertIn(self.screw, self.env['product.product'].search(
            Overview.get_action('attention_recommended')['domain']))
        self.assertEqual((rule.planning_mode, rule.planning_use_costs), ('history', False))
        rule.planning_use_costs = True
        self.screw.invalidate_recordset()
        self.assertTrue(self.screw.planning_follows_recommendation)
        self.assertNotIn('recommended', [point['key'] for point in Overview.get_data()['attention']])

        monthly.line_ids.filtered(lambda line: line.policy == 'history').cost = 2
        self.assertEqual(monthly.recommended_policy, 'history')
        self.assertIn('also the cheapest', monthly.recommendation)

    def test_screen(self):
        Evaluation = self.env['replenishment.evaluation'].with_user(self.user)
        original = self._create_evaluation([make_line('s_s', 2), make_line('ppo', 2.5)])
        self.assertEqual(Evaluation.get_comparison_data(monthly=True)['monthly_state'], 'none')
        usual = Evaluation.get_comparison_data()
        original.unlink()
        self._create_both({'history': 8, 'history_costs': 3})
        data = Evaluation.get_comparison_data(monthly=True)
        self.assertEqual([row['policy'] for row in data['rows']], ['history', 'history_costs', 'dqn', 'ppo', 's_s'])
        self.assertEqual(data['by_product'][0]['recommended'], 'Reinforcement Learning (PPO)')
        self.assertEqual(data['monthly_state'], 'done')
        # The first evaluation stays as it was, whatever was added.
        data = Evaluation.get_comparison_data()
        self.assertEqual([row for row in data['rows'] if row['policy'] != 'dqn'], usual['rows'])
        self.assertFalse(data['by_product'][0]['recommended'])

    def test_made_once(self):
        Evaluation = self.env['replenishment.evaluation']
        with self.assertRaisesRegex(UserError, 'Evaluate the agents first'):
            Evaluation.action_compare_monthly()
        original = self._create_evaluation([make_line('s_s', 2)])
        self.assertEqual(Evaluation.with_user(self.user).action_compare_monthly(), 1)
        monthly = Evaluation.search([('original_id', '=', original.id)])
        self.assertEqual(monthly.state, 'queued')
        self.assertEqual(Evaluation.action_compare_monthly(), 0)
        monthly.write({'state': 'done'})
        self.assertEqual(Evaluation.action_compare_monthly(), 0)
        self.assertEqual(Evaluation.search_count([('original_id', '=', original.id)]), 1)

    @needs_libraries
    def test_whole_path(self):
        agent = self._create_agent()
        agent.action_train()
        self._run_agents()
        self._wait(agent)
        self._run_agents()
        self.assertEqual(agent.state, 'trained', agent.error)
        played = datasets.add_holdout(agent.dataset, agent._get_replenishment_data())
        levels, runs = [20, 60], 2
        first_run = evaluations.EVALUATION_SEED + evaluations.PRODUCT_SEEDS * played['product']['id']
        policy = policies.min_max_policy(*levels, played['min_quantity'])
        costs = {
            scenario: policies.summarise(*policies.simulate(played, policy, scenario, runs, first_run))['cost']
            for scenario in ('holdout', 'stressed')}
        first, end = played['holdout']
        start = date.fromisoformat(played['start'])
        original = self._create_evaluation(
            [make_line('s_s', cost, scenario, levels='20 / 60') for scenario, cost in costs.items()],
            date_from=start + timedelta(days=first), date_to=start + timedelta(days=end - 1))
        self.env.flush_all()
        stored = original.line_ids.read()

        Evaluation = self.registry['replenishment.evaluation']
        methods = ('history', 'history_costs', 'forecast', 'forecast_costs')
        with patch.object(Evaluation, '_get_monthly_options', lambda self: {'runs': runs, 'tuning_runs': 1}), \
                patch.object(Evaluation, '_get_monthly_levels', lambda self, dates, days: {
                    method: [[day, [20 + index, 60]] for index, day in enumerate(days)] for method in methods}):
            original.with_user(self.user).action_compare_monthly()
            monthly = original.search([('original_id', '=', original.id)])
            self._run_agents()
            self.assertEqual(monthly.state, 'running', monthly.error)
            self._wait(monthly)
            self._run_agents()
        self.assertEqual(monthly.state, 'done', monthly.error)
        self.assertEqual(len(monthly.line_ids), 12)
        line = monthly.line_ids.filtered(lambda line: (line.policy, line.scenario) == ('history', 'holdout'))
        self.assertEqual(line.schedule[0], {'date': original.date_from.isoformat(), 'levels': [20, 60]})
        self.assertTrue(line.levels.startswith('20 / 60 → '))
        reference = monthly.line_ids.filtered(lambda line: line.policy == 's_s')
        self.assertEqual(set(reference.mapped('verdict')), {'reference'})
        original.line_ids.invalidate_recordset()
        self.assertEqual(original.line_ids.read(), stored)

        # A simulator that no longer gives the first results is not used to add others.
        original.line_ids.filtered(lambda line: line.scenario == 'stressed').cost += 0.01
        job = {'evaluation': played, 'reference': levels, 'runs': runs}
        with patch.object(Evaluation, '_read_json', lambda self, path: job), mute_logger(LOGGER):
            monthly._save_result(Path(), {'lines': [
                {'policy': 's_s', 'scenario': scenario, 'cost': cost} for scenario, cost in costs.items()]})
        self.assertEqual(monthly.state, 'failed')
        self.assertIn('would not be comparable', monthly.error)

        # Nor are other costs.
        agent.sudo().dataset = {**agent.dataset, 'costs': {**agent.dataset['costs'], 'per_order': 999}}
        with self.assertRaisesRegex(UserError, 'costs of the product changed'):
            monthly._prepare_job()
