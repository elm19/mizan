from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain

from .res_company import FREQUENCIES
from .stock_orderpoint import COMPUTED_MODES, PLANNING_MODES, POLICIES, RUN_FREQUENCIES, STATUSES

# Up to this shelf life, a product is not worth keeping in stock unless the user says so.
SHORT_SHELF_LIFE_DAYS = 7

# Fields of the product -> fields of its reordering rules.
RULE_FIELDS = {
    'planning_mode': 'planning_mode',
    'planning_agent_id': 'planning_agent_id',
    'planning_policy': 'planning_policy',
    'planning_shelf_life_days': 'planning_shelf_life_days',
    'planning_frequency': 'planning_frequency',
    'planning_frequency_days': 'planning_frequency_days',
    'planning_history_months': 'planning_history_months',
    'planning_service_level': 'planning_service_level',
    'planning_use_costs': 'planning_use_costs',
    'planning_model_id': 'planning_model_id',
    'planning_run_frequency': 'planning_run_frequency',
    'planning_trigger': 'trigger',
    'planning_min_qty': 'product_min_qty',
    'planning_max_qty': 'product_max_qty',
}


class ProductProduct(models.Model):
    """Choose the replenishment method of a product or component from the product itself.

    The choice is stored on the reordering rules of the product, created when needed, which keep
    applying it until it is changed. There is one rule per warehouse: they share the method.
    """
    _inherit = 'product.product'

    planning_rule_id = fields.Many2one(
        'stock.warehouse.orderpoint', 'Reordering Rule', compute='_compute_planning')
    planning_role = fields.Selection([
        ('product', 'Product'),
        ('finished', 'Manufactured'),
        ('subassembly', 'Sub-Assembly'),
        ('component', 'Component'),
    ], 'Role', compute='_compute_planning_role')
    planning_mode = fields.Selection(
        PLANNING_MODES, 'Replenishment Method', compute='_compute_planning', readonly=False, search='_search_planning_mode',
        help="Manual: enter the minimum and the maximum yourself.\n"
             "Sales History: computed from the average of the past sales.\n"
             "Demand Forecast: computed from the sales predicted by a model.\n"
             "Reinforcement Learning: no minimum nor maximum, a trained agent decides each day.\n"
             "Saving the method does not run anything: click Update, or wait for the "
             "next scheduled run. The method applies until you change it.")
    planning_policy = fields.Selection(
        POLICIES, 'Type of Stock', compute='_compute_planning', readonly=False,
        help="Kept in Stock: a minimum triggers the orders, with a safety stock.\n"
             "Short Shelf Life: for what cannot wait on a shelf, such as fresh food. There is no "
             "minimum and no reserve: each order is the demand expected for the days during "
             "which the product stays good.")
    planning_shelf_life_days = fields.Integer(
        'Shelf Life', compute='_compute_planning', readonly=False,
        help="Days during which the product can be sold after its receipt. 0 if it does not expire.")
    planning_frequency = fields.Selection(
        [*FREQUENCIES, ('custom', 'Custom')], 'Frequency', compute='_compute_planning', readonly=False,
        help="How often you want to replenish.")
    planning_frequency_days = fields.Integer('Replenish Every', compute='_compute_planning', readonly=False)
    planning_history_months = fields.Integer('Based on the Last', compute='_compute_planning', readonly=False)
    planning_service_level = fields.Float(
        'Service Level', compute='_compute_planning', readonly=False,
        help="Probability of not running out of stock while waiting for a replenishment. "
             "50% means no safety stock: just the expected demand.")
    planning_use_costs = fields.Boolean(
        'Use Costs and Real Delays', compute='_compute_planning', readonly=False,
        help="Off: the minimum uses the service level entered here, and the delay promised by the vendor.\n"
             "On: the service level is calculated from your stockout and storage costs, and the safety "
             "stock also covers the real delays of the vendor and their variations.")
    planning_used_service_level = fields.Float('Service Level Used', compute='_compute_planning')
    planning_model_id = fields.Many2one(
        'demand.forecast.model', 'Forecasting Model', compute='_compute_planning', readonly=False)
    planning_agent_id = fields.Many2one(
        'replenishment.agent', 'Agent', compute='_compute_planning', readonly=False,
        domain="[('product_id', '=', id), ('state', '=', 'trained')]",
        help="The trained agent that decides the orders of this product.")
    planning_decision_id = fields.Many2one(
        'replenishment.decision', 'Last Decision', compute='_compute_planning')
    planning_suggestion_id = fields.Many2one(
        'replenishment.decision', 'Suggestion', compute='_compute_planning')
    planning_suggestion = fields.Char(compute='_compute_planning')
    planning_trigger = fields.Selection(
        [('auto', 'Auto'), ('manual', 'Manual')], 'Orders', compute='_compute_planning', readonly=False,
        help="Auto: the orders are created by the scheduler when the stock falls below the minimum.\n"
             "Manual: they are suggested on the Replenishment report, for you to confirm.\n"
             "With Reinforcement Learning, Manual: the agent only suggests, and nothing is ordered until "
             "you validate it. Auto: the agent orders by itself, up to the maximum amount in the settings.")
    planning_min_qty = fields.Float('Min', digits='Product Unit', compute='_compute_planning', readonly=False)
    planning_max_qty = fields.Float('Max', digits='Product Unit', compute='_compute_planning', readonly=False)
    planning_to_order = fields.Float('To Order', digits='Product Unit', compute='_compute_planning')
    planning_status = fields.Selection(STATUSES, 'Status', compute='_compute_planning')
    planning_run_frequency = fields.Selection(
        RUN_FREQUENCIES, 'Recalculate', compute='_compute_planning', readonly=False,
        help="How often the quantities are computed again by themselves. The time and the days are "
             "in the settings.")
    planning_next_run = fields.Datetime('Next Scheduled Run', compute='_compute_planning')
    planning_covers_from = fields.Date('Covers From', compute='_compute_planning')
    planning_covers_until = fields.Date('Covers Until', compute='_compute_planning')
    planning_explanation = fields.Text('Why These Quantities', compute='_compute_planning')
    planning_updated_on = fields.Datetime('Last Computed', compute='_compute_planning')
    planning_warning = fields.Char(compute='_compute_planning')
    planning_forecast_ids = fields.Many2many(
        'demand.forecast', string='Trained Models', compute='_compute_planning')
    planning_accuracy = fields.Float(
        'Accuracy', compute='_compute_planning',
        help="Accuracy of the trained model. For a component, average over the products it is used in.")
    planning_state = fields.Selection([
        ('none', 'No Sales'),
        ('outdated', 'To Retrain'),
        ('average', 'Not Enough Sales'),
        ('weak', 'Weak'),
        ('good', 'Good'),
    ], 'Model', compute='_compute_planning')

    def _get_planning_rules(self):
        return self.env['stock.warehouse.orderpoint'].search(
            [('product_id', 'in', self.ids), ('company_id', '=', self.env.company.id)],
            order='warehouse_id, id')

    @api.depends_context('company')
    def _compute_planning(self):
        rules = self._get_planning_rules().grouped('product_id')
        company = self.env.company
        for product in self:
            rule = rules.get(product._origin, self.env['stock.warehouse.orderpoint'])[:1]
            product.planning_rule_id = rule
            for name, rule_name in RULE_FIELDS.items():
                product[name] = rule[rule_name]
            product.planning_to_order = sum(rules.get(product._origin, rule).mapped('qty_to_order')) \
                + rule.planning_suggestion_id.quantity
            for name in ('planning_updated_on', 'planning_status', 'planning_used_service_level', 'planning_next_run', 'planning_covers_from',
                         'planning_covers_until', 'planning_explanation', 'planning_decision_id',
                         'planning_suggestion_id', 'planning_suggestion'):
                product[name] = rule[name]
            product.planning_warning = rule.planning_mode != 'manual' and rule.planning_warning
            forecasts = rule.demand_forecast_ids if rule.planning_mode == 'forecast' \
                else self.env['demand.forecast']
            product.planning_forecast_ids = forecasts
            tested = forecasts.filtered('validation_count')
            product.planning_accuracy = sum(tested.mapped('accuracy')) / len(tested) if tested else 0.0
            states = set(forecasts.mapped('state'))
            product.planning_state = rule.planning_mode == 'forecast' and next(
                (state for state in ('outdated', 'average', 'weak', 'good') if state in states), 'none')
            if not rule:
                product.planning_frequency = company.planning_frequency
                product.planning_frequency_days = 14
                product.planning_history_months = 12
                product.planning_service_level = company.planning_service_level
                product.planning_use_costs = company.planning_use_costs
                product.planning_model_id = company._get_default_forecast_model()
                product.planning_trigger = 'manual'
                product.planning_run_frequency = 'same'
                product.update(product._get_default_policy())

    def _get_default_policy(self):
        """Guess whether the product can be kept in stock, from what is known of its expiration."""
        self.ensure_one()
        shelf_life = 0
        # Set by the Expiration Dates feature of the Inventory app, when it is installed.
        if 'use_expiration_date' in self._fields and self.use_expiration_date:
            shelf_life = self.expiration_time
        is_fresh = 0 < shelf_life <= SHORT_SHELF_LIFE_DAYS or not self.is_storable
        return {
            'planning_policy': 'fresh' if is_fresh else 'stock',
            'planning_shelf_life_days': shelf_life or (1 if is_fresh else 0),
        }

    @api.onchange('planning_policy')
    def _onchange_planning_policy(self):
        self.update(self.env['stock.warehouse.orderpoint']._complete_policy(
            {'planning_policy': self.planning_policy}, self))

    @api.onchange('planning_mode')
    def _onchange_planning_mode(self):
        if self.planning_mode == 'agent' and self._origin.planning_mode != 'agent':
            self.planning_trigger = 'manual'
        if self.planning_mode == 'agent' and not self.planning_agent_id:
            self.planning_agent_id = self.env['replenishment.agent']._get_default_agent(
                self._origin, self.planning_rule_id.warehouse_id or self.env['stock.warehouse'].search(
                    [('company_id', '=', self.env.company.id)], limit=1))

    @api.depends_context('company')
    def _compute_planning_role(self):
        used = {
            product.id for product, in self.env['mrp.bom.line'].sudo()._read_group(
                [('product_id', 'in', self.ids), ('bom_id.active', '=', True)], ['product_id'])
        }
        for product in self:
            built = bool(product.sudo().bom_ids)
            if product._origin.id in used:
                product.planning_role = 'subassembly' if built else 'component'
            else:
                product.planning_role = 'finished' if built else 'product'

    def _search_planning_mode(self, operator, value):
        if operator != 'in':
            return NotImplemented
        rules = self.env['stock.warehouse.orderpoint'].search([('company_id', '=', self.env.company.id)])
        domain = Domain('id', 'in', rules.filtered(lambda r: r.planning_mode in value).product_id.ids)
        if False in value:
            domain |= Domain('id', 'not in', rules.product_id.ids)
        return domain

    # === Saving the choice === #

    @api.model_create_multi
    def create(self, vals_list):
        plannings = [{name: vals.pop(name) for name in RULE_FIELDS if name in vals} for vals in vals_list]
        products = super().create(vals_list)
        for product, planning in zip(products, plannings):
            product._set_planning(planning)
        return products

    def write(self, vals):
        # Handled apart from the other fields: planning takes the rights to manage reordering
        # rules, which do not include the right to edit products.
        planning = {name: vals[name] for name in RULE_FIELDS if name in vals}
        if not planning:
            return super().write(vals)
        others = {name: value for name, value in vals.items() if name not in planning}
        res = super().write(others) if others else True
        self._set_planning(planning)
        return res

    def _set_planning(self, planning):
        """Apply `planning`, in the fields of the product, to the rules of the products."""
        vals = {RULE_FIELDS[name]: value for name, value in planning.items()}
        if not vals.get('planning_mode'):
            vals.pop('planning_mode', None)
        if not vals:
            return
        Rule = self.env['stock.warehouse.orderpoint']
        all_rules = self.with_context(active_test=False)._get_planning_rules().grouped('product_id')
        for product in self:
            rules = all_rules.get(product, Rule)
            if rules and not any(rules.mapped('active')):
                rules = rules[0]
                rules.active = True
            rules = rules.filtered('active')
            if rules:
                for rule in rules:
                    current = rule._convert_to_write({name: rule[name] for name in vals})
                    changes = {name: value for name, value in vals.items() if current[name] != value}
                    if 'planning_mode' in changes and 'trigger' in vals:
                        changes['trigger'] = vals['trigger']  # chosen together
                    if changes:
                        rule.write(changes)
            elif 'planning_mode' in vals:
                Rule.create({
                    'trigger': 'manual',
                    **(product._get_default_policy() if vals['planning_mode'] != 'manual' else {}),
                    **vals,
                    'product_id': product.id,
                    'company_id': self.env.company.id,
                })
        self.invalidate_recordset([*RULE_FIELDS, *(
            name for name, field in self._fields.items() if field.compute == '_compute_planning')])

    # === Actions === #

    def action_open_planning(self):
        self.ensure_one()
        return self.planning_rule_id.action_open_planning()

    def action_train_planning(self):
        """Train the models of the products, all of them without a selection."""
        return self._get_rules_to_run().action_train_planning()

    def action_compute_planning(self):
        """Compute the quantities again, without training anything."""
        return self._get_rules_to_run().action_compute_planning()

    def _get_rules_to_run(self):
        rules = self._get_planning_rules()
        if self and not rules.filtered(lambda rule: rule.planning_mode in COMPUTED_MODES):
            raise UserError(_("Choose the Sales History or the Demand Forecast method for this product first."))
        return rules

    def action_decide(self):
        """Let the agents of the products decide and order, all of them without a selection."""
        return self._get_planning_rules().action_decide()

    def action_validate_suggestion(self):
        return self._get_planning_rules().action_validate_suggestion()

    def action_refuse_suggestion(self):
        return self._get_planning_rules().action_refuse_suggestion()

    def action_view_decisions(self):
        return self._get_planning_rules().action_view_decisions()

    def action_view_demand_dashboard(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id('stock_demand_forecast.action_demand_dashboard')
        action['params'] = {'product_id': self.id}
        return action

    def action_view_planning_forecasts(self):
        self.ensure_one()
        return self.planning_rule_id.action_view_demand_forecasts()
