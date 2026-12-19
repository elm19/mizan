import json
from datetime import datetime, time, timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, new_test_user, tagged

from odoo.addons.stock_demand_forecast.models.product_supplierinfo import MIN_RECEIPTS
from odoo.addons.stock_demand_forecast.tests.test_planning import PlanningCommon


class PurchasingCommon(PlanningCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.vendor, cls.other_vendor = cls.env['res.partner'].create([{'name': 'Vendor'}, {'name': 'Other Vendor'}])
        cls.seller = cls._create_seller(cls.screw, cls.vendor, price=2, min_qty=10, delay=7)

    @classmethod
    def _create_seller(cls, product, vendor, **values):
        return cls.env['product.supplierinfo'].create({
            'partner_id': vendor.id,
            'product_tmpl_id': product.product_tmpl_id.id,
            'company_id': cls.company.id,
            **values,
        })

    def _order(self, vendor, quantity, ordered_on, product=None, expected_in=7):
        """Confirm a purchase order, as if it had been done on `ordered_on`."""
        ordered_at = datetime.combine(ordered_on, time(9))
        order = self.env['purchase.order'].create({
            'partner_id': vendor.id,
            'date_order': ordered_at,
            'order_line': [Command.create({
                'product_id': (product or self.screw).id,
                'product_qty': quantity,
                'price_unit': 2,
                'date_planned': ordered_at + timedelta(days=expected_in),
            })],
        })
        order.button_confirm()
        order.date_approve = ordered_at
        return order

    def _receive(self, order, received_on, quantity=None):
        """Receive an order, with a backorder when `quantity` is not the whole of it."""
        picking = order.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel'))
        move = picking.move_ids
        move.quantity = quantity or move.product_uom_qty
        move.picked = True
        picking._action_done()
        picking.date_done = datetime.combine(received_on, time(15))
        return picking

    def _buy(self, vendor, delays, product=None):
        start = self.today - timedelta(days=300)
        for index, days in enumerate(delays):
            ordered_on = start + timedelta(days=index * 10)
            self._receive(self._order(vendor, 10, ordered_on, product), ordered_on + timedelta(days=days))
        self.env.invalidate_all()


@tagged('post_install', '-at_install')
class TestCosts(PurchasingCommon):

    def test_company_defaults_and_product_costs(self):
        self.company.write({
            'planning_holding_rate': 0.365, 'planning_stockout_cost': 8, 'planning_order_cost': 30})
        self.screw.standard_price = 100
        self.assertEqual(self.screw.planning_stockout_cost, 8)
        self.assertEqual(self.screw.planning_order_cost, 30)
        self.assertAlmostEqual(self.screw.planning_holding_day_cost, 0.1)
        self.assertFalse(self.screw.planning_has_own_costs)

        # Free orders are not the same as following the company.
        self.screw.planning_order_cost = 0
        self.company.write({'planning_order_cost': 50, 'planning_stockout_cost': 9})
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual(self.screw.planning_order_cost, 0)
        self.assertEqual(self.screw.planning_stockout_cost, 9)
        self.assertTrue(self.screw.planning_has_own_costs)
        self.assertEqual(self.leg.planning_order_cost, 50)

        self.screw.action_reset_costs()
        self.company.planning_order_cost = 60
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual(self.screw.planning_order_cost, 60)
        self.assertFalse(self.screw.planning_has_own_costs)

    def test_costs_per_company(self):
        other = self.env['res.company'].create({'name': 'Other Company'})
        default = other.planning_stockout_cost
        self.company.planning_stockout_cost = default + 1
        self.screw.planning_order_cost = 77
        self.assertEqual(other.planning_stockout_cost, default)
        self.assertEqual(self.screw.with_company(other).planning_stockout_cost, default)
        self.assertNotEqual(self.screw.with_company(other).planning_order_cost, 77)

    def test_costs_cannot_be_negative(self):
        for record in (self.screw, self.company):
            for name in ('planning_holding_rate', 'planning_stockout_cost', 'planning_order_cost'):
                with self.subTest(record=record, name=name), self.assertRaises(ValidationError):
                    record[name] = -1

    def test_settings(self):
        order_cost = self.company.planning_order_cost
        self.assertTrue(order_cost)
        with Form(self.env['res.config.settings']) as form:
            form.planning_holding_rate = 0.3
            form.planning_stockout_cost = 12
        form.record.execute()
        self.assertAlmostEqual(self.leg.planning_holding_rate, 0.3)
        self.assertEqual(self.leg.planning_stockout_cost, 12)
        self.assertEqual(self.leg.planning_order_cost, order_cost)
        self.company.planning_order_cost = 40
        self.assertEqual(self.leg.planning_stockout_cost, 12)

    def test_access(self):
        # Managing the inventory is enough, as for the rest of the planning.
        self.assertFalse(self.screw.with_user(self.user).has_access('write'))
        self.screw.with_user(self.user).planning_stockout_cost = 3
        self.assertEqual(self.screw.planning_stockout_cost, 3)
        with self.assertRaises(AccessError):
            self.screw.with_user(self.user).write({'planning_stockout_cost': 4, 'name': 'Bolt'})
        self.screw.with_user(self.user).action_reset_costs()
        self.assertFalse(self.screw.planning_has_own_costs)

        clerk = new_test_user(
            self.env, 'clerk', groups='stock.group_stock_user',
            company_id=self.company.id, company_ids=[Command.set(self.company.ids)])
        self.assertEqual(self.screw.with_user(clerk).planning_order_cost, self.company.planning_order_cost)
        with self.assertRaises(AccessError):
            self.screw.with_user(clerk).planning_stockout_cost = 4


@tagged('post_install', '-at_install')
class TestLeadTime(PurchasingCommon):

    def test_observed_delays(self):
        delays = [6, 8, 7, 12, 7]
        self._buy(self.vendor, delays)
        self._buy(self.other_vendor, [30])
        self.assertEqual(self.seller.lead_receipt_count, 5)
        self.assertEqual(self.seller.lead_delays, '6, 8, 7, 12, 7')
        self.assertAlmostEqual(self.seller.lead_mean_days, 8)
        self.assertAlmostEqual(self.seller.lead_deviation_days, 5.5 ** 0.5, places=1)
        self.assertEqual(self.seller.lead_source, 'observed')
        self.assertAlmostEqual(self.seller.lead_used_days, 8)

    def test_configured_delay_until_enough_receipts(self):
        self.assertEqual((self.seller.lead_receipt_count, self.seller.lead_source), (0, 'configured'))
        self.assertFalse(self.seller.lead_delays)
        self._buy(self.vendor, [20] * (MIN_RECEIPTS - 1))
        self.assertEqual(self.seller.lead_source, 'configured')
        self.assertEqual(self.seller.lead_used_days, 7)
        self.assertEqual(self.seller.lead_mean_days, 20)

    def test_partial_receipts_and_returns(self):
        ordered_on = self.today - timedelta(days=50)
        order = self._order(self.vendor, 10, ordered_on)
        first = self._receive(order, ordered_on + timedelta(days=5), quantity=4)
        self._receive(order, ordered_on + timedelta(days=9))
        returned = first._create_return()
        returned.move_ids.write({'product_uom_qty': 4, 'quantity': 4, 'picked': True})
        returned._action_done()
        self._order(self.vendor, 10, self.today)  # not received
        self.env.invalidate_all()
        self.assertEqual((returned.move_ids.state, returned.move_ids.location_dest_usage), ('done', 'supplier'))
        self.assertEqual(self.seller.lead_delays, '5, 9')

    def test_contact_of_the_vendor(self):
        contact = self.env['res.partner'].create({'name': 'Sales', 'parent_id': self.vendor.id, 'type': 'other'})
        self._buy(contact, [4])
        self.assertEqual(self.seller.lead_delays, '4')

    def test_dates_are_those_of_the_company(self):
        self.company.partner_id.tz = 'Asia/Tokyo'
        ordered_on = self.today - timedelta(days=50)
        order = self._order(self.vendor, 10, ordered_on)
        picking = self._receive(order, ordered_on + timedelta(days=5))
        picking.date_done = datetime.combine(ordered_on + timedelta(days=5), time(20))  # 5 AM the next day
        self.env.invalidate_all()
        self.assertEqual(self.seller.lead_delays, '6')

    def test_access_and_views(self):
        self._buy(self.vendor, [6, 8])
        seller = self.seller.with_user(self.user)
        self.assertEqual(seller.lead_delays, '6, 8')
        self.assertEqual(Form(seller).lead_receipt_count, 2)
        for xmlid in ('action_supplier_lead_time', 'action_product_costs'):
            action = self.env['ir.actions.actions'].with_user(self.user)._for_xml_id(f'stock_demand_forecast.{xmlid}')
            model = self.env[action['res_model']].with_user(self.user)
            specification = {name: {} for name in model.get_view(action['view_id'][0], 'list')['models'][model._name]}
            self.assertTrue(model.web_search_read([], specification, limit=5)['records'])


@tagged('post_install', '-at_install')
class TestReplenishmentData(PurchasingCommon):

    def _get_data(self, product=None, **kwargs):
        self.env.invalidate_all()
        data = (product or self.screw)._get_replenishment_data(self.warehouse, **kwargs)
        self.assertEqual(json.loads(json.dumps(data)), data)
        return data

    def test_everything_at_once(self):
        self._create_boms()  # 24 screws a table, 6 a leg
        self._sell(self.table, 2, self.today - timedelta(days=4))
        self._sell(self.leg, 1, self.today - timedelta(days=2))
        self._sell(self.screw, 5, self.today - timedelta(days=2))
        self._sell(self.table, 100, self.today)  # the day is not over
        self._buy(self.vendor, [6, 8, 7, 12, 7])
        self._order(self.vendor, 30, self.today - timedelta(days=1))
        self.screw.standard_price = 1.825
        self.company.write({'planning_holding_rate': 0.2, 'planning_stockout_cost': 8, 'planning_order_cost': 30})

        data = self._get_data(horizon_days=10)
        self.assertEqual(data['on_hand'], 50)
        self.assertEqual(data['date'], self.today.isoformat())
        self.assertEqual([(line['date'], line['quantity'], line['ordered_on']) for line in data['incoming']], [
            ((self.today + timedelta(days=6)).isoformat(), 30, (self.today - timedelta(days=1)).isoformat())])
        self.assertEqual(data['demand']['start'], (self.today - timedelta(days=4)).isoformat())
        self.assertEqual(data['demand']['quantities'], [48, 0, 11, 0])
        self.assertEqual(
            {source['product_id']: source['quantity_per_unit'] for source in data['demand']['sources']},
            {self.table.id: 24, self.leg.id: 6, self.screw.id: 1})
        self.assertEqual(data['forecast']['method'], 'average')
        self.assertEqual(len(data['forecast']['quantities']), 10)
        self.assertAlmostEqual(data['forecast']['quantities'][0], 59 / 4)
        self.assertEqual(data['vendor'], {
            'id': self.vendor.id, 'name': 'Vendor', 'price': 2, 'min_quantity': 10})
        self.assertEqual(data['lead_time']['source'], 'observed')
        self.assertEqual(data['lead_time']['observed_days'], [6, 8, 7, 12, 7])
        self.assertAlmostEqual(data['lead_time']['mean_days'], 8)
        self.assertAlmostEqual(data['costs']['holding_per_unit_day'], 0.001)
        self.assertEqual((data['costs']['stockout_per_unit'], data['costs']['per_order']), (8, 30))

    def test_forecast_of_the_trained_model(self):
        self._sell_monthly(self.table, 12, lambda i: 10 + i)
        rule = self._create_rule(self.table, planning_mode='forecast')
        data = self._get_data(self.table, horizon_days=400)
        self.assertEqual((data['forecast']['method'], data['forecast']['model']), ('model', self.model.name))
        self.assertEqual(len(data['forecast']['quantities']), 400)
        self.assertAlmostEqual(sum(data['forecast']['quantities'][:30]) / 30, rule.daily_demand, delta=1)
        self.assertGreater(data['forecast']['quantities'][-1], 0)

        rule.planning_frequency = 'week'  # needs another training
        self.assertEqual(rule.planning_status, 'to_train')
        self.assertEqual(self._get_data(self.table)['forecast']['method'], 'average')

    def test_vendor_conditions(self):
        """Price in another currency, per dozen, with a discount from 5 dozens on."""
        currency = self.env['res.currency'].create({
            'name': 'TST', 'symbol': 'T', 'rate_ids': [Command.create({
                'name': self.today - timedelta(days=1), 'rate': 4, 'company_id': self.company.id})]})
        common = {'currency_id': currency.id, 'uom_id': self.dozen.id, 'delay': 3}
        self.seller.write({**common, 'price': 96, 'min_qty': 2})
        self._create_seller(self.screw, self.vendor, price=48, min_qty=5, **common)
        data = self._get_data()
        self.assertEqual(data['vendor']['min_quantity'], 24)
        self.assertAlmostEqual(data['vendor']['price'], 96 / 12 / 4)
        self.assertEqual((data['lead_time']['source'], data['lead_time']['mean_days']), ('configured', 3))

        # The vendor chosen on the rule comes first.
        seller = self._create_seller(self.screw, self.other_vendor, price=1, delay=9)
        self._create_rule(self.screw, supplier_id=seller.id)
        self.assertEqual(self._get_data()['vendor']['id'], self.other_vendor.id)

    def test_nothing_known(self):
        data = self._get_data(self.leg, horizon_days=3)
        self.assertIsNone(data['vendor'])
        self.assertIsNone(data['lead_time'])
        self.assertEqual((data['on_hand'], data['incoming']), (0, []))
        self.assertEqual(data['demand'], {'start': None, 'quantities': [], 'sources': []})
        self.assertEqual(data['forecast']['quantities'], [0, 0, 0])

    def test_inventory_manager(self):
        self._create_boms()
        self._sell(self.table, 2, self.today - timedelta(days=4))
        self._buy(self.vendor, [6])
        self._order(self.vendor, 30, self.today)
        self.env.invalidate_all()
        data = self.screw.with_user(self.user)._get_replenishment_data(self.warehouse)
        self.assertEqual(data['demand']['quantities'][0], 48)
        self.assertEqual(data['lead_time']['observed_days'], [6])
        self.assertEqual(len(data['incoming']), 1)
