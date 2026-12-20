from odoo import _, api, models
from odoo.exceptions import UserError
from odoo.fields import Domain

from .stock_orderpoint import COMPUTED_MODES, PLANNING_MODES


class DemandOverview(models.AbstractModel):
    """First screen of the app: the flow, what each method uses, and what waits for someone."""
    _name = 'demand.overview'
    _description = 'Overview of the Demand Planning'

    @api.model
    def get_data(self):
        self.env['stock.warehouse.orderpoint'].check_access('read')
        rules = self._get_rules()
        products = self.env['product.product'].search_count([('type', '=', 'consu')])
        planned = rules.product_id
        vendors = self._get_vendor_lines()
        lines = self.env['replenishment.estimate.line'].search(
            [('company_id', '=', self.env.company.id), ('is_current', '=', True), ('is_available', '=', True)])
        forecasts = self.env['demand.forecast'].search_count(
            [('company_id', '=', self.env.company.id), ('state', '!=', 'draft')])
        to_order = self._get_rules_to_order(rules)
        waiting = len(self._get_orders_to_confirm())
        money = self.env.company.currency_id.format
        return {
            'steps': [{
                'title': _("Demand"),
                'question': _("How much will be sold or used?"),
                'figure': str(forecasts),
                'label': _("trained forecasts"),
                'links': [self._link('dashboard', _("Forecast vs Sales")), self._link('forecasts', _("Trained Models"))],
            }, {
                'title': _("Suppliers & Costs"),
                'question': _("How long does a delivery take, and what does a mistake cost?"),
                'figure': str(len(vendors.filtered(lambda v: v.lead_source == 'observed'))),
                'label': _("vendor delays measured on real receipts, out of %s", len(vendors)),
                'links': [self._link('vendors', _("Vendor Delays")), self._link('costs', _("Costs"))],
            }, {
                'title': _("Decisions"),
                'question': _("Which method chooses how much to order?"),
                'figure': str(len(planned)),
                'label': _("products have a method, out of %s", products),
                'links': [self._link('products', _("Products and Methods")), self._link('decisions', _("Decisions of the Agents"))],
            }, {
                'title': _("Orders"),
                'question': _("What has to be ordered now?"),
                'figure': str(len(to_order) + waiting),
                'label': _("%(order)s to order, %(confirm)s to confirm", order=len(to_order), confirm=waiting),
                'links': [self._link('to_order', _("To Order")), self._link('rfq', _("Requests for Quotation"))],
            }, {
                'title': _("Results"),
                'question': _("What does it cost, and would another method be cheaper?"),
                'figure': money(sum(lines.mapped('cost'))) if lines else _("–"),
                'label': _("a day, estimated for %s products", len(lines)) if lines else _("nothing estimated yet"),
                'links': [self._link('estimates', _("Estimated Costs")), self._link('comparison', _("Agents vs Min-Max"))],
            }],
            'methods': self._get_methods(rules),
            'attention': self._get_attention(rules),
        }

    def _link(self, key, label):
        return {'key': key, 'label': label}

    def _get_rules(self):
        return self.env['stock.warehouse.orderpoint'].search([('company_id', '=', self.env.company.id)])

    def _get_vendor_lines(self):
        return self.env['product.supplierinfo'].search([('company_id', 'in', (False, self.env.company.id))])

    def _get_rules_to_order(self, rules):
        return rules.filtered(lambda rule: rule.planning_mode != 'agent' and rule.uom_id.compare(rule.qty_to_order, 0) > 0)

    def _get_orders_to_confirm(self):
        return self.env['purchase.order'].sudo().search(
            [('company_id', '=', self.env.company.id), ('state', 'in', ('draft', 'sent', 'to approve'))])

    def _get_methods(self, rules):
        """From the simplest to the smartest, each one fixing a limit of the one before."""
        with_costs = rules.filtered(lambda rule: rule._uses_costs())
        texts = {
            'manual': {
                'decides': _("You enter the Min and the Max yourself."),
                'demand': _("Not used"), 'delays': _("Not used"), 'costs': _("Not used"),
                'good_for': _("Few products, that you know well"),
            },
            'history': {
                'decides': _("Calculates the Min and the Max from the average of the past sales."),
                'demand': _("Average of the past sales"), 'delays': None, 'costs': None,
                'good_for': _("Steady sales"),
            },
            'forecast': {
                'decides': _("Calculates the Min and the Max from the sales predicted by a model."),
                'demand': _("Predicted: trend and seasons"), 'delays': None, 'costs': None,
                'good_for': _("Sales that grow, or that follow the seasons"),
            },
            'agent': {
                'decides': _("No Min nor Max: an agent trained in a simulator chooses a quantity each day."),
                'demand': _("Predicted, seen again each day"),
                'delays': _("Real, with their variations"), 'costs': _("Storage, stockouts and orders"),
                'good_for': _("Purchased components only, once an agent is trained for them"),
            },
        }
        result = []
        for mode, label in PLANNING_MODES:
            text = texts[mode]
            if mode in COMPUTED_MODES:
                text = {
                    **text,
                    'delays': _("Promised, or real with the option"),
                    'costs': _("None, or storage and stockouts with the option"),
                }
            result.append({
                'mode': mode,
                'label': label,
                **text,
                'count': len(rules.filtered(lambda rule: rule.planning_mode == mode).product_id),
                'with_costs': len(with_costs.filtered(lambda rule: rule.planning_mode == mode).product_id),
            })
        return result

    # === What waits for someone === #

    def _get_attention_rules(self, rules):
        """The rules, or the records, behind each point."""
        planned = rules.filtered(lambda rule: rule.planning_mode in COMPUTED_MODES)
        agents = rules.filtered(lambda rule: rule.planning_mode == 'agent')
        return {
            'failed': planned.filtered(lambda rule: rule.planning_status == 'failed')
                | agents.filtered(lambda rule: rule.planning_decision_id.state == 'failed'),
            'to_order': self._get_rules_to_order(rules),
            'to_train': planned.filtered(lambda rule: rule.planning_status == 'to_train'),
            'to_compute': planned.filtered(lambda rule: rule.planning_status == 'to_compute'),
            'late': planned.filtered(lambda rule: not rule._uses_costs() and not rule._is_fresh() and self._is_late(rule)),
            'weak': planned.filtered(
                lambda rule: rule.planning_mode == 'forecast' and 'weak' in rule.demand_forecast_ids.mapped('state')),
        }

    def _is_late(self, rule):
        """Whether the vendor is known to take longer than it promises."""
        supply = rule._get_supply()
        return supply['kind'] == 'buy' and supply['source'] == 'observed' \
            and supply['vendor_days'] > supply['promised_days'] + 1

    def _get_attention(self, rules):
        found = self._get_attention_rules(rules)
        points = [
            ('failed', 'danger', len(found['failed'].product_id), _("Failed: open the product to see why")),
            ('to_order', 'danger', len(found['to_order'].product_id), _("Below the Min: to order now")),
            ('to_confirm', 'warning', len(self._get_orders_to_confirm()), _("Requests for quotation waiting for someone to confirm them")),
            ('to_train', 'warning', len(found['to_train'].product_id), _("Forecasting model never trained: click Update")),
            ('to_compute', 'warning', len(found['to_compute'].product_id), _("Settings changed since the quantities were calculated: click Update")),
            ('late', 'warning', len(found['late'].product_id), _("Vendor later than promised, and the Min does not know it: use the costs and real delays")),
            ('weak', 'info', len(found['weak'].product_id), _("Forecast hardly better than an average: Sales History may be enough")),
            ('outdated', 'info', len(self._get_outdated_estimates()), _("Settings changed since the cost was estimated: click Estimate the Costs")),
            ('recommended', 'info', len(self._get_other_than_recommended()), _("Another method was recommended by the comparison: see why, then decide")),
            ('no_method', 'info', self.env['product.product'].search_count(self._get_domain('no_method')), _("No method yet: these products are never ordered automatically")),
        ]
        return [
            {'key': key, 'level': level, 'count': count, 'text': text}
            for key, level, count, text in points if count
        ]

    def _get_outdated_estimates(self):
        return self.env['replenishment.estimate'].search(
            [('company_id', '=', self.env.company.id)]).filtered('is_outdated')

    def _get_other_than_recommended(self):
        """The products with a method, that is not the one recommended."""
        evaluations = self.env['replenishment.evaluation'].search(
            [('company_id', '=', self.env.company.id), ('original_id', '!=', False), ('state', '=', 'done')])
        return evaluations.product_id.filtered(
            lambda product: product.planning_mode and not product.planning_follows_recommendation)

    def _get_domain(self, key):
        """The products behind a point."""
        base = Domain('type', '=', 'consu')
        if key == 'no_method':
            return base & Domain('planning_mode', '=', False)
        if key == 'recommended':
            return Domain('id', 'in', self._get_other_than_recommended().ids)
        if key == 'outdated':
            return Domain('id', 'in', self._get_outdated_estimates().product_id.ids)
        rules = self._get_attention_rules(self._get_rules())
        if key not in rules:
            raise UserError(_("This screen does not exist."))
        return Domain('id', 'in', rules[key].product_id.ids)

    @api.model
    def get_action(self, key):
        """The screen behind a link, a point to look at (`attention_...`) or a method (`mode_...`)."""
        def load(xmlid, **values):
            return {**self.env['ir.actions.actions']._for_xml_id(xmlid), **values}

        screens = {
            'dashboard': 'stock_demand_forecast.action_demand_dashboard',
            'forecasts': 'stock_demand_forecast.action_demand_forecast',
            'vendors': 'stock_demand_forecast.action_supplier_lead_time',
            'costs': 'stock_demand_forecast.action_product_costs',
            'products': 'stock_demand_forecast.action_product_planning',
            'decisions': 'stock_demand_forecast.action_replenishment_decision',
            'to_order': 'stock.action_replenishment',
            'rfq': 'purchase.purchase_rfq',
            'estimates': 'stock_demand_forecast.action_replenishment_estimate_line',
            'comparison': 'stock_demand_forecast.action_replenishment_comparison',
        }
        if key in screens:
            return load(screens[key])
        kind, _sep, name = key.partition('_')
        if kind == 'mode' and name in dict(PLANNING_MODES):
            return load(screens['products'], context={f'search_default_{name}': 1})
        if key == 'attention_to_order':
            return load(screens['to_order'])
        if key == 'attention_to_confirm':
            return load(screens['rfq'], domain=[('id', 'in', self._get_orders_to_confirm().ids)], context={})
        if kind == 'attention':
            return load(screens['products'], domain=list(self._get_domain(name)), context={})
        raise UserError(_("This screen does not exist."))
