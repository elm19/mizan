from datetime import date, timedelta
from statistics import fmean, stdev

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from ..tools import replenishment_dataset as datasets
from .replenishment_agent import ALGORITHMS
from .replenishment_job import BUSY

# Fixed before the first evaluation: see the protocol in docs/PROGRESS.md.
SEEDS = [0, 1, 2, 3, 4]
RUNS = 300
TUNING_RUNS = 120
SCENARIOS = [
    ('holdout', 'Real Delays'),
    ('stressed', 'More Irregular Delays'),
]
POLICIES = [
    ('s_q', 'Static (s, Q)'),
    ('s_s', 'Static (s, S): Min-Max'),
    ('formula', 'Usual Min-Max, Not Tuned'),
    ('q_learning', 'Tabular Q-Learning'),
    ('dqn', 'DQN'),
    ('ppo', 'PPO'),
    # Recalculated every month, in the additional comparison.
    ('history', 'Sales History'),
    ('history_costs', 'Sales History + Costs and Real Delays'),
    ('forecast', 'Demand Forecast'),
    ('forecast_costs', 'Demand Forecast + Costs and Real Delays'),
    ('s_s_monthly', 'Tuned Min-Max, Every Month'),
]
# Rows of the additional comparison: the methods, the agents, then the yardsticks.
MONTHLY_ORDER = ['history', 'history_costs', 'forecast', 'forecast_costs', 'dqn', 'ppo', 's_s', 's_s_monthly']
REFERENCE = 's_s'
VERDICTS = [
    ('reference', 'Reference'),
    ('better', 'Cheaper'),
    ('equal', 'No Clear Difference'),
    ('worse', 'More Expensive'),
]
AMOUNTS = ['cost', 'holding', 'stockout', 'ordering']
CREATION_FIELDS = {'product_id', 'warehouse_id'}


def get_verdict(policy, gap, interval):
    if policy == REFERENCE:
        return 'reference'
    return 'better' if gap + interval < 0 else 'worse' if gap - interval > 0 else 'equal'


class ReplenishmentEvaluation(models.Model):
    """The policies of one product compared on the months held out of the trainings.

    The process trains the agents again with other seeds, on the same data, to tell the algorithm
    from the luck of one training: see `rl/evaluation.py`.
    """
    _name = 'replenishment.evaluation'
    _inherit = ['replenishment.job']
    _description = 'Evaluation of the Replenishment Policies'
    _order = 'id desc'
    _rec_name = 'product_id'

    product_id = fields.Many2one('product.product', required=True, index=True, ondelete='cascade')
    warehouse_id = fields.Many2one('stock.warehouse', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='warehouse_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    state = fields.Selection([
        ('draft', 'Draft'),
        ('queued', 'Waiting'),
        ('running', 'Running'),
        ('done', 'Done'),
        ('failed', 'Failed'),
    ], default='draft', required=True, readonly=True, copy=False, index=True)
    evaluated_on = fields.Datetime(readonly=True, copy=False)
    date_from = fields.Date('Held-Out Months From', readonly=True, copy=False)
    date_to = fields.Date('To', readonly=True, copy=False)
    runs = fields.Integer('Simulations', readonly=True, copy=False, aggregator=False)
    seeds = fields.Integer('Trainings per Algorithm', readonly=True, copy=False, aggregator=False)
    line_ids = fields.One2many('replenishment.evaluation.line', 'evaluation_id', readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._check_written(vals)
        return super().create(vals_list)

    def write(self, vals):
        self._check_written(vals)
        return super().write(vals)

    @api.model
    def _check_written(self, vals):
        """The results are only written by the evaluations: nobody can make them up."""
        if not self.env.su and vals.keys() - CREATION_FIELDS:
            raise AccessError(_("The results of an evaluation cannot be edited."))

    # === Actions === #

    def action_start(self):
        self.check_access('write')
        self.env['replenishment.agent']._check_libraries()
        self.filtered(lambda e: e.state in ('draft', 'failed')).sudo().write({
            'state': 'queued', 'progress': 0, 'error': False})
        self._trigger_runner()
        return True

    def action_stop(self):
        self.check_access('write')
        evaluations = self.sudo().filtered(lambda e: e.state in BUSY)
        evaluations._clean_up()
        evaluations.write({'state': 'draft', 'progress': 0})
        return True

    # === Work === #

    def _get_agents(self):
        """The last trained agent of each algorithm."""
        self.ensure_one()
        agents = self.env['replenishment.agent'].search([
            ('product_id', '=', self.product_id.id), ('warehouse_id', '=', self.warehouse_id.id),
            ('state', '=', 'trained')], order='trained_on desc, id desc')
        result = {algorithm: agents.filtered(lambda a: a.algorithm == algorithm)[:1] for algorithm, _name in ALGORITHMS}
        return {algorithm: agent for algorithm, agent in result.items() if agent}

    def _get_options(self):
        return {'seeds': SEEDS, 'runs': RUNS, 'tuning_runs': TUNING_RUNS}

    def _prepare_job(self):
        agents = self._get_agents()
        if not agents:
            raise UserError(_("The product has no trained agent."))
        first = next(iter(agents.values()))
        dataset = first.dataset
        if any(agent.dataset != dataset for agent in agents.values()):
            raise UserError(_(
                "The agents of this product did not learn from the same data: train them again "
                "together, otherwise they cannot be compared."))
        data = first._get_replenishment_data()
        options = self._get_options()
        return 'evaluate', {
            **options,
            'dataset': dataset,
            'evaluation': datasets.add_holdout(dataset, data),
            'agents': {algorithm: agent.settings for algorithm, agent in agents.items()},
            'q_learning': self._get_q_learning_levels(first, data, len(options['seeds'])),
        }, {
            f'{algorithm}.pt': agent.with_context(bin_size=False).model_file.content
            for algorithm, agent in agents.items()
        }

    def _get_q_learning_levels(self, agent, data, count):
        """The levels of the existing tabular method, then those it finds with other seeds."""
        dataset = agent.dataset
        usual = dataset['baselines']['q_learning']
        cycle_days, service_level = agent._get_planning_context()
        levels = [
            datasets.get_baselines(
                dataset['demand'][:dataset['training'][1]], datasets.get_protection_days(data),
                cycle_days, service_level, seed=dataset['product']['id'] + seed)['q_learning']
            for seed in range(count)
        ]
        # The settings of the rule have changed since the training: the others would not be comparable.
        return levels if levels[0] == usual else [usual]

    def _save_result(self, directory, result):
        job = self._read_json(directory / 'job.json')
        evaluation = job['evaluation']
        first, end = evaluation['holdout']
        start = date.fromisoformat(evaluation['start'])
        reference = {line['scenario']: line['cost'] for line in result['lines'] if line['policy'] == REFERENCE}
        policies = [name for name, _label in POLICIES]
        names = ('days', 'runs', 'deviation', 'error', 'levels')
        self.write({
            'state': 'done',
            'progress': 100,
            'error': False,
            'evaluated_on': fields.Datetime.now(),
            'duration': result['duration'],
            'date_from': start + timedelta(days=first),
            'date_to': start + timedelta(days=end - 1),
            'runs': job['runs'],
            'seeds': len(job['seeds']),
            'line_ids': [fields.Command.clear(), *(fields.Command.create({
                **{name: value for name, value in line.items() if name not in names},
                'sequence': policies.index(line['policy']),
                'run_deviation': line['deviation'],
                'seed_count': len(line['seed_costs']),
                'gap_rate': line['gap'] / reference[line['scenario']] if reference[line['scenario']] else 0,
                'levels': ' / '.join(f'{level:g}' for level in line['levels'] or []),
                'stock_value': line['stock'] * self.product_id.with_company(self.company_id).standard_price,
                'verdict': get_verdict(line['policy'], line['gap'], line['gap_interval']),
            }) for line in result['lines'])],
        })

    # === Screen === #

    @api.model
    def get_comparison_data(self, product_id=False, scenario='holdout', monthly=False):
        """What the comparison screen displays: one product, or all of them together.

        The costs are added up, seed by seed. The service levels are averaged over the products,
        whose units cannot be added.

        :param monthly: the additional comparison, with the agents of the first evaluation, rather
            than the first evaluation itself
        """
        evaluations = self.search([
            ('company_id', '=', self.env.company.id), ('state', '=', 'done'),
            ('original_id', '!=' if monthly else '=', False)])
        latest = self._get_latest(evaluations).sorted(lambda e: e.product_id.display_name)
        shown = latest.filtered(lambda e: e.product_id.id == product_id) or latest
        get_lines = {
            evaluation: evaluation._get_monthly_lines(scenario) if monthly
            else evaluation.line_ids.filtered(lambda line: line.scenario == scenario)
            for evaluation in latest}
        lines = self.env['replenishment.evaluation.line'].union(get_lines[evaluation] for evaluation in shown)
        all_policies = lines.sorted(
            lambda line: MONTHLY_ORDER.index(line.policy) if monthly else line.sequence).grouped('policy')
        labels, verdicts = dict(POLICIES), dict(VERDICTS)
        # Only the policies that were played for every product can be added up.
        rows = [
            {'policy': policy, 'label': labels[policy], **self._add_up(policy, policy_lines, all_policies)}
            for policy, policy_lines in all_policies.items() if len(policy_lines) == len(shown)
        ]
        for row in rows:
            row['verdict_label'] = verdicts[row['verdict']]
        return {
            'products': [{'id': e.product_id.id, 'name': e.product_id.display_name} for e in latest],
            'product_id': shown.product_id.id if len(shown) == 1 else False,
            'is_monthly': monthly,
            'monthly_state': self._get_monthly_state(),
            'scenario': scenario,
            'scenarios': [{'id': name, 'label': label} for name, label in SCENARIOS],
            'currency_id': self.env.company.currency_id.id,
            'date_from': min(shown.mapped('date_from'), default=False) and min(shown.mapped('date_from')).isoformat(),
            'date_to': max(shown.mapped('date_to'), default=False) and max(shown.mapped('date_to')).isoformat(),
            'runs': min(shown.mapped('runs'), default=0),
            'seeds': min(shown.mapped('seeds'), default=0),
            'uom': shown.product_id.uom_id.name if len(shown) == 1 else False,
            'rows': rows,
            'by_product': [{
                'id': evaluation.product_id.id,
                'name': evaluation.product_id.display_name,
                'recommended': monthly and self._get_method_labels().get(evaluation.recommended_policy),
                'recommendation': monthly and evaluation.recommendation,
                'method_in_use': monthly and self._get_method_in_use(evaluation.product_id),
                'policies': {
                    line.policy: {
                        'cost': line.cost, 'gap_rate': line.gap_rate, 'verdict': line.verdict,
                        'served': line.served, 'wins': line.wins, 'seeds': line.seed_count,
                    } for line in get_lines[evaluation]},
            } for evaluation in latest],
        }

    @api.model
    def _get_monthly_state(self):
        """How far the additional comparison is: 'none', 'running' or 'done'."""
        monthly = self.search([('company_id', '=', self.env.company.id), ('original_id', '!=', False)])
        if any(evaluation.state in BUSY for evaluation in monthly):
            return 'running'
        return 'done' if any(evaluation.state == 'done' for evaluation in monthly) else 'none'

    @api.model
    def _get_method_in_use(self, product):
        rule = product.planning_rule_id
        if not rule:
            return _("None")
        label = dict(rule._fields['planning_mode']._description_selection(self.env))[rule.planning_mode]
        if rule.planning_mode == 'agent':
            return f"{label} ({dict(ALGORITHMS).get(rule.planning_agent_id.algorithm, '')})"
        return label + (' + ' + _("Costs and Real Delays") if rule._uses_costs() else '')

    @api.model
    def _add_up(self, policy, lines, all_policies):
        reference = all_policies[REFERENCE]
        total, usual = sum(lines.mapped('cost')), sum(reference.mapped('cost'))
        gap = total - usual
        if len(lines) == 1:
            interval, deviation = lines.gap_interval, lines.seed_deviation
        else:
            # The products do not share their luck: the variances add up.
            interval = sum(line.gap_interval ** 2 for line in lines) ** 0.5
            seeds = [sum(costs) for costs in zip(*(
                line.seed_costs * (max(lines.mapped('seed_count')) if line.seed_count == 1 else 1) for line in lines))]
            deviation = stdev(seeds) if len(seeds) > 1 else 0.0
        return {
            **{name: sum(lines.mapped(name)) for name in (*AMOUNTS, 'orders', 'stock_value')},
            'stock': lines.stock if len(lines) == 1 else False,
            'served': fmean(lines.mapped('served')),
            'days_served': fmean(lines.mapped('days_served')),
            'blind': fmean(lines.mapped('blind')),
            'levels': lines.levels if len(lines) == 1 else False,
            'seed_count': max(lines.mapped('seed_count')),
            'seed_deviation': deviation,
            'run_deviation': sum(line.run_deviation ** 2 for line in lines) ** 0.5,
            'gap': gap,
            'gap_interval': interval,
            'gap_rate': gap / usual if usual else 0.0,
            'wins': lines.wins if len(lines) == 1 else False,
            'verdict': get_verdict(policy, gap, interval),
        }


class ReplenishmentEvaluationLine(models.Model):
    """One policy in one scenario. The costs are per day, in the currency of the company."""
    _name = 'replenishment.evaluation.line'
    _description = 'Result of a Replenishment Policy'
    _order = 'evaluation_id desc, scenario, sequence'
    _rec_name = 'policy'

    evaluation_id = fields.Many2one('replenishment.evaluation', required=True, index=True, ondelete='cascade')
    product_id = fields.Many2one(related='evaluation_id.product_id', store=True, index=True)
    company_id = fields.Many2one(related='evaluation_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    scenario = fields.Selection(SCENARIOS, required=True)
    policy = fields.Selection(POLICIES, required=True)
    sequence = fields.Integer()
    levels = fields.Char(
        help="Minimum and quantity of (s, Q), minimum and maximum of the others.")
    cost = fields.Float('Daily Cost', help="Storage, stockouts and orders, per day.")
    holding = fields.Float('Storage')
    stockout = fields.Float('Stockouts')
    ordering = fields.Float('Orders')
    served = fields.Float('Demand Served', aggregator='avg', help="Share of the units asked for that were in stock.")
    days_served = fields.Float('Days Without Stockout', aggregator='avg')
    stock = fields.Float('Average Stock', digits='Product Unit', aggregator=False)
    stock_value = fields.Float('Value of the Stock')
    orders = fields.Float('Orders Placed', digits=(16, 1), help="During the whole period, on average.")
    run_deviation = fields.Float(
        'Spread of the Delays', aggregator='avg',
        help="Standard deviation of the daily cost between the simulations: the luck of the delays.")
    seed_count = fields.Integer('Trainings', aggregator=False)
    seed_deviation = fields.Float(
        'Spread of the Trainings', aggregator='avg',
        help="Standard deviation of the daily cost between the trainings: the luck of the algorithm.")
    seed_costs = fields.Json('Cost of Each Training')
    gap = fields.Float('Gap to the Min-Max', help="Negative: cheaper than the tuned Min-Max.")
    gap_interval = fields.Float(
        'Uncertainty of the Gap', aggregator=False,
        help="Half of the 95% interval. A gap smaller than this may come from luck.")
    gap_rate = fields.Float('Gap (%)', aggregator='avg')
    wins = fields.Integer(
        'Cheaper Trainings', aggregator=False, help="How many of the trainings cost less than the tuned Min-Max.")
    blind = fields.Float(
        'Blind Days', aggregator='avg',
        help="Share of the days when the agent would order nothing even with an empty stock. In real "
             "decisions, the Min-Max replaces it on these days; here it plays alone.")
    verdict = fields.Selection(VERDICTS)
