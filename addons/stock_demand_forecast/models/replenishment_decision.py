import logging
from datetime import timedelta

from psycopg2 import OperationalError
from psycopg2.errors import UniqueViolation

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .replenishment_agent import ALGORITHMS

_logger = logging.getLogger(__name__)


class ReplenishmentDecision(models.Model):
    """What an agent decided for a product one day, on what grounds, and the order that came out.

    There is at most one per product, warehouse and day: the database itself prevents a job that
    runs twice, even at the same time, from ordering twice.
    """
    _name = 'replenishment.decision'
    _description = 'Decision of a Replenishment Agent'
    _order = 'date desc, id desc'

    date = fields.Date(required=True, index=True, readonly=True)
    decided_on = fields.Datetime(readonly=True)
    product_id = fields.Many2one('product.product', required=True, index=True, readonly=True, ondelete='cascade')
    uom_id = fields.Many2one(related='product_id.uom_id')
    warehouse_id = fields.Many2one('stock.warehouse', required=True, readonly=True, ondelete='cascade')
    company_id = fields.Many2one(related='warehouse_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    orderpoint_id = fields.Many2one(
        'stock.warehouse.orderpoint', 'Reordering Rule', index='btree_not_null', readonly=True, ondelete='set null')
    agent_id = fields.Many2one('replenishment.agent', readonly=True, ondelete='set null')
    algorithm = fields.Selection(ALGORITHMS, readonly=True)
    agent_trained_on = fields.Datetime(
        readonly=True, help="Tells which version of the agent decided, even if it is trained again later.")
    state = fields.Selection([
        ('nothing', 'Nothing to Order'),
        ('ordered', 'Ordered'),
        ('failed', 'Failed'),
    ], required=True, readonly=True, index=True)
    source = fields.Selection([
        ('agent', 'Agent'),
        ('min_max', 'Tuned Min-Max'),
    ], 'Decided By', readonly=True,
        help="The tuned Min-Max replaces an agent that would order nothing even with an empty stock: "
             "the situation is too far from what it has learnt.")
    agent_qty = fields.Float('Agent Quantity', digits='Product Unit', readonly=True, aggregator=False)
    quantity = fields.Float(
        'Ordered', digits='Product Unit', readonly=True, aggregator=False,
        help="After the minimum quantity and the packaging of the vendor.")
    amount = fields.Monetary(readonly=True)
    message = fields.Text(readonly=True)

    # The state that the agent has seen. The whole of it is in `situation`.
    situation = fields.Json('State Seen', readonly=True)
    stock = fields.Float('In Stock', digits='Product Unit', readonly=True, aggregator=False)
    on_order = fields.Float(
        digits='Product Unit', readonly=True, aggregator=False,
        help="Confirmed orders not received yet, and requests for quotation not confirmed yet.")
    expected_demand = fields.Float(
        'Expected Demand a Day', digits=(16, 1), readonly=True, aggregator=False)
    lead_days = fields.Float('Vendor Delay (Days)', digits=(16, 1), readonly=True, aggregator=False)
    situation_text = fields.Text('Details', compute='_compute_situation_text')

    purchase_line_id = fields.Many2one(
        'purchase.order.line', readonly=True, index='btree_not_null', ondelete='set null')
    purchase_order_id = fields.Many2one(
        'purchase.order', 'Purchase Order', readonly=True, index='btree_not_null', ondelete='set null')
    purchase_state = fields.Selection(related='purchase_order_id.state', string='Order Status')

    _one_per_day = models.Constraint(
        'UNIQUE (product_id, warehouse_id, date)',
        'An agent decides once a day for a product.')

    @api.depends('product_id', 'date')
    def _compute_display_name(self):
        for decision in self:
            decision.display_name = f"{decision.product_id.display_name}, {decision.date}"

    @api.depends('situation')
    def _compute_situation_text(self):
        for decision in self:
            state = decision.situation
            if not state:
                decision.situation_text = False
                continue
            lines = [
                _("Date: %s", state['date']),
                _("In stock: %g", state['stock']),
                _("Expected demand: %.1f a day", state['forecast']),
                _("Delay of the vendor: %(mean).1f days on average, deviation %(deviation).1f",
                  mean=state['lead_mean'], deviation=state['lead_deviation']),
            ]
            lines += [
                _("On order: %(quantity)g expected in %(days)s days", quantity=quantity, days=days) if days >= 0
                else _("On order: %(quantity)g, %(days)s days late", quantity=quantity, days=-days)
                for days, quantity in state['incoming']]
            decision.situation_text = '\n'.join(lines)

    def action_view_purchase(self):
        self.ensure_one()
        if not self.purchase_order_id:
            raise UserError(_("Nothing was ordered, or the order was deleted."))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'purchase.order',
            'res_id': self.purchase_order_id.id,
            'views': [(False, 'form')],
        }

    # === From the decision to the order === #

    def _apply(self, answer):
        """Order what the agent wants, or what the Min-Max wants when the agent is not reliable."""
        self.ensure_one()
        if 'error' in answer:
            raise UserError(answer['error'])
        state = answer['state']
        on_order = sum(quantity for _days, quantity in state['incoming'])
        self.write({
            'agent_qty': answer['quantity'],
            'situation': {**state, 'reliable': answer['reliable']},
            'stock': state['stock'],
            'on_order': on_order,
            'expected_demand': state['forecast'],
            'lead_days': state['lead_mean'],
        })
        source, quantity, message = 'agent', answer['quantity'], False
        if not answer['reliable']:
            results = self.agent_id.results
            low, high = results.get('tuned', results['formula'])['levels']
            position = state['stock'] + on_order
            source, quantity = 'min_max', high - position if position <= low else 0
            message = _(
                "The agent would order nothing even with an empty stock: the Min-Max tuned with it "
                "decided instead (min %(low)g, max %(high)g).", low=low, high=high)
        vals = {'state': 'nothing', 'source': source, 'quantity': 0, 'message': message}
        if quantity > 0:
            rule = self.orderpoint_id
            # The vendor may have raised its minimum since the training.
            quantity = rule._get_multiple_rounded_qty(max(quantity, answer['min_quantity']))
            line = rule._order_quantity(quantity, self.agent_id)
            order = line.order_id
            price = line.price_subtotal / line.product_uom_qty if line.product_uom_qty else 0
            vals.update({
                'state': 'ordered',
                'quantity': quantity,
                'purchase_line_id': line.id,
                'purchase_order_id': order.id,
                'amount': order.currency_id._convert(
                    price * quantity, self.company_id.currency_id, self.company_id, self.date),
            })
        self.write(vals)

    def _confirm_orders(self):
        """Confirm the requests for quotation, when the company allows it. The others, and those
        that cannot be confirmed, wait for a person: the decisions tell why."""
        for company, decisions in self.filtered(lambda d: d.state == 'ordered').grouped('company_id').items():
            if not company.planning_auto_confirm:
                continue
            limit = company.planning_auto_confirm_limit
            if company.po_double_validation == 'two_step':
                # The approval of the managers is not bypassed.
                limit = min(limit, company.po_double_validation_amount)
            for order in decisions.purchase_order_id.filtered(lambda o: o.state == 'draft'):
                reason = self._get_reason_not_to_confirm(order, limit)
                if not reason:
                    try:
                        with self.env.cr.savepoint():
                            order.button_confirm()
                    except OperationalError:
                        raise
                    except Exception as error:
                        if not isinstance(error, UserError):
                            _logger.exception("The order %s could not be confirmed", order.name)
                        reason = _("The order could not be confirmed: %s", error)
                if reason:
                    for decision in decisions.filtered(lambda d: d.purchase_order_id == order):
                        if reason not in (decision.message or ''):
                            decision.message = '\n'.join(filter(None, [decision.message, reason]))

    @api.model
    def _get_reason_not_to_confirm(self, order, limit):
        lines = order.order_line.filtered(lambda line: not line.display_type)
        ordered = {
            line: quantity for line, quantity in self._read_group(
                [('purchase_line_id', 'in', lines.ids)], ['purchase_line_id'], ['quantity:sum'])}
        if any(line.product_id.uom_id.compare(line.product_uom_qty, ordered.get(line, 0)) > 0 for line in lines):
            return _("To be confirmed by a person: the order also contains what the agents did not order.")
        currency = order.company_id.currency_id
        if currency.compare_amounts(order.amount_total_cc, limit) > 0:
            return _(
                "To be confirmed by a person: the amount of the order, %(amount)s, is above the limit of %(limit)s.",
                amount=currency.format(order.amount_total_cc), limit=currency.format(limit))
        return False


class StockWarehouseOrderpoint(models.Model):
    """The rules whose orders are decided by an agent, instead of a minimum and a maximum."""
    _inherit = 'stock.warehouse.orderpoint'

    planning_decision_ids = fields.One2many('replenishment.decision', 'orderpoint_id', 'Decisions')
    planning_decision_id = fields.Many2one(
        'replenishment.decision', 'Last Decision', compute='_compute_planning_decision')

    @api.depends('planning_decision_ids')
    def _compute_planning_decision(self):
        for orderpoint in self:
            orderpoint.planning_decision_id = orderpoint.planning_decision_ids[:1]

    def action_decide(self):
        """What the daily job does, now: the decisions of today that exist already are kept."""
        self.check_access('write')
        rules = (self or self.search([('company_id', '=', self.env.company.id)])).filtered(
            lambda rule: rule.planning_mode == 'agent')
        if not rules:
            raise UserError(_("Choose the Reinforcement Learning method for a product first."))
        rules.sudo()._order_from_agents()
        return rules.action_view_decisions()

    def action_view_decisions(self):
        action = self.env['ir.actions.act_window']._for_xml_id('stock_demand_forecast.action_replenishment_decision')
        action['domain'] = [('product_id', 'in', self.product_id.ids), ('warehouse_id', 'in', self.warehouse_id.ids)]
        action['context'] = {}
        return action

    @api.model
    def _cron_order_from_agents(self):
        rules = self.search([('planning_mode', '=', 'agent'), ('product_id.active', '=', True)])
        self.env['ir.cron']._commit_progress(remaining=len(rules))
        rules._order_from_agents(commit=True)

    def _order_from_agents(self, commit=False):
        """Let the agents decide, and order. A product whose decision of today exists is left
        alone, unless it failed. An error on one product does not prevent the others from ordering.

        :param commit: save after each product, for the scheduled action
        """
        Decision = self.env['replenishment.decision']
        for company, rules in self.grouped('company_id').items():
            rules = rules.with_company(company)
            today = company._get_planning_today()
            known = {
                (decision.product_id, decision.warehouse_id): decision
                for decision in Decision.search([
                    ('product_id', 'in', rules.product_id.ids), ('warehouse_id', 'in', rules.warehouse_id.ids),
                    ('date', '=', today)])}
            waiting = rules.filtered(lambda rule: known.get(
                (rule.product_id, rule.warehouse_id), Decision).state in (False, 'failed'))
            # All at once: most of the time is spent starting the process.
            answers = waiting.filtered(lambda rule: not rule._get_agent_error()) \
                .planning_agent_id._decide(raise_errors=False)
            for rule in waiting:
                error = rule._get_agent_error()
                answer = {'error': error} if error else answers[rule.planning_agent_id]
                rule._save_decision(today, answer, known.get((rule.product_id, rule.warehouse_id), Decision))
                if commit:
                    self.env['ir.cron']._commit_progress(1)
            if commit:
                self.env['ir.cron']._commit_progress(len(rules) - len(waiting))
            # Once everything is on the requests for quotation, shared by the products of a vendor.
            Decision.search([
                ('warehouse_id', 'in', rules.warehouse_id.ids), ('product_id', 'in', rules.product_id.ids),
                ('date', '=', today)])._confirm_orders()
            if commit:
                self.env['ir.cron']._commit_progress()

    def _get_agent_error(self):
        self.ensure_one()
        agent = self.planning_agent_id
        if not agent:
            return _("No agent is chosen for this product, or it was deleted.")
        if agent.product_id != self.product_id or agent.warehouse_id != self.warehouse_id:
            return _("The agent chosen for this product was trained for another one, or for another warehouse.")
        return False

    def _save_decision(self, date, answer, previous):
        """Create the decision of the day and its order, or tell what went wrong.

        :param previous: the decision of the day when it failed, to try again
        """
        self.ensure_one()
        Decision = self.env['replenishment.decision']
        agent = self.planning_agent_id
        vals = {
            'decided_on': fields.Datetime.now(),
            'orderpoint_id': self.id,
            'agent_id': agent.id,
            'algorithm': agent.algorithm,
            'agent_trained_on': agent.trained_on,
        }

        def get_decision(**values):
            if previous:
                previous.write({**vals, **values})
                return previous
            return Decision.create({
                **vals, 'product_id': self.product_id.id, 'warehouse_id': self.warehouse_id.id, 'date': date, **values})

        try:
            with self.env.cr.savepoint():
                # Before ordering anything: if another job is deciding too, one of them stops here.
                get_decision(state='nothing')._apply(answer)
        except UniqueViolation:
            _logger.info("The decision of %s was already taken by another job", self.product_id.display_name)
            return
        except OperationalError:
            raise  # the database asks to try again
        except Exception as error:
            if not isinstance(error, UserError):
                _logger.exception("The decision for %s failed", self.product_id.display_name)
            message = str(error)
            get_decision(state='failed', message=message)
            self.planning_warning = _("The last decision failed: %s", message)
        else:
            self.planning_warning = False

    def _order_quantity(self, quantity, agent):
        """Order as the scheduler of Odoo does, for a quantity that comes from elsewhere than the
        minimum and the maximum. The route chooses the vendor, the price and the dates, and adds
        to the request for quotation of the vendor if there is one.

        :return: the purchase order line
        """
        self.ensure_one()
        lines = self.env['purchase.order.line']
        domain = [('product_id', '=', self.product_id.id), ('order_id.state', '=', 'draft')]
        before = {line.id: line.product_qty for line in lines.search(domain)}
        date = self._get_orderpoint_procurement_date() - timedelta(days=int(self.get_horizon_days()))
        origin = f"{self.name} ({dict(ALGORITHMS)[agent.algorithm]})"
        self.env['stock.rule'].with_context(from_orderpoint=True).run([self.env['stock.rule'].Procurement(
            self.product_id, quantity, self.uom_id, self.location_id, self.name, origin, self.company_id,
            self._prepare_procurement_values(date=date))])
        line = lines.search(domain).filtered(lambda line: line.product_qty != before.get(line.id, 0))
        if len(line) != 1:
            raise UserError(_(
                "No purchase order came out: check that the product is bought, with the Buy route."))
        return line
