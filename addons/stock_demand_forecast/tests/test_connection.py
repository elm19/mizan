"""The Min/Max methods with the costs and the real delays of the agents."""
import importlib.util
import math
import time
from datetime import timedelta
from statistics import NormalDist, stdev
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import BaseCase, Form, tagged
from odoo.tools import file_path

from odoo.addons.stock_demand_forecast.models import replenishment_estimate
from odoo.addons.stock_demand_forecast.models.stock_orderpoint import format_amount
from odoo.addons.stock_demand_forecast.tests.test_purchasing import PurchasingCommon
from odoo.addons.stock_demand_forecast.tests.test_replenishment_env import (
    HOLDOUT_START, environment, make_data, make_simple_dataset, needs_libraries,
)
from odoo.addons.stock_demand_forecast.tools import replenishment_dataset as datasets
from odoo.addons.stock_demand_forecast.tools import stock_levels

try:
    import numpy as np

    from odoo.addons.stock_demand_forecast.rl import policies
except ImportError:
    np = policies = None


@tagged('post_install', '-at_install')
class TestStockLevels(BaseCase):

    def test_service_level(self):
        # 5 x 10 = 50 against 0.01 x 500 = 5
        self.assertAlmostEqual(stock_levels.get_service_level(5, 0.01, 10, 500)[0], 50 / 55)
        # Kept within what can be entered in the application.
        self.assertEqual(stock_levels.get_service_level(5, 0, 10, 500), (0.999, 1.0))
        service, wanted = stock_levels.get_service_level(0.01, 1, 1, 100)
        self.assertEqual(service, 0.5)
        self.assertLess(wanted, 0.5)
        for nothing in ((0, 0, 10, 500), (5, 0.01, 0, 0)):
            self.assertEqual(stock_levels.get_service_level(*nothing), (None, None))

    def test_safety_stock(self):
        z = NormalDist().inv_cdf(0.95)
        self.assertAlmostEqual(stock_levels.get_safety_stock(0.95, 9, 4), z * 4 * 3)
        self.assertAlmostEqual(
            stock_levels.get_safety_stock(0.95, 9, 4, 10, 2), z * math.sqrt(9 * 16 + 100 * 4))


@tagged('post_install', '-at_install')
class TestCostsAndDelays(PurchasingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        buy = cls.env.ref('purchase_stock.route_warehouse0_buy')
        buy.product_selectable = True
        (cls.screw + cls.leg).write({'route_ids': [(4, buy.id)]})
        cls.screw.standard_price = 100
        cls.company.write({
            'planning_holding_rate': 0.365, 'planning_stockout_cost': 8, 'planning_order_cost': 30})

    def _sell_unevenly(self, product):
        self._sell_monthly(product, 12, lambda i: 5 if i % 2 else 15)

    def _get_levels(self, rule):
        return rule.product_min_qty, rule.product_max_qty, rule.safety_stock_qty

    def test_off_by_default(self):
        self.assertFalse(self.company.planning_use_costs)
        self._sell_unevenly(self.screw)
        self._buy(self.vendor, [10, 20, 12, 18, 15])
        rule = self._create_rule(self.screw, planning_mode='history')
        self.assertFalse(rule.planning_use_costs)
        # The original formula: the delay promised, and the service level entered.
        self.assertEqual(rule.lead_days, 7)
        safety = NormalDist().inv_cdf(0.95) * math.sqrt(8) * rule._get_daily_deviation(rule._get_demand_profile())
        self.assertAlmostEqual(rule.safety_stock_qty, safety, 2)
        self.assertEqual(rule.product_min_qty, math.ceil(rule.lead_demand_qty + safety))
        self.assertNotIn('Costs used', rule.planning_explanation)

    def test_observed_delays(self):
        self._sell_unevenly(self.screw)
        delays = [10, 20, 12, 18, 15]
        self._buy(self.vendor, delays)
        rule = self._create_rule(self.screw, planning_mode='history', planning_frequency='month')
        old_min, old_max, _safety = self._get_levels(rule)
        rule.planning_use_costs = True
        self.assertEqual(rule.planning_status, 'to_compute')
        self.assertEqual(self._get_levels(rule)[:2], (old_min, old_max))  # until it is computed
        self._run(rule)

        # 15 days on average, and one for the scheduler.
        demand = rule.daily_demand
        self.assertEqual(rule.planning_used_days, 16)
        self.assertAlmostEqual(rule.lead_demand_qty, 16 * demand, 1)
        # p*D / (p*D + h*Q), for 30 days of demand that cost 0.1 a day each.
        service = 8 * demand / (8 * demand + 0.1 * 30 * demand)
        self.assertAlmostEqual(rule.planning_used_service_level, service)
        self.assertEqual(rule.planning_service_level, 0.95)  # what was entered is not lost
        deviation = rule._get_daily_deviation(rule._get_demand_profile())
        self.assertAlmostEqual(rule.safety_stock_qty, NormalDist().inv_cdf(service) * math.sqrt(
            16 * deviation ** 2 + demand ** 2 * stdev(delays) ** 2), 1)
        self.assertEqual(rule.product_min_qty, math.ceil(rule.lead_demand_qty + rule.safety_stock_qty))

        original = rule.planning_basis['original']
        self.assertEqual((original['min'], original['max'], original['days']), (old_min, old_max, 8))
        text = rule.planning_explanation
        for part in (
            'Vendor promises 7 day(s)', 'last 5 receipts took 15.0 days', '8.00', 'the calculation counts 16 days',
            'service level of 72.7%', 'What changed', f'Min {old_min:g} and Max {old_max:g}',
            f'Min {rule.product_min_qty:g} and Max {rule.product_max_qty:g}', 'Late deliveries covered',
        ):
            self.assertIn(part, text)

        # Back to the original formula.
        rule.planning_use_costs = False
        self._run(rule)
        self.assertEqual(self._get_levels(rule)[:2], (old_min, old_max))

    def test_too_few_receipts(self):
        self._sell_unevenly(self.screw)
        self._buy(self.vendor, [20, 20, 30])
        rule = self._create_rule(self.screw, planning_mode='history', planning_use_costs=True)
        self.assertEqual(rule.planning_used_days, 8)
        self.assertEqual(rule.planning_basis['supply']['deviation_days'], 0)
        self.assertIn('only 3 known receipt(s)', rule.planning_explanation)
        self.assertNotIn('Late deliveries covered', rule.planning_explanation)

    def test_minimum_of_the_vendor(self):
        """The vendor may impose more than the demand until the next order: it is kept longer."""
        self._sell_monthly(self.screw, 12, lambda i: 1)
        self.seller.min_qty = 60
        rule = self._create_rule(self.screw, planning_mode='history', planning_use_costs=True)
        self.assertAlmostEqual(rule.planning_used_service_level, 8 / (8 + 0.1 * 60))
        self.assertEqual(rule.planning_basis['order_quantity'], 60)

    def test_limits(self):
        self._sell_unevenly(self.screw)
        self.screw.standard_price = 0
        rule = self._create_rule(self.screw, planning_mode='history', planning_use_costs=True)
        self.assertEqual(rule.planning_used_service_level, 0.999)
        self.assertIn('highest level accepted', rule.planning_explanation)
        self.screw.planning_stockout_cost = 0
        self.assertEqual(rule.planning_status, 'to_compute')  # the costs changed
        self._run(rule)
        self.assertEqual(rule.planning_used_service_level, 0.95)
        self.assertIn('is kept', rule.planning_explanation)
        self.screw.standard_price = 100
        self._run(rule)
        self.assertEqual(rule.planning_used_service_level, 0.5)
        self.assertEqual(rule.safety_stock_qty, 0)

    def test_manufactured(self):
        self._create_boms()
        self.table.bom_ids.produce_delay = 4
        manufacture = self.env.ref('mrp.route_warehouse0_manufacture')
        manufacture.product_selectable = True
        self.table.route_ids = [(4, manufacture.id)]
        self._sell_unevenly(self.table)
        rule = self._create_rule(self.table, planning_mode='history', planning_use_costs=True)
        self.assertEqual(rule.planning_basis['supply']['kind'], 'manufacture')
        self.assertEqual(rule.planning_used_days, 5)
        self.assertIn('manufacturing delay of 4 day(s)', rule.planning_explanation)

    def test_forecast_method(self):
        self._sell_monthly(self.screw, 24, lambda i: 10 + i)
        self._buy(self.vendor, [10, 20, 12, 18, 15])
        rule = self._create_rule(self.screw, planning_mode='forecast')
        usual = self._get_levels(rule)
        rule.planning_use_costs = True
        self._run(rule)
        self.assertGreater(rule.lead_demand_qty, usual[0] / 2)
        self.assertEqual(rule.planning_basis['original']['min'], usual[0])
        self.assertIn('Costs used', rule.planning_explanation)

    def test_learnt_min_max(self):
        """A model that sets the Min and the Max itself only predicts the demand, then."""
        self.leg.route_ids = [(5,)]
        self._sell_monthly(self.leg, 12, lambda i: 10)
        model = self.env.ref('stock_demand_forecast.forecast_model_rl_q_learning')
        rule = self._create_rule(
            self.leg, planning_mode='forecast', planning_model_id=model.id, planning_use_costs=True)
        self.assertEqual(rule.planning_status, 'ready')
        self.assertIn('only its prediction of the demand', rule.planning_explanation)
        rule.planning_use_costs = False
        self.assertEqual(rule.planning_status, 'to_compute')

    def test_short_shelf_life(self):
        for offset in range(1, 60):
            self._sell(self.screw, 4, self.today - timedelta(days=offset))
        values = {'planning_mode': 'history', 'planning_policy': 'fresh', 'planning_frequency': 'day'}
        rule = self._create_rule(self.screw, **values)
        expected = rule.qty_to_order
        rule.planning_use_costs = True
        self._run(rule)
        self.assertFalse(rule._uses_costs())
        self.assertEqual((rule.qty_to_order, rule.product_max_qty), (expected, 0))

    def test_company_default(self):
        self._sell_unevenly(self.screw)
        before = self._create_rule(self.leg, planning_mode='history')
        with Form(self.env['res.config.settings']) as form:
            form.planning_use_costs = True
        form.record.execute()
        self.assertTrue(self.company.planning_use_costs)
        self.assertFalse(before.planning_use_costs)
        self.screw.with_user(self.user).planning_mode = 'history'
        self.assertTrue(self.screw.planning_use_costs)
        self.screw.with_user(self.user).planning_use_costs = False
        self.assertFalse(self.screw.planning_rule_id.planning_use_costs)

    def test_costs_of_the_company_changed(self):
        self._sell_unevenly(self.screw)
        self._sell_unevenly(self.leg)
        rules = self._create_rule(self.screw, planning_mode='history', planning_use_costs=True) \
            + self._create_rule(self.leg, planning_mode='history')
        self.company.planning_stockout_cost = 9
        self.assertEqual(rules.mapped('planning_status'), ['to_compute', 'ready'])

    def test_amounts(self):
        currency = self.company.currency_id
        self.assertEqual(format_amount(5, currency), f'5.00 {currency.name}')
        self.assertEqual(format_amount(0.0000247, currency), f'0.000025 {currency.name}')
        self.assertEqual(format_amount(0, currency), f'0.00 {currency.name}')


@needs_libraries
@tagged('post_install', '-at_install')
class TestEstimateSimulator(BaseCase):

    def _make_dataset(self, **values):
        data = make_data()
        supply = {'kind': 'buy', 'source': 'observed', 'mean_days': 9.0, 'vendor_days': 7.0, 'min_quantity': 40.0}
        return datasets.build_estimate_dataset(data, {**supply, **values}, days=100)

    def test_dataset(self):
        dataset = self._make_dataset()
        self.assertEqual(dataset['estimate'], [800, 900])
        delays = make_data()['lead_time']['observed_days']
        self.assertEqual(dataset['lead_times']['estimate'], [delay + 2 for delay in delays])  # added by the route
        built = self._make_dataset(kind='manufacture', source='configured', mean_days=3.5, min_quantity=0)
        self.assertEqual(built['lead_times']['estimate'], [4])
        supply = {'kind': 'other', 'source': 'configured', 'mean_days': 1, 'min_quantity': 0}
        with self.assertRaises(datasets.NotEnoughData):
            datasets.build_estimate_dataset(make_data(demand=[0.0] * 50 + [5.0] * 5), supply)

    def test_agent_meets_the_same_days(self):
        """What the network of an agent was made for changes its state, not what it has to face."""
        learnt = datasets.build_dataset(make_data(), HOLDOUT_START)
        supply = {'kind': 'buy', 'source': 'observed', 'mean_days': 7.0, 'vendor_days': 7.0, 'min_quantity': 40.0}
        dataset = datasets.build_estimate_dataset(make_data(), supply, learnt, days=100)
        self.assertEqual(dataset['quantities'], learnt['quantities'])
        self.assertEqual(dataset['daily_demand'], learnt['daily_demand'])
        seen = []
        for observe in (False, True):
            dataset['forecast'] = [10.0] * 901
            env = environment.ReplenishmentEnv(dataset, 'estimate', replay=False, observe=observe)
            env.reset(seed=3, options={'stock': env.sufficient_stock})
            seen.append((env.demands, env.order_delays, env.stock))
        self.assertEqual(*seen)

    def test_without_the_state(self):
        dataset = {**make_simple_dataset(), 'costs': {
            'holding_per_unit_day': 0.1, 'stockout_per_unit': 5.0, 'per_order': 20.0}}
        policy = policies.min_max_policy(40, 120, 50)
        self.assertEqual(
            policies.evaluate(dataset, policy, runs=3), policies.evaluate(dataset, policy, runs=3, observe=False))

    def test_replaced_agent(self):
        """As in Odoo: an agent that would let the product run out is replaced by the tuned Min-Max."""
        class Lazy:
            def predict(self, observations, deterministic=True):
                return np.zeros(len(observations), dtype=int), None

        dataset = make_simple_dataset()
        usual = policies.evaluate(dataset, policies.min_max_policy(40, 120, 50), runs=2)
        policy = policies.supervised_agent_policy(Lazy(), [40, 120], 50)
        self.assertEqual(policies.evaluate(dataset, policy, runs=2), usual)


@tagged('post_install', '-at_install')
class TestEstimate(PurchasingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        buy = cls.env.ref('purchase_stock.route_warehouse0_buy')
        buy.product_selectable = True
        cls.screw.route_ids = [(4, buy.id)]
        cls.screw.standard_price = 100
        cls.startClassPatcher(patch.object(
            cls.registry['replenishment.agent'], '_check_libraries', lambda self: None))

    def _sell_daily(self, product, days=60):
        for offset in range(1, days + 1):
            self._sell(product, 3 + offset % 3, self.today - timedelta(days=offset))

    def _estimate(self, products):
        products.with_user(self.user).action_estimate_costs()
        return self.env['replenishment.estimate'].search([('product_id', 'in', products.ids)])

    def test_only_queued_by_the_web_request(self):
        self._sell_daily(self.screw)
        self._create_rule(self.screw, planning_mode='history')
        estimate = self._estimate(self.screw)
        self.assertEqual((estimate.run_id.state, estimate.line_ids.ids), ('queued', []))
        self.assertTrue(self.screw.planning_is_estimating)
        self.assertIn('running in the background', self.screw.planning_estimate_table)
        # Clicking again does not add a second calculation.
        run = estimate.run_id
        self._estimate(self.screw)
        self.assertEqual(estimate.run_id, run)

    def test_methods(self):
        self._sell_daily(self.screw)
        self._buy(self.vendor, [10, 20, 12, 18, 15])
        rule = self._create_rule(self.screw, planning_mode='history', planning_frequency='week')
        levels = [rule.product_min_qty, rule.product_max_qty]
        job, files = self._estimate(self.screw)._prepare()
        self.assertEqual(files, {})
        methods = {method['method']: method for method in job['methods']}
        self.assertEqual([m for m, values in methods.items() if values['is_current']], ['history'])
        self.assertEqual(methods['history']['levels'], levels)
        self.assertGreater(methods['history_costs']['levels'][0], levels[0])  # the real delays are longer
        self.assertIn('enter the Min and the Max yourself', methods['manual']['reason'])
        self.assertIn('never trained', methods['forecast']['reason'])
        self.assertIn('No agent', methods['agent']['reason'])
        # One demand, one list of delays and the costs of the product, for all of them.
        self.assertEqual(job['dataset']['lead_times']['estimate'], [10, 20, 12, 18, 15])
        self.assertEqual(job['dataset']['costs']['stockout_per_unit'], self.screw.planning_stockout_cost)
        # Nothing changed on the rule, and no rule was created.
        self.assertEqual([rule.product_min_qty, rule.product_max_qty], levels)
        self.assertEqual(self.screw._get_planning_rules(), rule)
        # What the other method would give is what it gives once chosen.
        rule.planning_use_costs = True
        self._run(rule)
        self.assertEqual([rule.product_min_qty, rule.product_max_qty], methods['history_costs']['levels'])

    def test_manual(self):
        self._sell_daily(self.screw)
        rule = self._create_rule(self.screw, product_min_qty=30, product_max_qty=90)
        job, _files = self._estimate(self.screw)._prepare()
        self.assertEqual(job['methods'][0], {'method': 'manual', 'is_current': True, 'levels': [30, 90]})
        rule.write({'product_min_qty': 0, 'product_max_qty': 0})
        job, _files = self._estimate(self.screw)._prepare()
        self.assertIn('No Min and Max', job['methods'][0]['reason'])

    def test_without_a_method(self):
        self._sell_daily(self.screw)
        job, _files = self._estimate(self.screw)._prepare()
        self.assertFalse(any(method['is_current'] for method in job['methods']))
        self.assertTrue(job['methods'][1]['levels'])
        self.assertFalse(self.screw._get_planning_rules())

    def test_manufactured(self):
        self._create_boms()
        self.table.bom_ids.produce_delay = 4
        manufacture = self.env.ref('mrp.route_warehouse0_manufacture')
        manufacture.product_selectable = True
        self.table.route_ids = [(4, manufacture.id)]
        self._sell_daily(self.table)
        self._create_rule(self.table, planning_mode='history')
        estimate = self._estimate(self.table)
        job, _files = estimate._prepare()
        self.assertEqual(job['values']['supply_kind'], 'manufacture')
        self.assertEqual(job['dataset']['lead_times']['estimate'], [4])
        result = {'cost': 2, 'holding': 1, 'stockout': 0, 'ordering': 1, 'served': 1, 'stock': 5, 'orders': 3}
        estimate.sudo()._save(job, [{} if 'reason' in method else result for method in job['methods']])
        table = self.table.planning_estimate_table
        self.assertIn('Launches', table)
        self.assertIn('manufacturing delay', table)
        self.assertIn('not a proof', table)
        self.assertEqual(self.table.planning_estimated_cost, 2)

    def test_short_shelf_life(self):
        self._sell_daily(self.screw)
        self._create_rule(
            self.screw, planning_mode='history', planning_policy='fresh', planning_shelf_life_days=2)
        estimate = self._estimate(self.screw)
        self._run_jobs()
        self.assertIn('Not available', estimate.reason)
        self.assertFalse(estimate.line_ids)
        self.assertFalse(self.screw.planning_has_estimated_cost)
        self.assertIn('Not available', self.screw.planning_estimate_table)

    def _run_jobs(self):
        with patch.object(self.registry['ir.cron'], '_commit_progress', lambda *args, **kwargs: 1):
            self.env['replenishment.agent'].sudo()._cron_run_trainings()

    @needs_libraries
    def test_whole_path(self):
        for product in (self.screw, self.leg):
            self._sell_daily(product)
            self._create_rule(product, planning_mode='history', planning_frequency='week')
        estimates = self._estimate(self.screw + self.leg)
        run = estimates.run_id
        self.assertEqual(len(run), 1)
        with patch.object(replenishment_estimate, 'ESTIMATE_RUNS', 3):
            self._run_jobs()
            self.assertEqual(run.state, 'running', run.error)
            end = time.monotonic() + 60
            while run.sudo()._is_alive():
                self.assertLess(time.monotonic(), end)
                time.sleep(0.1)
            self._run_jobs()
        self.assertEqual(run.state, 'done', run.error)
        for estimate in estimates:
            line = estimate.line_ids.filtered('is_current')
            self.assertEqual(line.method, 'history')
            self.assertGreater(line.cost, 0)
            self.assertAlmostEqual(line.cost, line.holding + line.stockout + line.ordering, 4)
            self.assertFalse(estimate.is_outdated)
        self.assertEqual(self.screw.planning_estimated_cost, estimates[0].line_ids.filtered('is_current').cost
                         if estimates[0].product_id == self.screw else estimates[1].line_ids.filtered('is_current').cost)
        # Told when the settings or the costs change.
        self.screw.planning_stockout_cost += 1
        self.env.invalidate_all()
        outdated = estimates.filtered('is_outdated')
        self.assertEqual(outdated.product_id, self.screw)
        self.assertIn('settings changed', self.screw.planning_estimate_table)

    def test_access(self):
        self._sell_daily(self.screw, 5)
        estimate = self._estimate(self.screw)
        with self.assertRaises(AccessError):
            estimate.with_user(self.user).write({'reason': 'made up'})
        for name in ('replenishment.estimate.line',):
            self.env[name].with_user(self.user).get_views([(False, 'list'), (False, 'pivot'), (False, 'search')])


@tagged('post_install', '-at_install')
class TestFlowScreens(PurchasingCommon):
    """The overview, and the same five blocks on every product."""

    def _get_blocks(self, product):
        product.invalidate_recordset()
        return [str(product[f'planning_flow_{name}']) for name in ('demand', 'supply', 'decision', 'order')]

    def test_blocks_of_each_method(self):
        self._buy(self.vendor, [10, 20, 12, 18, 15])
        for offset in range(1, 61):
            self._sell(self.screw, 4, self.today - timedelta(days=offset))
        demand, supply, decision, order = self._get_blocks(self.screw)
        self.assertIn('a day', demand)
        self.assertIn('takes 15 days', supply)
        self.assertIn('No method yet', decision)
        self.assertIn('until a method is chosen', order)
        self.assertFalse(self.screw._get_planning_rules(), "Reading the page creates nothing.")

        rule = self._create_rule(self.screw, product_min_qty=10, product_max_qty=50)
        _demand, supply, decision, order = self._get_blocks(self.screw)
        self.assertIn('uses none of them', supply)
        self.assertIn('below 10', decision)
        self.assertIn('You entered these quantities', decision)

        rule.planning_mode = 'history'
        self.assertIn('Not calculated yet', self._get_blocks(self.screw)[2])
        self._run(rule)
        _demand, supply, decision, _order = self._get_blocks(self.screw)
        self.assertIn('only use the promised delay', supply)
        self.assertIn('safety stock', decision)
        self.assertNotIn('Without the costs', decision)

        rule.planning_use_costs = True
        self.assertIn('settings changed', self._get_blocks(self.screw)[2])
        self._run(rule)
        _demand, supply, decision, _order = self._get_blocks(self.screw)
        self.assertIn('calculated with these costs', supply)
        self.assertIn('Without the costs', decision)

        self._create_agent_rule(rule)
        _demand, supply, decision, order = self._get_blocks(self.screw)
        self.assertIn('real delays of the vendor', supply)
        self.assertIn('3 days of demand', decision)
        self.assertIn('It decided to order', decision)
        self.assertIn('nothing', decision)
        self.assertIn('request for quotation', order)
        for record in (rule, self.screw.product_tmpl_id):
            record.invalidate_recordset()
            positions = [str(record.planning_flow).index(title) for title in (
                'Expected Demand', 'Vendor Delay and Costs', 'Decision and Why', '>Order<', '>Cost<')]
            self.assertEqual(positions, sorted(positions))

    def _create_agent_rule(self, rule):
        agent = self.env['replenishment.agent'].sudo().create({
            'product_id': rule.product_id.id, 'warehouse_id': self.warehouse.id, 'state': 'trained'})
        rule.write({'planning_mode': 'agent', 'planning_agent_id': agent.id})
        self.env['replenishment.decision'].create({
            'date': self.today, 'product_id': self.screw.id, 'warehouse_id': self.warehouse.id, 'orderpoint_id': rule.id,
            'state': 'nothing', 'source': 'agent', 'stock': 12, 'expected_demand': 4, 'lead_days': 15})

    def test_manufactured(self):
        self._create_boms()
        manufacture = self.env.ref('mrp.route_warehouse0_manufacture')
        manufacture.product_selectable = True
        self.table.route_ids = [(4, manufacture.id)]
        self.table.bom_ids.produce_delay = 3
        _demand, supply, _decision, _order = self._get_blocks(self.table)
        self.assertIn('Manufactured in 3 days', supply)
        self.assertIn('each launch costs', ' '.join(supply.split()))
        self.assertEqual(self.table.planning_supply_kind, 'manufacture')
        # The agents only buy: the page says so, rather than describing an agent that does not exist.
        self._create_rule(self.table).planning_mode = 'agent'
        _demand, _supply, decision, order = self._get_blocks(self.table)
        self.assertIn('this product is manufactured', decision)
        self.assertNotIn('Each day', decision)
        self.assertIn('until an agent is chosen', order)
        self.assertIn('Table (4 each)', ' '.join(self._get_blocks(self.leg)[0].split()))

    def test_overview(self):
        Overview = self.env['demand.overview'].with_user(self.user)
        data = Overview.get_data()
        self.assertEqual([step['title'] for step in data['steps']], [
            'Demand', 'Suppliers & Costs', 'Decisions', 'Orders', 'Results'])
        self.assertEqual([method['mode'] for method in data['methods']], ['manual', 'history', 'forecast', 'agent'])
        self._buy(self.vendor, [10, 20, 12, 18, 15])
        self._sell_monthly(self.screw, 12, lambda index: 5)
        rule = self._create_rule(self.screw, planning_mode='history')
        data = Overview.get_data()
        counts = {method['mode']: (method['count'], method['with_costs']) for method in data['methods']}
        self.assertEqual(counts, {'manual': (0, 0), 'history': (1, 0), 'forecast': (0, 0), 'agent': (0, 0)})
        points = {point['key']: point['count'] for point in data['attention']}
        self.assertEqual((points['late'], points['to_order']), (1, 1))  # 7 days promised, 15 taken
        rule.planning_use_costs = True
        points = {point['key']: point['count'] for point in Overview.get_data()['attention']}
        self.assertNotIn('late', points)
        self.assertEqual(points['to_compute'], 1)
        products = self.env['product.product'].search(Overview.get_action('attention_to_compute')['domain'])
        self.assertEqual(products, self.screw)
        # Every link leads somewhere, with the products that were counted.
        keys = [link['key'] for step in data['steps'] for link in step['links']]
        keys += ['mode_history', *(f'attention_{key}' for key in points)]
        for key in keys:
            self.assertTrue(Overview.get_action(key)['type'], key)
        with self.assertRaises(UserError):
            Overview.get_action('attention')

    def test_menus(self):
        """In the order of the flow, and each with a screen."""
        root = self.env.ref('stock_demand_forecast.menu_demand_planning_root')
        self.assertEqual(root.child_id.mapped('name'), [
            'Overview', 'Demand', 'Suppliers & Costs', 'Decisions', 'Orders', 'Results', 'Configuration'])
        for menu in root.child_id:
            self.assertTrue(menu.action or all(menu.child_id.mapped('action')), menu.name)

    def test_names_of_the_models(self):
        """Nothing but the agents is called reinforcement learning."""
        for xmlid in ('rl_bandit', 'rl_policy_gradient', 'rl_q_learning'):
            model = self.env.ref(f'stock_demand_forecast.forecast_model_{xmlid}')
            label = dict(model._fields['algorithm'].selection)[model.algorithm]
            for text in (label, model.description, self.env['demand.forecast.model'].new({'algorithm': xmlid}).description):
                self.assertNotIn('RL:', text)
                self.assertNotIn('Reinforcement', text)

    def test_migration_keeps_the_names_of_the_user(self):
        path = file_path('stock_demand_forecast/migrations/1.8.0/post-rename.py')
        spec = importlib.util.spec_from_file_location('rename', path)
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        bandit = self.env.ref('stock_demand_forecast.forecast_model_rl_bandit')
        gradient = self.env.ref('stock_demand_forecast.forecast_model_rl_policy_gradient')
        bandit.write({'name': 'My Bandit', 'description': 'Mine'})
        gradient.name = 'RL: Policy Gradient'
        rule = self._create_rule(self.screw)
        rule.planning_explanation = 'predicted by the model “RL: Policy Gradient”.'
        self.env.flush_all()
        script.migrate(self.env.cr, '1.7.0')
        self.env.invalidate_all()
        self.assertEqual((bandit.name, bandit.description), ('My Bandit', 'Mine'))
        self.assertEqual(gradient.name, 'Trial-and-Error Forecast (Policy Gradient)')
        self.assertIn('“Trial-and-Error Forecast (Policy Gradient)”', rule.planning_explanation)
