from collections import defaultdict
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta

from odoo import fields, models

from ..tools.periods import iter_periods, next_period, period_days, period_start


class ProductProduct(models.Model):
    _inherit = 'product.product'

    def _get_demand_sources(self, company):
        """Return the products whose sales consume this one: itself, and whatever is built
        from it at any level, with the quantity consumed per unit sold.

        :rtype: dict[product.product, float]
        """
        self.ensure_one()
        sources = defaultdict(float)

        def visit(product, factor, path):
            sources[product] += factor
            lines = self.env['mrp.bom.line'].sudo().search([
                ('product_id', '=', product.id),
                ('bom_id.active', '=', True),
                ('bom_id.company_id', 'in', [False, company.id]),
            ])
            for line in lines:
                bom = line.bom_id
                parents = bom.product_id or bom.product_tmpl_id.product_variant_ids
                used_boms = bom._bom_find(parents, company_id=company.id)
                for parent in parents - path:
                    if used_boms[parent] != bom or line._skip_bom_line(parent):
                        continue
                    consumed = line.uom_id._compute_quantity(line.product_qty, product.uom_id, round=False)
                    produced = bom.uom_id._compute_quantity(bom.product_qty, parent.uom_id, round=False)
                    if produced:
                        visit(parent, factor * consumed / produced, path | parent)

        product = self.sudo()
        visit(product, 1.0, product)
        return {source.sudo(False): factor for source, factor in sources.items()}

    def _get_sales_series(self, warehouse, grain, months):
        """Return the confirmed sales of each product per complete period, in its own unit.

        The running period is left out, being incomplete. A series starts with the first sale
        when it is more recent than `months`.

        :rtype: dict[product.product, list[tuple[date, float]]]
        """
        tz = warehouse.company_id.partner_id.tz or 'UTC'
        today = datetime.now(ZoneInfo(tz)).date()
        end = period_start(today, grain)
        start = period_start(end - relativedelta(months=months), grain)
        report = self.env['sale.report'].sudo().with_context(tz=tz)
        domain = [
            ('product_id', 'in', self.ids),
            ('warehouse_id', '=', warehouse.id),
            ('state', 'in', report._get_done_states()),
        ]
        first_sales = {
            product.id: fields.Datetime.context_timestamp(report, first).date()
            for product, first in report._read_group(domain, ['product_id'], ['date:min'])
        }
        # One day of margin: the bounds are local dates, the orders are stored in UTC.
        groups = report._read_group(
            [
                *domain,
                ('date', '>=', datetime.combine(start - timedelta(days=1), time.min)),
                ('date', '<', datetime.combine(end + timedelta(days=1), time.min)),
            ],
            ['product_id', 'date:day'], ['product_uom_qty:sum'])
        quantities = defaultdict(lambda: defaultdict(float))
        for product, day, quantity in groups:
            quantities[product.id][period_start(day.date(), grain)] += quantity

        result = {}
        for product in self:
            first_sale = first_sales.get(product.id)
            if not first_sale:
                result[product] = []
                continue
            first_period = start
            if first_sale >= start:
                first_period = period_start(first_sale, grain)
                # A launch late in a period would pass for a slow period.
                if (first_sale - first_period).days > period_days(first_period, grain) / 2:
                    first_period = next_period(first_period, grain)
            result[product] = [
                (date, quantities[product.id][date])
                for date in iter_periods(first_period, end, grain)
            ]
        return result
