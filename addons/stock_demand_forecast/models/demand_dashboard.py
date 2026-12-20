from odoo import api, models

from .stock_orderpoint import COMPUTED_MODES


class DemandForecast(models.Model):
    """Data of the Forecast vs Sales screen: one product at a time."""
    _inherit = 'demand.forecast'

    @api.model
    def get_dashboard_data(self, product_id=False, grain=False, forecast_id=False):
        """Return what to display for a product, the best one to start with by default.

        The choices that are not available for the product are replaced by the closest ones: the
        model used by its reordering rule, then the most accurate one.
        """
        company = self.env.company
        forecasts = self.search([('company_id', '=', company.id), ('state', '!=', 'draft')])
        rules = self.env['stock.warehouse.orderpoint'].search([
            ('company_id', '=', company.id), ('planning_mode', 'in', COMPUTED_MODES), ('planning_updated_on', '!=', False),
        ], order='planning_updated_on desc, id')
        products = forecasts.product_id | rules.product_id
        if not products:
            return {'product_ids': []}
        product = self.env['product.product'].browse(product_id)
        if product not in products:
            # A product with its own model in use tells the most.
            used = forecasts.filtered(lambda f: f.product_id in f.orderpoint_ids.product_id)
            best = (used or forecasts).sorted('accuracy', reverse=True)[:1]
            product = best.product_id or products[:1]

        rule = rules.filtered(lambda r: r.product_id == product)[:1]
        own = forecasts.filtered(lambda f: f.product_id == product)
        in_use = rule.demand_forecast_ids if rule.planning_mode == 'forecast' else self.browse()
        forecast = own.filtered(lambda f: f.id == forecast_id)
        if not forecast:
            candidates = own.filtered(lambda f: f.grain == grain) or own
            forecast = (candidates & in_use)[:1] or candidates.sorted('accuracy', reverse=True)[:1]
        selected = forecast.grain
        selections = {
            name: dict(self._fields[name]._description_selection(self.env)) for name in ('grain', 'state')}
        categories = dict(forecast.model_id._fields['category']._description_selection(self.env))

        data = {
            'product_ids': products.ids,
            'product_id': product.id,
            'product_name': product.display_name,
            'uom': product.uom_id.name,
            'grain': selected,
            'grains': [
                {'id': key, 'label': label} for key, label in selections['grain'].items() if key in own.mapped('grain')],
            'models': [{
                'id': candidate.id,
                'name': candidate.model_id.name,
                'category': categories.get(candidate.model_id.category, ''),
                'description': candidate.model_id.description or '',
                'state': candidate.state,
                'state_label': selections['state'][candidate.state],
                'is_tested': bool(candidate.validation_count),
                'accuracy': candidate.accuracy,
                'in_use': candidate in in_use,
            } for candidate in own.filtered(lambda f: f.grain == selected).sorted('accuracy', reverse=True)],
            'forecast': False,
            'rule': False,
            'chart': rule.planning_chart or False,
        }
        if forecast:
            data['chart'] = forecast.chart_data
            data['forecast'] = {
                'id': forecast.id,
                'accuracy': forecast.accuracy,
                'gain': forecast.gain,
                'bias': forecast.bias,
                'validation_count': forecast.validation_count,
                'is_fallback': forecast.is_fallback,
                'trained_on': forecast.trained_on,
                'explanation': forecast.explanation or '',
                'next': [{
                    'date': line.date.isoformat(),
                    'expected': line.forecast_qty,
                    'lower': line.lower_qty,
                    'upper': line.upper_qty,
                    'explanation': line.explanation or '',
                } for line in forecast.line_ids.filtered(lambda line: line.period_type == 'forecast').sorted('date')],
            }
        if rule:
            data['rule'] = {
                'id': rule.id,
                'mode': rule.planning_mode,
                'is_fresh': rule._is_fresh(),
                'min': rule.product_min_qty,
                'max': rule.product_max_qty,
                'to_order': rule.qty_to_order,
                'covers_from': rule.planning_covers_from and rule.planning_covers_from.isoformat(),
                'covers_until': rule.planning_covers_until and rule.planning_covers_until.isoformat(),
                'explanation': rule.planning_explanation or '',
            }
        return data
