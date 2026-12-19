from collections import defaultdict
from datetime import timedelta
from statistics import fmean, pstdev

from odoo import fields, models

from ..tools.periods import quantity_between
from .product_costs import DAYS_PER_YEAR


class ProductProduct(models.Model):
    """Everything needed to simulate the replenishment of a product, as plain data."""
    _inherit = 'product.product'

    def _get_replenishment_data(self, warehouse, history_months=36, horizon_days=90):
        """Return what is known of the replenishment of the product in `warehouse`.

        Only numbers, strings, booleans, None, lists and dicts: it can be saved as JSON. The
        dates are ISO strings in the time zone of the company, the quantities are in the unit of
        the product, and the amounts in the currency of the company. The format is documented in
        docs/PROGRESS.md.

        :param history_months: how far back the daily demand goes, at most
        :param horizon_days: number of days of the forecast, from today on
        """
        self.ensure_one()
        warehouse.ensure_one()
        company = warehouse.company_id
        product = self.with_company(company)
        rules = self.env['stock.warehouse.orderpoint'].search(
            [('product_id', '=', self.id), ('warehouse_id', '=', warehouse.id)])
        rule = (rules.filtered(lambda r: r.planning_mode != 'manual') or rules)[:1]
        today = company._get_planning_today()
        demand = product._get_daily_demand(warehouse, history_months)
        vendor, lead_time = product._get_vendor_data(company, rule)
        return {
            'date': today.isoformat(),
            'product': {
                'id': self.id,
                'code': self.default_code or '',
                'name': self.name,
                'uom': self.uom_id.name,
            },
            'warehouse': {'id': warehouse.id, 'code': warehouse.code, 'name': warehouse.name},
            'currency': company.currency_id.name,
            'on_hand': product.with_context(warehouse_id=warehouse.id).qty_available,
            'incoming': product._get_incoming(warehouse),
            'demand': demand,
            'forecast': product._get_daily_forecast(rule, demand, today, horizon_days),
            'vendor': vendor,
            'lead_time': lead_time,
            'costs': {
                'unit_cost': product.standard_price,
                'holding_rate': product.planning_holding_rate,
                'holding_per_unit_day': product.standard_price * product.planning_holding_rate / DAYS_PER_YEAR,
                'stockout_per_unit': product.planning_stockout_cost,
                'per_order': product.planning_order_cost,
            },
        }

    def _get_daily_demand(self, warehouse, months):
        """Quantity consumed by the sales of each day until yesterday, whether the product was
        sold itself or built into what was sold. Every day is there, with 0 when nothing was sold."""
        self.ensure_one()
        sources = self._get_demand_sources(warehouse.company_id)
        all_series = self.env['product.product'].union(sources)._get_sales_series(warehouse, 'day', months)
        quantities = defaultdict(float)
        for source, series in all_series.items():
            for date, quantity in series:
                quantities[date] += quantity * sources[source]
        start = min(quantities, default=None)
        days = (max(quantities) - start).days + 1 if quantities else 0
        return {
            'start': start and start.isoformat(),
            'quantities': [quantities[start + timedelta(days=offset)] for offset in range(days)],
            'sources': [{
                'product_id': source.id,
                'code': source.default_code or '',
                'quantity_per_unit': factor,
            } for source, factor in sources.items() if all_series[source]],
        }

    def _get_daily_forecast(self, rule, demand, today, days):
        """Quantity expected each day from today on: predicted by the trained models when the
        product is planned with them, the average of the last year of demand otherwise."""
        self.ensure_one()
        result = {'method': 'average', 'model': None, 'start': today.isoformat()}
        if rule.planning_mode == 'forecast' and rule._get_planning_status() != 'to_train':
            profile = rule._get_demand_profile(days)
            if profile['history']:
                dates = [today + timedelta(days=offset) for offset in range(days)]
                return {
                    **result,
                    # Without enough sales, a model is nothing but the average.
                    'method': 'average' if all(profile['forecasts'].mapped('is_fallback')) else 'model',
                    'model': rule.planning_model_id.name,
                    'quantities': [
                        quantity_between(profile['future'], profile['grain'], date, date + timedelta(days=1))
                        for date in dates],
                    'daily_deviation': rule._get_daily_deviation(profile),
                }
        recent = demand['quantities'][-DAYS_PER_YEAR:]
        return {
            **result,
            'quantities': [fmean(recent) if recent else 0.0] * days,
            'daily_deviation': pstdev(recent) if recent else 0.0,
        }

    def _get_incoming(self, warehouse):
        """What is ordered and not received yet, from the earliest expected date. A date in the
        past means that the receipt is late. The requests for quotation come last: they are not
        confirmed, but what is on them must not be ordered a second time."""
        self.ensure_one()
        get_date = warehouse.company_id._get_planning_date
        # The inventory users are not all allowed to read the purchases.
        moves = self.env['stock.move'].sudo().search([
            ('product_id', '=', self.id),
            ('state', 'in', ('waiting', 'confirmed', 'assigned', 'partially_available')),
            ('location_dest_id', 'child_of', warehouse.view_location_id.id),
            '!', ('location_id', 'child_of', warehouse.view_location_id.id),
        ], order='date, id')
        result = []
        for move in moves:
            order = move.purchase_line_id.order_id
            result.append({
                'date': get_date(move.date).isoformat(),
                'quantity': move.product_qty,
                'ordered_on': get_date(order.date_approve).isoformat() if order.date_approve else None,
                'reference': order.name or move.reference or '',
                'vendor_id': order.partner_id.commercial_partner_id.id or None,
                'confirmed': True,
            })
        lines = self.env['purchase.order.line'].sudo().search([
            ('product_id', '=', self.id),
            ('order_id.state', 'in', ('draft', 'sent', 'to approve')),
            ('order_id.picking_type_id.warehouse_id', '=', warehouse.id),
            ('move_dest_ids', '=', False),  # otherwise it is already promised to something else
        ], order='date_planned, id')
        result += [{
            'date': get_date(line.date_planned or line.order_id.date_order).isoformat(),
            'quantity': line.product_uom_qty,
            'ordered_on': None,
            'reference': line.order_id.name,
            'vendor_id': line.order_id.partner_id.commercial_partner_id.id or None,
            'confirmed': False,
        } for line in lines if line.product_uom_qty > 0]
        return result

    def _get_vendor_data(self, company, rule):
        """Return the vendor that Odoo would order from with its conditions, and its lead time.
        Both are None without any vendor."""
        self.ensure_one()
        # The smallest quantity comes first, for the vendors with several prices.
        seller = rule.supplier_id._get_seller_info() or self._select_seller(quantity=None, ordered_by='min_qty')
        if not seller:
            return None, None
        vendor = seller['partner_id'].commercial_partner_id
        receipts = self._get_vendor_receipts(company).get((self, vendor), [])
        price = seller['currency_id']._convert(
            seller['price_discounted'], company.currency_id, company, fields.Date.today(), round=False)
        return {
            'id': vendor.id,
            'name': vendor.name,
            'price': price,
            'min_quantity': seller['uom_id']._compute_quantity(seller['min_qty'], self.uom_id, round=False),
        }, {
            **self.env['product.supplierinfo']._get_lead_time([days for _date, days in receipts], seller['delay']),
            # To leave the latest receipts out of a training.
            'observed_on': [date.isoformat() for date, _days in receipts],
        }
