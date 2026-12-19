from statistics import fmean, stdev

from odoo.tests import TransactionCase, tagged

from odoo.addons.demand_demo_data.purchases import ORDER_REF, VENDORS, seed_purchases


@tagged('post_install', '-at_install')
class TestDemoPurchases(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=cls.env.ref('base.main_company').ids))
        cls.products = cls.env['product.product'].search([
            ('default_code', 'in', [code for *_vendor, codes in VENDORS.values() for code in codes])])
        cls.domain = [('partner_ref', '=like', ORDER_REF + '%')]

    def _count(self):
        return {
            name: self.env[name].with_context(active_test=False).search_count([])
            for name in ('purchase.order', 'product.supplierinfo', 'res.partner', 'stock.move', 'stock.picking')
        }

    def test_running_twice_changes_nothing(self):
        quantities = self.products.mapped('qty_available')
        counts = self._count()
        seed_purchases(self.env)
        self.env.invalidate_all()
        self.assertEqual(self._count(), counts)
        self.assertEqual(self.products.mapped('qty_available'), quantities)

    def test_stock_is_unchanged(self):
        """What was received was consumed, product by product."""
        moves = self.env['purchase.order'].search(self.domain).picking_ids.move_ids
        self.assertEqual(set(moves.mapped('state')), {'done'})
        consumed = self.env['stock.move'].search([
            ('origin', '=like', ORDER_REF + '%'), ('location_dest_usage', '=', 'production')])
        for product in self.products:
            received = moves.filtered(lambda m: m.product_id == product)
            self.assertTrue(received)
            self.assertEqual(
                sum(received.mapped('quantity')),
                sum(consumed.filtered(lambda m: m.product_id == product).mapped('quantity')))

    def test_vendors_and_route(self):
        buy_route = self.env.ref('purchase_stock.route_warehouse0_buy')
        warehouse = self.env['stock.warehouse'].search([('company_id', '=', self.env.company.id)], limit=1)
        for product in self.products:
            self.assertTrue(product.seller_ids)
            self.assertIn(buy_route, product.route_ids)
            rules = product._get_rules_from_location(warehouse.lot_stock_id)
            self.assertLess(rules._get_lead_days(product)[0]['total_delay'], 365)

    def test_delays_tell_the_vendors_apart(self):
        delays = {}
        for email, (name, *_rest) in VENDORS.items():
            orders = self.env['purchase.order'].search([*self.domain, ('partner_id.email', '=', email)])
            self.assertGreater(len(orders), 40)
            delays[name] = [(order.effective_date.date() - order.date_approve.date()).days for order in orders]
        self.assertLess(stdev(delays['Atlas Steel']), 1.5)
        self.assertGreater(stdev(delays['Bamboo Trading']), 4)
        late = [days > 10 for days in delays['Global Parts']]
        self.assertGreater(fmean(late), 0.5)
