from statistics import fmean

from odoo import _, api, fields, models

from .product_supplierinfo import MIN_RECEIPTS
from .replenishment_agent import ALGORITHMS
from .stock_orderpoint import COMPUTED_MODES, format_amount

# Expected demand -> vendor delay and costs -> decision and why -> order -> cost.
BLOCKS = ['demand', 'supply', 'decision', 'order']


class StockWarehouseOrderpoint(models.Model):
    """Tell how a product is replenished, with the same blocks in the same order whatever its method."""
    _inherit = 'stock.warehouse.orderpoint'

    planning_flow = fields.Html(compute='_compute_planning_flow', sanitize=False)

    @api.depends('planning_mode')
    def _compute_planning_flow(self):
        for rule in self:
            rule.planning_flow = rule._origin and rule._origin._render_flow()

    def _render_flow(self):
        """The whole flow, to read it at a glance."""
        values = self._get_flow_values()
        product = self.product_id
        line = product.planning_estimate_id.line_ids.filtered('is_current')
        return self.env['ir.qweb']._render('stock_demand_forecast.planning_flow', {**values, 'line': line})

    def _render_flow_blocks(self):
        values = self._get_flow_values()
        return {
            block: self.env['ir.qweb']._render(f'stock_demand_forecast.planning_flow_{block}', values)
            for block in BLOCKS
        }

    def _get_flow_values(self):
        """What the blocks need. Works on a rule in memory too, for a product without a method."""
        self.ensure_one()
        currency = self.company_id.currency_id
        mode = self.planning_mode if self._origin else False
        supply = self._get_supply()
        decision = self.planning_decision_id if mode == 'agent' else self.env['replenishment.decision']
        incoming = self.product_id._get_incoming(self.warehouse_id)
        return {
            'rule': self,
            'mode': mode,
            'uom': self.uom_id.name or self.product_id.uom_id.name,
            'is_fresh': self._is_fresh() and mode,
            'uses_costs': bool(mode) and self._uses_costs(),
            'supply': supply,
            'min_receipts': MIN_RECEIPTS,
            'costs': {name: format_amount(value, currency) for name, value in self._get_costs().items()},
            'is_built': supply['kind'] == 'manufacture',
            'decision': decision,
            'algorithm': dict(ALGORITHMS).get(self.planning_agent_id.algorithm),
            'days_left': (decision.stock + decision.on_order) / decision.expected_demand
                if decision.expected_demand else None,
            'incoming': incoming,
            'on_order': sum(line['quantity'] for line in incoming),
            'money': currency.format,
            'number': lambda value, digits=1: f'{value:,.{digits}f}'.removesuffix('.' + '0' * digits),
            'date': lambda value: fields.Date.to_date(value).strftime('%b %d, %Y'),
            **self._get_flow_demand(mode, decision),
        }

    def _get_flow_demand(self, mode, decision):
        """The demand that the method relies on: `daily`, and `origin`, where it comes from."""
        months = self.planning_history_months or 12
        if mode in COMPUTED_MODES and self.planning_updated_on and self.daily_demand:
            daily = self.daily_demand
            origin = 'forecast' if mode == 'forecast' else 'history'
        elif decision.expected_demand:
            daily, origin = decision.expected_demand, 'agent'
        else:
            quantities = self.product_id._get_daily_demand(self.warehouse_id, 12)['quantities']
            daily, origin, months = fmean(quantities) if quantities else 0, 'average', 12
        sources = self.product_id._get_demand_sources(self.company_id)
        forecasts = self.demand_forecast_ids.filtered('validation_count')
        return {
            'daily': daily,
            'origin': origin,
            'months': months,
            'accuracy': fmean(forecasts.mapped('accuracy')) if origin == 'forecast' and forecasts else None,
            'users': [(product, factor) for product, factor in sources.items() if product != self.product_id],
            'is_sold': self.product_id.sale_ok,
        }


class ProductProduct(models.Model):
    _inherit = 'product.product'

    planning_flow_demand = fields.Html(compute='_compute_planning_flow', sanitize=False)
    planning_flow_supply = fields.Html(compute='_compute_planning_flow', sanitize=False)
    planning_flow_decision = fields.Html(compute='_compute_planning_flow', sanitize=False)
    planning_flow_order = fields.Html(compute='_compute_planning_flow', sanitize=False)
    planning_supply_kind = fields.Selection([
        ('buy', 'Purchased'),
        ('manufacture', 'Manufactured'),
        ('other', 'Other'),
    ], 'Obtained', compute='_compute_planning_flow')

    def _get_flow_rule(self):
        """The rule of the product, or one in memory to know its demand, its vendor and its costs."""
        self.ensure_one()
        if rule := self._get_planning_rules()[:1]:
            return rule
        warehouse = self.env['stock.warehouse'].search([('company_id', '=', self.env.company.id)], limit=1)
        return self.env['stock.warehouse.orderpoint'].new({
            'product_id': self.id,
            'warehouse_id': warehouse.id,
            'location_id': warehouse.lot_stock_id.id,
            'company_id': self.env.company.id,
            'planning_mode': 'manual',
        })

    @api.depends_context('company')
    def _compute_planning_flow(self):
        for product in self:
            blocks, kind = {}, False
            if product._origin.id and product.type == 'consu':
                rule = product._origin._get_flow_rule()
                blocks, kind = rule._render_flow_blocks(), rule._get_supply()['kind']
            for block in BLOCKS:
                product[f'planning_flow_{block}'] = blocks.get(block, False)
            product.planning_supply_kind = kind


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    planning_flow = fields.Html(compute='_compute_planning_flow', sanitize=False)

    @api.depends_context('company')
    def _compute_planning_flow(self):
        """With several variants, each one has its own."""
        for template in self:
            variant = template._origin.product_variant_ids
            template.planning_flow = len(variant) == 1 and template.type == 'consu' \
                and variant._get_flow_rule()._render_flow()
