from datetime import datetime, time, timedelta
from unittest.mock import patch

from dateutil.relativedelta import relativedelta

from odoo import Command, fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, TransactionCase, new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.stock_demand_forecast.tools.periods import iter_periods, period_days


class PlanningCommon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env['res.company'].create({'name': 'Planning Company'})
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=cls.company.ids))
        cls.warehouse = cls.env['stock.warehouse'].search([('company_id', '=', cls.company.id)], limit=1)
        cls.partner = cls.env['res.partner'].create({'name': 'Customer'})
        cls.unit = cls.env.ref('uom.product_uom_unit')
        cls.dozen = cls.env.ref('uom.product_uom_dozen')
        # A model of its own, used by default, so as not to count what exists in the database.
        cls.model = cls.env.ref('stock_demand_forecast.forecast_model_linear_regression').copy({
            'name': 'Test Regression', 'sequence': -1})
        cls.table, cls.leg, cls.screw = cls.env['product.product'].create([
            {'name': name, 'type': 'consu', 'is_storable': True} for name in ('Table', 'Leg', 'Screw')
        ])
        cls.today = cls.company._get_planning_today()
        cls.month = cls.today.replace(day=1)
        cls.user = new_test_user(
            cls.env, 'planner', groups='stock.group_stock_manager',
            company_id=cls.company.id, company_ids=[Command.set(cls.company.ids)])

    def _sell(self, product, quantity, date, uom=None):
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'warehouse_id': self.warehouse.id,
            'order_line': [Command.create({
                'product_id': product.id,
                'product_uom_qty': quantity,
                'product_uom_id': (uom or self.unit).id,
                'price_unit': 1,
            })],
        })
        order.action_confirm()
        order.date_order = datetime.combine(date, time(12))
        return order

    def _sell_monthly(self, product, months, rate):
        """Sell `rate(index)` a day over the last `months` complete months."""
        start = self.month - relativedelta(months=months)
        for index, date in enumerate(iter_periods(start, self.month, 'month')):
            self._sell(product, rate(index) * period_days(date, 'month'), date)

    def _create_rule(self, product, **values):
        """Create a rule and, as the user would do next, click Train."""
        rule = self.env['stock.warehouse.orderpoint'].create({
            'product_id': product.id,
            'warehouse_id': self.warehouse.id,
            'location_id': self.warehouse.lot_stock_id.id,
            'company_id': self.company.id,
            **values,
        })
        self._run(rule)
        return rule

    def _run(self, rules):
        """Run the steps of the training dialog."""
        rules = rules.filtered(lambda rule: rule.planning_mode != 'manual')
        if rules:
            for step in rules.action_train_planning()['params']['steps']:
                getattr(self.env[step['model']].browse(step['id']), step['method'])()
        self.env.invalidate_all()

    def _plan(self, product, **values):
        """Choose a method from the product, then train and compute it."""
        product.write({f'planning_{name}': value for name, value in values.items()})
        self._run(product._get_planning_rules())

    def _run_cron(self):
        with patch.object(self.registry['ir.cron'], '_commit_progress', lambda *args, **kwargs: 1):
            self.env['stock.warehouse.orderpoint']._cron_update_stock_levels()

    def _create_boms(self):
        """1 table = 4 legs, 1 batch of 2 legs = 1 dozen screws, hence 24 screws a table."""
        self.env['mrp.bom'].create([{
            'product_tmpl_id': self.table.product_tmpl_id.id,
            'product_qty': 1,
            'bom_line_ids': [Command.create({'product_id': self.leg.id, 'product_qty': 4})],
        }, {
            'product_tmpl_id': self.leg.product_tmpl_id.id,
            'product_qty': 2,
            'bom_line_ids': [Command.create({
                'product_id': self.screw.id, 'product_qty': 1, 'uom_id': self.dozen.id})],
        }])


@tagged('post_install', '-at_install')
class TestPlanning(PlanningCommon):

    # === Sales history === #

    def test_history_constant_demand(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        rule = self._create_rule(self.table, planning_mode='history', planning_frequency='month')
        self.assertAlmostEqual(rule.safety_stock_qty, 0)
        self.assertAlmostEqual(rule.daily_demand, 10)
        self.assertEqual(rule.product_min_qty, 10 * (rule.lead_days + 1))
        self.assertEqual(rule.product_max_qty, rule.product_min_qty + 300)

        rule.planning_frequency = 'quarter'
        self._run(rule)
        self.assertEqual(rule.product_max_qty, rule.product_min_qty + 910)
        rule.write({'planning_frequency': 'custom', 'planning_frequency_days': 45})
        self._run(rule)
        self.assertEqual(rule.product_max_qty, rule.product_min_qty + 450)

    def test_history_daily_and_weekly(self):
        for offset in range(1, 71):
            self._sell(self.table, 4, self.today - timedelta(days=offset))
        rule = self._create_rule(self.table, planning_mode='history', planning_frequency='day')
        self.assertEqual(rule.product_min_qty, 4 * (rule.lead_days + 1))
        self.assertEqual(rule.product_max_qty, rule.product_min_qty + 4)
        rule.planning_frequency = 'week'
        self._run(rule)
        self.assertAlmostEqual(rule.cycle_demand_qty, 28)

    def test_safety_stock_follows_service_level(self):
        self._sell_monthly(self.table, 12, lambda i: 5 if i % 2 else 15)
        rule = self._create_rule(self.table, planning_mode='history', planning_service_level=0.5)
        self.assertAlmostEqual(rule.safety_stock_qty, 0)
        rule.planning_service_level = 0.9
        self._run(rule)
        stock_at_90 = rule.safety_stock_qty
        self.assertGreater(stock_at_90, 0)
        rule.planning_service_level = 0.99
        self._run(rule)
        self.assertGreater(rule.safety_stock_qty, stock_at_90)
        for values in ({'planning_service_level': 1}, {'planning_frequency_days': 0}):
            with self.assertRaises(ValidationError):
                rule.write(values)

    def test_sales_are_converted_and_filtered(self):
        for date in iter_periods(self.month - relativedelta(months=3), self.month, 'month'):
            self._sell(self.table, period_days(date, 'month'), date, uom=self.dozen)
        self._sell(self.table, 1000, self.month - relativedelta(months=1)).action_cancel()
        self._sell(self.table, 1000, self.today)
        series = self.table._get_sales_series(self.warehouse, 'month', 12)[self.table]
        self.assertEqual(len(series), 3)
        for date, quantity in series:
            self.assertAlmostEqual(quantity, 12 * period_days(date, 'month'))

    def test_sales_use_the_company_timezone(self):
        self.company.partner_id.tz = 'Asia/Tokyo'
        date = self.company._get_planning_today() - timedelta(days=5)
        order = self._sell(self.table, 7, date)
        order.date_order = datetime.combine(date - timedelta(days=1), time(20))  # 5 AM the next day
        series = self.table._get_sales_series(self.warehouse, 'day', 1)[self.table]
        self.assertEqual(series[0], (date, 7))

    def test_no_sales_keeps_levels(self):
        rule = self._create_rule(self.table, product_min_qty=7, product_max_qty=9)
        for mode in ('history', 'forecast'):
            rule.planning_mode = mode
            self._run(rule)
            self.assertEqual((rule.product_min_qty, rule.product_max_qty), (7, 9))
            self.assertTrue(rule.planning_warning)

    def test_manual_rule_is_untouched(self):
        self._sell_monthly(self.table, 6, lambda i: 10)
        rule = self._create_rule(self.table, product_min_qty=7, product_max_qty=9)
        rule.planning_frequency = 'week'
        self._run_cron()
        self.assertEqual((rule.product_min_qty, rule.product_max_qty), (7, 9))

    # === Demand forecast === #

    def test_forecast_follows_trend(self):
        self._sell_monthly(self.table, 12, lambda i: 10 + i)
        history = self._create_rule(self.table, planning_mode='history')
        average = history.daily_demand
        history.planning_mode = 'forecast'
        self._run(history)
        forecast = history.demand_forecast_ids
        self.assertEqual(forecast.model_id, self.model)
        self.assertEqual(forecast.period_count, 12)
        self.assertEqual(forecast.validation_count, 2)
        self.assertGreater(forecast.accuracy, 0.95)
        self.assertGreater(history.daily_demand, 20)
        self.assertGreater(history.daily_demand, average)
        self.assertEqual(
            set(forecast.line_ids.mapped('period_type')), {'history', 'validation', 'forecast'})

    def test_forecast_never_negative(self):
        self._sell_monthly(self.table, 8, lambda i: 40 - 5 * i)
        rule = self._create_rule(self.table, planning_mode='forecast', planning_frequency='quarter')
        self.assertGreaterEqual(rule.cycle_demand_qty, 0)
        self.assertGreaterEqual(min(rule.demand_forecast_ids.line_ids.mapped('forecast_qty')), 0)

    def test_forecast_falls_back_on_average(self):
        self._sell_monthly(self.table, 3, lambda i: 10)
        rule = self._create_rule(self.table, planning_mode='forecast')
        self.assertTrue(rule.demand_forecast_ids.is_fallback)
        self.assertIn('3 complete periods', rule.planning_warning)
        self.assertAlmostEqual(rule.daily_demand, 10)

    def test_training_is_explicit(self):
        self._sell_monthly(self.table, 8, lambda i: 10)
        rule = self._create_rule(self.table, planning_mode='forecast')
        Forecast = self.registry['demand.forecast.model']
        with patch.object(Forecast, '_linear_regression_fit', autospec=True,
                          side_effect=Forecast._linear_regression_fit) as fit:
            levels = rule.product_min_qty, rule.product_max_qty, rule.planning_updated_on
            rule.write({'planning_service_level': 0.99, 'planning_frequency': 'quarter'})
            self.assertEqual(rule.planning_status, 'to_compute')
            self.assertEqual((rule.product_min_qty, rule.product_max_qty, rule.planning_updated_on), levels)
            rule.run_planning()
            self.assertEqual(rule.planning_status, 'ready')
            self.assertGreater(rule.product_max_qty, levels[1])
            self.assertFalse(fit.called)

            # Another frequency needs another training, which only a click starts.
            rule.planning_frequency = 'week'
            self.assertEqual(rule.planning_status, 'to_train')
            rule.run_planning()
            self.assertEqual(rule.planning_status, 'to_train')
            self.assertFalse(fit.called)
            self._run(rule)
            self.assertEqual(rule.planning_status, 'ready')
            self.assertTrue(fit.called)

    def test_switching_model_trains_the_new_one(self):
        self._sell_monthly(self.table, 8, lambda i: 10)
        rule = self._create_rule(self.table, planning_mode='forecast')
        other = self.model.copy({'name': 'Flat', 'use_trend': False, 'use_seasonality': False})
        rule.planning_model_id = other
        self._run(rule)
        self.assertEqual(rule.demand_forecast_ids.model_id, other)
        self.assertEqual(rule.demand_forecast_ids.parameters['columns'], ['intercept'])

    def test_model_may_decide_stock_levels(self):
        """The entry point of reinforcement learning: a policy instead of a prediction."""
        self._sell_monthly(self.table, 8, lambda i: 10)
        with patch.object(self.registry['demand.forecast.model'], '_linear_regression_stock_levels',
                          lambda self, rule, profile: {'product_min_qty': 123, 'product_max_qty': 456},
                          create=True):
            rule = self._create_rule(self.table, planning_mode='forecast')
        self.assertEqual((rule.product_min_qty, rule.product_max_qty), (123, 456))

    # === Components === #

    def test_components_follow_finished_products(self):
        self._create_boms()
        self._sell_monthly(self.table, 12, lambda i: 10)
        self._sell_monthly(self.leg, 12, lambda i: 1)  # spare parts
        sources = self.screw._get_demand_sources(self.company)
        self.assertEqual(sources, {self.screw: 1, self.leg: 6, self.table: 24})
        for mode in ('history', 'forecast'):
            with self.subTest(mode=mode):
                rule = self._create_rule(self.screw, planning_mode=mode)
                self.assertAlmostEqual(rule.daily_demand, 24 * 10 + 6 * 1, places=2)
                rule.unlink()

    def test_component_needs(self):
        self._create_boms()
        self._sell_monthly(self.table, 12, lambda i: 10)
        rule = self._create_rule(self.table, planning_mode='forecast', planning_frequency='month')
        component = rule.planning_component_ids
        self.assertEqual(component.product_id, self.leg)
        self.assertAlmostEqual(component.required_qty, 1200, places=1)
        self.assertAlmostEqual(
            component.missing_qty, component.required_qty - component.qty_forecast, places=1)
        self.assertFalse(component.component_orderpoint_id)

        rule.action_plan_components()
        leg_rule = component.component_orderpoint_id
        self.assertEqual(leg_rule.planning_status, 'ready')  # the model of the table is used
        self.assertEqual(leg_rule.planning_mode, 'forecast')
        self.assertAlmostEqual(leg_rule.daily_demand, 40, places=2)
        self.assertEqual(leg_rule.planning_component_ids.product_id, self.screw)

    def test_manual_component_rule_is_kept(self):
        self._create_boms()
        self._sell_monthly(self.table, 12, lambda i: 10)
        leg_rule = self._create_rule(self.leg, product_min_qty=3, product_max_qty=5)
        rule = self._create_rule(self.table, planning_mode='history')
        rule.action_plan_components()
        self.assertEqual((leg_rule.planning_mode, leg_rule.product_min_qty), ('manual', 3))
        rule.planning_component_ids.action_plan()
        self.assertEqual(leg_rule.planning_mode, 'history')

    # === Integration with the native replenishment === #

    def test_replenishment_orders_up_to_max(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        rule = self._create_rule(self.table, planning_mode='history')
        self.assertLess(rule.qty_forecast, 0)  # nothing was delivered yet
        self.assertEqual(rule.qty_to_order, rule.product_max_qty - rule.qty_forecast)

    def test_planned_rule_survives_the_report(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        Orderpoint = self.env['stock.warehouse.orderpoint']
        Orderpoint.action_open_orderpoints()
        rule = Orderpoint.search([('product_id', '=', self.table.id)])
        self.assertEqual(rule.trigger, 'manual')
        rule.planning_mode = 'history'
        self._run(rule)
        self.env['stock.quant']._update_available_quantity(
            self.table, self.warehouse.lot_stock_id, 100000)
        rule.invalidate_recordset()
        rule._compute_qty_to_order_computed()
        self.assertEqual(rule.qty_to_order, 0)
        Orderpoint.action_open_orderpoints()
        self.assertTrue(rule.exists())
        rule.planning_mode = 'manual'
        Orderpoint.action_open_orderpoints()
        self.assertFalse(rule.exists())

    def test_suggestion_refuses_planned_rules(self):
        rule = self._create_rule(self.table, planning_mode='history')
        wizard = self.env['stock.orderpoint.suggest'].create({'orderpoint_ids': rule.ids})
        with self.assertRaises(UserError):
            wizard.action_apply()

    def test_cron_survives_a_faulty_rule(self):
        self._sell_monthly(self.table, 8, lambda i: 10)
        self._sell_monthly(self.leg, 8, lambda i: 10)
        rules = self._create_rule(self.table, planning_mode='history') \
            + self._create_rule(self.leg, planning_mode='history')
        rules.write({'planning_last_run': fields.Datetime.now() - timedelta(days=40), 'product_min_qty': 0})
        Orderpoint = self.registry['stock.warehouse.orderpoint']
        get_profile = Orderpoint._get_demand_profile

        def faulty(rule):
            if rule == rules[0]:
                raise ValueError("broken")
            return get_profile(rule)

        with patch.object(Orderpoint, '_get_demand_profile', faulty), \
                mute_logger('odoo.addons.stock_demand_forecast.models.stock_orderpoint'):
            self._run_cron()
        self.assertIn('failed', rules[0].planning_warning)
        self.assertEqual(rules.mapped('planning_status'), ['failed', 'ready'])
        self.assertGreater(rules[1].product_min_qty, 0)

    def test_inventory_manager_without_sales_rights(self):
        self._create_boms()
        self._sell_monthly(self.table, 12, lambda i: 10)
        self.assertFalse(self.env['sale.report'].with_user(self.user).has_access('read'))
        rule = self._create_rule(self.leg).with_user(self.user)
        with Form(rule, 'stock.view_warehouse_orderpoint_form') as form:
            form.planning_mode = 'forecast'
        self.assertEqual(rule.planning_status, 'to_train')
        for step in rule.action_train_planning()['params']['steps']:
            getattr(self.env[step['model']].with_user(self.user).browse(step['id']), step['method'])()
        self.assertAlmostEqual(rule.daily_demand, 40, places=2)
        self.assertTrue(rule.planning_chart['points'])
        table_rule = self._create_rule(self.table, planning_mode='forecast').with_user(self.user)
        table_rule.planning_component_ids.read(['missing_qty', 'component_planning_mode'])
