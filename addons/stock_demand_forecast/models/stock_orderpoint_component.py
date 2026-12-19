from odoo import api, fields, models

from .stock_orderpoint import PLANNING_MODES


class StockOrderpointComponent(models.Model):
    _name = 'stock.orderpoint.component'
    _description = 'Component Needed by a Reordering Rule'
    _order = 'id'
    _rec_name = 'product_id'

    orderpoint_id = fields.Many2one(
        'stock.warehouse.orderpoint', required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one(related='orderpoint_id.company_id', store=True, index=True)
    product_id = fields.Many2one('product.product', 'Component', required=True, ondelete='cascade')
    uom_id = fields.Many2one(related='product_id.uom_id')
    required_qty = fields.Float(
        'Needed', digits='Product Unit',
        help="Quantity consumed to build the demand expected until the next replenishment.")
    qty_on_hand = fields.Float('On Hand', digits='Product Unit', compute='_compute_quantities')
    qty_forecast = fields.Float('Forecasted', digits='Product Unit', compute='_compute_quantities')
    missing_qty = fields.Float(
        'Missing', digits='Product Unit', compute='_compute_quantities',
        help="What the forecasted stock does not cover.")
    component_orderpoint_id = fields.Many2one(
        'stock.warehouse.orderpoint', 'Reordering Rule', compute='_compute_component_orderpoint')
    component_planning_mode = fields.Selection(
        PLANNING_MODES, 'Method', compute='_compute_component_orderpoint')

    @api.depends('product_id', 'required_qty', 'orderpoint_id.location_id')
    def _compute_quantities(self):
        for location, components in self.grouped(lambda c: c.orderpoint_id.location_id).items():
            for component in components.with_context(location=location.id):
                product = component.product_id
                component.qty_on_hand = product.qty_available
                component.qty_forecast = product.virtual_available
                component.missing_qty = max(component.required_qty - product.virtual_available, 0.0)

    @api.depends('product_id', 'orderpoint_id.location_id')
    def _compute_component_orderpoint(self):
        rules = {
            (rule.product_id, rule.location_id): rule
            for rule in self.env['stock.warehouse.orderpoint'].search([
                ('product_id', 'in', self.product_id.ids),
                ('location_id', 'in', self.orderpoint_id.location_id.ids),
            ])
        }
        for component in self:
            rule = rules.get((component.product_id, component.orderpoint_id.location_id))
            component.component_orderpoint_id = rule
            component.component_planning_mode = rule and rule.planning_mode

    def action_plan(self):
        """Plan the components with the same settings as the product they are needed for."""
        for component in self:
            source = component.orderpoint_id
            vals = source._get_planning_settings()
            vals.pop('planning_agent_id')  # an agent only knows its own product
            if component.component_orderpoint_id:
                component.component_orderpoint_id.write(vals)
            else:
                self.env['stock.warehouse.orderpoint'].create({
                    **vals,
                    'product_id': component.product_id.id,
                    'warehouse_id': source.warehouse_id.id,
                    'location_id': source.location_id.id,
                    'company_id': source.company_id.id,
                    'trigger': source.trigger,
                })
        self.invalidate_recordset(['component_orderpoint_id', 'component_planning_mode'])
        # Asked for explicitly, and quick as long as there is nothing to train.
        self.component_orderpoint_id.filtered(
            lambda o: o.planning_status == 'to_compute')._update_stock_levels()

    def action_open_rule(self):
        self.ensure_one()
        return self.component_orderpoint_id.action_open_planning()
