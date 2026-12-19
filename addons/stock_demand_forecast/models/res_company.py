from datetime import UTC
from zoneinfo import ZoneInfo

from odoo import _, fields, models
from odoo.exceptions import ValidationError

from .product_costs import COST_FIELDS

FREQUENCIES = [
    ('day', 'Daily'),
    ('week', 'Weekly'),
    ('month', 'Monthly'),
    ('quarter', 'Quarterly'),
]


class ResCompany(models.Model):
    _inherit = 'res.company'

    planning_frequency = fields.Selection(
        FREQUENCIES, 'Replenishment Frequency', default='month', required=True)
    planning_service_level = fields.Float('Service Level', default=0.95, required=True)
    planning_model_id = fields.Many2one('demand.forecast.model', 'Default Forecasting Model')
    planning_use_costs = fields.Boolean(
        'Use Costs and Real Delays',
        help="Default of the products that get the Sales History or the Demand Forecast method from now "
             "on: their service level is calculated from the costs, and their safety stock covers the real "
             "delays of the vendors. The products that already have a method do not change.")

    planning_run_hour = fields.Selection(
        [(str(hour), f'{hour:02}:00') for hour in range(24)], 'Run At', default='2', required=True,
        help="Time of the scheduled computations, in the time zone of the company.")
    planning_run_weekday = fields.Selection([
        ('0', 'Monday'), ('1', 'Tuesday'), ('2', 'Wednesday'), ('3', 'Thursday'), ('4', 'Friday'),
        ('5', 'Saturday'), ('6', 'Sunday'),
    ], 'Weekly Runs On', default='0', required=True)
    planning_run_monthday = fields.Integer(
        'Monthly Runs On Day', default=1, required=True,
        help="Day of the month of the monthly and quarterly computations, from 1 to 28.")

    # The defaults of the products, where they are stored: a product that has no cost of its own
    # reads them directly.
    planning_holding_rate = fields.Float(
        'Storage Cost', compute='_compute_planning_costs', inverse='_inverse_planning_holding_rate',
        help="Yearly cost of keeping a product in stock, as a percentage of its cost.")
    planning_stockout_cost = fields.Float(
        'Stockout Cost', compute='_compute_planning_costs', inverse='_inverse_planning_stockout_cost',
        help="Penalty for each unit that is needed and missing.")
    planning_order_cost = fields.Float(
        'Cost per Order', compute='_compute_planning_costs', inverse='_inverse_planning_order_cost',
        help="Fixed cost of a purchase order, whatever its quantity.")

    planning_auto_confirm = fields.Boolean(
        'Confirm the Orders of the Agents',
        help="Otherwise, they stay requests for quotation until a person confirms them.")
    planning_auto_confirm_limit = fields.Monetary(
        'Maximum Amount', default=1000.0,
        help="Total amount of an order above which a person must confirm it.")

    _planning_auto_confirm_limit_positive = models.Constraint(
        'CHECK (planning_auto_confirm_limit >= 0)',
        'The maximum amount confirmed automatically cannot be negative.')
    _planning_run_monthday_range = models.Constraint(
        'CHECK (planning_run_monthday BETWEEN 1 AND 28)',
        'The day of the monthly runs must be between 1 and 28.')
    _planning_service_level_range = models.Constraint(
        'CHECK (planning_service_level >= 0.5 AND planning_service_level <= 0.999)',
        'The service level must be between 50% and 99.9%.')

    def _compute_planning_costs(self):
        for company in self:
            products = self.env['product.product'].with_company(company)
            for name in COST_FIELDS:
                company[name] = products._fields[name].get_company_dependent_fallback(products)

    # One per cost: those that are not written cannot be read during an inverse.
    def _inverse_planning_holding_rate(self):
        self._set_default_cost('planning_holding_rate')

    def _inverse_planning_stockout_cost(self):
        self._set_default_cost('planning_stockout_cost')

    def _inverse_planning_order_cost(self):
        self._set_default_cost('planning_order_cost')

    def _set_default_cost(self, name):
        # Read first: setting a default empties the cache.
        for company, value in [(company, company[name]) for company in self]:
            if value < 0:
                raise ValidationError(_("The storage, stockout and order costs cannot be negative."))
            self.env['ir.default'].sudo().set('product.product', name, value, company_id=company.id)
            self.env['stock.warehouse.orderpoint']._mark_costs_changed([('company_id', '=', company.id)])

    def _get_default_forecast_model(self):
        return self.planning_model_id or self.env['demand.forecast.model'].search([], limit=1)

    def _get_planning_today(self):
        """The date for the company, whoever (or whichever cron) is asking.

        `planning_today`, in the context, replaces it: what would have been calculated on that day,
        from what was known then."""
        if day := self.env.context.get('planning_today'):
            return fields.Date.to_date(day)
        return fields.Date.context_today(self.with_context(tz=self.partner_id.tz or 'UTC'))

    def _get_planning_date(self, value):
        """The date of a datetime (stored in UTC) for the company."""
        return value.replace(tzinfo=UTC).astimezone(ZoneInfo(self.partner_id.tz or 'UTC')).date()
