from odoo import _, api, fields, models
from odoo.exceptions import UserError


class DemandForecastTrain(models.TransientModel):
    _name = 'demand.forecast.train'
    _description = 'Train Demand Models'

    model_ids = fields.Many2many(
        'demand.forecast.model', string='Forecasting Models', required=True,
        default=lambda self: self.env['demand.forecast.model'].browse(self.env.context.get('default_model_id'))
        or self.env.company._get_default_forecast_model())
    warehouse_id = fields.Many2one(
        'stock.warehouse', 'Warehouse', required=True,
        default=lambda self: self.env['stock.warehouse'].search(
            [('company_id', '=', self.env.company.id)], limit=1))
    scope = fields.Selection([
        ('all', 'All the products sold'),
        ('selection', 'Some products or components'),
    ], 'Train On', default='all', required=True)
    product_ids = fields.Many2many('product.product', string='Products', domain=[('type', '=', 'consu')])
    train_day = fields.Boolean('Daily')
    train_week = fields.Boolean('Weekly')
    train_month = fields.Boolean('Monthly', default=True)

    @api.model
    def _get_sold_products(self, warehouse, products=None):
        domain = [
            ('warehouse_id', '=', warehouse.id),
            ('state', 'in', self.env['sale.report']._get_done_states()),
            ('product_id.type', '=', 'consu'),
        ]
        if products is not None:
            domain.append(('product_id', 'in', products.ids))
        groups = self.env['sale.report'].sudo()._read_group(domain, ['product_id'])
        return self.env['product.product'].browse([product.id for product, in groups])

    def action_train(self):
        self.ensure_one()
        grains = [grain for grain in ('day', 'week', 'month') if self[f'train_{grain}']]
        if not grains:
            raise UserError(_("Choose at least one frequency to train for."))
        products = None
        if self.scope == 'selection':
            # The demand for a component comes from the products built with it.
            products = self.env['product.product'].union(
                source for product in self.product_ids
                for source in product._get_demand_sources(self.warehouse_id.company_id))
        products = self._get_sold_products(self.warehouse_id, products)
        if not products:
            raise UserError(_("There are no confirmed sales to learn from for these products."))

        forecasts = self.env['demand.forecast']
        for model in self.model_ids:
            for grain in grains:
                forecasts |= forecasts._find(products, self.warehouse_id, model, grain, create=True)
        return forecasts.action_train()
