from datetime import timedelta

from odoo.exceptions import AccessError, UserError
from odoo.tests import Form, new_test_user, tagged

from odoo.addons.stock_demand_forecast.tests.test_planning import PlanningCommon


@tagged('post_install', '-at_install')
class TestFlow(PlanningCommon):
    """Choosing a replenishment method from the product, and following the trained models."""

    def _rule(self, product):
        return self.env['stock.warehouse.orderpoint'].search([('product_id', '=', product.id)])

    # === The method belongs to the product === #

    def test_method_is_persistent(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        self.assertFalse(self.table.planning_mode)
        self._plan(self.table, mode='history', frequency='quarter')
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual((self.table.planning_mode, self.table.planning_frequency), ('history', 'quarter'))
        self.assertAlmostEqual(self.table.planning_max_qty - self.table.planning_min_qty, 910)
        rule = self._rule(self.table)

        # Nothing is to order: the replenishment report cleans such rules up.
        self.env['stock.quant']._update_available_quantity(self.table, self.warehouse.lot_stock_id, 100000)
        rule.invalidate_recordset()
        rule._compute_qty_to_order_computed()
        self.env['stock.warehouse.orderpoint'].action_open_orderpoints()
        rule.action_replenish()
        self._run_cron()
        self.env.invalidate_all()
        self.assertEqual(self._rule(self.table), rule)
        self.assertEqual(self.table.planning_mode, 'history')

        self.table.planning_mode = 'forecast'
        self.assertEqual(self._rule(self.table), rule)
        self.assertEqual(rule.planning_mode, 'forecast')
        self.assertEqual(self.table.planning_frequency, 'quarter')

    def test_manual_method(self):
        self.table.write({'planning_mode': 'manual', 'planning_min_qty': 5, 'planning_max_qty': 25})
        rule = self._rule(self.table)
        self.assertEqual((rule.product_min_qty, rule.product_max_qty, rule.trigger), (5, 25, 'manual'))
        self.assertEqual(self.table.planning_to_order, 25)
        self.table.planning_max_qty = 30
        self.assertEqual(rule.product_max_qty, 30)

    def test_method_on_creation_and_archived_rule(self):
        product = self.env['product.product'].create({
            'name': 'Shelf', 'type': 'consu', 'is_storable': True, 'planning_mode': 'manual'})
        rule = self._rule(product)
        rule.active = False
        self.env.invalidate_all()
        self.assertFalse(product.planning_mode)
        product.planning_mode = 'history'
        self.assertTrue(rule.active)
        self.assertEqual(rule.planning_mode, 'history')

    def test_method_needs_tracked_inventory(self):
        service = self.env['product.product'].create({'name': 'Advice', 'type': 'service'})
        with self.assertRaises(UserError):
            service.planning_mode = 'history'

    def test_method_shared_by_warehouses(self):
        self._sell_monthly(self.table, 6, lambda i: 10)
        self.table.planning_mode = 'history'
        other = self.env['stock.warehouse'].create({'name': 'Second', 'code': 'SEC', 'company_id': self.company.id})
        rule = self.env['stock.warehouse.orderpoint'].create({
            'product_id': self.table.id, 'warehouse_id': other.id,
            'location_id': other.lot_stock_id.id, 'company_id': self.company.id})
        self.assertEqual(rule.planning_mode, 'history')
        self.table.planning_frequency = 'week'
        self.assertEqual(self._rule(self.table).mapped('planning_frequency'), ['week', 'week'])

    def test_search_and_roles(self):
        self._create_boms()
        self.table.planning_mode = 'manual'
        products = self.table + self.leg + self.screw
        domain = [('id', 'in', products.ids)]
        Product = self.env['product.product']
        self.assertEqual(Product.search([*domain, ('planning_mode', '=', 'manual')]), self.table)
        self.assertEqual(Product.search([*domain, ('planning_mode', '=', False)]), self.leg + self.screw)
        self.assertEqual(Product.search([*domain, ('planning_mode', '!=', False)]), self.table)
        self.assertEqual(products.mapped('planning_role'), ['finished', 'subassembly', 'component'])

    def test_planner_does_not_need_product_rights(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        table = self.table.with_user(self.user)
        with self.assertRaises(AccessError):
            table.name = 'Renamed'
        table.planning_mode = 'forecast'
        for step in table.action_train_planning()['params']['steps']:
            getattr(self.env[step['model']].with_user(self.user).browse(step['id']), step['method'])()
        self.env.invalidate_all()
        self.assertEqual(table.planning_state, 'good')
        stock_user = new_test_user(
            self.env, 'picker', groups='stock.group_stock_user',
            company_id=self.company.id, company_ids=self.company.ids)
        with self.assertRaises(AccessError):
            self.table.with_user(stock_user).planning_mode = 'manual'

    def test_product_forms(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        with Form(self.table, 'product.product_normal_form_view') as form:
            form.planning_mode = 'forecast'
        self.assertEqual(self.table.planning_status, 'to_train')
        with Form(self.table.product_tmpl_id, 'product.product_template_only_form_view') as form:
            with form.product_variant_ids.edit(0) as line:
                line.planning_mode = 'history'
        self.env.invalidate_all()
        self.assertEqual(self.table.planning_mode, 'history')

    # === Training what is chosen === #

    def test_each_frequency_is_trained_once(self):
        self._sell_monthly(self.table, 12, lambda i: 10 + i)
        Forecast = self.env['demand.forecast']
        self.table.write({'planning_mode': 'forecast', 'planning_frequency': 'month'})
        self.assertFalse(Forecast.search([('product_id', '=', self.table.id)]))
        self._plan(self.table, frequency='month')
        forecast = Forecast.search([('product_id', '=', self.table.id)])
        self.assertEqual((forecast.grain, len(forecast.training_ids)), ('month', 1))
        self._plan(self.table, frequency='week')
        self.assertEqual(
            set(Forecast.search([('product_id', '=', self.table.id)]).mapped('grain')), {'month', 'week'})
        # Back to a frequency already trained: there is only to compute.
        self.table.planning_frequency = 'month'
        self.assertEqual(self.table.planning_status, 'to_compute')

    def test_component_uses_the_models_of_its_products(self):
        self._create_boms()
        self._sell_monthly(self.table, 12, lambda i: 10)
        self._plan(self.screw, mode='forecast')
        self.assertEqual(self.screw.planning_forecast_ids.product_id, self.table)
        self.assertEqual(self.screw.planning_state, 'good')

    def test_states(self):
        self._sell_monthly(self.table, 3, lambda i: 10)
        self._plan(self.table + self.leg, mode='forecast')
        self.assertEqual(self.table.planning_state, 'average')
        self.assertEqual(self.leg.planning_state, 'none')

    # === Models, trainings and metrics === #

    def test_metrics(self):
        self._sell_monthly(self.table, 10, lambda i: 10)
        self._plan(self.table, mode='forecast')
        forecast = self.table.planning_forecast_ids
        series = [(line.date, line.actual_qty) for line in forecast.line_ids.sorted('date') if line.period_type != 'forecast']
        # Ten times the sales of the last two periods, sold 20% less than expected.
        expected = [quantity * 0.8 for _date, quantity in series]
        metrics = forecast._get_metrics(series, expected, range(8, 10))
        self.assertAlmostEqual(metrics['accuracy'], 0.8)
        self.assertAlmostEqual(metrics['bias'], -0.2)
        self.assertAlmostEqual(metrics['mae'], 0.2 * (series[8][1] + series[9][1]) / 2)
        self.assertEqual(metrics['validation_count'], 2)

    def test_daily_metrics_are_measured_by_week(self):
        for week in range(1, 11):
            self._sell(self.table, 7, self.today - timedelta(days=7 * week))
        self._plan(self.table, mode='forecast', frequency='day')
        self.assertGreater(self.table.planning_accuracy, 0.8)
        self.assertEqual(self.table.planning_state, 'good')

    def test_model_worse_than_average_is_weak(self):
        # A growth that stops: following the trend is worse than the average.
        self._sell_monthly(self.table, 15, lambda i: 10 + 3 * i if i < 12 else 12)
        self._plan(self.table, mode='forecast')
        self.assertLess(self.table.planning_forecast_ids.gain, 0)
        self.assertEqual(self.table.planning_state, 'weak')

    def test_changing_settings_outdates_the_trainings(self):
        self._sell_monthly(self.table, 12, lambda i: 10 + i)
        self._plan(self.table, mode='forecast')
        forecast = self.table.planning_forecast_ids
        self.model.name = 'Renamed'
        self.assertEqual(forecast.state, 'good')
        self.model.use_trend = False
        self.assertEqual(forecast.state, 'outdated')
        self.assertEqual(self.model.outdated_count, 1)
        self._rule(self.table).planning_last_run -= timedelta(days=40)
        self._run_cron()
        self.assertNotEqual(forecast.state, 'outdated')
        self.assertNotIn('trend', forecast.parameters['columns'])
        self.assertEqual(len(forecast.training_ids), 2)
        self.assertEqual(forecast.last_origin, 'scheduled')
        self.assertNotEqual(*forecast.training_ids.mapped('settings'))

    def test_train_wizard(self):
        self._create_boms()
        self._sell_monthly(self.table, 12, lambda i: 10)
        wizard = self.env['demand.forecast.train'].with_context(default_model_id=self.model.id).create({
            'warehouse_id': self.warehouse.id, 'scope': 'selection',
            'product_ids': self.screw.ids, 'train_week': True})
        self.assertEqual(wizard.model_ids, self.model)
        steps = wizard.action_train()['params']['steps']
        self.assertEqual({step['kind'] for step in steps}, {'train'})
        forecasts = self.env['demand.forecast'].browse([step['id'] for step in steps])
        for forecast in forecasts:
            self.assertIn('accurate', forecast.run_training()['summary'])
        self.assertEqual(forecasts.product_id, self.table)
        self.assertEqual(set(forecasts.mapped('grain')), {'week', 'month'})
        self.assertNotIn('draft', forecasts.mapped('state'))
        self.assertEqual(self.model.forecast_count, 2)
        wizard.write({'train_week': False, 'train_month': False})
        with self.assertRaises(UserError):
            wizard.action_train()

    def test_learnt_summary(self):
        self._sell_monthly(self.table, 24, lambda i: 10 + i)
        self._plan(self.table, mode='forecast')
        self.assertIn('Trend: +12', self.table.planning_forecast_ids.learnt)
