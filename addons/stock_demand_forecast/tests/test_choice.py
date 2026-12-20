from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import Form, new_test_user, tagged

from odoo.addons.stock_demand_forecast.tests.test_planning import PlanningCommon
from odoo.addons.stock_demand_forecast.tests.test_replenishment_orders import OrdersCommon


class ChoiceCommon(PlanningCommon):

    def _run_steps(self, action):
        results = [getattr(self.env[step['model']].browse(step['id']), step['method'])()
                   for step in action['params']['steps']]
        self.env.invalidate_all()
        return results

    def _kinds(self, action):
        return [step['kind'] for step in action['params']['steps']]


@tagged('post_install', '-at_install')
class TestUpdate(ChoiceCommon):
    """The button Update only runs what changed."""

    def test_only_what_changed(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        self._sell_monthly(self.leg, 12, lambda i: 10)
        self.table.planning_mode = 'forecast'
        self.leg.planning_mode = 'history'
        Product = self.env['product.product']
        action = Product.action_update_planning()
        self.assertEqual(self._kinds(action), ['train', 'compute', 'compute'])
        self._run_steps(action)
        for products in (Product, self.table, self.table + self.leg):
            self.assertEqual(products.action_update_planning()['tag'], 'display_notification')

        # Another setting of one product: the other one, and the model, are left alone.
        self.table.planning_service_level = 0.8
        action = Product.action_update_planning()
        self.assertEqual(self._kinds(action), ['compute'])
        self.assertEqual(action['params']['skipped'], 1)
        self._run_steps(action)

        # A new month of sales: to compute again, and to train again only when the model says so.
        rule, forecast = self.table.planning_rule_id, self.table.planning_forecast_ids
        long_ago = fields.Datetime.now() - timedelta(days=45)
        rule.planning_updated_on = long_ago
        self.assertEqual(self._kinds(self.table.action_update_planning()), ['compute'])
        forecast.trained_on = long_ago
        self.assertEqual(self._kinds(self.table.action_update_planning()), ['train', 'compute'])
        self.model.retrain_frequency = 'never'
        self.assertEqual(self._kinds(self.table.action_update_planning()), ['compute'])
        self.model.use_trend = False
        self.assertEqual(self._kinds(self.table.action_update_planning()), ['train', 'compute'])

    def test_nothing_to_update(self):
        with self.assertRaises(UserError):
            self.table.action_update_planning()


@tagged('post_install', '-at_install')
class TestChooseModel(ChoiceCommon):

    def _open(self, product):
        return self.env['demand.forecast.choose'].browse(product.action_choose_model()['res_id'])

    def test_compare_then_use_the_best(self):
        # A growth: the average and the models that follow the last sales are late.
        self._sell_monthly(self.table, 24, lambda i: 10 + 2 * i)
        self.table.planning_mode = 'forecast'
        models = self.env['demand.forecast.model'].search([])
        wizard = self._open(self.table)
        self.assertEqual(wizard.line_ids.model_id, models)
        self.assertFalse(any(wizard.line_ids.mapped('is_trained')))
        self.assertEqual(wizard.line_ids.filtered('is_current').model_id, self.model)

        action = wizard.action_train_all()
        self.assertEqual(self._kinds(action), ['train'] * len(models) + ['choose'])
        summary = self._run_steps(action)[-1]['summary']
        wizard = self._open(self.table)
        best = wizard.line_ids.filtered('is_best')
        self.assertEqual(len(best), 1)
        self.assertEqual(best.model_id, self.table.planning_model_id)
        self.assertIn(best.model_id.name, summary)
        self.assertEqual(self.table.planning_status, 'ready')
        self.assertGreater(self.table.planning_max_qty, 0)
        predicting = wizard.line_ids.filtered(lambda line: line.model_id.algorithm != 'rl_q_learning')
        self.assertGreaterEqual(best.accuracy, max(predicting.mapped('accuracy')) - 0.01)
        # All of them are trained by now: there is only to compare.
        self.assertEqual(self._kinds(wizard.action_train_all()), ['choose'])

    def test_use_a_model(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        self._plan(self.table, mode='forecast')
        other = self.env.ref('stock_demand_forecast.forecast_model_exponential_smoothing')
        line = self._open(self.table).line_ids.filtered(lambda line: line.model_id == other)
        action = line.action_use()
        self.assertEqual(self._kinds(action), ['train', 'compute'])
        self._run_steps(action)
        self.assertEqual((self.table.planning_model_id, self.table.planning_status), (other, 'ready'))
        # Back to the one trained before: nothing to train.
        line = self._open(self.table).line_ids.filtered(lambda line: line.model_id == self.model)
        self.assertTrue(line.is_trained)
        self.assertEqual(self._kinds(line.action_use()), ['compute'])
        self.env.invalidate_all()
        self.assertEqual(self.table.planning_model_id, self.model)

    def test_component(self):
        self._create_boms()
        self._sell_monthly(self.table, 12, lambda i: 10)
        self._plan(self.screw, mode='forecast')
        line = self._open(self.screw).line_ids.filtered('is_current')
        self.assertTrue(line.is_trained)
        self.assertGreater(line.accuracy, 0.9)

    def test_too_few_sales(self):
        with self.assertRaises(UserError):
            self.table.action_choose_model()
        self.table.planning_mode = 'forecast'
        with self.assertRaises(UserError):
            self.table.action_choose_model()
        self._sell_monthly(self.table, 2, lambda i: 10)
        self.env.invalidate_all()
        result = self._run_steps(self._open(self.table).action_train_all())[-1]
        self.assertIn('Not enough sales', result['summary'])
        self.assertEqual(self.table.planning_model_id, self.model)

    def test_method_starts_with_a_trained_model(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        other = self.env.ref('stock_demand_forecast.forecast_model_exponential_smoothing')
        self._plan(self.table, mode='forecast', model_id=other.id)
        self.table.write({'planning_mode': 'history', 'planning_model_id': self.model.id})
        with Form(self.table, 'product.product_normal_form_view') as form:
            form.planning_mode = 'forecast'
            self.assertEqual(form.planning_model_id, other)
        self.assertEqual(self.table.planning_status, 'to_compute')
        self.table.write({'planning_mode': 'history', 'planning_model_id': self.model.id})
        with Form(self.table.planning_rule_id, 'stock.view_warehouse_orderpoint_form') as form:
            form.planning_mode = 'forecast'
            self.assertEqual(form.planning_model_id, other)

    def test_access(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        self.table.planning_mode = 'forecast'
        self.assertTrue(self.table.with_user(self.user).action_choose_model())
        clerk = new_test_user(
            self.env, 'clerk', groups='stock.group_stock_user',
            company_id=self.company.id, company_ids=self.company.ids)
        with self.assertRaises(AccessError):
            self.table.with_user(clerk).action_choose_model()


@tagged('post_install', '-at_install')
class TestNewAgent(OrdersCommon):

    def _ask(self, rule, algorithm='both'):
        context = rule.with_user(self.user).action_new_agent()['context']
        with patch.object(self.registry['replenishment.agent'], '_trigger_runner', lambda self, at=None: None):
            self.env['replenishment.agent.new'].with_user(self.user).with_context(context).create(
                {'algorithm': algorithm}).action_train()
        return self.env['replenishment.agent'].search([('assign_rule_id', '=', rule.id)])

    def _finish(self, agent, cost):
        agent.write({'state': 'trained', 'cost': cost})
        agent._assign()

    def test_the_cheapest_is_assigned(self):
        self.rule.planning_agent_id = False
        agents = self._ask(self.rule)
        self.assertEqual(set(agents.mapped('algorithm')), {'ppo', 'dqn'})
        self.assertEqual(set(agents.mapped('state')), {'queued'})
        self.assertEqual(agents.product_id, self.screw)
        # Not the same agent as the one trained before.
        self.assertEqual(agents.filtered(lambda a: a.algorithm == 'ppo').seed, 1)
        self.assertEqual(self.rule.planning_training_state, 'busy')
        with self.assertRaises(UserError):
            self._ask(self.rule)

        self._finish(agents[0], 5)
        self.assertFalse(self.rule.planning_agent_id)
        self._finish(agents[1], 3)
        self.assertEqual(self.rule.planning_agent_id, agents[1])
        self.assertFalse(agents.assign_rule_id)
        self.rule.invalidate_recordset()
        self.assertFalse(self.rule.planning_training_state)

    def test_failures(self):
        self.rule.planning_agent_id = False
        agents = self._ask(self.rule)
        agents[0]._fail('No memory')
        self._finish(agents[1], 3)
        self.assertEqual(self.rule.planning_agent_id, agents[1])

        self.rule.planning_agent_id = False
        agent = self._ask(self.rule, 'dqn')
        agent._fail('No memory')
        self.rule.invalidate_recordset()
        self.assertFalse(self.rule.planning_agent_id)
        self.assertEqual(self.rule.planning_training_state, 'failed')
        self.assertEqual(self.rule.action_view_training()['res_id'], agent.id)

    def test_method_changed_in_the_meantime(self):
        self.rule.planning_agent_id = False
        agent = self._ask(self.rule, 'ppo')
        self.rule.planning_mode = 'manual'
        self._finish(agent, 3)
        self.assertFalse(self.rule.planning_agent_id)

    def test_forms_without_an_agent(self):
        """The method can be saved before there is an agent, to train one from there."""
        self.rule.write({'planning_mode': 'manual', 'planning_agent_id': False})
        self.env['replenishment.agent'].search([('product_id', '=', self.screw.id)]).unlink()
        with Form(self.rule, 'stock.view_warehouse_orderpoint_form') as form:
            form.planning_mode = 'agent'
        self.assertEqual(self.rule.planning_mode, 'agent')
        self.rule.planning_mode = 'manual'
        self.env.invalidate_all()
        with Form(self.screw, 'product.product_normal_form_view') as form:
            form.planning_mode = 'agent'
            self.assertFalse(form.planning_agent_block)
        self.assertTrue(self.screw.action_new_agent())

    def test_blocked(self):
        self.table.planning_mode = 'agent'
        self.assertIn('no vendor', self.table.planning_agent_block)
        with self.assertRaisesRegex(UserError, 'no vendor'):
            self.table.action_new_agent()
        self.env['mrp.bom'].create({'product_tmpl_id': self.table.product_tmpl_id.id, 'product_qty': 1})
        self.env.invalidate_all()
        self.assertIn('manufactured', self.table.planning_agent_block)
