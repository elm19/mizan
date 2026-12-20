from odoo import fields, models


class DemandForecastChoose(models.TransientModel):
    """The forecasting models side by side for one product, to use one of them."""
    _name = 'demand.forecast.choose'
    _description = 'Choose a Forecasting Model'

    orderpoint_id = fields.Many2one('stock.warehouse.orderpoint', required=True, ondelete='cascade')
    line_ids = fields.One2many('demand.forecast.choose.line', 'wizard_id', readonly=True)

    def action_train_all(self):
        self.ensure_one()
        return self.orderpoint_id._train_and_use_best()


class DemandForecastChooseLine(models.TransientModel):
    _name = 'demand.forecast.choose.line'
    _description = 'Forecasting Model to Choose'

    wizard_id = fields.Many2one('demand.forecast.choose', required=True, ondelete='cascade')
    model_id = fields.Many2one('demand.forecast.model', 'Model', required=True, ondelete='cascade')
    category = fields.Selection(related='model_id.category')
    is_trained = fields.Boolean()
    is_tested = fields.Boolean()
    state = fields.Selection([
        ('outdated', 'To Retrain'),
        ('average', 'Not Enough Sales'),
        ('weak', 'Weak'),
        ('good', 'Good'),
    ], 'Result')
    accuracy = fields.Float()
    gain = fields.Float('Gain vs Average')
    trained_on = fields.Datetime('Last Training')
    is_current = fields.Boolean('In Use')
    is_best = fields.Boolean('Best')

    def action_use(self):
        self.ensure_one()
        return self.wizard_id.orderpoint_id._use_model(self.model_id)
