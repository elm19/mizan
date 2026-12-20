import base64
import time
from datetime import timedelta
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.stock_demand_forecast.models import replenishment_agent
from odoo.addons.stock_demand_forecast.tests.test_purchasing import PurchasingCommon
from odoo.addons.stock_demand_forecast.tests.test_replenishment_env import make_data, needs_libraries

LOGGER = 'odoo.addons.stock_demand_forecast.models.replenishment_job'
TINY = {
    'ppo': {'n_steps': 64, 'batch_size': 64, 'n_epochs': 1, 'env_count': 2},
    'dqn': {'learning_starts': 50, 'buffer_size': 500, 'target_update_interval': 100, 'env_count': 1},
}


class AgentCommon(PurchasingCommon):
    """Very short trainings, on data that does not take years of orders to create."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Agent = cls.registry['replenishment.agent']
        get_settings = Agent._get_training_settings
        data = make_data()
        for name, function in {
            '_get_replenishment_data': lambda self: data,
            '_get_job_options': lambda self: {'tune': False, 'comparison_runs': 2},
            '_get_training_settings': lambda self: {
                **get_settings(self), **TINY[self.algorithm],
                'evaluations': 2, 'evaluation_runs': 2, 'episode_days': 30},
        }.items():
            cls.startClassPatcher(patch.object(Agent, name, function))

    def _create_agent(self, **values):
        return self.env['replenishment.agent'].with_user(self.user).create({
            'product_id': self.screw.id, 'warehouse_id': self.warehouse.id, 'total_steps': 300, **values})

    def _run_agents(self):
        with patch.object(self.registry['ir.cron'], '_commit_progress', lambda *args, **kwargs: 1):
            self.env['replenishment.agent'].sudo()._cron_run_trainings()

    def _wait(self, agents):
        end = time.monotonic() + 90
        while any(agent.sudo()._is_alive() for agent in agents):
            self.assertLess(time.monotonic(), end, "The training takes too long")
            time.sleep(0.1)


@tagged('post_install', '-at_install')
class TestReplenishmentAgent(AgentCommon):

    def test_missing_libraries(self):
        agent = self._create_agent()
        with patch.object(replenishment_agent, 'LIBRARIES', ['json', 'no_such_library']):
            agent.invalidate_recordset()
            self.assertIn('no_such_library', agent.library_error)
            self.assertNotIn('json', agent.library_error)
            for method in ('action_train', 'action_decide'):
                with self.subTest(method), self.assertRaisesRegex(UserError, 'no_such_library'):
                    getattr(agent, method)()
        self.assertEqual(agent.state, 'draft')
        # They may also disappear while the agent waits.
        agent.sudo().state = 'queued'
        with patch.object(replenishment_agent, 'LIBRARIES', ['no_such_library']), mute_logger(LOGGER):
            self._run_agents()
        self.assertEqual(agent.state, 'failed')
        self.assertIn('no_such_library', agent.error)

    def test_settings(self):
        with Form(self.env['replenishment.agent'].with_user(self.user)) as form:
            form.product_id = self.screw
            steps = form.total_steps
            form.algorithm = 'dqn'
            self.assertNotEqual(form.total_steps, steps)
            form.seed = 4
        agent = form.record
        self.assertEqual(agent.warehouse_id, self.warehouse)
        self.assertEqual(agent.display_name, 'Screw · DQN')
        for name, value in {'total_steps': 0, 'learning_rate': 0, 'discount': 1.5}.items():
            with self.subTest(name), self.assertRaises(ValidationError):
                agent[name] = value

    def test_access(self):
        agent = self._create_agent()
        # Nobody makes up an agent nor its results, not even the managers.
        for values in ({'cost': 1}, {'model_file': base64.b64encode(b'x')}, {'state': 'trained'}, {'dataset': {}}):
            with self.subTest(values), self.assertRaises(AccessError):
                agent.write(values)
        with self.assertRaises(AccessError):
            self._create_agent(state='trained')
        clerk = new_test_user(
            self.env, 'clerk', groups='stock.group_stock_user',
            company_id=self.company.id, company_ids=[Command.set(self.company.ids)])
        self.assertEqual(agent.with_user(clerk).state, 'draft')
        for method in ('action_train', 'action_stop', 'action_decide'):
            with self.subTest(method), self.assertRaises(AccessError):
                getattr(agent.with_user(clerk), method)()

    def test_verdict(self):
        def verdict(agent, tuned, formula, error=0.0, q_learning=9):
            return self.env['replenishment.agent']._get_verdict({
                name: {'cost': cost, 'error': error}
                for name, cost in [
                    ('agent', agent), ('tuned', tuned), ('formula', formula), ('q_learning', q_learning)]})
        self.assertEqual(verdict(1.0, 1.5, 3), 'better')
        self.assertEqual(verdict(1.0, 1.5, 3, error=0.2), 'equal')  # within the luck of the delays
        self.assertEqual(verdict(1.5, 1.5, 3), 'equal')
        self.assertEqual(verdict(2, 1.5, 3), 'partial')
        self.assertEqual(verdict(4, 1.5, 3), 'worse')
        # Another static policy may do better than the one that was tuned.
        self.assertEqual(verdict(4, 5, 3), 'worse')
        self.assertEqual(verdict(2, 2.5, 3, q_learning=1), 'partial')

    def test_views(self):
        Agent = self.env['replenishment.agent'].with_user(self.user)
        self._create_agent()
        views = Agent.get_views([(False, 'list'), (False, 'form'), (False, 'search')])
        names = views['models'][Agent._name]['fields']
        self.assertTrue({'results_table', 'learning_curve', 'decision_text'} <= set(names))
        self.assertTrue(Agent.web_search_read([], {name: {} for name in names})['records'])


@needs_libraries
@tagged('post_install', '-at_install')
class TestReplenishmentAgentTraining(AgentCommon):

    def test_train_from_the_rule(self):
        """From a product without an agent to a product that uses one, as a user does it."""
        rule = self.env['stock.warehouse.orderpoint'].create({
            'product_id': self.screw.id, 'warehouse_id': self.warehouse.id, 'company_id': self.company.id,
            'location_id': self.warehouse.lot_stock_id.id, 'planning_mode': 'agent'})
        settings = {name: {**values, 'total_steps': 300} for name, values in replenishment_agent.DEFAULT_SETTINGS.items()}
        with patch.object(replenishment_agent, 'DEFAULT_SETTINGS', settings):
            wizard = self.env['replenishment.agent.new'].with_user(self.user).with_context(
                rule.with_user(self.user).action_new_agent()['context']).create({})
            wizard.action_train()
            agents = self.env['replenishment.agent'].search([('assign_rule_id', '=', rule.id)])
            self.assertEqual(len(agents), 2)
            self._run_agents()
            self._wait(agents)
            self._run_agents()
        self.assertEqual(agents.mapped('state'), ['trained'] * 2, agents.mapped('error'))
        self.assertEqual(rule.planning_agent_id, agents.sorted('cost')[0])
        self.assertTrue(rule.planning_agent_id._decide()[rule.planning_agent_id]['state'])

    def test_train_and_decide(self):
        agents = self._create_agent(seed=1) + self._create_agent(seed=1) + self._create_agent(algorithm='dqn')
        agents.action_train()
        self.assertEqual(set(agents.mapped('state')), {'queued'})
        with self.assertRaises(UserError):
            agents[0].total_steps = 10
        self._run_agents()
        self.assertEqual(set(agents.mapped('state')), {'running'})
        self.assertEqual(agents[0].get_progress()['state'], 'running')
        directories = [agent._get_directory() for agent in agents.sudo()]
        self._wait(agents)
        self._run_agents()
        self.assertEqual(agents.mapped('state'), ['trained'] * 3, agents.mapped('error'))
        self.assertFalse(any(directory.exists() for directory in directories))
        for agent in agents:
            self.assertGreaterEqual(len(agent.learning_curve), 2)
            self.assertEqual(agent.settings['total_steps'], 300)
            self.assertAlmostEqual(agent.cost, agent.results['agent']['cost'])
            self.assertTrue(agent.verdict)
            self.assertIn('Daily Cost', agent.results_table)
            self.assertLess(agent.training_start, agent.validation_start)
            self.assertLess(agent.validation_start, agent.holdout_start)
        # Same seed, same agent.
        self.assertEqual(agents[0].results['agent'], agents[1].results['agent'])
        self.assertEqual(agents[0].learning_curve, agents[1].learning_curve)

        # What is saved is enough to decide, in another process.
        self.env.flush_all()
        self.env.invalidate_all()
        decisions = agents._decide()
        self.assertEqual(set(decisions), set(agents))
        for agent, decision in decisions.items():
            self.assertIn(decision['quantity'], agent.dataset['quantities'])
            self.assertEqual(agent.decision_qty, decision['quantity'])
            self.assertIn('60 Units in stock', agent.decision_text)
            self.assertEqual(agent.decision_unreliable, not decision['reliable'])
        self.assertEqual(decisions[agents[0]], decisions[agents[1]])
        agents[0].sudo().decision_state = {**agents[0].decision_state, 'reliable': False}
        self.assertTrue(agents[0].decision_unreliable)
        self.assertFalse(self.env['purchase.order'].search_count([('company_id', '=', self.company.id)]))

        # What was learnt is dropped with the product it was learnt for.
        agents[0].write({'note': 'Kept', 'product_id': self.screw.id})
        self.assertEqual(agents[0].state, 'trained')
        agents[0].product_id = self.leg
        self.assertEqual(agents[0].state, 'draft')
        self.assertFalse(agents[0].model_file or agents[0].results)

    def test_interruptions(self):
        agent = self._create_agent(total_steps=5_000_000)
        with self.assertRaises(UserError):
            agent.action_decide()
        agent.action_train()
        self._run_agents()
        process = agent.sudo()._get_process()
        self.assertTrue(process)
        # Killed for its memory, or with the whole server.
        process.kill()
        self._wait(agent)
        with mute_logger(LOGGER):
            self._run_agents()
        self.assertEqual(agent.state, 'failed')
        self.assertIn('interrupted', agent.error)

        # A result that cannot be read does not stop the others.
        agent.action_train()
        self._run_agents()
        agent.sudo()._get_process().kill()
        self._wait(agent)
        (agent.sudo()._get_directory() / 'result.json').write_text('{"curve": []}')
        with mute_logger(LOGGER):
            self._run_agents()
        self.assertEqual(agent.state, 'failed')
        self.assertIn('could not be read', agent.error)

        # After a restart, the same number may be that of another process.
        agent.sudo().write({'state': 'running', 'job_token': 'no-such-training', 'job_pid': 1})
        self.assertFalse(agent.sudo()._is_alive())

        agent.sudo().write({'state': 'failed', 'job_token': False, 'job_pid': 0})
        agent.action_train()
        self._run_agents()
        process = agent.sudo()._get_process()
        directory = agent.sudo()._get_directory()
        self.assertTrue(process and directory.exists())
        agent.action_stop()
        self.assertEqual((agent.state, directory.exists()), ('draft', False))
        process.wait(10)

    def test_error_of_the_training(self):
        agent = self._create_agent()
        agent.action_train()
        with patch.object(
                self.registry['replenishment.agent'], '_get_training_settings',
                lambda self: {'total_steps': 10, 'no_such_setting': 1}), mute_logger(LOGGER):
            self._run_agents()
            self._wait(agent)
            self._run_agents()
        self.assertEqual(agent.state, 'failed')
        self.assertIn('no_such_setting', agent.error)


@needs_libraries
@tagged('post_install', '-at_install')
class TestReplenishmentAgentData(PurchasingCommon):

    def test_dataset_from_the_database(self):
        """From the sales and the purchases to the dataset, the last six months left out."""
        for age in range(14, 420, 14):
            self._sell(self.screw, 14, self.today - timedelta(days=age))
        self._buy(self.vendor, [6, 8, 7, 12, 7, 9])  # ordered 300 to 250 days ago
        agent = self.env['replenishment.agent'].create({
            'product_id': self.screw.id, 'warehouse_id': self.warehouse.id})
        agent.state = 'queued'
        with patch.object(self.registry['ir.cron'], '_commit_progress', lambda *args, **kwargs: 1), \
                mute_logger(LOGGER):
            agent._cron_run_trainings()
        self.assertEqual(agent.state, 'failed')
        self.assertIn('days of demand', agent.error)

        tools = 'odoo.addons.stock_demand_forecast.tools.replenishment_dataset'
        with patch(f'{tools}.VALIDATION_DAYS', 60), patch(f'{tools}.MIN_TRAINING_DAYS', 60):
            dataset = agent._get_dataset()
        holdout = replenishment_agent.datasets.get_holdout_start(self.today - timedelta(days=14))
        self.assertEqual(dataset['holdout_start'], holdout.isoformat())
        self.assertEqual(len(dataset['demand']), (holdout - (self.today - timedelta(days=406))).days)
        self.assertAlmostEqual(dataset['daily_demand'], 1, delta=0.2)
        self.assertEqual(dataset['lead_times']['validation'], [6, 8, 7, 12, 7, 9])
        self.assertEqual(dataset['min_quantity'], 10)
        self.assertEqual(dataset['costs']['stockout_per_unit'], self.company.planning_stockout_cost)
