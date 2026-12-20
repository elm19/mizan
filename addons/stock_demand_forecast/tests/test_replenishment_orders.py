import time
from datetime import timedelta
from unittest.mock import patch

from psycopg2.errors import CheckViolation, UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, new_test_user, tagged
from odoo.tools import mute_logger
from odoo.tools.binary import BinaryBytes

from odoo.addons.stock_demand_forecast.tests.test_purchasing import PurchasingCommon
from odoo.addons.stock_demand_forecast.tests.test_replenishment_agent import TINY
from odoo.addons.stock_demand_forecast.tests.test_replenishment_env import make_simple_dataset, needs_libraries

JOB_LOGGER = 'odoo.addons.stock_demand_forecast.models.replenishment_decision'


class OrdersCommon(PurchasingCommon):
    """The state is read from the database; only the network is replaced by `self.wishes`."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company.partner_id.tz = 'Europe/Paris'
        cls.company.planning_auto_confirm_limit = 0
        cls._create_seller(cls.leg, cls.vendor, price=3, min_qty=5, delay=7)
        cls.agent, cls.leg_agent = cls._create_trained_agent(cls.screw), cls._create_trained_agent(cls.leg)
        cls.wishes = {}

        def run(agents, _directory, jobs):
            # The name of the model tells which agent is asked.
            return [cls.wishes.get(int(job['model'].split('.')[0]), {'quantity': 0, 'reliable': True}) for job in jobs]

        cls.startClassPatcher(patch.object(cls.registry['replenishment.agent'], '_run_decisions', run))
        cls.startClassPatcher(patch.object(
            cls.registry['replenishment.agent'], '_check_libraries', lambda self: None))

    @classmethod
    def _create_trained_agent(cls, product, **values):
        agent = cls.env['replenishment.agent'].create({
            'product_id': product.id, 'warehouse_id': cls.warehouse.id, 'algorithm': 'ppo'})
        agent.write({
            'state': 'trained', 'model_file': BinaryBytes(b'weights'), 'dataset': make_simple_dataset(),
            'settings': {'net_arch': [8]}, 'trained_on': '2026-01-01 10:00:00',
            'results': {'tuned': {'levels': [100, 260]}, 'formula': {'levels': [10, 20]}}, **values})
        return agent

    def setUp(self):
        super().setUp()
        self.wishes.clear()
        for product in (self.screw, self.leg):
            self._sell(product, 8, self.today - timedelta(days=2))
        self.rules = self._manage(self.agent) + self._manage(self.leg_agent)
        self.rule, self.leg_rule = self.rules

    def _manage(self, agent, **values):
        return self.env['stock.warehouse.orderpoint'].create({
            'product_id': agent.product_id.id, 'warehouse_id': self.warehouse.id, 'company_id': self.company.id,
            'location_id': self.warehouse.lot_stock_id.id, 'planning_mode': 'agent', 'planning_agent_id': agent.id,
            'trigger': 'auto', **values})

    def _wish(self, agent, quantity, reliable=True):
        self.wishes[agent.id] = {'quantity': quantity, 'reliable': reliable}

    def _run_job(self):
        with patch.object(self.registry['ir.cron'], '_commit_progress', lambda *args, **kwargs: 1):
            self.env['stock.warehouse.orderpoint']._cron_order_from_agents()
        self.env.invalidate_all()
        return self._get_decisions()

    def _get_decisions(self):
        decisions = self.env['replenishment.decision'].search([('company_id', '=', self.company.id)])
        return {
            product: decisions.filtered(lambda d: d.product_id == product) for product in (self.screw, self.leg)}

    def _get_orders(self):
        return self.env['purchase.order'].search([('company_id', '=', self.company.id)])

    def _at(self, days):
        """Another day, for everything that asks which one it is."""
        day = self.today + timedelta(days=days)
        return patch.object(self.registry['res.company'], '_get_planning_today', lambda company: day)


@tagged('post_install', '-at_install')
class TestReplenishmentOrders(OrdersCommon):

    # === From the decision to the order === #

    def test_request_for_quotation(self):
        self._create_seller(self.screw, self.vendor, price=1.5, min_qty=100, delay=7)  # cheaper by 100
        self.env['stock.quant']._update_available_quantity(self.screw, self.warehouse.lot_stock_id, 30)
        self._order(self.vendor, 20, self.today - timedelta(days=3))
        self._wish(self.agent, 120)
        mails = self.env['mail.mail'].search_count([])
        decision = self._run_job()[self.screw]

        # What the agent has seen, what it wanted, and what came out of it.
        self.assertEqual((decision.date, decision.state, decision.source), (self.today, 'ordered', 'agent'))
        self.assertEqual((decision.agent_id, decision.algorithm), (self.agent, 'ppo'))
        self.assertEqual(decision.agent_trained_on, self.agent.trained_on)
        self.assertEqual((decision.stock, decision.on_order, decision.lead_days), (30, 20, 7))
        self.assertAlmostEqual(decision.expected_demand, 4)  # 8 in 2 days
        self.assertEqual(decision.situation['incoming'], [[4, 20]])
        self.assertEqual((decision.agent_qty, decision.quantity, decision.amount), (120, 120, 180))
        self.assertIn('In stock: 30', decision.situation_text)

        order = decision.purchase_order_id
        self.assertEqual((order.state, order.partner_id, decision.purchase_state), ('draft', self.vendor, 'draft'))
        line = order.order_line
        self.assertEqual((line.product_id, line.product_qty, line.price_unit), (self.screw, 120, 1.5))
        self.assertEqual(self.company._get_planning_date(line.date_planned), self.today + timedelta(days=7))
        self.assertEqual(self.company._get_planning_date(order.date_order), self.today)
        self.assertEqual(line.orderpoint_id, self.rule)
        self.assertIn('PPO', order.origin)
        self.assertEqual(order.picking_type_id, self.warehouse.in_type_id)
        # Nothing is sent to the vendor.
        self.assertEqual(self.env['mail.mail'].search_count([]), mails)
        self.assertNotIn(self.vendor, order.message_partner_ids)

        # The other product had nothing to order, which is a decision too.
        decision = self._get_decisions()[self.leg]
        self.assertEqual((decision.state, decision.quantity, decision.purchase_order_id.ids), ('nothing', 0, []))

    def test_minimum_and_unit_of_the_vendor(self):
        self.seller.min_qty = 50
        self._wish(self.agent, 30)
        self.assertEqual(self._run_job()[self.screw].quantity, 50)
        # Sold by the dozen: the price and the quantity are those of a dozen.
        self.leg.seller_ids.write({'uom_id': self.dozen.id, 'min_qty': 1, 'price': 24})
        self._wish(self.leg_agent, 30)
        self._get_decisions()[self.leg].unlink()
        decision = self._run_job()[self.leg]
        line = decision.purchase_line_id
        self.assertEqual((decision.quantity, line.product_qty, line.uom_id), (36, 3, self.dozen))
        self.assertEqual((line.price_unit, decision.amount), (24, 72))

    def test_unreliable_agent(self):
        """The Min-Max tuned with the agent decides instead: 100 / 260."""
        self._wish(self.agent, 0, reliable=False)
        self.env['stock.quant']._update_available_quantity(self.screw, self.warehouse.lot_stock_id, 60)
        self.env['stock.quant']._update_available_quantity(self.leg, self.warehouse.lot_stock_id, 101)
        self._wish(self.leg_agent, 0, reliable=False)
        decisions = self._run_job()
        decision = decisions[self.screw]
        self.assertEqual((decision.source, decision.agent_qty, decision.quantity), ('min_max', 0, 200))
        self.assertIn('min 100, max 260', decision.message)
        self.assertEqual((decisions[self.leg].source, decisions[self.leg].state), ('min_max', 'nothing'))

    # === Never twice === #

    def test_twice_the_same_day(self):
        self._wish(self.agent, 100)
        self._run_job()
        self._run_job()
        self.rules.with_user(self.user).action_decide()
        self.assertEqual(self._get_orders().order_line.mapped('product_qty'), [100])
        self.assertEqual(len(self._get_decisions()[self.screw]), 1)
        # Even when two jobs start together, and none sees the decision of the other.
        with self.assertRaises(UniqueViolation), mute_logger('odoo.sql_db'), self.env.cr.savepoint():
            self.env['replenishment.decision'].create({
                'product_id': self.screw.id, 'warehouse_id': self.warehouse.id, 'date': self.today, 'state': 'nothing'})
        with mute_logger('odoo.sql_db'):
            self.rule._save_decision(self.today, {
                'quantity': 50, 'reliable': True, 'min_quantity': 1,
                'state': self._get_decisions()[self.screw].situation}, self.env['replenishment.decision'])
        self.assertEqual(self._get_orders().order_line.mapped('product_qty'), [100])

    def test_next_day(self):
        """The agent knows what it has asked for, even when nobody has confirmed it yet."""
        self._wish(self.agent, 100)
        self._run_job()
        order = self._get_orders()
        with self._at(1):
            self._wish(self.agent, 0)
            decision = self._run_job()[self.screw][0]
            self.assertEqual((decision.date, decision.state), (self.today + timedelta(days=1), 'nothing'))
            self.assertEqual((decision.on_order, decision.situation['incoming']), (100, [[7, 100]]))
        # Once confirmed, it counts once; once cancelled, it does not count any more.
        order.button_confirm()
        with self._at(2):
            self.assertEqual(self._run_job()[self.screw][0].on_order, 100)
        order.button_cancel()
        with self._at(3):
            self.assertEqual(self._run_job()[self.screw][0].on_order, 0)

    def test_second_order_on_the_same_request(self):
        self._wish(self.agent, 100)
        self._run_job()
        with self._at(1):
            self._wish(self.agent, 50)
            decision = self._run_job()[self.screw][0]
        order = self._get_orders()
        self.assertEqual(len(order), 1)
        self.assertEqual((order.order_line.product_qty, decision.quantity, decision.amount), (150, 50, 100))

    def test_scheduler_of_odoo(self):
        """Neither the scheduler nor the deliveries order what an agent manages."""
        self.rules.write({'product_min_qty': 500, 'product_max_qty': 900, 'trigger': 'auto'})
        other = self.env['stock.warehouse.orderpoint'].create({
            'product_id': self.screw.id, 'warehouse_id': self.warehouse.id, 'company_id': self.company.id,
            'location_id': self.env['stock.location'].create({
                'name': 'Shelf', 'location_id': self.warehouse.lot_stock_id.id}).id,
            'product_min_qty': 500, 'product_max_qty': 900, 'trigger': 'auto'})
        self.assertEqual(other.planning_mode, 'manual')
        self.env.flush_all()
        self.assertEqual(self.rules.mapped('qty_to_order'), [0, 0])
        self.env['stock.rule']._run_scheduler_tasks(company_id=self.company.id)
        self._sell(self.screw, 1000, self.today)
        self.assertFalse(self._get_orders())
        self.rule.action_replenish()
        self.assertFalse(self._get_orders())

        # The same rule without its agent does order: the test above means something.
        self.leg_rule.planning_mode = 'manual'
        self.env['stock.rule']._run_scheduler_tasks(company_id=self.company.id)
        self.assertEqual(self._get_orders().order_line.product_id, self.leg)

    def test_planning_job_ignores_the_agents(self):
        self.assertFalse(self.rule.planning_next_run)
        self.rule.planning_last_run = '2020-01-01'
        levels = self.rule.product_min_qty, self.rule.product_max_qty
        self._run_cron()
        self.assertEqual((self.rule.product_min_qty, self.rule.product_max_qty), levels)
        self.assertFalse(self.rule.planning_status)
        with self.assertRaises(UserError):
            self.rule.action_compute_planning()

    # === Confirmation === #

    def test_confirmation(self):
        self.company.write({'planning_auto_confirm_limit': 200})
        self._wish(self.agent, 100)  # 200.00: at the limit
        mails = self.env['mail.mail'].search_count([])
        decision = self._run_job()[self.screw]
        order = decision.purchase_order_id
        self.assertEqual((order.state, decision.purchase_state, decision.message), ('purchase', 'purchase', False))
        self.assertTrue(order.date_approve)
        self.assertEqual(self.env['mail.mail'].search_count([]), mails)
        picking = order.picking_ids
        self.assertEqual((picking.state, picking.move_ids.product_uom_qty), ('assigned', 100))
        self._receive(order, self.today)
        self.assertEqual(self.screw.with_context(warehouse_id=self.warehouse.id).qty_available, 100)

    def test_above_the_limit(self):
        self.company.write({'planning_auto_confirm_limit': 199.99})
        self._wish(self.agent, 100)
        decision = self._run_job()[self.screw]
        self.assertEqual(decision.purchase_order_id.state, 'draft')
        self.assertIn('199.99', decision.message)
        self._run_job()
        self.assertEqual(decision.message.count('above the limit'), 1)
        # What is above the limit for a whole order is so for each of its products.
        self.company.planning_auto_confirm_limit = 0
        self.assertEqual(self._run_job()[self.screw].purchase_order_id.state, 'draft')

    def test_limit_of_the_whole_order(self):
        """Both products are on the same request: 200 + 150 is above 300, though neither is alone."""
        self.company.write({'planning_auto_confirm_limit': 300})
        self._wish(self.agent, 100)
        self._wish(self.leg_agent, 50)
        decisions = self._run_job()
        order = self._get_orders()
        self.assertEqual((len(order), order.amount_untaxed, order.state), (1, 350, 'draft'))
        self.assertTrue(decisions[self.screw].message and decisions[self.leg].message)

    def test_approval_of_the_managers(self):
        self.company.write({
            'planning_auto_confirm_limit': 1000,
            'po_double_validation': 'two_step', 'po_double_validation_amount': 150})
        self._wish(self.agent, 100)
        self.assertEqual(self._run_job()[self.screw].purchase_order_id.state, 'draft')

    def test_request_shared_with_a_person(self):
        """What a person has prepared is not confirmed by the job."""
        self.company.write({'planning_auto_confirm_limit': 10_000})
        order = self.env['purchase.order'].create({
            'partner_id': self.vendor.id, 'user_id': False,  # the scheduler leaves alone those of a buyer
            'order_line': [Command.create({'product_id': self.table.id, 'product_qty': 1, 'price_unit': 9})]})
        self._wish(self.agent, 100)
        decision = self._run_job()[self.screw]
        self.assertEqual((decision.purchase_order_id, order.state), (order, 'draft'))
        self.assertIn('the agents did not order', decision.message)
        # Nor what a person has increased.
        order.order_line.filtered(lambda line: line.product_id == self.table).unlink()
        order.order_line.product_qty = 101
        self._run_job()
        self.assertEqual(order.state, 'draft')
        order.order_line.product_qty = 100
        self._run_job()
        self.assertEqual(order.state, 'purchase')

    # === Errors === #

    def test_errors_do_not_block_the_others(self):
        self._wish(self.agent, 100)
        self._wish(self.leg_agent, 100)

        def check(message):
            decisions = self._run_job()
            self.assertEqual((decisions[self.screw].state, decisions[self.leg].state), ('failed', 'ordered'))
            self.assertIn(message, decisions[self.screw].message)
            self.assertIn(message, self.rule.planning_warning)
            self.assertFalse(decisions[self.screw].purchase_order_id)
            self.assertEqual(self._get_orders().order_line.product_id, self.leg)

        self.seller.unlink()
        check('no vendor')
        self.rule.planning_agent_id = False
        check('No agent is chosen')
        self.rule.planning_agent_id = self.agent
        self.seller = self._create_seller(self.screw, self.vendor, price=2, min_qty=10, delay=7)
        self.wishes[self.agent.id] = {'error': 'RuntimeError: broken'}
        check('RuntimeError: broken')
        self.agent.state = 'running'
        check('being trained')
        self.agent.state = 'trained'
        self._wish(self.agent, 100)
        with patch.object(self.registry['stock.warehouse.orderpoint'], '_order_quantity', lambda *args: 1 / 0), \
                mute_logger(JOB_LOGGER):
            check('division by zero')

        # Once repaired, the next run of the day orders what is missing, and only that.
        decisions = self._run_job()
        self.assertEqual(decisions[self.screw].state, 'ordered')
        self.assertNotIn('division by zero', decisions[self.screw].message)
        self.assertFalse(self.rule.planning_warning)
        self.assertEqual(sorted(self._get_orders().order_line.mapped('product_qty')), [100, 100])

    def test_product_that_is_not_bought(self):
        self.warehouse.buy_to_resupply = False
        self._wish(self.agent, 100)
        decision = self._run_job()[self.screw]
        self.assertEqual(decision.state, 'failed')
        self.assertFalse(self._get_orders())

    def test_deleted_agent(self):
        self.agent.unlink()
        self.assertEqual((self.rule.planning_mode, self.rule.planning_agent_id.ids), ('agent', []))
        self.assertEqual(self._run_job()[self.screw].state, 'failed')

    def test_order_that_cannot_be_confirmed(self):
        self.company.write({'planning_auto_confirm_limit': 10_000})
        self._wish(self.agent, 100)

        def refuse(order):
            raise UserError("Not today")

        with patch.object(self.registry['purchase.order'], 'button_confirm', refuse):
            decision = self._run_job()[self.screw]
        self.assertEqual((decision.state, decision.purchase_order_id.state), ('ordered', 'draft'))
        self.assertIn('Not today', decision.message)

    # === Choosing the method === #

    def test_choice_from_the_product(self):
        self.rules.write({'planning_mode': 'manual', 'planning_agent_id': False})
        better = self._create_trained_agent(self.screw, cost=-1)
        with Form(self.screw, 'stock_demand_forecast.product_normal_form_view') as form:
            form.planning_mode = 'agent'
            self.assertEqual(form.planning_agent_id, better)  # the cheapest one, unless another is chosen
            form.planning_agent_id = self.agent
            self.assertEqual(form.planning_trigger, 'manual')
            form.planning_trigger = 'auto'
        self.assertEqual(self.rule.trigger, 'auto')
        self.assertEqual((self.rule.planning_mode, self.rule.planning_agent_id), ('agent', self.agent))
        self._wish(self.agent, 100)
        action = self.screw.with_user(self.user).action_decide()
        self.assertEqual(action['res_model'], 'replenishment.decision')
        self.env.invalidate_all()
        decision = self.screw.planning_decision_id
        self.assertEqual((decision.quantity, decision.state), (100, 'ordered'))
        self.assertIn(self.screw, self.env['product.product'].search([('planning_mode', '=', 'agent')]))

    def test_constraints(self):
        with self.assertRaisesRegex(ValidationError, 'cannot decide for'):
            self.rule.planning_agent_id = self.leg_agent
        with self.assertRaisesRegex(ValidationError, 'Another rule'):
            self._manage(self.agent, location_id=self.env['stock.location'].create({
                'name': 'Shelf', 'location_id': self.warehouse.lot_stock_id.id}).id)
        with self.assertRaises(CheckViolation), mute_logger('odoo.sql_db'), self.env.cr.savepoint():
            self.company.planning_auto_confirm_limit = -1
            self.env.flush_all()

    def test_access(self):
        self._wish(self.agent, 100)
        clerk = new_test_user(
            self.env, 'clerk', groups='stock.group_stock_user',
            company_id=self.company.id, company_ids=[Command.set(self.company.ids)])
        with self.assertRaises(AccessError):
            self.rule.with_user(clerk).action_decide()
        self.assertFalse(self._get_orders())
        # The managers of the stock need no right on the purchases, as for the scheduler.
        self.rule.with_user(self.user).action_decide()
        decision = self._get_decisions()[self.screw]
        self.assertEqual(decision.with_user(clerk).purchase_state, 'draft')
        for values in ({'quantity': 1}, {'state': 'nothing'}):
            with self.subTest(values), self.assertRaises(AccessError):
                decision.with_user(self.user).write(values)
        with self.assertRaises(AccessError):
            decision.with_user(self.user).unlink()

    def test_views(self):
        self._run_job()
        for name, kinds in {
            'replenishment.decision': ('list', 'form', 'search'),
            'stock.warehouse.orderpoint': ('form', 'search'),
        }.items():
            Model = self.env[name].with_user(self.user)
            views = Model.get_views([(False, kind) for kind in kinds])
            names = views['models'][name]['fields']
            self.assertTrue(Model.web_search_read([], {field: {} for field in names}, limit=5)['records'])
        cron = self.env.ref('stock_demand_forecast.ir_cron_replenishment_orders')
        self.assertEqual((cron.interval_type, cron.interval_number), ('days', 1))

    def test_settings(self):
        with Form(self.env['res.config.settings']) as form:
            self.assertEqual(form.planning_auto_confirm_limit, 0)
            form.planning_auto_confirm_limit = 750
        form.record.execute()
        self.assertEqual(self.company.planning_auto_confirm_limit, 750)


@tagged('post_install', '-at_install')
class TestSuggestions(OrdersCommon):
    """With Orders on Manual, the agent suggests and a person validates."""

    def setUp(self):
        super().setUp()
        self.rules.trigger = 'manual'
        self.company.planning_auto_confirm_limit = 10_000  # only for the automatic orders
        self.buyer = new_test_user(
            self.env, 'buyer', groups='stock.group_stock_user,purchase.group_purchase_user',
            company_id=self.company.id, company_ids=[Command.set(self.company.ids)])

    def _suggest(self, quantity=100):
        self._wish(self.agent, quantity)
        return self._run_job()[self.screw][0]

    def test_validate(self):
        decision = self._suggest()
        self.assertEqual((decision.state, decision.quantity, decision.amount), ('suggested', 100, 200))
        self.assertFalse(decision.purchase_order_id)
        self._run_job()
        self.assertFalse(self._get_orders())
        self.assertEqual((self.screw.planning_suggestion_id, self.screw.planning_to_order), (decision, 100))
        self.assertIn('100', self.screw.planning_suggestion)

        # More than the maximum amount of the automatic orders: here, a person has agreed.
        self.company.planning_auto_confirm_limit = 1
        action = self.screw.with_user(self.buyer).action_validate_suggestion()
        self.assertEqual(action['params']['type'], 'success')
        order = decision.purchase_order_id
        self.assertEqual((decision.state, order.state, order.order_line.product_qty), ('ordered', 'purchase', 100))
        self.assertEqual((decision.amount, decision.answered_by_id), (200, self.buyer))
        self.env.invalidate_all()
        self.assertFalse(self.screw.planning_suggestion_id)
        self.assertIs(self.screw.planning_suggestion, False)
        # Neither a second click nor the job orders again.
        with self.assertRaisesRegex(UserError, 'already answered'):
            decision.with_user(self.buyer).action_validate()
        self._run_job()
        self.assertEqual(self._get_orders(), order)

    def test_refuse(self):
        decision = self._suggest()
        decision.with_user(self.buyer).action_refuse()
        self._run_job()
        self.assertEqual((decision.state, decision.answered_by_id), ('refused', self.buyer))
        self.assertFalse(self._get_orders())
        with self.assertRaises(UserError):
            decision.with_user(self.buyer).action_validate()

    def test_newer_decision_replaces(self):
        old = self._suggest()
        with self._at(1):
            new = self._suggest(50)
        self.assertEqual((old.state, new.state, new.on_order), ('expired', 'suggested', 0))
        (old + new).with_user(self.buyer).action_validate()
        self.assertEqual(self._get_orders().order_line.mapped('product_qty'), [50])

    def test_other_method(self):
        decision = self._suggest()
        self.rule.planning_mode = 'manual'
        self.assertEqual(decision.state, 'expired')
        # Coming back to an agent never makes it order by itself without asking for it.
        self.rule.trigger = 'auto'
        self.rule.write({'planning_mode': 'agent', 'planning_agent_id': self.agent.id})
        self.assertEqual(self.rule.trigger, 'manual')

    def test_several_products(self):
        self._wish(self.leg_agent, 50)
        self._suggest()
        decisions = self._run_job()
        (decisions[self.screw] + decisions[self.leg]).with_user(self.buyer).action_validate()
        order = self._get_orders()
        self.assertEqual((len(order), order.state, order.amount_untaxed), (1, 'purchase', 350))

    def test_request_with_something_else(self):
        """Validating one product does not confirm what nobody has validated."""
        self.leg_rule.trigger = 'auto'
        self.company.planning_auto_confirm_limit = 0
        self._wish(self.leg_agent, 50)
        decision = self._suggest()
        action = decision.with_user(self.buyer).action_validate()
        self.assertEqual((action['params']['type'], decision.purchase_order_id.state), ('warning', 'draft'))
        self.assertIn('something else', decision.message)

    def test_approval_of_a_manager(self):
        self.company.write({'po_double_validation': 'two_step', 'po_double_validation_amount': 150})
        decision = self._suggest()
        decision.with_user(self.buyer).action_validate()
        self.assertEqual(decision.purchase_order_id.state, 'to approve')

    def test_unit_of_the_vendor(self):
        self.seller.write({'uom_id': self.dozen.id, 'min_qty': 1, 'price': 24})
        decision = self._suggest(30)
        self.assertEqual((decision.quantity, decision.amount), (36, 72))
        decision.with_user(self.buyer).action_validate()
        self.assertEqual((decision.amount, decision.purchase_line_id.product_qty), (72, 3))

    def test_rights(self):
        decision = self._suggest()
        for action in ('action_validate', 'action_refuse'):
            with self.subTest(action), self.assertRaises(AccessError):
                getattr(decision.with_user(self.user), action)()
        self.assertEqual(decision.state, 'suggested')

    def test_screens(self):
        self._suggest()
        self.assertIn('Waiting for you', str(self.screw.planning_flow))
        # The app is for the managers of the stock; those who may also purchase can validate.
        self.user.group_ids += self.env.ref('purchase.group_purchase_user')
        for record, view in (
            (self.rule, 'stock.view_warehouse_orderpoint_form'),
            (self.screw, 'stock_demand_forecast.product_normal_form_view'),
            (self.screw.product_tmpl_id, 'product.product_template_only_form_view'),
        ):
            arch = self.env[record._name].with_user(self.user).get_views([(self.env.ref(view).id, 'form')])
            self.assertIn('action_validate_suggestion', arch['views']['form']['arch'])


@needs_libraries
@tagged('post_install', '-at_install')
class TestReplenishmentFullPath(PurchasingCommon):

    def test_from_the_sales_to_the_receipt(self):
        """Nothing is replaced here but the length of the training and of the history: sales and
        receipts, training, decision by the network, request for quotation, order, receipt."""
        for age in range(14, 420, 14):
            self._sell(self.screw, 14, self.today - timedelta(days=age))
        self._buy(self.vendor, [6, 8, 7, 12, 7, 9])
        self.env['stock.quant']._update_available_quantity(self.screw, self.warehouse.lot_stock_id, -60)
        agent = self.env['replenishment.agent'].create({
            'product_id': self.screw.id, 'warehouse_id': self.warehouse.id, 'total_steps': 300})
        Agent = self.registry['replenishment.agent']
        get_settings = Agent._get_training_settings
        tools = 'odoo.addons.stock_demand_forecast.tools.replenishment_dataset'
        with patch(f'{tools}.VALIDATION_DAYS', 60), patch(f'{tools}.MIN_TRAINING_DAYS', 60), \
                patch.object(Agent, '_get_job_options', lambda self: {'tune': False, 'comparison_runs': 2}), \
                patch.object(Agent, '_get_training_settings', lambda self: {
                    **get_settings(self), **TINY['ppo'], 'evaluations': 1, 'evaluation_runs': 2, 'episode_days': 30}), \
                patch.object(self.registry['ir.cron'], '_commit_progress', lambda *args, **kwargs: 1):
            agent.action_train()
            agent._cron_run_trainings()
            end = time.monotonic() + 90
            while agent._is_alive():
                self.assertLess(time.monotonic(), end, "The training takes too long")
                time.sleep(0.1)
            agent._cron_run_trainings()
            self.assertEqual(agent.state, 'trained', agent.error)

            self.screw.write({
                'planning_mode': 'agent', 'planning_agent_id': agent.id, 'planning_trigger': 'auto'})
            self.company.write({'planning_auto_confirm_limit': 1_000_000})
            self.env['stock.warehouse.orderpoint']._cron_order_from_agents()
            self.env['stock.warehouse.orderpoint']._cron_order_from_agents()
        decision = self.env['replenishment.decision'].search([('product_id', '=', self.screw.id)])
        # With an empty stock, either the agent orders, or it is not reliable and the Min-Max does.
        self.assertEqual((len(decision), decision.state, decision.stock), (1, 'ordered', 0), decision.message)
        if decision.source == 'agent':
            self.assertIn(decision.agent_qty, agent.dataset['quantities'])
        order = decision.purchase_order_id
        self.assertEqual((order.state, order.partner_id), ('purchase', self.vendor))
        self.assertEqual(order.order_line.product_qty, decision.quantity)
        self.assertEqual(self.screw._get_incoming(self.warehouse)[0]['quantity'], decision.quantity)
        self._receive(order, self.today)
        self.env.invalidate_all()
        self.assertEqual(self.screw.with_context(location=self.warehouse.lot_stock_id.id).qty_available, decision.quantity)
        self.assertEqual(self.screw._get_incoming(self.warehouse), [])
