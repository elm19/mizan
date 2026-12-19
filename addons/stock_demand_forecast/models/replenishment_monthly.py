import math
from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..tools import replenishment_dataset as datasets
from .replenishment_evaluation import REFERENCE, RUNS, TUNING_RUNS, get_verdict

# The methods of the app, recalculated every month: `policy: (mode, with the costs and real delays)`.
MONTHLY_METHODS = {
    'history': ('history', False),
    'history_costs': ('history', True),
    'forecast': ('forecast', False),
    'forecast_costs': ('forecast', True),
}
AGENTS = ('dqn', 'ppo')
# From the simplest to the most complex. The agents are the same step.
CANDIDATES = [*MONTHLY_METHODS, *AGENTS]
# Below this share of the cheapest cost, a difference is not worth a more complex method.
SMALL_DIFFERENCE = 0.05


class _Undo(Exception):
    """Ends a calculation that must leave no trace."""


def get_recalculation_dates(first, end):
    """`first`, then the first day of each month until `end`, excluded."""
    dates, day = [first], first.replace(day=1) + relativedelta(months=1)
    while day < end:
        dates.append(day)
        day += relativedelta(months=1)
    return dates


def recommend(costs):
    """The simplest method that is not clearly more expensive than the cheapest one.

    :param costs: for each candidate, `(cost, gap_interval)`: its 95% half-interval against the reference
    :return: the recommended policy, and the cheapest one
    """
    known = [policy for policy in CANDIDATES if policy in costs]
    if not known:
        return False, False
    cheapest = min(known, key=lambda policy: costs[policy][0])
    least, least_interval = costs[cheapest]

    def is_clearly_dearer(policy):
        cost, interval = costs[policy]
        return cost - least > max(math.hypot(interval, least_interval), SMALL_DIFFERENCE * least)

    best = next(policy for policy in known if not is_clearly_dearer(policy))
    if best in AGENTS:
        best = min((policy for policy in AGENTS if policy in costs), key=lambda policy: costs[policy][0])
    return best, cheapest


class ReplenishmentEvaluation(models.Model):
    """The additional comparison: see its protocol in docs/PROGRESS.md.

    It is stored apart from the first evaluation, which it points to and never changes."""
    _inherit = 'replenishment.evaluation'

    original_id = fields.Many2one(
        'replenishment.evaluation', 'First Evaluation', index='btree_not_null', readonly=True, ondelete='cascade',
        help="Set for an additional comparison: the methods recalculated every month, on the same months.")
    recommended_policy = fields.Selection(
        selection='_get_policies', string='Recommended Method', compute='_compute_recommendation')
    recommendation = fields.Char('Reason', compute='_compute_recommendation')

    _one_monthly = models.UniqueIndex(
        '(original_id) WHERE original_id IS NOT NULL', 'This comparison is made once per evaluation.')

    @api.model
    def _get_policies(self):
        return self.env['replenishment.evaluation.line']._fields['policy'].selection

    @api.model
    def _get_method_labels(self):
        """The policies, named as the methods of a product: "PPO" is one of the agents."""
        labels = dict(self._get_policies())
        method = dict(self.env['stock.warehouse.orderpoint']._fields['planning_mode']._description_selection(self.env))
        return {**labels, **{policy: f"{method['agent']} ({labels[policy]})" for policy in AGENTS}}

    # === Run === #

    @api.model
    def action_compare_monthly(self):
        """Queue the additional comparison of each product, once: one that is done is not run again."""
        self.check_access('write')
        self.env['replenishment.agent']._check_libraries()
        originals = self._get_latest(self.search([
            ('company_id', '=', self.env.company.id), ('state', '=', 'done'), ('original_id', '=', False)]))
        if not originals:
            raise UserError(_("Evaluate the agents first: this comparison uses the same months."))
        Evaluation = self.sudo()
        known = Evaluation.search([('original_id', 'in', originals.ids)])
        missing = Evaluation.create([{
            'product_id': original.product_id.id,
            'warehouse_id': original.warehouse_id.id,
            'original_id': original.id,
        } for original in originals - known.original_id])
        waiting = missing | known.filtered(lambda evaluation: evaluation.state in ('draft', 'failed'))
        if waiting:
            waiting.action_start()
        return len(waiting)

    @api.model
    def _get_latest(self, evaluations):
        """The last evaluation of each product. They are given the last one first."""
        latest = self.browse()
        for evaluation in evaluations:
            if evaluation.product_id not in latest.product_id:
                latest += evaluation
        return latest

    def _prepare_job(self):
        if self.original_id:
            return 'compare', self._prepare_monthly_job(), {}
        return super()._prepare_job()

    def _get_monthly_options(self):
        return {'runs': RUNS, 'tuning_runs': TUNING_RUNS}

    def _prepare_monthly_job(self, period='holdout'):
        """
        :param period: 'holdout', or 'validation' to test the code without reading the last months
        """
        self.ensure_one()
        original = self.original_id
        agent = next(iter(self._get_agents().values()), None)
        if not agent:
            raise UserError(_("The product has no trained agent."))
        dataset, data = agent.dataset, agent._get_replenishment_data()
        if any(abs(dataset['costs'][name] - data['costs'][name]) > 1e-9 for name in dataset['costs']):
            raise UserError(_("The costs of the product changed since the first evaluation: they cannot be compared."))
        start = date.fromisoformat(dataset['start'])
        evaluation = datasets.add_holdout(dataset, data) if period == 'holdout' else dataset
        first, end = evaluation[period]
        first_date, end_date = start + timedelta(days=first), start + timedelta(days=end)
        if period == 'holdout' and (first_date, end_date - timedelta(days=1)) != (original.date_from, original.date_to):
            raise UserError(_("The months to play are no longer those of the first evaluation."))
        reference = original.line_ids.filtered(
            lambda line: line.policy == REFERENCE and line.scenario == 'holdout').levels
        dates = get_recalculation_dates(first_date, end_date)
        days = [(day - start).days for day in dates]
        receipts = list(zip(data['lead_time']['observed_on'], data['lead_time']['observed_days']))
        return {
            **self._get_monthly_options(),
            'scenarios': ['holdout', 'stressed'] if period == 'holdout' else [period],
            # Only the agents look at the forecast of the dataset.
            'evaluation': {**evaluation, 'forecast': []},
            'reference': [int(level) for level in reference.split(' / ')],
            'schedules': self._get_monthly_levels(dates, days),
            'tunings': [{
                'day': day,
                'dataset': datasets.build_tuning_dataset(
                    evaluation, day,
                    [delay for received_on, delay in receipts if received_on < on.isoformat()],
                    data['lead_time']['configured_days']),
            } for on, day in zip(dates, days)],
        }

    def _get_monthly_levels(self, dates, days):
        """The Min and the Max that each method would have calculated at each date, from what was
        known then. The code of the app runs with another "today", and all it wrote is undone."""
        self.ensure_one()
        levels = {policy: [] for policy in MONTHLY_METHODS}
        for on, day in zip(dates, days):
            try:
                with self.env.cr.savepoint():
                    Rule = self.env['stock.warehouse.orderpoint'].with_context(
                        planning_today=fields.Date.to_string(on))
                    rules = Rule.search([
                        ('product_id', '=', self.product_id.id), ('warehouse_id', '=', self.warehouse_id.id),
                    ], order='id')
                    rule = (rules.filtered(lambda rule: rule.planning_mode != 'manual') or rules)[:1]
                    model = self.company_id._get_default_forecast_model()

                    def get_virtual(mode, use_costs):
                        virtual = Rule._get_virtual(self.product_id, self.warehouse_id, rule, mode, use_costs)
                        if mode == 'forecast':
                            virtual.planning_model_id = model
                        return virtual

                    for policy, (mode, use_costs) in MONTHLY_METHODS.items():
                        if mode == 'forecast':
                            get_virtual(mode, use_costs)._find_forecasts(create=True)._train(origin='scheduled')
                        # After the training, which empties the cache where this rule lives.
                        virtual = get_virtual(mode, use_costs)
                        values = virtual._get_levels(virtual._get_demand_profile())
                        if not values:
                            raise UserError(_("There were not enough sales on %s.", on))
                        levels[policy].append([day, [values['product_min_qty'], values['product_max_qty']]])
                    raise _Undo
            except _Undo:
                pass
        return levels

    def _save_result(self, directory, result):
        if not self.original_id:
            return super()._save_result(directory, result)
        job = self._read_json(directory / 'job.json')
        start = date.fromisoformat(job['evaluation']['start'])
        original = self.original_id.line_ids.filtered(lambda line: line.policy == REFERENCE).grouped('scenario')
        policies = [name for name, _label in self._get_policies()]
        reference = {line['scenario']: line['cost'] for line in result['lines'] if line['policy'] == REFERENCE}
        for scenario, cost in reference.items():
            if abs(cost - original[scenario].cost) > 1e-6:
                return self._fail(_(
                    "The Min-Max of the first evaluation costs %(new)s in this simulation, and %(old)s in the first "
                    "one: the results would not be comparable.", new=cost, old=original[scenario].cost))
        names = ('days', 'runs', 'deviation', 'error')
        price = self.product_id.with_company(self.company_id).standard_price
        schedules = {**result['schedules'], REFERENCE: [[job['evaluation']['holdout'][0], job['reference']]]}

        def describe(schedule):
            """The first and the last levels. All of them are in `schedule`."""
            return ' → '.join(dict.fromkeys(
                f'{levels[0]:g} / {levels[1]:g}' for _day, levels in (schedule[0], schedule[-1])))

        return self.write({
            'state': 'done',
            'progress': 100,
            'error': False,
            'evaluated_on': fields.Datetime.now(),
            'duration': result['duration'],
            'date_from': self.original_id.date_from,
            'date_to': self.original_id.date_to,
            'runs': job['runs'],
            'seeds': self.original_id.seeds,
            'line_ids': [fields.Command.clear(), *(fields.Command.create({
                **{name: value for name, value in line.items() if name not in names},
                'sequence': policies.index(line['policy']),
                'run_deviation': line['deviation'],
                'seed_count': 1,
                'gap_rate': line['gap'] / reference[line['scenario']] if reference[line['scenario']] else 0,
                'schedule': [
                    {'date': (start + timedelta(days=day)).isoformat(), 'levels': levels}
                    for day, levels in schedules[line['policy']]],
                'levels': describe(schedules[line['policy']]),
                'stock_value': line['stock'] * price,
                'verdict': get_verdict(line['policy'], line['gap'], line['gap_interval']),
            }) for line in result['lines'])],
        })

    # === Recommendation === #

    def _get_monthly_lines(self, scenario='holdout'):
        """The lines of the comparison, and those of the agents in the first evaluation."""
        self.ensure_one()
        return self.line_ids.filtered(lambda line: line.scenario == scenario) | self.original_id.line_ids.filtered(
            lambda line: line.scenario == scenario and line.policy in AGENTS)

    @api.depends('line_ids.cost', 'original_id.line_ids.cost')
    def _compute_recommendation(self):
        labels = self._get_method_labels()
        for evaluation in self:
            lines = evaluation._get_monthly_lines().grouped('policy') if evaluation.original_id else {}
            best, cheapest = recommend({policy: (line.cost, line.gap_interval) for policy, line in lines.items()})
            evaluation.recommended_policy = best
            if not best:
                evaluation.recommendation = False
                continue
            money = evaluation.company_id.currency_id.format
            simpler = [] if best not in lines else [
                policy for policy in CANDIDATES[:CANDIDATES.index(best)]
                if policy in lines and not (best in AGENTS and policy in AGENTS)]
            if best != cheapest:
                evaluation.recommendation = _(
                    "%(best)s cost %(cost)s a day, and the cheapest, %(cheapest)s, %(least)s: the difference is "
                    "small or uncertain, so the simplest is preferred.",
                    best=labels[best], cost=money(lines[best].cost),
                    cheapest=labels[cheapest], least=money(lines[cheapest].cost))
            elif not simpler:
                evaluation.recommendation = _(
                    "%(best)s is the simplest method, and it was also the cheapest: %(cost)s a day.",
                    best=labels[best], cost=money(lines[best].cost))
            else:
                other = min(simpler, key=lambda policy: lines[policy].cost)
                evaluation.recommendation = _(
                    "%(best)s cost %(cost)s a day, clearly less than every simpler method: the best of them, "
                    "%(other)s, cost %(more)s.",
                    best=labels[best], cost=money(lines[best].cost),
                    other=labels[other], more=money(lines[other].cost))

    @api.model
    def _get_recommendations(self, products):
        """The additional comparison of each product, as far as there is one."""
        evaluations = self.search([
            ('product_id', 'in', products.ids), ('company_id', '=', self.env.company.id), ('state', '=', 'done'),
            ('original_id', '!=', False)])
        return self._get_latest(evaluations).grouped('product_id')


class ReplenishmentEvaluationLine(models.Model):
    _inherit = 'replenishment.evaluation.line'

    schedule = fields.Json('Levels by Date', help="For the policies recalculated every month.")


class ProductProduct(models.Model):
    _inherit = 'product.product'

    planning_recommended_policy = fields.Char('Recommended Method', compute='_compute_planning_recommendation')
    planning_recommendation = fields.Char('Why This Method', compute='_compute_planning_recommendation')
    planning_follows_recommendation = fields.Boolean(compute='_compute_planning_recommendation')

    @api.depends_context('company')
    def _compute_planning_recommendation(self):
        Evaluation = self.env['replenishment.evaluation']
        evaluations = Evaluation._get_recommendations(self)
        labels = Evaluation._get_method_labels()
        for product in self:
            evaluation = evaluations.get(product._origin, Evaluation)
            best = evaluation.recommended_policy
            mode, use_costs = MONTHLY_METHODS.get(best, ('agent', False))
            if mode == 'agent':
                follows = product.planning_mode == 'agent' and product.planning_agent_id.algorithm == best
            else:
                follows = product.planning_mode == mode and product.planning_use_costs == use_costs
            product.planning_recommended_policy = best and labels[best]
            product.planning_recommendation = evaluation.recommendation
            product.planning_follows_recommendation = not best or follows
