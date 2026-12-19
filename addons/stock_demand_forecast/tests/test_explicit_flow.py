from datetime import datetime, time, timedelta

from lxml import etree

from odoo import Command, fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, tagged

from odoo.addons.stock_demand_forecast.tests.test_planning import PlanningCommon


@tagged('post_install', '-at_install')
class TestExplicitFlow(PlanningCommon):
    """Nothing runs by accident, everything runs on schedule, and everything is explained."""

    def _sell_daily(self, product, days, quantity):
        """Sell `quantity(date)` on each of the last `days` days, in one order."""
        order = self.env['sale.order'].create([{
            'partner_id': self.partner.id,
            'warehouse_id': self.warehouse.id,
            'state': 'sale',
            'date_order': datetime.combine(self.today - timedelta(days=offset), time(12)),
            'order_line': [Command.create({
                'product_id': product.id,
                'product_uom_qty': quantity(self.today - timedelta(days=offset)),
                'price_unit': 1,
            })],
        } for offset in range(1, days + 1) if quantity(self.today - timedelta(days=offset))])
        self.env.flush_all()
        return order

    def _receive(self, product, quantity, date):
        move = self.env['stock.move'].create({
            'product_id': product.id,
            'product_uom_qty': quantity,
            'location_id': self.env.ref('stock.stock_location_suppliers').id,
            'location_dest_id': self.warehouse.lot_stock_id.id,
            'date': datetime.combine(date, time(12)),
            'company_id': self.company.id,
        })
        move._action_confirm()
        return move

    # === Buttons === #

    def test_dialog_steps(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        with self.assertRaises(UserError):
            self.table.action_train_planning()
        self.table.planning_mode = 'forecast'
        self.assertFalse(self.table.planning_forecast_ids)
        self.assertEqual(self.table.planning_min_qty, 0)

        action = self.table.action_compute_planning()
        self.assertEqual(action['tag'], 'stock_demand_forecast.training')
        self.assertEqual([step['kind'] for step in action['params']['steps']], ['compute'])
        rule = self.table.planning_rule_id
        self.assertIn('Skipped', rule.run_planning()['summary'])
        self.assertFalse(self.env['demand.forecast'].search([('product_id', '=', self.table.id)]))

        action = self.table.action_train_planning()
        self.assertTrue(action['params']['autostart'])
        self.assertEqual([step['kind'] for step in action['params']['steps']], ['train', 'compute'])
        # Without a selection, all the planned products are run, after a confirmation.
        action = self.env['product.product'].action_train_planning()
        self.assertFalse(action['params']['autostart'])
        # The replenishment page has the same buttons, whether products are selected or not.
        view = self.env.ref('stock.view_warehouse_orderpoint_tree_editable')
        arch = etree.fromstring(rule.get_view(view.id, 'list')['arch'])
        self.assertEqual(
            arch.xpath("//header/button[@display='always']/@name"),
            ['action_train_planning', 'action_compute_planning'])
        self._run(rule)
        self.assertEqual(self.table.planning_status, 'ready')
        self.assertGreater(self.table.planning_min_qty, 0)

    def test_wizard_training_unlocks_the_rule(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        self.table.planning_mode = 'forecast'
        wizard = self.env['demand.forecast.train'].create({
            'model_ids': self.model.ids, 'warehouse_id': self.warehouse.id,
            'scope': 'selection', 'product_ids': self.table.ids})
        for step in wizard.action_train()['params']['steps']:
            self.env[step['model']].browse(step['id']).run_training()
        self.env.invalidate_all()
        self.assertEqual(self.table.planning_status, 'to_compute')

    def test_changing_algorithm_forgets_what_was_learnt(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        self._plan(self.table, mode='forecast')
        self.model.algorithm = 'exponential_smoothing'
        self.env.invalidate_all()
        self.assertEqual(self.table.planning_status, 'to_train')
        self.assertIn('Holt-Winters', self.model.description)

    # === Schedule === #

    def test_next_run_follows_the_configuration(self):
        self.company.partner_id.tz = 'Asia/Tokyo'  # UTC+9, without daylight saving
        self.company.write({
            'planning_run_hour': '6', 'planning_run_weekday': '2', 'planning_run_monthday': 5})
        rule = self._create_rule(self.table, planning_mode='history', planning_frequency='day')
        after = datetime(2026, 12, 18, 10)  # Friday, 19:00 in Tokyo
        cases = [
            ({'planning_frequency': 'day'}, datetime(2026, 12, 18, 21)),
            ({'planning_frequency': 'week'}, datetime(2026, 12, 22, 21)),  # Wednesday 23, 6:00 in Tokyo
            ({'planning_frequency': 'month'}, datetime(2027, 1, 4, 21)),
            ({'planning_frequency': 'custom', 'planning_frequency_days': 10}, datetime(2026, 12, 27, 21)),
            ({'planning_run_frequency': 'day'}, datetime(2026, 12, 18, 21)),
            ({'planning_run_frequency': 'never'}, False),
        ]
        for vals, expected in cases:
            with self.subTest(vals=vals):
                rule.write(vals)
                self.assertEqual(rule._get_next_run(after), expected)
        self.assertFalse(rule.planning_next_run)
        rule.write({'planning_run_frequency': 'same', 'planning_frequency': 'quarter', 'planning_last_run': after})
        self.assertEqual(rule.planning_next_run, datetime(2027, 1, 4, 21))
        self.company.planning_run_monthday = 6
        self.assertEqual(rule.planning_next_run, datetime(2027, 1, 5, 21))

    def test_schedule_runs_what_is_due(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        self._sell_monthly(self.leg, 12, lambda i: 10)
        due = self._create_rule(self.table, planning_mode='forecast')
        later = self._create_rule(self.leg, planning_mode='history')
        forecast = due.demand_forecast_ids
        long_ago = fields.Datetime.now() - timedelta(days=45)
        (due + later).write({'product_min_qty': 0})
        due.planning_last_run = long_ago
        self._run_cron()
        self.assertGreater(due.product_min_qty, 0)
        self.assertEqual(later.product_min_qty, 0)
        self.assertGreater(due.planning_next_run, fields.Datetime.now())
        self.assertEqual(len(forecast.training_ids), 1)  # trained today

        forecast.trained_on = long_ago
        self.model.retrain_frequency = 'never'
        due.planning_last_run = long_ago
        self._run_cron()
        self.assertEqual(len(forecast.training_ids), 1)
        self.model.retrain_frequency = 'month'
        due.planning_last_run = long_ago
        self._run_cron()
        self.assertEqual(forecast.training_ids.mapped('origin'), ['scheduled', 'manual'])

    def test_schedule_never_starts_a_first_training(self):
        self._sell_monthly(self.table, 12, lambda i: 10)
        self.table.planning_mode = 'forecast'
        rule = self.table.planning_rule_id
        rule.planning_last_run = fields.Datetime.now() - timedelta(days=45)
        self._run_cron()
        self.assertEqual(rule.planning_status, 'to_train')
        self.assertFalse(self.env['demand.forecast'].search([('product_id', '=', self.table.id)]))
        self.assertGreater(rule.planning_next_run, fields.Datetime.now())

    # === Short shelf life === #

    def test_fresh_orders_the_demand(self):
        """Sold 10 a day and 30 on Saturdays, good for one day."""
        self._sell_daily(self.table, 84, lambda day: 30 if day.weekday() == 5 else 10)
        self._plan(self.table, mode='forecast', policy='fresh', frequency='month')
        rule = self.table.planning_rule_id
        tomorrow = self.today + timedelta(days=1)
        demand = 30 if tomorrow.weekday() == 5 else 10
        self.assertEqual(rule.planning_shelf_life_days, 1)
        self.assertEqual(rule.planning_service_level, 0.5)
        self.assertEqual(rule.demand_forecast_ids.grain, 'day')
        self.assertEqual((rule.product_min_qty, rule.product_max_qty, rule.safety_stock_qty), (0, 0, 0))
        self.assertEqual((rule.planning_covers_from, rule.planning_covers_until), (tomorrow, tomorrow))
        self.assertEqual(rule.qty_to_order, demand)
        self.assertIn('every 1 day(s)', rule.planning_warning)

        # What is left today will be lost tomorrow: it does not count.
        self.env['stock.quant']._update_available_quantity(self.table, self.warehouse.lot_stock_id, 500)
        self.env.invalidate_all()
        rule._compute_qty_to_order_computed()
        self.assertEqual(rule.qty_to_order, demand)
        self.assertFalse(rule.unwanted_replenish)
        # What is already ordered for tomorrow does.
        self._receive(self.table, demand, tomorrow)
        rule._compute_qty_to_order_computed()
        self.assertEqual(rule.qty_to_order, 0)

    def test_fresh_covers_the_shelf_life(self):
        self._sell_daily(self.table, 70, lambda day: 10)
        self._plan(self.table, mode='history', policy='fresh', shelf_life_days=3, frequency='week')
        rule = self.table.planning_rule_id
        self.assertEqual(rule.qty_to_order, 30)
        quant = self.env['stock.quant']
        # 15 in stock, 10 sold today: the 5 left do not cover tomorrow.
        quant._update_available_quantity(self.table, self.warehouse.lot_stock_id, 15)
        self.env.invalidate_all()
        rule._compute_qty_to_order_computed()
        self.assertEqual(rule.qty_to_order, 25)
        # 10 left: tomorrow is covered, the order can wait.
        quant._update_available_quantity(self.table, self.warehouse.lot_stock_id, 5)
        self.env.invalidate_all()
        rule._compute_qty_to_order_computed()
        self.assertEqual(rule.qty_to_order, 0)

    def test_fresh_margin(self):
        self._sell_daily(self.table, 70, lambda day: 5 if day.toordinal() % 2 else 15)
        self._plan(self.table, mode='history', policy='fresh', frequency='day')
        self.assertEqual(self.table.planning_to_order, 10)
        self._plan(self.table, service_level=0.95)
        self.assertGreater(self.table.planning_to_order, 15)
        self.table.planning_policy = 'stock'
        self.assertEqual(self.table.planning_service_level, 0.95)

    def test_fresh_product_without_inventory(self):
        snack = self.env['product.product'].create({'name': 'Snack', 'type': 'consu', 'is_storable': False})
        self.assertEqual(snack.planning_policy, 'fresh')
        self._sell_daily(snack, 70, lambda day: 8)
        with self.assertRaises(ValidationError):
            snack.write({'planning_mode': 'history', 'planning_policy': 'stock'})
        self._plan(snack, mode='history', frequency='day')
        self.assertEqual(snack.planning_to_order, 8)

    def test_fresh_is_ordered_once_by_the_scheduler(self):
        self._sell_daily(self.table, 70, lambda day: 10)
        self.env['mrp.bom'].create({'product_tmpl_id': self.table.product_tmpl_id.id, 'product_qty': 1})
        self._plan(self.table, mode='history', policy='fresh', frequency='day', trigger='auto')
        rule = self.table.planning_rule_id
        for _run in range(2):
            self.env['stock.rule'].run_scheduler(company_id=self.company.id)
            self.env.invalidate_all()
        orders = self.env['mrp.production'].search([('product_id', '=', self.table.id)])
        self.assertEqual(orders.mapped('product_qty'), [10])
        rule._compute_qty_to_order_computed()
        self.assertEqual(rule.qty_to_order, 0)

    def test_stock_is_limited_by_the_shelf_life(self):
        self._sell_daily(self.table, 200, lambda day: 10)
        self._plan(self.table, mode='history', frequency='month')
        unlimited = self.table.planning_max_qty
        self._plan(self.table, shelf_life_days=12)
        rule = self.table.planning_rule_id
        self.assertEqual(rule.product_max_qty, 10 * (rule._get_protection_days() + 12))
        self.assertLess(rule.product_max_qty, unlimited)
        self.assertIn('shelf life', rule.planning_warning)

    def test_fresh_form(self):
        rule = self._create_rule(self.table)
        with Form(rule, 'stock.view_warehouse_orderpoint_form') as form:
            form.planning_mode = 'history'
            form.planning_policy = 'fresh'
            self.assertEqual(form.planning_shelf_life_days, 1)
            self.assertEqual(form.planning_service_level, 0.5)
        self.assertEqual(rule.planning_policy, 'fresh')

    # === Families of models === #

    def test_every_family_trains_predicts_and_explains(self):
        self._sell_daily(self.table, 400, lambda day: 12 + day.weekday())
        families = dict(self.model._fields['algorithm']._description_selection(self.env))
        for algorithm in families:
            model = self.model.copy({'name': f'Test {algorithm}', 'algorithm': algorithm})
            for name in ('category', 'description', 'how_it_works', 'when_to_use', 'limitations', 'reading_guide'):
                self.assertTrue(model[name], f"{algorithm} has no {name}")
            for frequency in ('day', 'week', 'month'):
                with self.subTest(algorithm=algorithm, frequency=frequency):
                    self._plan(self.table, mode='forecast', model_id=model.id, frequency=frequency)
                    rule = self.table.planning_rule_id
                    forecast = rule.demand_forecast_ids
                    self.assertEqual((rule.planning_status, forecast.model_id), ('ready', model))
                    self.assertFalse(forecast.is_fallback)
                    self.assertGreater(forecast.accuracy, 0.85)
                    self.assertAlmostEqual(rule.daily_demand, 15, delta=2.5)
                    if algorithm == 'rl_q_learning' and frequency == 'day':
                        # Ordering every day, topping up to the same level is a sound policy.
                        self.assertGreaterEqual(rule.product_max_qty, rule.product_min_qty)
                    else:
                        self.assertGreater(rule.product_max_qty, rule.product_min_qty)
                    self.assertTrue(forecast.learnt)
                    self.assertEqual(bool(forecast.learning_curve), algorithm.startswith('rl_'))
                    for line in forecast.line_ids.filtered(lambda line: line.period_type == 'forecast'):
                        days = {'day': 1, 'week': 7}.get(frequency) or fields.Date.end_of(line.date, 'month').day
                        self.assertAlmostEqual(sum(line.reasons.values()) * days, line.forecast_qty, delta=0.05)
                        self.assertLessEqual(line.lower_qty, line.forecast_qty)
                        self.assertGreaterEqual(line.upper_qty, line.forecast_qty)
                        self.assertTrue(line.explanation)

    def test_daily_families_learn_the_week(self):
        self._sell_daily(self.table, 200, lambda day: 60 if day.weekday() == 5 else 10)
        for algorithm in ('linear_regression', 'exponential_smoothing', 'rl_bandit', 'rl_policy_gradient'):
            with self.subTest(algorithm=algorithm):
                model = self.model.copy({'algorithm': algorithm})
                self._plan(self.table, mode='forecast', model_id=model.id, frequency='day')
                forecast = self.table.planning_forecast_ids
                expected = {
                    line.date.weekday(): line.forecast_qty
                    for line in forecast.line_ids if line.period_type == 'forecast'}
                self.assertAlmostEqual(expected[5], 60, delta=8)
                self.assertAlmostEqual(expected[1], 10, delta=4)
                self.assertIn('Saturday sells the most', forecast.learnt)

    def test_q_learning_is_trained_for_the_settings(self):
        self._sell_daily(self.table, 300, lambda day: 5 + day.toordinal() * 7 % 11)
        model = self.model.copy({'algorithm': 'rl_q_learning'})
        self._plan(self.table, mode='forecast', model_id=model.id, frequency='week')
        rule = self.table.planning_rule_id
        policy = rule.demand_forecast_ids.parameters['policy']
        self.assertEqual((policy['cycle_days'], policy['service_level']), (7, 0.95))
        self.assertEqual(policy['protection_days'], rule._get_protection_days())
        self.assertGreater(policy['replay']['policy']['served'], 0.9)
        self.assertIn('learnt the Min and the Max by itself', rule.planning_explanation)
        low = policy['min_days']
        rule.planning_service_level = 0.995
        self.assertEqual(rule.planning_status, 'to_train')
        self._run(rule)
        self.assertEqual(rule.planning_status, 'ready')
        self.assertGreaterEqual(rule.demand_forecast_ids.parameters['policy']['min_days'], low)
        # A policy that would leave much more demand unserved than the formula is not applied.
        forecast = rule.demand_forecast_ids
        poor = {**forecast.parameters, 'policy': {**forecast.parameters['policy'], 'replay': {
            'days': 300,
            'policy': {'served': 0.2, 'average_stock_days': 0, 'orders': 300},
            'formula': {'served': 0.9, 'average_stock_days': 5, 'orders': 30},
        }}}
        forecast.parameters = poor
        rule.run_planning()
        self.assertIn('instead of the learnt Min and Max', rule.planning_explanation)
        # For a component, only the prediction is used.
        self._create_boms()
        self._plan(self.leg, mode='forecast', model_id=model.id, frequency='week')
        self.assertIn('usual formula', self.leg.planning_explanation)

    # === Explanations and dashboard === #

    def test_the_database_tells_why(self):
        self._create_boms()
        self._sell_monthly(self.table, 24, lambda i: 10 + i)
        self._plan(self.table, mode='forecast')
        forecast = self.table.planning_forecast_ids
        self.env.flush_all()
        self.env.cr.execute("""
            SELECT m.description, f.explanation, o.planning_explanation, l.explanation, t.explanation
              FROM stock_warehouse_orderpoint o
              JOIN demand_forecast_orderpoint_rel r ON r.orderpoint_id = o.id
              JOIN demand_forecast f ON f.id = r.forecast_id
              JOIN demand_forecast_model m ON m.id = f.model_id
              JOIN demand_forecast_line l ON l.forecast_id = f.id AND l.period_type = 'forecast'
              JOIN demand_forecast_training t ON t.forecast_id = f.id
             WHERE o.product_id = %s ORDER BY l.date LIMIT 1""", [self.table.id])
        model, trained, rule, line, training = self.env.cr.fetchone()
        self.assertIn('straight line', model)
        for text in ('Table', 'Data: 24 complete months', 'Trend: +12', 'accurate', forecast.settings, 'Next months'):
            self.assertIn(text, trained)
        self.assertEqual(training, trained)
        self.assertIn('trend', line)
        self.assertIn(f'Min = {self.table.planning_min_qty:g}', rule)
        self._plan(self.leg, mode='forecast')
        self.assertIn('the sales of Table, each consuming 4', self.leg.planning_explanation)

    def test_dashboard_shows_one_product(self):
        get_data = self.env['demand.forecast'].get_dashboard_data
        self.assertEqual(get_data(), {'product_ids': []})
        self._create_boms()
        self._sell_monthly(self.table, 24, lambda i: 10 + i)
        self._plan(self.table, mode='forecast')
        other = self.model.copy({'name': 'Other', 'algorithm': 'intermittent_demand'})
        used = self.table.planning_forecast_ids
        compared = used.copy({'model_id': other.id})
        compared.run_training()
        self._plan(self.leg, mode='history')

        data = get_data()
        self.assertEqual(data['product_id'], self.table.id)
        self.assertEqual(set(data['product_ids']), {self.table.id, self.leg.id})
        self.assertEqual(data['forecast']['id'], used.id)
        self.assertEqual([model['in_use'] for model in data['models']], [True, False])
        self.assertEqual({point['type'] for point in data['chart']['points']}, {'history', 'validation', 'forecast'})
        self.assertEqual(get_data(self.table.id, 'month', compared.id)['forecast']['id'], compared.id)
        # A component has no model of its own: the demand comes from its rule.
        data = get_data(self.leg.id)
        self.assertFalse(data['forecast'])
        self.assertTrue(data['chart']['points'])
        self.assertEqual(data['rule']['min'], self.leg.planning_min_qty)
