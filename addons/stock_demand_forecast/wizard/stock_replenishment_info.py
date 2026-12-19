from odoo import fields, models


class StockReplenishmentInfo(models.TransientModel):
    _inherit = 'stock.replenishment.info'

    planning_mode = fields.Selection(related='orderpoint_id.planning_mode')
    lead_demand_qty = fields.Float(related='orderpoint_id.lead_demand_qty')
    safety_stock_qty = fields.Float(related='orderpoint_id.safety_stock_qty')
    cycle_demand_qty = fields.Float(related='orderpoint_id.cycle_demand_qty')

    def action_open_planning(self):
        return self.orderpoint_id.action_open_planning()
