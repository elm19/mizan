from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

# The same names are used by the company, for its default costs.
COST_FIELDS = ['planning_holding_rate', 'planning_stockout_cost', 'planning_order_cost']
DAYS_PER_YEAR = 365


class ProductProduct(models.Model):
    """What it costs to have too much, too little, or to order too often.

    A product follows the costs of the company, kept as the default values of these fields, until
    other ones are entered on it. Entering the cost of the company again makes it follow it again.
    """
    _inherit = 'product.product'

    planning_holding_rate = fields.Float(
        'Storage Cost (% per Year)', company_dependent=True, groups='base.group_user',
        help="Cost of keeping the product in stock for a year, as a percentage of its cost: space, "
             "insurance, losses, and the money tied up.")
    planning_stockout_cost = fields.Float(
        'Stockout Cost', company_dependent=True, groups='base.group_user', min_display_digits='Product Price',
        help="Penalty for each unit that is needed and missing, in the currency of the company.")
    planning_order_cost = fields.Float(
        'Cost per Order', company_dependent=True, groups='base.group_user', min_display_digits='Product Price',
        help="Fixed cost of a purchase order, whatever its quantity: paperwork, transport, receipt.")
    planning_holding_day_cost = fields.Float(
        'Storage per Unit and Day', compute='_compute_planning_holding_day_cost', digits=(16, 6),
        groups='base.group_user',
        help="Cost of the product × yearly storage cost / 365, in the currency of the company.")
    planning_has_own_costs = fields.Boolean(
        'Own Costs', compute='_compute_planning_has_own_costs', groups='base.group_user',
        help="At least one of the costs differs from the default of the company.")

    @api.constrains(*COST_FIELDS)
    def _check_planning_costs(self):
        if any(product[name] < 0 for product in self for name in COST_FIELDS):
            raise ValidationError(_("The storage, stockout and order costs cannot be negative."))

    @api.depends_context('company')
    @api.depends('standard_price', 'planning_holding_rate')
    def _compute_planning_holding_day_cost(self):
        for product in self:
            product.planning_holding_day_cost = \
                product.standard_price * product.planning_holding_rate / DAYS_PER_YEAR

    @api.depends_context('company')
    @api.depends(*COST_FIELDS)
    def _compute_planning_has_own_costs(self):
        company = self.env.company
        for product in self:
            product.planning_has_own_costs = any(product[name] != company[name] for name in COST_FIELDS)

    def write(self, vals):
        # Like the rest of the planning, the costs take the rights to manage the inventory, which
        # do not include the right to edit products.
        costs = {name: vals[name] for name in COST_FIELDS if name in vals}
        if not costs or self.env.su or not self.env.user.has_group('stock.group_stock_manager'):
            res = super().write(vals)
            if costs:
                self.env['stock.warehouse.orderpoint']._mark_costs_changed(
                    [('product_id', 'in', self.ids), ('company_id', '=', self.env.company.id)])
            return res
        self.check_access('read')
        others = {name: value for name, value in vals.items() if name not in costs}
        res = super().write(others) if others else True
        self.sudo().write(costs)
        return res

    def action_reset_costs(self):
        """Follow the costs of the company again."""
        company = self.env.company
        self.write({name: company[name] for name in COST_FIELDS})
