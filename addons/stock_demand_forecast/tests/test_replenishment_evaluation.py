from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.stock_demand_forecast.models.replenishment_evaluation import get_verdict
from odoo.addons.stock_demand_forecast.tests.test_replenishment_agent import LOGGER, AgentCommon
from odoo.addons.stock_demand_forecast.tests.test_replenishment_env import needs_libraries


def make_line(policy, cost, scenario='holdout', **values):
    return {
        'scenario': scenario, 'policy': policy, 'cost': cost, 'holding': cost, 'stockout': 0, 'ordering': 0,
        'served': 0.9, 'days_served': 0.9, 'stock': 10, 'orders': 3, 'seed_costs': [cost], 'seed_count': 1,
        'sequence': ['s_q', 's_s', 'formula', 'q_learning', 'dqn', 'ppo'].index(policy),
        'gap': cost - 2, 'gap_interval': 0.1, 'wins': int(cost < 2), **values}


@tagged('post_install', '-at_install')
class TestReplenishmentComparison(AgentCommon):

    def _create_evaluation(self, product, lines):
        evaluation = self.env['replenishment.evaluation'].create({
            'product_id': product.id, 'warehouse_id': self.warehouse.id})
        evaluation.write({
            'state': 'done', 'runs': 10, 'seeds': 2, 'date_from': '2026-01-01', 'date_to': '2026-06-30',
            'line_ids': [(0, 0, line) for line in lines]})
        return evaluation

    def test_verdict(self):
        self.assertEqual(get_verdict('s_s', 0, 0), 'reference')
        self.assertEqual(get_verdict('ppo', -0.5, 0.2), 'better')
        self.assertEqual(get_verdict('ppo', -0.1, 0.2), 'equal')
        self.assertEqual(get_verdict('ppo', 0.5, 0.2), 'worse')

    def test_comparison(self):
        Evaluation = self.env['replenishment.evaluation']
        self.assertEqual(Evaluation.get_comparison_data()['rows'], [])
        self._create_evaluation(self.screw, [make_line('s_s', 99)])  # replaced by the next one
        for product in (self.screw, self.leg):
            self._create_evaluation(product, [
                make_line('s_s', 2), make_line('ppo', 1, seed_costs=[0.5, 1.5], seed_count=2),
                make_line('s_s', 4, 'stressed')])
        self.env.flush_all()
        data = Evaluation.with_user(self.user).get_comparison_data()
        self.assertEqual([product['id'] for product in data['products']], [self.leg.id, self.screw.id])
        usual, ppo = data['rows']
        self.assertEqual((usual['policy'], usual['cost'], usual['verdict']), ('s_s', 4, 'reference'))
        self.assertEqual((ppo['cost'], ppo['gap'], ppo['gap_rate'], ppo['verdict']), (2, -2, -0.5, 'better'))
        self.assertAlmostEqual(ppo['seed_deviation'], 2 ** 0.5)  # 1 then 3 in all
        self.assertAlmostEqual(ppo['gap_interval'], 0.1 * 2 ** 0.5)
        self.assertEqual(len(data['by_product']), 2)

        data = Evaluation.get_comparison_data(self.screw.id)
        self.assertEqual((data['product_id'], data['rows'][1]['cost'], data['uom']), (self.screw.id, 1, 'Units'))
        self.assertEqual(Evaluation.get_comparison_data(scenario='stressed')['rows'][0]['cost'], 8)

    def test_access(self):
        Evaluation = self.env['replenishment.evaluation'].with_user(self.user)
        evaluation = Evaluation.create({'product_id': self.screw.id, 'warehouse_id': self.warehouse.id})
        for values in ({'state': 'done'}, {'line_ids': [(0, 0, make_line('ppo', 0))]}):
            with self.subTest(values), self.assertRaises(AccessError):
                evaluation.write(values)
        with self.assertRaises(AccessError):
            self.env['replenishment.evaluation.line'].with_user(self.user).create({
                **make_line('ppo', 0), 'evaluation_id': evaluation.id})

    def test_views(self):
        for name in ('replenishment.evaluation', 'replenishment.evaluation.line'):
            self.env[name].with_user(self.user).get_views([(False, 'list'), (False, 'form'), (False, 'search')])

    def test_nothing_to_evaluate(self):
        agent = self._create_agent()
        with self.assertRaisesRegex(UserError, 'Train an agent'):
            agent.action_evaluate()
        evaluation = self._create_evaluation(self.screw, [])
        evaluation.state = 'queued'
        with mute_logger(LOGGER):
            self._run_agents()
        self.assertEqual(evaluation.state, 'failed')
        self.assertIn('no trained agent', evaluation.error)


@needs_libraries
@tagged('post_install', '-at_install')
class TestReplenishmentEvaluation(AgentCommon):

    def test_evaluate(self):
        agents = self._create_agent() + self._create_agent(algorithm='dqn')
        agents.action_train()
        self._run_agents()
        self._wait(agents)
        self._run_agents()
        self.assertEqual(agents.mapped('state'), ['trained'] * 2, agents.mapped('error'))
        dataset = agents[0].dataset
        options = {'seeds': [0, 1], 'runs': 2, 'tuning_runs': 1}
        with patch.object(self.registry['replenishment.evaluation'], '_get_options', lambda self: options):
            action = agents.action_evaluate()
            self.assertEqual(action['res_model'], 'replenishment.evaluation')
            evaluation = self.env['replenishment.evaluation'].search([('product_id', '=', self.screw.id)])
            self.assertEqual((len(evaluation), evaluation.state), (1, 'queued'))
            self._run_agents()
            self.assertEqual(evaluation.state, 'running', evaluation.error)
            self._wait(evaluation)
            self._run_agents()
        self.assertEqual(evaluation.state, 'done', evaluation.error)
        self.assertEqual(len(evaluation.line_ids), 12)
        self.assertEqual(evaluation.date_from, agents[0].holdout_start)
        for line in evaluation.line_ids:
            self.assertEqual(line.seed_count, 2 if line.policy in ('ppo', 'dqn', 'q_learning') else 1)
            self.assertAlmostEqual(line.cost, line.holding + line.stockout + line.ordering, 4)
            self.assertEqual(line.verdict == 'reference', line.policy == 's_s')
        # The agents in use are not touched.
        self.assertEqual(agents[0].dataset, dataset)
        rows = self.env['replenishment.evaluation'].get_comparison_data()['rows']
        self.assertEqual([row['policy'] for row in rows], ['s_q', 's_s', 'formula', 'q_learning', 'dqn', 'ppo'])

        # Trained on other data, they could not be compared.
        agents[1].sudo().dataset = {**dataset, 'daily_demand': 1}
        with self.assertRaisesRegex(UserError, 'the same data'):
            evaluation.sudo()._prepare_job()
