import logging
import math
from collections import defaultdict
from datetime import UTC, datetime, time, timedelta
from statistics import NormalDist
from zoneinfo import ZoneInfo

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_round

from .demand_forecast import DISPLAY_HORIZON, LIKELY_RANGE
from .res_company import FREQUENCIES
from ..tools.periods import iter_periods, period_days, quantity_between

_logger = logging.getLogger(__name__)

FREQUENCY_DAYS = {'day': 1, 'week': 7, 'month': 30, 'quarter': 91}
# Past periods displayed on the chart of a rule.
CHART_HISTORY = {'day': 60, 'week': 52, 'month': 24}
# The choices made once for a product, and kept until they are changed.
PLANNING_SETTINGS = [
    'planning_mode', 'planning_agent_id', 'planning_policy', 'planning_shelf_life_days', 'planning_frequency',
    'planning_frequency_days', 'planning_history_months', 'planning_service_level',
    'planning_model_id', 'planning_run_frequency',
]
# Changing one of these makes the quantities obsolete.
PLANNING_INPUTS = {
    *PLANNING_SETTINGS, 'product_id', 'warehouse_id', 'location_id', 'route_id', 'bom_id',
} - {'planning_run_frequency'}

PLANNING_MODES = [
    ('manual', 'Manual'),
    ('history', 'Sales History'),
    ('forecast', 'Demand Forecast'),
    ('agent', 'Reinforcement Learning'),
]
# Those that compute a minimum and a maximum. An agent has none: it decides each day.
COMPUTED_MODES = ('history', 'forecast')

POLICIES = [
    ('stock', 'Kept in Stock'),
    ('fresh', 'Short Shelf Life'),
]
STATUSES = [
    ('to_train', 'To Train'),
    ('to_compute', 'To Compute'),
    ('ready', 'Up to Date'),
    ('failed', 'Failed'),
]
RUN_FREQUENCIES = [
    ('same', 'As Often as Replenished'),
    ('day', 'Every Day'),
    ('week', 'Every Week'),
    ('month', 'Every Month'),
    ('never', 'Only when I click Compute'),
]


def _ceil(quantity):
    return math.ceil(float_round(quantity, precision_digits=6))


class StockWarehouseOrderpoint(models.Model):
    _inherit = 'stock.warehouse.orderpoint'

    planning_mode = fields.Selection(
        PLANNING_MODES, 'Replenishment Method', default='manual', required=True,
        help="Manual: enter the minimum and the maximum yourself.\n"
             "Sales History: computed from the average of the past sales.\n"
             "Demand Forecast: computed from the sales predicted by a trained model.\n"
             "Reinforcement Learning: no minimum nor maximum. Each day, a trained agent looks at the "
             "stock, the orders to receive and the demand, and decides how much to order.\n"
             "Saving the method does not run anything: click Train or Compute, or wait for the "
             "next scheduled run.")
    planning_policy = fields.Selection(
        POLICIES, 'Storage', default='stock', required=True,
        help="Kept in Stock: a minimum triggers the orders, with a safety stock.\n"
             "Short Shelf Life: for what cannot wait on a shelf, such as fresh food. There is no "
             "minimum and no reserve: each order is the demand expected for the days during "
             "which the product stays good.")
    planning_shelf_life_days = fields.Integer(
        'Shelf Life', help="Days during which the product can be sold after its receipt. 0 if it does not expire.")
    planning_frequency = fields.Selection(
        [*FREQUENCIES, ('custom', 'Custom')], 'Replenish',
        default=lambda self: self.env.company.planning_frequency, required=True,
        help="How often you want to replenish. Each replenishment covers the demand until the next one.")
    planning_frequency_days = fields.Integer('Replenish Every', default=14)
    planning_history_months = fields.Integer(
        'Based on the Last', default=12, help="Months of confirmed sales to average.")
    planning_service_level = fields.Float(
        'Service Level', default=lambda self: self.env.company.planning_service_level, required=True,
        help="Probability of not running out of stock while waiting for a replenishment. The higher "
             "it is, the bigger the safety stock. 50% means no safety stock: just the expected demand.")
    planning_model_id = fields.Many2one(
        'demand.forecast.model', 'Forecasting Model', ondelete='restrict',
        default=lambda self: self.env.company._get_default_forecast_model())

    planning_agent_id = fields.Many2one(
        'replenishment.agent', 'Agent', ondelete='set null', index='btree_not_null',
        domain="[('product_id', '=', product_id), ('warehouse_id', '=', warehouse_id), ('state', '=', 'trained')]",
        help="The trained agent that decides the orders of this product.")

    planning_status = fields.Selection(
        STATUSES, 'Status', readonly=True, copy=False,
        help="To Train: the model was never trained for this product and these settings. Click Train.\n"
             "To Compute: the settings changed since the last computation. Click Compute.")
    planning_run_frequency = fields.Selection(
        RUN_FREQUENCIES, 'Compute', default='same', required=True,
        help="How often the quantities are computed again by themselves. The time and the days are "
             "in the settings. With a short shelf life, it is every day unless another frequency "
             "is chosen.")
    planning_next_run = fields.Datetime(
        'Next Scheduled Run', compute='_compute_planning_next_run', store=True)
    planning_last_run = fields.Datetime(
        'Last Run', readonly=True, copy=False, help="Last computation, or last time a scheduled one was due.")
    planning_updated_on = fields.Datetime('Last Update', readonly=True, copy=False)
    planning_warning = fields.Char(readonly=True, copy=False)
    planning_explanation = fields.Text(
        'Why These Quantities', readonly=True, copy=False,
        help="How the quantities were computed, with the figures used, in plain words.")
    planning_chart = fields.Json(readonly=True, copy=False)
    planning_future = fields.Json(
        readonly=True, copy=False, help="Quantity expected per period, for the running period and the next ones.")
    planning_covers_from = fields.Date(
        'Covers From', readonly=True, copy=False, help="Short shelf life: first day that the next order is for.")
    planning_covers_until = fields.Date(
        'Covers Until', readonly=True, copy=False, help="Short shelf life: last day that the next order is for.")
    lead_demand_qty = fields.Float(
        'Demand During Lead Time', digits='Product Unit', readonly=True, copy=False,
        help="Demand expected between an order and its receipt, plus one day for the scheduler to run.")
    safety_stock_qty = fields.Float(
        'Safety Stock', digits='Product Unit', readonly=True, copy=False,
        help="Covers the variations of the demand, according to the service level.")
    cycle_demand_qty = fields.Float(
        'Demand Between Orders', digits='Product Unit', readonly=True, copy=False,
        help="Demand expected until the next replenishment, according to the frequency.")
    demand_forecast_ids = fields.Many2many(
        'demand.forecast', 'demand_forecast_orderpoint_rel', 'orderpoint_id', 'forecast_id',
        'Demand Forecasts', readonly=True, copy=False)
    demand_forecast_count = fields.Integer(compute='_compute_demand_forecast_count')
    planning_component_ids = fields.One2many(
        'stock.orderpoint.component', 'orderpoint_id', 'Components Needed', readonly=True, copy=False)

    @api.depends('demand_forecast_ids')
    def _compute_demand_forecast_count(self):
        for orderpoint in self:
            orderpoint.demand_forecast_count = len(orderpoint.demand_forecast_ids)

    @api.constrains('planning_mode', 'planning_model_id')
    def _check_planning_model(self):
        if any(o.planning_mode == 'forecast' and not o.planning_model_id for o in self):
            raise ValidationError(_("Choose a forecasting model to compute the stock levels from the demand forecast."))

    @api.constrains('planning_mode', 'planning_agent_id', 'product_id', 'warehouse_id')
    def _check_planning_agent(self):
        for orderpoint in self.filtered(lambda o: o.planning_mode == 'agent'):
            product, agent = orderpoint.product_id, orderpoint.planning_agent_id
            if not product.is_storable:
                raise ValidationError(_(
                    "The inventory of %s is not tracked: an agent could not see its stock.", product.display_name))
            if agent and (agent.product_id != product or agent.warehouse_id != orderpoint.warehouse_id):
                raise ValidationError(_(
                    "%(agent)s was trained in %(trained)s, and cannot decide for %(product)s in %(warehouse)s.",
                    agent=agent.display_name, trained=agent.warehouse_id.display_name,
                    product=product.display_name, warehouse=orderpoint.warehouse_id.display_name))
            if self.search_count([
                ('planning_mode', '=', 'agent'), ('product_id', '=', product.id),
                ('warehouse_id', '=', orderpoint.warehouse_id.id), ('id', '!=', orderpoint.id),
            ], limit=1):
                raise ValidationError(_(
                    "Another rule already lets an agent order %(product)s in %(warehouse)s.",
                    product=product.display_name, warehouse=orderpoint.warehouse_id.display_name))

    @api.onchange('planning_mode')
    def _onchange_planning_mode(self):
        if self.planning_mode == 'agent' and not self.planning_agent_id:
            self.planning_agent_id = self.env['replenishment.agent']._get_default_agent(
                self.product_id, self.warehouse_id)

    @api.constrains('planning_service_level', 'planning_frequency_days', 'planning_history_months')
    def _check_planning_values(self):
        for orderpoint in self:
            if not 0.5 <= orderpoint.planning_service_level <= 0.999:
                raise ValidationError(_("The service level must be between 50% and 99.9%."))
            if orderpoint.planning_frequency_days <= 0 or orderpoint.planning_history_months <= 0:
                raise ValidationError(_("The replenishment frequency and the sales history must be positive."))

    @api.constrains('planning_mode', 'planning_policy', 'planning_shelf_life_days', 'product_id')
    def _check_planning_policy(self):
        for orderpoint in self:
            product = orderpoint.product_id
            if orderpoint.planning_shelf_life_days < 0:
                raise ValidationError(_("The shelf life cannot be negative."))
            if orderpoint.planning_mode == 'manual' or product.is_storable:
                continue
            if product.type != 'consu':
                raise ValidationError(_("%s is not a product that can be replenished.", product.display_name))
            if orderpoint.planning_policy != 'fresh':
                raise ValidationError(_(
                    "The inventory of %s is not tracked, so it cannot have a minimum stock. Set its "
                    "storage to Short Shelf Life, or track its inventory.", product.display_name))

    @api.onchange('planning_policy')
    def _onchange_planning_policy(self):
        self.update(self._complete_policy({'planning_policy': self.planning_policy}, self))

    @api.model
    def _complete_policy(self, vals, orderpoint=None):
        """Add what goes along with the storage, unless it is chosen at the same time."""
        if vals.get('planning_policy') == 'fresh':
            # As often a bit too much as a bit too little: just the demand.
            vals.setdefault('planning_service_level', 0.5)
            if not vals.get('planning_shelf_life_days') and not (orderpoint and orderpoint.planning_shelf_life_days):
                vals['planning_shelf_life_days'] = 1
        elif vals.get('planning_policy') == 'stock' and orderpoint and orderpoint.planning_service_level == 0.5:
            vals.setdefault('planning_service_level', self.env.company.planning_service_level)
        return vals

    # === CRUD === #

    @api.model_create_multi
    def create(self, vals_list):
        # A product keeps its method, whatever creates another rule for it. Except with an agent,
        # which decides alone for the whole of its warehouse.
        for vals in vals_list:
            if 'planning_mode' not in vals and vals.get('product_id'):
                planned = self.search([
                    ('product_id', '=', vals['product_id']),
                    ('company_id', '=', vals.get('company_id') or self.env.company.id),
                    ('planning_mode', 'in', COMPUTED_MODES),
                ], limit=1)
                if planned:
                    vals.update(planned._get_planning_settings())
            self._complete_policy(vals)
        orderpoints = super().create(vals_list)
        orderpoints._mark_to_compute()
        return orderpoints

    def write(self, vals):
        if 'planning_policy' in vals and len(self) > 1:
            return all([orderpoint.write(dict(vals)) for orderpoint in self])  # noqa: C419
        if 'planning_policy' in vals and self and self.planning_policy != vals['planning_policy']:
            vals = self._complete_policy(dict(vals), self)
        if vals.get('planning_mode') == 'agent':
            # A quantity entered before is not a decision of the agent.
            vals = {**vals, 'qty_to_order_manual': 0}
        res = super().write(vals)
        if PLANNING_INPUTS & vals.keys():
            self._mark_to_compute()
        return res

    def _mark_to_compute(self):
        """Nothing is trained nor computed when saving: the user, or the schedule, decides when."""
        for orderpoint in self:
            status = orderpoint._get_planning_status(changed=True)
            if status != orderpoint.planning_status:
                orderpoint.planning_status = status
            if not status and orderpoint.planning_warning:
                orderpoint.planning_warning = False

    def unlink(self):
        # The rules suggested by the replenishment report are deleted once nothing is left to
        # order, which would lose the planning configured on them.
        if self.env.context.get('keep_planned_orderpoints'):
            self = self.filtered(lambda o: o.planning_mode == 'manual')  # noqa: PLW0642
        return super(StockWarehouseOrderpoint, self).unlink()

    @api.autovacuum
    def _unlink_processed_orderpoints(self):
        return super(
            StockWarehouseOrderpoint, self.with_context(keep_planned_orderpoints=True),
        )._unlink_processed_orderpoints()

    def action_replenish(self):
        return super(
            StockWarehouseOrderpoint, self.with_context(keep_planned_orderpoints=True),
        ).action_replenish()

    def _get_planning_settings(self):
        self.ensure_one()
        return self._convert_to_write({name: self[name] for name in PLANNING_SETTINGS})

    # === Actions === #

    def action_open_planning(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.product_id.display_name,
            'res_model': self._name,
            'res_id': self.id,
            'views': [(self.env.ref('stock.view_warehouse_orderpoint_form').id, 'form')],
        }

    def action_train_planning(self):
        """Train the models of the rules, then compute the quantities, in front of the user."""
        return self._get_planning_action(_("Train and Compute"), train=True)

    def action_compute_planning(self):
        """Compute the quantities with the models as they are."""
        return self._get_planning_action(_("Compute"))

    def _get_planning_action(self, name, train=False):
        orderpoints = (self or self.search([('company_id', '=', self.env.company.id)])).filtered(
            lambda o: o.planning_mode in COMPUTED_MODES)
        if not orderpoints:
            raise UserError(_(
                "There is nothing to compute: choose the Sales History or the Demand Forecast method first."))
        forecasts = self.env['demand.forecast']
        if train:
            for orderpoint in orderpoints.filtered(lambda o: o.planning_mode == 'forecast'):
                forecasts |= orderpoint._find_forecasts(create=True)
        steps = [forecast._get_training_step() for forecast in forecasts]
        steps += [orderpoint._get_compute_step() for orderpoint in orderpoints]
        # Without a selection, everything is concerned: let the user confirm.
        return forecasts._get_training_action(name, steps, autostart=bool(self))

    def _get_compute_step(self):
        self.ensure_one()
        return {
            'kind': 'compute',
            'model': self._name,
            'method': 'run_planning',
            'id': self.id,
            'title': self.product_id.display_name,
            'subtitle': _("Quantities to order"),
        }

    def run_planning(self):
        """Compute one rule, and return what to display in the training dialog."""
        self.ensure_one()
        self._update_stock_levels()
        uom = self.uom_id.name
        if self.planning_status == 'to_train':
            summary = _("Skipped: the model was never trained for this product and these settings. Click Train.")
        elif not self.planning_future['quantities']:
            summary = _("No sales to compute from")
        elif self._is_fresh():
            summary = _("%(quantity)s %(uom)s to order, for %(start)s", quantity=f"{self.qty_to_order:g}",
                        uom=uom, start=fields.Date.to_string(self.planning_covers_from))
        else:
            summary = _("Min %(low)s · Max %(high)s · %(quantity)s %(uom)s to order",
                        low=f"{self.product_min_qty:g}", high=f"{self.product_max_qty:g}",
                        quantity=f"{self.qty_to_order:g}", uom=uom)
        statuses = dict(self._fields['planning_status']._description_selection(self.env))
        return {
            'state': self.planning_status,
            'state_label': statuses[self.planning_status],
            'summary': summary,
            'learning_curve': [],
        }

    def action_view_demand_forecasts(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id('stock_demand_forecast.action_demand_forecast')
        action['domain'] = [('id', 'in', self.demand_forecast_ids.ids)]
        action['context'] = {}
        if self.demand_forecast_count == 1:
            action.update(views=[(False, 'form')], res_id=self.demand_forecast_ids.id)
        return action

    def action_plan_components(self):
        """Create the missing rules of the components, planned like the finished product."""
        self.planning_component_ids.filtered(lambda c: not c.component_orderpoint_id).action_plan()

    # === Schedule === #

    @api.depends(
        'planning_mode', 'planning_policy', 'planning_frequency', 'planning_frequency_days',
        'planning_run_frequency', 'planning_last_run', 'company_id.planning_run_hour',
        'company_id.planning_run_weekday', 'company_id.planning_run_monthday', 'company_id.partner_id.tz')
    def _compute_planning_next_run(self):
        for orderpoint in self:
            orderpoint.planning_next_run = orderpoint.planning_mode in COMPUTED_MODES and orderpoint._get_next_run(
                orderpoint.planning_last_run or fields.Datetime.now())

    def _get_next_run(self, after):
        """Return when the first run due after `after` takes place, False for never."""
        self.ensure_one()
        frequency = self.planning_run_frequency
        if frequency == 'never':
            return False
        if frequency == 'same':
            frequency = 'day' if self._is_fresh() else self.planning_frequency
        company = self.company_id
        tz = ZoneInfo(company.partner_id.tz or 'UTC')
        hour = time(int(company.planning_run_hour))
        local = after.replace(tzinfo=UTC).astimezone(tz)
        first = local.date()
        if frequency == 'custom':
            first += timedelta(days=self.planning_frequency_days)

        def is_due(day):
            if frequency == 'week':
                return day.weekday() == int(company.planning_run_weekday)
            if frequency in ('month', 'quarter'):
                return day.day == company.planning_run_monthday and (frequency == 'month' or day.month % 3 == 1)
            return True

        for offset in range(100):
            day = first + timedelta(days=offset)
            run = datetime.combine(day, hour, tzinfo=tz)
            if run > local and is_due(day):
                return run.astimezone(UTC).replace(tzinfo=None)
        return False

    @api.model
    def _cron_update_stock_levels(self):
        """Run what is due: the rules at their frequency, after training their models again when it
        is time to. The models that the user never trained are left alone."""
        orderpoints = self.search([
            ('planning_mode', 'in', COMPUTED_MODES),
            ('planning_next_run', '<=', fields.Datetime.now()),
        ], order='planning_next_run, id')
        cron = self.env['ir.cron']
        cron._commit_progress(remaining=len(orderpoints))
        for orderpoint in orderpoints:
            try:
                with self.env.cr.savepoint():
                    if orderpoint.planning_mode == 'forecast':
                        orderpoint._find_forecasts().filtered(
                            lambda f: f._is_retraining_due())._train(origin='scheduled')
                    orderpoint._update_stock_levels()
            except Exception:  # noqa: BLE001 - one faulty rule must not block the others
                _logger.exception("Could not update the stock levels of %s", orderpoint.name)
                orderpoint.write({
                    'planning_last_run': fields.Datetime.now(),
                    'planning_status': 'failed',
                    'planning_warning': _("The last scheduled run failed. Click Compute to see why."),
                })
            if not cron._commit_progress(1):
                break

    # === Planning === #

    def _is_fresh(self):
        self.ensure_one()
        return self.planning_mode in COMPUTED_MODES and self.planning_policy == 'fresh'

    def _get_planning_days(self):
        """Days between two replenishments."""
        self.ensure_one()
        days = FREQUENCY_DAYS.get(self.planning_frequency) or self.planning_frequency_days
        if self._is_fresh():
            # What is ordered for later would be lost.
            days = min(days, max(self.planning_shelf_life_days, 1))
        return days

    def _get_planning_grain(self):
        days = self._get_planning_days()
        return 'day' if days < 7 else 'week' if days < 28 else 'month'

    def _get_protection_days(self):
        """Days until an order is received. The scheduler runs once a day."""
        self.ensure_one()
        return math.ceil(self.lead_days) + 1

    def _round_up(self, quantity):
        return _ceil(quantity)

    def _get_sold_sources(self):
        """Return the products whose sales consume this one, as `_get_demand_sources` does,
        restricted to those with at least one complete period of sales."""
        self.ensure_one()
        sources = self.product_id._get_demand_sources(self.company_id)
        series = self.env['product.product'].union(sources)._get_sales_series(
            self.warehouse_id, self._get_planning_grain(), self.planning_history_months)
        return {product: factor for product, factor in sources.items() if series[product]}

    def _find_forecasts(self, create=False, sources=None):
        """Return the models that this rule needs, as far as they exist."""
        self.ensure_one()
        sources = self._get_sold_sources() if sources is None else sources
        return self.env['demand.forecast']._find(
            self.env['product.product'].union(sources), self.warehouse_id, self.planning_model_id,
            self._get_planning_grain(), create=create)

    def _get_planning_status(self, changed=False):
        self.ensure_one()
        if self.planning_mode not in COMPUTED_MODES:
            return False
        if self.planning_mode == 'forecast':
            sources = self._get_sold_sources()
            forecasts = self._find_forecasts(sources=sources).filtered(
                lambda f: f.state != 'draft' and self.planning_model_id._is_trained_for(self, f))
            if len(forecasts) < len(sources):
                return 'to_train'
        return 'to_compute' if changed else 'ready'

    def _get_policy_context(self):
        """The settings that a stock policy is learnt for."""
        self.ensure_one()
        return {
            'protection_days': self._get_protection_days(),
            'cycle_days': self._get_planning_days(),
            'service_level': self.planning_service_level,
        }

    def _can_use_policy(self, forecast):
        """Whether a stock policy learnt on the sales of `forecast` applies to this rule."""
        self.ensure_one()
        return not self._is_fresh() and list(self._get_sold_sources()) == [forecast.product_id] \
            and forecast.product_id == self.product_id

    def _update_stock_levels(self):
        for orderpoint in self:
            now = fields.Datetime.now()
            if orderpoint._get_planning_status() == 'to_train':
                # Training is up to the user: what was computed before is kept.
                orderpoint.write({'planning_status': 'to_train', 'planning_last_run': now})
                continue
            profile = orderpoint._get_demand_profile()
            vals = {
                'planning_status': 'ready',
                'planning_updated_on': now,
                'planning_last_run': now,
                'planning_chart': orderpoint._get_planning_chart(profile),
                'planning_future': {
                    'grain': profile['grain'],
                    'deviation': orderpoint._get_daily_deviation(profile),
                    'quantities': {date.isoformat(): qty for date, qty in sorted(profile['future'].items())},
                },
                'planning_covers_from': False,
                'planning_covers_until': False,
                'demand_forecast_ids': [fields.Command.set(profile['forecasts'].ids)],
            }
            levels = {}
            if profile['history']:
                if orderpoint._is_fresh():
                    levels = orderpoint._get_fresh_levels(profile)
                else:
                    hook = orderpoint.planning_mode == 'forecast' and \
                        orderpoint.planning_model_id._get_hook('stock_levels')
                    levels = hook(orderpoint, profile) if hook else orderpoint._get_stock_levels(profile)
                    levels = orderpoint._limit_to_shelf_life(profile, levels)
                # Keep the native replenishment information consistent with the levels.
                vals.update(min_max_based_on='custom', min_max_based_on_factor=100)
            note = levels.pop('note', False)
            warnings = [profile['warning'], levels.pop('warning', False)]
            vals.update(levels, planning_warning=' '.join(filter(None, warnings)))
            orderpoint.write(vals)
            orderpoint.planning_explanation = orderpoint._get_planning_explanation(profile, note)
            orderpoint._update_planning_components()

    def _get_demand_profile(self, min_horizon_days=0):
        """Gather the demand for the product, including the demand for what is built from it.

        The quantities are in the unit of the product, keyed by the start of their period:

        * `history`: quantity sold (or consumed by what was sold), empty without any sales;
        * `fitted`: what the average or the model expected for the same periods;
        * `future`: quantity expected from the running period on.
        """
        self.ensure_one()
        company = self.company_id
        today = company._get_planning_today()
        grain = self._get_planning_grain()
        protection_days = self._get_protection_days()
        cycle_days = self._get_planning_days()
        # A week of margin: the orders of the products with a short shelf life follow the
        # prediction from day to day, even when it is not computed every day.
        horizon = max(
            today + timedelta(days=max(protection_days + cycle_days + 7, min_horizon_days)),
            today + DISPLAY_HORIZON[grain])
        future_periods = list(iter_periods(today, horizon, grain))

        sources = self._get_sold_sources()
        products = self.env['product.product'].union(sources)
        history, fitted, future = defaultdict(float), defaultdict(float), defaultdict(float)
        forecasts = self.env['demand.forecast']
        warnings = []

        def add(target, dates, quantities, factor):
            for date, quantity in zip(dates, quantities):
                target[date] += quantity * factor

        if self.planning_mode == 'history':
            all_series = products._get_sales_series(self.warehouse_id, grain, self.planning_history_months)
            for product, series in all_series.items():
                dates = [date for date, _qty in series]
                rate = sum(qty for _date, qty in series) / sum(period_days(date, grain) for date in dates)
                add(history, dates, [qty for _date, qty in series], sources[product])
                add(fitted, dates, [rate * period_days(date, grain) for date in dates], sources[product])
                add(future, future_periods, [rate * period_days(date, grain) for date in future_periods], sources[product])
        else:
            forecasts = self._find_forecasts(sources=sources)
            for forecast in forecasts:
                factor = sources[forecast.product_id]
                lines = forecast.line_ids.filtered(lambda line: line.period_type != 'forecast')
                add(history, lines.mapped('date'), lines.mapped('actual_qty'), factor)
                add(fitted, lines.mapped('date'), lines.mapped('forecast_qty'), factor)
                add(future, future_periods, forecast._predict(future_periods), factor)
            warnings = [warning for forecast in forecasts if (warning := forecast._get_warning())]

        if not history:
            warnings = [_(
                "No complete period of sales was found for this product, nor for the products built "
                "from it: the quantities are left unchanged.")]
        return {
            'today': today,
            'grain': grain,
            'protection_days': protection_days,
            'cycle_days': cycle_days,
            'sources': sources,
            'history': dict(history),
            'fitted': dict(fitted),
            'future': dict(future),
            'forecasts': forecasts,
            'warning': ' '.join(warnings),
        }

    def _get_stock_levels(self, profile):
        """Return the values of the stock level fields for a demand profile.

        Min covers the demand until an order placed tomorrow is received, plus the safety stock.
        Max adds the demand until the next replenishment.
        """
        self.ensure_one()
        grain = profile['grain']
        order_date = profile['today'] + timedelta(days=profile['protection_days'])
        next_date = order_date + timedelta(days=profile['cycle_days'])
        lead_demand = quantity_between(profile['future'], grain, profile['today'], order_date)
        cycle_demand = quantity_between(profile['future'], grain, order_date, next_date)
        safety_stock = NormalDist().inv_cdf(self.planning_service_level) \
            * self._get_daily_deviation(profile) * math.sqrt(profile['protection_days'])

        min_qty = _ceil(lead_demand + safety_stock)
        return {
            'lead_demand_qty': lead_demand,
            'safety_stock_qty': safety_stock,
            'cycle_demand_qty': cycle_demand,
            'daily_demand': (lead_demand + cycle_demand) / (next_date - profile['today']).days,
            'product_min_qty': min_qty,
            'product_max_qty': _ceil(min_qty + cycle_demand),
        }

    def _get_daily_deviation(self, profile):
        """Standard deviation of the daily demand from what was expected, assuming that the errors
        of each day are independent."""
        history, fitted, grain = profile['history'], profile['fitted'], profile['grain']
        variance = sum(
            (quantity - fitted[date]) ** 2 / period_days(date, grain)
            for date, quantity in history.items()
        ) / max(len(history) - 1, 1)
        return math.sqrt(variance)

    def _limit_to_shelf_life(self, profile, levels):
        """Never keep more than what can be sold before it expires."""
        self.ensure_one()
        if not self.planning_shelf_life_days:
            return levels
        received = profile['today'] + timedelta(days=profile['protection_days'])
        sellable = _ceil(quantity_between(
            profile['future'], profile['grain'], profile['today'],
            received + timedelta(days=self.planning_shelf_life_days)))
        if levels['product_max_qty'] <= sellable:
            return levels
        warning = _(
            "The maximum is limited to what can be sold within the shelf life of %s days.",
            self.planning_shelf_life_days)
        if levels['product_min_qty'] > sellable:
            warning += ' ' + _(
                "Even the safety stock may expire: the Short Shelf Life storage may suit this product better.")
        return {
            **levels,
            'product_min_qty': min(levels['product_min_qty'], sellable),
            'product_max_qty': sellable,
            'warning': warning,
        }

    # === Short shelf life === #

    def _get_fresh_levels(self, profile):
        """No minimum nor maximum, since nothing is kept: the next order is the demand."""
        self.ensure_one()
        start, end = self._get_fresh_window()
        days = (end - start).days
        demand = quantity_between(profile['future'], profile['grain'], start, end)
        wished = FREQUENCY_DAYS.get(self.planning_frequency) or self.planning_frequency_days
        return {
            'lead_demand_qty': 0,
            'safety_stock_qty': self._get_fresh_margin(self._get_daily_deviation(profile), days),
            'cycle_demand_qty': demand,
            'daily_demand': demand / days,
            'product_min_qty': 0,
            'product_max_qty': 0,
            'planning_covers_from': start,
            'planning_covers_until': end - timedelta(days=1),
            'warning': wished > days and _(
                "With a shelf life of %(days)s day(s), an order cannot cover the %(wished)s days until the "
                "next replenishment: expect to order every %(days)s day(s).", days=days, wished=wished),
        }

    def _get_fresh_window(self):
        """The days that an order placed now is for: from its receipt, tomorrow at the earliest,
        until the product expires or is replenished. The end is excluded."""
        self.ensure_one()
        start = self.company_id._get_planning_today() + timedelta(days=max(math.ceil(self.lead_days), 1))
        return start, start + timedelta(days=self._get_planning_days())

    def _get_fresh_margin(self, deviation, days):
        return NormalDist().inv_cdf(self.planning_service_level) * deviation * math.sqrt(days)

    def _get_fresh_order(self):
        """Return the quantity to order now, from the last prediction.

        What is already ordered, or still good when the order arrives, is deducted. When it is
        enough for the first day covered, the order can wait.
        """
        self.ensure_one()
        future = self.planning_future
        if not future or not future['quantities']:
            return 0.0
        quantities = {fields.Date.to_date(date): quantity for date, quantity in future['quantities'].items()}

        def expected(start, end):
            return quantity_between(quantities, future['grain'], start, end)

        today = self.company_id._get_planning_today()
        start, end = self._get_fresh_window()
        available = self._get_receipts(start, end) + self._quantity_in_progress()[self.id]
        shelf_life = self.planning_shelf_life_days
        if shelf_life > (start - today).days:
            if self.product_id.is_storable:
                on_hand = self.product_id.with_context(location=self.location_id.id).qty_available
                left = on_hand + self._get_receipts(None, start) - expected(today, start)
            else:
                # The stock is unknown: deduce it from the receipts that will not have expired.
                first = start - timedelta(days=shelf_life - 1)
                past_days = max((today - first).days, 0)
                left = self._get_receipts(first, start, done=True) - expected(max(first, today), start) \
                    - past_days * expected(today, today + timedelta(days=1))
            available += max(left, 0.0)
        if available and self.uom_id.compare(available, expected(start, start + timedelta(days=1))) >= 0:
            return 0.0
        quantity = expected(start, end) + self._get_fresh_margin(future['deviation'], (end - start).days) - available
        # To the nearest: rounding up every day would add up to a lot of waste.
        is_unit = self.uom_id._has_common_reference(self.env.ref('uom.product_uom_unit'))
        return max(float_round(quantity, precision_digits=0 if is_unit else 1), 0.0)

    def _get_receipts(self, start, end, done=False):
        """Quantity to receive, and already received if `done`, from `start` to `end` (excluded)."""
        self.ensure_one()
        tz = ZoneInfo(self.company_id.partner_id.tz or 'UTC')

        def to_utc(day):
            return datetime.combine(day, time.min, tzinfo=tz).astimezone(UTC).replace(tzinfo=None)

        states = ['waiting', 'confirmed', 'assigned', 'partially_available'] + (['done'] if done else [])
        domain = [
            ('product_id', '=', self.product_id.id),
            ('state', 'in', states),
            ('location_dest_id', 'child_of', self.location_id.id),
            '!', ('location_id', 'child_of', self.location_id.id),
            ('date', '<', to_utc(end)),
        ]
        if start:
            domain.append(('date', '>=', to_utc(start)))
        return self.env['stock.move']._read_group(domain, aggregates=['product_qty:sum'])[0][0] or 0.0

    def _get_qty_to_order(self, *args, **kwargs):
        self.ensure_one()
        if self._is_fresh():
            return self._get_multiple_rounded_qty(self._get_fresh_order())
        return super()._get_qty_to_order(*args, **kwargs)

    def _split_fresh(self):
        fresh = self.filtered(lambda o: o._is_fresh())
        return fresh, self - fresh

    # === Agents === #

    def _filter_agents(self):
        return self.filtered(lambda o: o.planning_mode == 'agent')

    def _procure_orderpoint_confirm(self, *args, **kwargs):
        """The only way for Odoo to order from the rules: the daily scheduler, and the deliveries
        that empty the stock. What an agent manages is left to it, whatever the rule. A person who
        enters a quantity on the Replenishment report can still order it."""
        rules = self
        if not self.env.context.get('manual_replenishment'):
            managed = {
                (product, warehouse) for product, warehouse in self.env['stock.warehouse.orderpoint'].sudo()._read_group(
                    [('planning_mode', '=', 'agent'), ('product_id', 'in', self.product_id.ids)],
                    ['product_id', 'warehouse_id'])}
            rules = self.filtered(lambda o: (o.product_id.sudo(), o.warehouse_id.sudo()) not in managed)
        return super(StockWarehouseOrderpoint, rules)._procure_orderpoint_confirm(*args, **kwargs)

    @api.depends('planning_mode', 'planning_policy', 'planning_shelf_life_days', 'planning_frequency',
                 'planning_frequency_days', 'planning_service_level', 'planning_future')
    def _compute_qty_to_order_computed(self):
        agents = self._filter_agents()
        agents.qty_to_order_computed = 0.0
        fresh, others = (self - agents)._split_fresh()
        for orderpoint in fresh:
            orderpoint.qty_to_order_computed = orderpoint._get_qty_to_order() if orderpoint.id else 0.0
        super(StockWarehouseOrderpoint, others)._compute_qty_to_order_computed()

    @api.depends('planning_mode', 'planning_policy', 'qty_to_order_computed')
    def _compute_qty_to_order_to_max(self):
        agents = self._filter_agents()
        agents.qty_to_order_to_max = 0.0
        fresh, others = (self - agents)._split_fresh()
        for orderpoint in fresh:
            orderpoint.qty_to_order_to_max = orderpoint.qty_to_order_computed
        super(StockWarehouseOrderpoint, others)._compute_qty_to_order_to_max()

    @api.depends('planning_mode', 'planning_policy')
    def _compute_unwanted_replenish(self):
        agents = self._filter_agents()
        agents.unwanted_replenish = False
        fresh, others = (self - agents)._split_fresh()
        fresh.unwanted_replenish = False
        super(StockWarehouseOrderpoint, others)._compute_unwanted_replenish()

    @api.depends('planning_mode', 'planning_policy', 'qty_to_order_computed')
    def _compute_deadline_date(self):
        agents = self._filter_agents()
        agents.deadline_date = False
        fresh, others = (self - agents)._split_fresh()
        for orderpoint in fresh:
            orderpoint.deadline_date = orderpoint.qty_to_order_computed > 0 and fields.Date.today()
        super(StockWarehouseOrderpoint, others)._compute_deadline_date()

    def _get_orderpoint_procurement_date(self):
        if not self._is_fresh():
            return super()._get_orderpoint_procurement_date()
        tz = ZoneInfo(self.company_id.partner_id.tz or 'UTC')
        # The caller deducts the horizon, which orders other products in advance.
        start = self._get_fresh_window()[0] + timedelta(days=int(self.get_horizon_days()))
        return datetime.combine(start, time(12), tzinfo=tz).astimezone(UTC).replace(tzinfo=None)

    # === Explanation === #

    def _get_planning_explanation(self, profile, note=False):
        """Tell how the quantities were computed, so that it can be understood from the database."""
        self.ensure_one()
        if not profile['history']:
            return profile['warning']
        uom = self.uom_id.name
        service = self.planning_service_level * 100
        if self.planning_mode == 'history':
            method = _("the average of its sales over the last %s months", self.planning_history_months)
        else:
            method = _("the demand predicted by the model “%s”", self.planning_model_id.name)
        sources = [
            _("its own sales") if source == self.product_id else _(
                "the sales of %(product)s, each consuming %(factor)s %(uom)s",
                product=source.display_name, factor=f"{factor:g}", uom=uom)
            for source, factor in profile['sources'].items()
        ]
        paragraphs = [
            _("%(product)s in %(warehouse)s is replenished from %(method)s. Computed on %(date)s.",
              product=self.product_id.display_name, warehouse=self.warehouse_id.display_name,
              method=method, date=profile['today']),
            _("The demand comes from: %s.", '; '.join(sources)),
        ]
        if self._is_fresh():
            paragraphs.append(_(
                "Its shelf life is short (%(life)s day(s)): it has no minimum, and nothing is kept in "
                "reserve. The next order is for the sales from %(start)s to %(end)s included, when "
                "%(demand).1f %(uom)s are expected to be sold.",
                life=self.planning_shelf_life_days, start=self.planning_covers_from,
                end=self.planning_covers_until, demand=self.cycle_demand_qty, uom=uom))
            if self.uom_id.compare(self.safety_stock_qty, 0) > 0:
                paragraphs.append(_(
                    "%(margin).1f are added to reach a service level of %(service).1f%%, knowing that "
                    "they may be lost.", margin=self.safety_stock_qty, service=service))
            paragraphs.append(_(
                "To order now: %(quantity)s %(uom)s, once deducted what is already ordered or will "
                "still be good on that date.", quantity=f"{self.qty_to_order_computed:g}", uom=uom))
        else:
            if note:
                paragraphs.append(note)
            paragraphs += [
                _("Min = %(low)s. During the %(days)s day(s) until an order is received, %(lead).1f "
                  "%(uom)s are expected to be sold. The safety stock is %(safety).1f, for a service "
                  "level of %(service).1f%%.",
                  low=f"{self.product_min_qty:g}", days=profile['protection_days'],
                  lead=self.lead_demand_qty, uom=uom, safety=self.safety_stock_qty, service=service),
                _("Max = %(high)s. It adds the %(cycle).1f %(uom)s expected to be sold until the next "
                  "replenishment, %(days)s day(s) later.",
                  high=f"{self.product_max_qty:g}", cycle=self.cycle_demand_qty, uom=uom,
                  days=profile['cycle_days']),
                _("An order is needed when the forecasted stock is below the minimum. It is "
                  "%(stock)s: %(quantity)s %(uom)s are to order.",
                  stock=f"{self.qty_forecast:g}", quantity=f"{self.qty_to_order_computed:g}", uom=uom),
            ]
        if self.planning_warning:
            paragraphs.append(_("Warning: %s", self.planning_warning))
        if profile['forecasts']:
            paragraphs.append(_(
                "Why this demand is predicted is told by the trained models (demand_forecast): %s.",
                ', '.join(f"{forecast.product_id.display_name} (id {forecast.id})" for forecast in profile['forecasts'])))
        return '\n\n'.join(paragraphs)

    def _get_planning_chart(self, profile):
        grain = profile['grain']
        past = sorted(profile['history'])[-CHART_HISTORY[grain]:]
        end = profile['today'] + DISPLAY_HORIZON[grain]
        days = sum(period_days(date, grain) for date in profile['history'])
        deviation = self._get_daily_deviation(profile)

        def get_point(date, quantity, actual=None):
            length = period_days(date, grain)
            margin = LIKELY_RANGE * deviation * math.sqrt(length)
            is_future = actual is None
            return {
                'date': date.isoformat(),
                'days': length,
                'type': 'forecast' if is_future else 'history',
                'actual': actual,
                'expected': quantity,
                'lower': max(quantity - margin, 0.0) if is_future else None,
                'upper': quantity + margin if is_future else None,
            }

        return {
            'grain': grain,
            'uom': self.uom_id.name,
            'average_rate': sum(profile['history'].values()) / days if days else 0,
            'learning_curve': [],
            'points': [
                get_point(date, profile['fitted'][date], profile['history'][date]) for date in past
            ] + [
                get_point(date, quantity) for date, quantity in sorted(profile['future'].items()) if date < end
            ],
        }

    def _update_planning_components(self):
        """List the components needed to build the demand until the next replenishment."""
        self.ensure_one()
        commands = [fields.Command.clear()]
        bom = (self.bom_id or self.env['mrp.bom'].sudo()._bom_find(
            self.product_id, company_id=self.company_id.id)[self.product_id]).sudo()
        if bom and self.cycle_demand_qty:
            bom_qty = self.uom_id._compute_quantity(
                self.cycle_demand_qty, bom.uom_id, round=False) / bom.product_qty
            needs = defaultdict(float)
            for line, line_data in bom.explode(self.product_id, bom_qty)[1]:
                if line.product_id.is_storable:
                    needs[line.product_id.id] += line.uom_id._compute_quantity(
                        line_data['qty'], line.product_id.uom_id, round=False)
            commands += [
                fields.Command.create({'product_id': product_id, 'required_qty': quantity})
                for product_id, quantity in needs.items()
            ]
        self.planning_component_ids = commands
