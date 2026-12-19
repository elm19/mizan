from odoo import _, models
from odoo.exceptions import UserError


class StockOrderpointSuggest(models.TransientModel):
    _inherit = 'stock.orderpoint.suggest'

    def action_apply(self):
        planned = self.orderpoint_ids.filtered(lambda o: o.planning_mode != 'manual')
        if planned:
            raise UserError(_(
                "The minimum and the maximum of these rules are computed automatically. Set them "
                "to Manual before applying a suggestion: %s",
                ', '.join(planned.product_id.mapped('display_name'))))
        return super().action_apply()
