from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    planning_frequency = fields.Selection(
        related='company_id.planning_frequency', readonly=False, required=True)
    planning_service_level = fields.Float(
        related='company_id.planning_service_level', readonly=False)
    planning_model_id = fields.Many2one(
        related='company_id.planning_model_id', readonly=False)
    planning_use_costs = fields.Boolean(
        related='company_id.planning_use_costs', readonly=False)
    planning_run_hour = fields.Selection(
        related='company_id.planning_run_hour', readonly=False, required=True)
    planning_run_weekday = fields.Selection(
        related='company_id.planning_run_weekday', readonly=False, required=True)
    planning_run_monthday = fields.Integer(
        related='company_id.planning_run_monthday', readonly=False)
    planning_holding_rate = fields.Float(
        related='company_id.planning_holding_rate', readonly=False)
    planning_stockout_cost = fields.Float(
        related='company_id.planning_stockout_cost', readonly=False)
    planning_order_cost = fields.Float(
        related='company_id.planning_order_cost', readonly=False)
    planning_auto_confirm = fields.Boolean(
        related='company_id.planning_auto_confirm', readonly=False)
    planning_auto_confirm_limit = fields.Monetary(
        related='company_id.planning_auto_confirm_limit', readonly=False, currency_field='company_currency_id')
