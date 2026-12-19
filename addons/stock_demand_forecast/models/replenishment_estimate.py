from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..tools import replenishment_dataset as datasets
from .product_planning import SHORT_SHELF_LIFE_DAYS
from .replenishment_job import BUSY
from .stock_orderpoint import COMPUTED_MODES, PLANNING_MODES

# What is played for each method: the last days of demand, as many times.
ESTIMATE_DAYS = 180
ESTIMATE_RUNS = 100
MODE_LABELS = dict(PLANNING_MODES)
# From the simplest to the smartest: `(method, mode, with the costs and the real delays)`.
METHODS = [
    ('manual', 'manual', False),
    ('history', 'history', False),
    ('history_costs', 'history', True),
    ('forecast', 'forecast', False),
    ('forecast_costs', 'forecast', True),
    ('agent', 'agent', False),
]
METHOD_LABELS = [
    (method, MODE_LABELS[mode] + (' + Costs and Real Delays' if use_costs else ''))
    for method, mode, use_costs in METHODS
]


class ReplenishmentEstimate(models.Model):
    """What each method would cost for a product, with its present settings.

    It is an estimate, not a proof: the Min and the Max are calculated from the same sales that are
    played. The fair comparison, on months that nothing was calculated from, is the one of
    `replenishment.evaluation`.
    """
    _name = 'replenishment.estimate'
    _description = 'Estimated Cost of the Replenishment Methods'
    _order = 'product_id, id'
    _rec_name = 'product_id'

    product_id = fields.Many2one('product.product', required=True, index=True, readonly=True, ondelete='cascade')
    warehouse_id = fields.Many2one('stock.warehouse', required=True, readonly=True, ondelete='cascade')
    company_id = fields.Many2one(related='warehouse_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    uom_id = fields.Many2one(related='product_id.uom_id')
    run_id = fields.Many2one('replenishment.estimate.run', 'Calculation', readonly=True, ondelete='set null')
    is_running = fields.Boolean(compute='_compute_is_running')
    estimated_on = fields.Datetime(readonly=True)
    reason = fields.Char('Not Available', readonly=True, help="Why no cost could be estimated.")
    line_ids = fields.One2many('replenishment.estimate.line', 'estimate_id', 'Methods', readonly=True)

    # What every method faced.
    days = fields.Integer('Days Played', readonly=True, aggregator=False)
    runs = fields.Integer('Times Played', readonly=True, aggregator=False)
    date_from = fields.Date('Demand From', readonly=True)
    date_to = fields.Date('To', readonly=True)
    daily_demand = fields.Float('Demand a Day', digits=(16, 1), readonly=True, aggregator=False)
    supply_kind = fields.Selection([
        ('buy', 'Purchased'),
        ('manufacture', 'Manufactured'),
        ('other', 'Other'),
    ], 'Obtained', readonly=True)
    delay_days = fields.Float('Average Delay', digits=(16, 1), readonly=True, aggregator=False)
    delay_deviation = fields.Float('Deviation of the Delay', digits=(16, 1), readonly=True, aggregator=False)
    signature = fields.Json(readonly=True, help="The settings that were estimated.")
    is_outdated = fields.Boolean(
        'Outdated', compute='_compute_is_outdated', help="The settings of the product changed since.")

    _one_per_product = models.Constraint(
        'UNIQUE (product_id, warehouse_id)', 'A product is estimated once per warehouse.')

    @api.depends('run_id.state')
    def _compute_is_running(self):
        for estimate in self:
            estimate.is_running = estimate.run_id.sudo().state in BUSY

    @api.depends('signature')
    def _compute_is_outdated(self):
        rules = self._get_rules()
        for estimate in self:
            estimate.is_outdated = bool(estimate.signature) and \
                estimate.signature != estimate._get_signature(rules[estimate])

    def _get_rules(self):
        """The rule of each product, possibly empty."""
        Rule = self.env['stock.warehouse.orderpoint']
        found = Rule.search([
            ('product_id', 'in', self.product_id.ids), ('warehouse_id', 'in', self.warehouse_id.ids),
        ], order='id').grouped(lambda rule: (rule.product_id, rule.warehouse_id))
        result = {}
        for estimate in self:
            rules = found.get((estimate.product_id, estimate.warehouse_id), Rule)
            result[estimate] = (rules.filtered(lambda rule: rule.planning_mode != 'manual') or rules)[:1]
        return result

    def _get_signature(self, rule):
        """Everything that the estimate depends on and that a person can change."""
        self.ensure_one()
        costs = (rule or self._get_virtual_rule(rule, 'history'))._get_costs()
        return {
            'mode': rule.planning_mode or False,
            'use_costs': rule.planning_use_costs,
            'policy': rule.planning_policy or False,
            'levels': [rule.product_min_qty, rule.product_max_qty],
            'cycle_days': rule and rule._get_planning_days(),
            'service_level': rule.planning_service_level,
            'model': rule.planning_model_id.id,
            'agent': rule.planning_agent_id.id,
            'costs': {name: round(value, 9) for name, value in costs.items()},
        }

    # === Methods === #

    def _get_virtual_rule(self, rule, mode, use_costs=False):
        self.ensure_one()
        return self.env['stock.warehouse.orderpoint']._get_virtual(
            self.product_id, self.warehouse_id, rule, mode, use_costs)

    def _get_current_method(self, rule):
        for method, mode, use_costs in METHODS:
            if rule.planning_mode == mode and (mode not in COMPUTED_MODES or rule.planning_use_costs == use_costs):
                return method
        return False

    def _prepare_methods(self, rule, agent):
        """Return, for each method, the `levels` or the `agent` to play, or the `reason` why it
        cannot be."""
        self.ensure_one()
        current = self._get_current_method(rule)
        result = []
        for method, mode, use_costs in METHODS:
            values = {'method': method, 'is_current': method == current}
            if mode == 'manual':
                if method != current:
                    values['reason'] = _("Only known when you enter the Min and the Max yourself.")
                elif rule.product_max_qty <= 0:
                    values['reason'] = _("No Min and Max were entered.")
                else:
                    values['levels'] = [rule.product_min_qty, rule.product_max_qty]
            elif mode == 'agent':
                if agent:
                    values['agent'] = agent
                else:
                    values['reason'] = _("No agent was trained for this product.")
            elif method == current and rule.planning_updated_on and rule.product_max_qty:
                # What is really applied today, even if it is to be computed again.
                values['levels'] = [rule.product_min_qty, rule.product_max_qty]
            else:
                virtual = self._get_virtual_rule(rule, mode, use_costs)
                if virtual._get_planning_status() == 'to_train':
                    values['reason'] = _(
                        "The model “%s” was never trained for this product.", virtual.planning_model_id.name)
                else:
                    levels = virtual._get_levels(virtual._get_demand_profile())
                    if levels.get('product_max_qty'):
                        values['levels'] = [levels['product_min_qty'], levels['product_max_qty']]
                    else:
                        values['reason'] = _("There are not enough sales to calculate a Min and a Max.")
            result.append(values)
        return result

    def _prepare(self):
        """Return what the process needs to play every method of the product, all with the same
        demand, delays and costs, and the files of the agent.

        :raise UserError: the product cannot be simulated
        """
        self.ensure_one()
        rule = self._get_rules()[self]
        virtual = rule or self._get_virtual_rule(rule, 'history')
        product = self.product_id.with_company(self.company_id)
        policy = {'planning_policy': rule.planning_policy, 'planning_shelf_life_days': rule.planning_shelf_life_days} \
            if rule else product._get_default_policy()
        if policy['planning_policy'] == 'fresh' or 0 < policy['planning_shelf_life_days'] <= SHORT_SHELF_LIFE_DAYS:
            raise UserError(_(
                "Not available: the simulator does not make the products expire, so its costs would be wrong for "
                "a short shelf life."))
        if not product.is_storable:
            raise UserError(_("Not available: the inventory of the product is not tracked."))
        agent = rule.planning_agent_id if rule.planning_mode == 'agent' else self.env['replenishment.agent']
        agent = (agent or self.env['replenishment.agent']._get_default_agent(self.product_id, self.warehouse_id)).filtered(
            lambda agent: agent.state == 'trained')
        agent = agent.sudo().with_context(bin_size=False)
        supply = virtual._get_supply()
        data = self.product_id._get_replenishment_data(self.warehouse_id, horizon_days=1)
        try:
            dataset = datasets.build_estimate_dataset(data, supply, agent.dataset, ESTIMATE_DAYS)
        except datasets.NotEnoughData as error:
            raise UserError(_("Not available: %s", error)) from None
        methods = self._prepare_methods(rule, agent)
        files = {}
        for values in methods:
            if values.pop('agent', False):
                name = f'{agent.id}.pt'
                results = agent.results or {}
                values.update(
                    algorithm=agent.algorithm, model=name, settings={'net_arch': agent.settings['net_arch']},
                    agent_id=agent.id, levels=results.get('tuned', results.get('formula', {})).get('levels'))
                files[name] = agent.model_file.content
        delays = dataset['lead_times']['estimate']
        mean = sum(delays) / len(delays)
        return {
            'estimate_id': self.id,
            'dataset': dataset,
            'methods': methods,
            'values': {
                'supply_kind': supply['kind'],
                'delay_days': mean,
                'delay_deviation': (sum((delay - mean) ** 2 for delay in delays) / len(delays)) ** 0.5,
                'signature': self._get_signature(rule),
            },
        }, files

    def _save(self, job, results):
        self.ensure_one()
        dataset = job['dataset']
        first, end = dataset['estimate']
        start = fields.Date.to_date(dataset['start'])
        played = dataset['demand'][first:end]
        lines = []
        for sequence, (method, result) in enumerate(zip(job['methods'], results)):
            vals = {
                'sequence': sequence,
                'method': method['method'],
                'is_current': method['is_current'],
                'agent_id': method.get('agent_id'),
                'reason': method.get('reason') or result.get('error'),
                'is_available': 'cost' in result,
            }
            if 'cost' in result:
                vals.update({name: result[name] for name in (
                    'cost', 'holding', 'stockout', 'ordering', 'served', 'stock', 'orders')})
                if not method.get('agent_id'):
                    vals.update(minimum=method['levels'][0], maximum=method['levels'][1])
            lines.append(fields.Command.create(vals))
        self.write({
            **job['values'],
            'reason': False,
            'estimated_on': fields.Datetime.now(),
            'days': end - first,
            'runs': ESTIMATE_RUNS,
            'date_from': start + timedelta(days=first),
            'date_to': start + timedelta(days=end - 1),
            'daily_demand': sum(played) / len(played),
            'line_ids': [fields.Command.clear(), *lines],
        })

    def _save_reason(self, reason):
        """No number rather than a wrong one."""
        self.ensure_one()
        self.write({
            'reason': reason,
            'estimated_on': fields.Datetime.now(),
            'signature': self._get_signature(self._get_rules()[self]),
            'line_ids': [fields.Command.clear()],
        })

    # === Actions === #

    def action_estimate(self):
        return self.product_id.action_estimate_costs()

    def action_open_planning(self):
        self.ensure_one()
        return self.product_id.action_open_planning()


class ReplenishmentEstimateLine(models.Model):
    """One method. The costs are per day, in the currency of the company."""
    _name = 'replenishment.estimate.line'
    _description = 'Estimated Cost of a Replenishment Method'
    _order = 'estimate_id, sequence'
    _rec_name = 'method'

    estimate_id = fields.Many2one('replenishment.estimate', required=True, index=True, ondelete='cascade')
    product_id = fields.Many2one(related='estimate_id.product_id', store=True, index=True)
    company_id = fields.Many2one(related='estimate_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    sequence = fields.Integer()
    method = fields.Selection(METHOD_LABELS, required=True)
    is_current = fields.Boolean('In Use')
    is_available = fields.Boolean('Available')
    reason = fields.Char('Why Not Available')
    agent_id = fields.Many2one('replenishment.agent', ondelete='set null')
    minimum = fields.Float('Min', digits='Product Unit', aggregator=False)
    maximum = fields.Float('Max', digits='Product Unit', aggregator=False)
    cost = fields.Float('Cost a Day', help="Storage, stockouts and orders, per day.")
    holding = fields.Float('Storage')
    stockout = fields.Float('Stockouts')
    ordering = fields.Float('Orders', help="For a manufactured product: the launches of production.")
    served = fields.Float('Demand Served', aggregator='avg', help="Share of the units asked for that were in stock.")
    stock = fields.Float('Average Stock', digits='Product Unit', aggregator=False)
    orders = fields.Float('Orders Placed', digits=(16, 1), aggregator=False, help="Over all the days played.")


class ReplenishmentEstimateRun(models.Model):
    """The calculation of some estimates, in the background."""
    _name = 'replenishment.estimate.run'
    _inherit = ['replenishment.job']
    _description = 'Calculation of the Estimated Costs'
    _order = 'id desc'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    estimate_ids = fields.One2many('replenishment.estimate', 'run_id')
    state = fields.Selection([
        ('queued', 'Waiting'),
        ('running', 'Running'),
        ('done', 'Done'),
        ('failed', 'Failed'),
    ], default='queued', required=True, index=True)

    def _prepare_job(self):
        jobs, files = [], {}
        for estimate in self.estimate_ids:
            try:
                with self.env.cr.savepoint():
                    job, models_files = estimate._prepare()
            except UserError as error:
                estimate._save_reason(str(error))
                continue
            jobs.append(job)
            files.update(models_files)
        return 'estimate', {'products': jobs, 'runs': ESTIMATE_RUNS}, files

    def _save_result(self, directory, result):
        jobs = self._read_json(directory / 'job.json')['products']
        estimates = self.estimate_ids.grouped('id')
        for job, results in zip(jobs, result['products']):
            if estimate := estimates.get(job['estimate_id']):
                estimate._save(job, results)
        self.write({'state': 'done', 'progress': 100, 'error': False, 'duration': result['duration']})

    @api.autovacuum
    def _unlink_old_runs(self):
        self.search([
            ('state', 'in', ('done', 'failed')), ('create_date', '<', fields.Datetime.now() - timedelta(days=30)),
        ]).unlink()


class ProductProduct(models.Model):
    _inherit = 'product.product'

    planning_estimate_id = fields.Many2one(
        'replenishment.estimate', 'Estimated Cost', compute='_compute_planning_estimate')
    planning_estimated_cost = fields.Float(
        'Estimated Cost a Day', compute='_compute_planning_estimate',
        help="Storage, stockouts and orders of the present method, as played by the simulator on the last months of "
             "demand. An estimate, not a proof.")
    planning_has_estimated_cost = fields.Boolean(compute='_compute_planning_estimate')
    planning_is_estimating = fields.Boolean(compute='_compute_planning_estimate')
    planning_estimate_table = fields.Html(compute='_compute_planning_estimate_table', sanitize=False)

    @api.depends_context('company')
    def _compute_planning_estimate(self):
        estimates = self.env['replenishment.estimate'].search(
            [('product_id', 'in', self.ids), ('company_id', '=', self.env.company.id)]).grouped('product_id')
        for product in self:
            estimate = estimates.get(product._origin, self.env['replenishment.estimate'])[:1]
            line = estimate.line_ids.filtered('is_current')
            product.planning_estimate_id = estimate
            product.planning_has_estimated_cost = line.is_available
            product.planning_estimated_cost = line.cost
            product.planning_is_estimating = estimate.is_running

    @api.depends_context('company')
    def _compute_planning_estimate_table(self):
        for product in self:
            product.planning_estimate_table = self.env['ir.qweb']._render(
                'stock_demand_forecast.replenishment_estimate_table', product._get_estimate_values())

    def _get_estimate_values(self):
        """What the table of the methods shows."""
        self.ensure_one()
        estimate = self.planning_estimate_id
        lines = estimate.line_ids
        available = lines.filtered('is_available')
        lowest = min(available.mapped('cost'), default=0)
        # A method that costs many times the others would make their bars unreadable.
        scale = min(max(available.mapped('cost'), default=0), 4 * lowest) or 1
        return {
            'estimate': estimate,
            'run': estimate.run_id.sudo(),
            'lines': lines,
            'labels': dict(METHOD_LABELS),
            'is_lowest': lambda line: line.is_available and len(available) > 1 and line.cost == lowest,
            'width': lambda value: 100 * value / scale,
            'money': lambda value: self.env.company.currency_id.format(value),
            'is_built': estimate.supply_kind == 'manufacture',
        }

    def action_estimate_costs(self):
        """Estimate the cost of every method in the background, for all the products that have a
        method without a selection."""
        self.env['stock.warehouse.orderpoint'].check_access('write')
        self.env['replenishment.agent']._check_libraries()
        company = self.env.company
        products = self or self.env['stock.warehouse.orderpoint'].search(
            [('company_id', '=', company.id)]).product_id
        if not products:
            raise UserError(_("Choose a method for a product first."))
        Estimate = self.env['replenishment.estimate'].sudo()
        estimates = Estimate.search([('product_id', 'in', products.ids), ('company_id', '=', company.id)])
        default = self.env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
        rules = products._get_planning_rules().grouped('product_id')
        estimates += Estimate.create([{
            'product_id': product.id,
            'warehouse_id': (rules[product][0].warehouse_id if product in rules else default).id,
        } for product in products - estimates.product_id])
        waiting = estimates.filtered(lambda estimate: not estimate.is_running)
        if waiting:
            waiting.run_id = self.env['replenishment.estimate.run'].sudo().create({'company_id': company.id})
            self.env['replenishment.job']._trigger_runner()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'info',
                'title': _("Estimating the costs"),
                'message': _("%s product(s) are being simulated in the background. The costs appear in a minute or two: "
                             "reload the page.", len(estimates)),
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    def action_view_estimate(self):
        action = self.env['ir.actions.act_window']._for_xml_id('stock_demand_forecast.action_replenishment_estimate_line')
        action.update(domain=[('product_id', 'in', self.ids)], context={})
        return action
