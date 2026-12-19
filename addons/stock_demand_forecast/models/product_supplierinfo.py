from statistics import fmean, stdev

from odoo import api, fields, models

# With fewer receipts, an average says little: the delay configured on the vendor is used.
MIN_RECEIPTS = 5
LEAD_TIME_SOURCES = [
    ('observed', 'Real Receipts'),
    ('configured', 'Promised Delay'),
]


class ProductSupplierinfo(models.Model):
    """How long a vendor really takes, next to the delay that was agreed on."""
    _inherit = 'product.supplierinfo'

    lead_receipt_count = fields.Integer(
        'Receipts', compute='_compute_lead_time',
        help="Number of receipts of this product from this vendor.")
    lead_mean_days = fields.Float(
        'Average Delay', compute='_compute_lead_time', digits=(16, 1),
        help="Average number of days between the confirmation of an order and its receipt.")
    lead_deviation_days = fields.Float(
        'Deviation (Days)', compute='_compute_lead_time', digits=(16, 1),
        help="Standard deviation of the delays: the higher, the less predictable the vendor.")
    lead_delays = fields.Text(
        'Observed Delays', compute='_compute_lead_time',
        help="Days taken by each receipt, from the oldest to the latest.")
    lead_source = fields.Selection(
        LEAD_TIME_SOURCES, 'Based On', compute='_compute_lead_time',
        help=f"Real Receipts: from {MIN_RECEIPTS} receipts on, the real delays are used.\n"
             "Promised Delay: until then, the delay entered on the vendor is used.")
    lead_used_days = fields.Float(
        'Delay Used', compute='_compute_lead_time', digits=(16, 1),
        help="The average of the real delays, or the promised one when there are too few receipts.")

    @api.depends_context('company')
    @api.depends('partner_id', 'product_id', 'product_tmpl_id', 'company_id', 'delay')
    def _compute_lead_time(self):
        for company, sellers in self.grouped(lambda s: s.company_id or self.env.company).items():
            products = sellers.product_id | sellers.product_tmpl_id.product_variant_ids
            receipts = products._get_vendor_receipts(company)
            for seller in sellers:
                variants = seller.product_id or seller.product_tmpl_id.product_variant_ids
                vendor = seller.partner_id.commercial_partner_id
                found = [receipt for variant in variants._origin for receipt in receipts.get((variant, vendor), [])]
                lead_time = self._get_lead_time([days for _date, days in sorted(found)], seller.delay)
                seller.lead_receipt_count = lead_time['receipt_count']
                seller.lead_mean_days = lead_time['observed_mean_days']
                seller.lead_deviation_days = lead_time['observed_deviation_days']
                seller.lead_delays = ', '.join(map(str, lead_time['observed_days']))
                seller.lead_source = lead_time['source']
                seller.lead_used_days = lead_time['mean_days']

    @api.model
    def _get_lead_time(self, delays, configured):
        """Sum the observed `delays` up, and choose between them and the `configured` one."""
        mean = fmean(delays) if delays else 0.0
        deviation = stdev(delays) if len(delays) > 1 else 0.0
        is_observed = len(delays) >= MIN_RECEIPTS
        return {
            'source': 'observed' if is_observed else 'configured',
            'mean_days': mean if is_observed else float(configured),
            'deviation_days': deviation if is_observed else 0.0,
            'configured_days': configured,
            'receipt_count': len(delays),
            'observed_mean_days': mean,
            'observed_deviation_days': deviation,
            'observed_days': delays,
        }


class ProductProduct(models.Model):
    _inherit = 'product.product'

    def _get_vendor_receipts(self, company):
        """Return the date and the delay, in days, of each receipt of the products, by vendor.

        The delay goes from the confirmation of the purchase order to the receipt, in calendar
        days. An order received in several times counts as many receipts; the returns and what is
        delivered straight to a customer are left out.

        :rtype: dict[tuple[product.product, res.partner], list[tuple[date, int]]]
        """
        # The inventory users are not all allowed to read the purchases.
        moves = self.env['stock.move'].sudo().search([
            ('product_id', 'in', self.ids),
            ('company_id', '=', company.id),
            ('state', '=', 'done'),
            ('quantity', '>', 0),
            ('purchase_line_id.order_id.date_approve', '!=', False),
            ('location_id.usage', 'in', ('supplier', 'transit')),
            ('location_dest_id.usage', 'in', ('internal', 'transit')),
            ('origin_returned_move_id', '=', False),
        ], order='date, id')
        # A calculation as of a past day does not know the receipts that followed.
        known_until = fields.Date.to_date(self.env.context.get('planning_today'))
        receipts = {}
        for move in moves:
            order = move.purchase_line_id.order_id
            key = move.product_id.sudo(False), order.partner_id.commercial_partner_id.sudo(False)
            # The same product on several lines of an order is received once.
            receipt = order, move.picking_id or move
            date = company._get_planning_date(move.date)
            if known_until and date >= known_until:
                continue
            days = max((date - company._get_planning_date(order.date_approve)).days, 0)
            receipts.setdefault(key, {}).setdefault(receipt, (date, days))
        return {key: list(found.values()) for key, found in receipts.items()}
