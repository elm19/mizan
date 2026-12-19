import math
import time
from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Command

from ..tools.periods import GRAINS, iter_periods, next_period, period_days, period_start

# How far ahead the forecasts are displayed.
DISPLAY_HORIZON = {
    'day': relativedelta(days=30),
    'week': relativedelta(weeks=12),
    'month': relativedelta(months=6),
}

# A model is weak when its error is 10% bigger than with the average sales, or when it is 30%
# off on the total quantity.
WEAK_GAIN = -0.1
WEAK_BIAS = 0.3

# The sales are expected to fall in the likely range 8 times out of 10.
LIKELY_RANGE = 1.28


class DemandForecastMetrics(models.AbstractModel):
    """Result of a training. The metrics are measured on the most recent fifth of the sales,
    predicted by the model without having learnt them."""
    _name = 'demand.forecast.metrics'
    _description = 'Demand Forecast Metrics'

    is_fallback = fields.Boolean(
        'Average Used', readonly=True, copy=False,
        help="There were not enough sales to train the model: the average is used instead.")
    period_count = fields.Integer('Periods Learnt', readonly=True, copy=False)
    validation_count = fields.Integer('Periods Tested', readonly=True, copy=False)
    accuracy = fields.Float(
        readonly=True, copy=False, aggregator='avg',
        help="100% minus the total error relative to the quantity sold, period by period. Daily "
             "forecasts are compared week by week, since few products are sold every day.")
    gain = fields.Float(
        'Gain vs Average', readonly=True, copy=False, aggregator='avg',
        help="How much smaller the error is than when using the average sales as a forecast. "
             "Negative when the average would have done better.")
    bias = fields.Float(
        readonly=True, copy=False, aggregator='avg',
        help="Total quantity expected compared to the total quantity sold. Positive when the "
             "model expects too much, negative when it expects too little.")
    mae = fields.Float(
        'Mean Error', digits='Product Unit', readonly=True, copy=False, aggregator='avg',
        help="Mean absolute error (MAE), in units per period.")
    rmse = fields.Float(
        'Root Mean Square Error', digits='Product Unit', readonly=True, copy=False, aggregator='avg',
        help="Like the mean error, but big misses weigh more (RMSE).")
    duration = fields.Float('Training Time (s)', digits=(16, 3), readonly=True, copy=False, aggregator='avg')
    parameters = fields.Json('Trained Parameters', readonly=True, copy=False)
    settings = fields.Char('Model Settings', readonly=True, copy=False)
    learning_curve = fields.Json(
        readonly=True, copy=False,
        help="Error or cost of the model as it was learning, as [step, value] pairs. Only for the "
             "models that learn step by step, such as reinforcement learning.")
    explanation = fields.Text(
        readonly=True, copy=False,
        help="What the model learnt from, what it found, how good it is and why it predicts what "
             "it predicts, in plain words.")


class DemandForecast(models.Model):
    """The sales of one product in one warehouse, learnt by one model."""
    _name = 'demand.forecast'
    _inherit = ['demand.forecast.metrics']
    _description = 'Trained Demand Model'
    _order = 'trained_on desc, id desc'
    _rec_name = 'product_id'
    _check_company_auto = True

    product_id = fields.Many2one(
        'product.product', 'Product', required=True, index=True, ondelete='cascade',
        check_company=True, domain=[('type', '=', 'consu')])
    uom_id = fields.Many2one(related='product_id.uom_id')
    warehouse_id = fields.Many2one(
        'stock.warehouse', 'Warehouse', required=True, ondelete='cascade', check_company=True,
        default=lambda self: self.env['stock.warehouse'].search(
            [('company_id', '=', self.env.company.id)], limit=1))
    company_id = fields.Many2one(related='warehouse_id.company_id', store=True, index=True)
    model_id = fields.Many2one(
        'demand.forecast.model', 'Forecasting Model', required=True, ondelete='restrict',
        default=lambda self: self.env.company._get_default_forecast_model())
    grain = fields.Selection(
        GRAINS, 'Period', required=True, default='month',
        help="The sales are summed per period before training the model.")
    trained_on = fields.Datetime('Last Training', readonly=True, copy=False)
    trained_until = fields.Date(
        'Trained Until', readonly=True, copy=False,
        help="Start of the period that was running when the model was trained.")
    last_origin = fields.Selection(
        [('manual', 'Started by a User'), ('scheduled', 'Scheduled'), ('upgrade', 'Upgrade')],
        'Started By', readonly=True, copy=False)
    state = fields.Selection([
        ('draft', 'Not Trained'),
        ('outdated', 'To Retrain'),
        ('average', 'Not Enough Sales'),
        ('weak', 'Weak'),
        ('good', 'Good'),
    ], 'Result', default='draft', required=True, readonly=True, copy=False,
        help="Good: the model predicts at least about as well as the average sales would.\n"
             "Weak: the average would do better, or the total quantity is off by more than 30%.\n"
             "Not Enough Sales: the average is used until there is enough history.\n"
             "To Retrain: the settings of the model changed since the training.")
    learnt = fields.Text('What Was Learnt', compute='_compute_learnt')
    training_ids = fields.One2many('demand.forecast.training', 'forecast_id', 'Trainings', copy=False)
    line_ids = fields.One2many('demand.forecast.line', 'forecast_id', 'Periods', copy=False)
    orderpoint_ids = fields.Many2many(
        'stock.warehouse.orderpoint', 'demand_forecast_orderpoint_rel', 'forecast_id', 'orderpoint_id',
        'Reordering Rules', copy=False)
    orderpoint_count = fields.Integer(compute='_compute_orderpoint_count')
    chart_data = fields.Json(compute='_compute_chart_data')

    _unique_forecast = models.Constraint(
        'UNIQUE (product_id, warehouse_id, model_id, grain)',
        'This product already has a forecast with the same warehouse, model and period.')

    @api.depends('orderpoint_ids')
    def _compute_orderpoint_count(self):
        for forecast in self:
            forecast.orderpoint_count = len(forecast.orderpoint_ids)

    @api.depends('line_ids.actual_qty', 'line_ids.forecast_qty', 'line_ids.period_type', 'learning_curve')
    def _compute_chart_data(self):
        for forecast in self:
            lines = forecast.line_ids.sorted('date')
            learnt = lines.filtered(lambda line: line.period_type == 'history')
            days = sum(period_days(line.date, forecast.grain) for line in learnt)
            forecast.chart_data = {
                'grain': forecast.grain,
                'uom': forecast.uom_id.name or '',
                'average_rate': sum(learnt.mapped('actual_qty')) / days if days else 0,
                'learning_curve': forecast.learning_curve or [],
                'points': [{
                    'date': line.date.isoformat(),
                    'days': period_days(line.date, forecast.grain),
                    'type': line.period_type,
                    'actual': None if line.period_type == 'forecast' else line.actual_qty,
                    'expected': line.forecast_qty,
                    'lower': line.lower_qty if line.period_type == 'forecast' else None,
                    'upper': line.upper_qty if line.period_type == 'forecast' else None,
                } for line in lines],
            }

    @api.depends('parameters', 'is_fallback', 'model_id')
    def _compute_learnt(self):
        for forecast in self:
            hook = forecast.parameters and not forecast.is_fallback and forecast.model_id._get_hook('describe')
            forecast.learnt = hook and '\n'.join(hook(forecast, forecast.parameters))

    # === Actions === #

    def action_train(self):
        """Train the models in a dialog that shows the progress, then update the rules using them."""
        if not self:
            raise UserError(_("There is no model to train."))
        steps = [forecast._get_training_step() for forecast in self]
        rules = self.orderpoint_ids.filtered(lambda o: o.planning_mode == 'forecast')
        return self._get_training_action(_("Train Models"), steps + [rule._get_compute_step() for rule in rules])

    @api.model
    def _get_training_action(self, name, steps, autostart=True):
        return {
            'type': 'ir.actions.client',
            'tag': 'stock_demand_forecast.training',
            'name': name,
            'target': 'new',
            'params': {'steps': steps, 'autostart': autostart},
        }

    def _get_training_step(self):
        self.ensure_one()
        grains = dict(self._fields['grain']._description_selection(self.env))
        return {
            'kind': 'train',
            'model': self._name,
            'method': 'run_training',
            'id': self.id,
            'title': self.product_id.display_name,
            'subtitle': f"{self.model_id.name} · {grains[self.grain]}",
        }

    def run_training(self):
        """Train one model, and return what to display in the training dialog."""
        self.ensure_one()
        self._train()
        grains = {'day': _("days"), 'week': _("weeks"), 'month': _("months")}
        learnt = _("%(count)s %(periods)s of sales learnt in %(duration).1f s",
                   count=self.period_count, periods=grains[self.grain], duration=self.duration)
        if self.is_fallback:
            result = _("not enough sales yet, the average is used")
        elif self.validation_count:
            result = _("%s%% accurate", round(self.accuracy * 100))
        else:
            result = _("not tested")
        states = dict(self._fields['state']._description_selection(self.env))
        return {
            'state': self.state,
            'state_label': states[self.state],
            'summary': f"{learnt} · {result}",
            'learning_curve': self.learning_curve or [],
        }

    def action_view_orderpoints(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id('stock.action_orderpoint')
        action['domain'] = [('id', 'in', self.orderpoint_ids.ids)]
        action['context'] = {}
        return action

    # === Training === #

    @api.model
    def _find(self, products, warehouse, model, grain, create=False):
        """Return the forecast of each product, including the ones never trained if `create`."""
        forecasts = self.search([
            ('product_id', 'in', products.ids),
            ('warehouse_id', '=', warehouse.id),
            ('model_id', '=', model.id),
            ('grain', '=', grain),
        ])
        if create:
            forecasts |= self.create([{
                'product_id': product.id,
                'warehouse_id': warehouse.id,
                'model_id': model.id,
                'grain': grain,
            } for product in products - forecasts.product_id])
        return forecasts

    def _is_retraining_due(self):
        """Whether a scheduled run must train this model again. Never the first time: it is up
        to the user to start using a model."""
        self.ensure_one()
        limit = self.model_id._get_retraining_limit()
        if not limit or self.state == 'draft':
            return False
        # Several rules of the same run may use this model: once is enough.
        just_trained = self.trained_on > fields.Datetime.now() - timedelta(minutes=50)
        return self.state == 'outdated' or (self.trained_on <= limit and not just_trained)

    def _get_policy_context(self):
        """What a stock policy must be learnt for: the settings of the product's rule, whether it
        uses this model already or not, so that the model can be compared before being chosen."""
        self.ensure_one()
        rules = self.env['stock.warehouse.orderpoint'].search([
            ('product_id', '=', self.product_id.id),
            ('warehouse_id', '=', self.warehouse_id.id),
        ]).filtered(lambda rule: not rule._is_fresh() and rule._get_planning_grain() == self.grain)
        if rules:
            return rules.sorted(
                lambda rule: rule.planning_mode == 'forecast' and rule.planning_model_id == self.model_id,
                reverse=True)[0]._get_policy_context()
        return {
            'protection_days': 1,
            'cycle_days': {'day': 1, 'week': 7, 'month': 30}[self.grain],
            'service_level': self.company_id.planning_service_level,
        }

    def _refresh_rules(self):
        """Tell the rules that were waiting for these models that they can be computed, and the
        other way round."""
        rules = self.env['stock.warehouse.orderpoint'].search([
            ('planning_mode', '=', 'forecast'),
            ('planning_model_id', 'in', self.model_id.ids),
            ('warehouse_id', 'in', self.warehouse_id.ids),
        ])
        for rule in rules:
            status = rule._get_planning_status(changed=rule.planning_status != 'ready')
            if status != rule.planning_status:
                rule.planning_status = status

    def _train(self, origin='manual'):
        for forecast in self:
            started = time.perf_counter()
            model = forecast.model_id
            grain = forecast.grain
            series = forecast.product_id._get_sales_series(
                forecast.warehouse_id, grain, model.training_months)[forecast.product_id]
            dates = [date for date, _qty in series]
            min_periods = model._get_min_periods(grain)
            is_fallback = len(series) < min_periods

            validation_count = 0
            learning_curve = False
            if is_fallback:
                days = sum(period_days(date, grain) for date in dates)
                sold = sum(qty for _date, qty in series)
                parameters = {'daily_rate': sold / days if days else 0.0}
                forecast.write({'is_fallback': True, 'parameters': parameters})
                expected = forecast._predict(dates)
            else:
                # Hold the latest periods out to measure the model on sales it has not seen.
                validation_count = min(max(round(len(series) * 0.2), 1), len(series) - min_periods)
                split = len(series) - validation_count
                validation = []
                if validation_count:
                    state = model._fit(forecast.with_context(demand_holdout=True), series[:split])
                    validation = model._predict(forecast, state, dates[split:])
                parameters = model._fit(forecast, series)
                learning_curve = parameters.pop('learning_curve', False)
                forecast.write({'is_fallback': False, 'parameters': parameters})
                expected = model._fitted(forecast, parameters, series)[:split] + validation

            tested = range(len(series) - validation_count, len(series))
            metrics = forecast._get_metrics(series, expected, tested)
            if is_fallback:
                state = 'average'
            elif metrics['gain'] < WEAK_GAIN or abs(metrics['bias']) > WEAK_BIAS:
                state = 'weak'
            else:
                state = 'good'
            today = forecast.company_id._get_planning_today()
            trained_until = period_start(today, grain)
            metrics.update(
                is_fallback=is_fallback,
                period_count=len(series),
                parameters=parameters,
                settings=model._get_settings_description(),
                learning_curve=learning_curve,
            )
            forecast.write({
                **metrics,
                'state': state,
                'trained_on': fields.Datetime.now(),
                'trained_until': trained_until,
                'last_origin': origin,
            })

            future = list(iter_periods(trained_until, today + DISPLAY_HORIZON[grain], grain))
            quantities = forecast._predict(future)
            # Usual error, on sales the model had not seen when there are enough of them.
            misses = [expected[i] - quantity for i, (_date, quantity) in enumerate(series)
                      if validation_count < 3 or i in tested]
            margin = LIKELY_RANGE * math.sqrt(sum(miss ** 2 for miss in misses) / len(misses)) if misses else 0.0
            why = [forecast._explain_period(date) for date in future]
            metrics.update(
                duration=time.perf_counter() - started,
                explanation=forecast._get_explanation(series, future, quantities, margin, why),
            )
            forecast.write({
                'duration': metrics['duration'],
                'explanation': metrics['explanation'],
                'training_ids': [Command.create({**metrics, 'state': state, 'origin': origin})],
                'line_ids': [Command.clear()] + [
                    Command.create({
                        'date': date,
                        'period_type': 'validation' if i in tested else 'history',
                        'actual_qty': quantity,
                        'forecast_qty': expected[i],
                    }) for i, (date, quantity) in enumerate(series)
                ] + [
                    Command.create({
                        'date': date,
                        'period_type': 'forecast',
                        'forecast_qty': quantity,
                        'lower_qty': max(quantity - margin, 0.0),
                        'upper_qty': quantity + margin,
                        'reasons': reasons,
                        'explanation': explanation,
                    }) for date, quantity, (reasons, explanation) in zip(future, quantities, why)
                ],
            })
        self._refresh_rules()

    def _get_metrics(self, series, expected, tested):
        """Compare the expected and the sold quantities of the `tested` periods (indexes)."""
        sold = [series[i][1] for i in tested]
        if not sum(sold):
            return dict.fromkeys(('validation_count', 'accuracy', 'gain', 'bias', 'mae', 'rmse'), 0)
        errors = [expected[i] - series[i][1] for i in tested]
        # Days are compared by groups of 7: what matters for the stock is the quantity sold until
        # the next receipts, not on which day exactly.
        size = 7 if self.grain == 'day' else 1

        def total_error(differences):
            return sum(abs(sum(differences[i:i + size])) for i in range(0, len(differences), size))

        error = total_error(errors)
        # Reference: the average of the sales known before the tested periods.
        learnt = series[:tested.start]
        rate = sum(qty for _date, qty in learnt) / sum(period_days(date, self.grain) for date, _qty in learnt)
        average_error = total_error(
            [rate * period_days(series[i][0], self.grain) - series[i][1] for i in tested])
        # Keeps the gain meaningful when the sales are so steady that both errors are null.
        margin = 0.001 * sum(sold)
        return {
            'validation_count': len(sold),
            'accuracy': max(0.0, 1 - error / sum(sold)),
            'gain': 1 - (error + margin) / (average_error + margin),
            'bias': sum(errors) / sum(sold),
            'mae': sum(map(abs, errors)) / len(sold),
            'rmse': math.sqrt(sum(e ** 2 for e in errors) / len(sold)),
        }

    def _predict(self, periods):
        """Return the quantity expected in each of `periods`, a list of period starts."""
        self.ensure_one()
        if self.is_fallback:
            return [self.parameters['daily_rate'] * period_days(date, self.grain) for date in periods]
        return self.model_id._predict(self, self.parameters, periods)

    # === Explanation === #

    @api.model
    def _get_reasons(self):
        """Names of what makes a prediction."""
        return {
            'average': _("average of the sales"),
            'base': _("usual quantity"),
            'trend': _("trend"),
            'season': _("time of the year"),
            'weekday': _("day of the week"),
            'level': _("current level"),
            'chance_times_size': _("chance of a sale × usual quantity"),
            'latest': _("latest sales"),
            'recent': _("recent average"),
            'long': _("average of the past year"),
            'momentum': _("momentum"),
            'last_year': _("same time last year"),
        }

    def _explain_period(self, date):
        """Return the reasons of the prediction for a period, as data and as a sentence."""
        self.ensure_one()
        if self.is_fallback:
            reasons = {'average': self.parameters['daily_rate']}
        else:
            reasons = self.model_id._explain(self, self.parameters, date)
        if not reasons:
            return {}, False
        labels = self._get_reasons()
        uom = self.uom_id.name
        rate = sum(reasons.values())
        parts = []
        for name, quantity in reasons.items():
            sign = '−' if quantity < 0 else '+' if parts else ''
            parts.append(f"{sign}{' ' if parts else ''}{abs(quantity):.2f} ({labels.get(name, name)})")
        sentence = _("%(parts)s = %(rate).2f %(uom)s a day", parts=' '.join(parts), rate=rate, uom=uom)
        if rate < 0:
            sentence += _(", brought back to 0 since sales cannot be negative")
        elif (days := period_days(date, self.grain)) > 1:
            sentence += _(", × %(days)s days = %(total).1f", days=days, total=rate * days)
        return {name: round(quantity, 4) for name, quantity in reasons.items()}, sentence

    def _get_explanation(self, series, future, quantities, margin, why):
        """Tell the whole story of a training, so that it can be understood from the database."""
        self.ensure_one()
        uom = self.uom_id.name
        model = self.model_id
        periods = {'day': _("days"), 'week': _("weeks"), 'month': _("months")}[self.grain]
        paragraphs = [_(
            "This is the demand for %(product)s in %(warehouse)s, predicted by %(model)s. %(description)s",
            product=self.product_id.display_name, warehouse=self.warehouse_id.display_name,
            model=model.name, description=model.description or '')]
        if not series:
            return '\n\n'.join([*paragraphs, _("There are no confirmed sales to learn from.")])

        total = sum(quantity for _date, quantity in series)
        days = sum(period_days(date, self.grain) for date, _quantity in series)
        best = max(series, key=lambda item: item[1])
        empty = sum(not quantity for _date, quantity in series)
        data = [_(
            "Data: %(count)s complete %(periods)s of confirmed sales, from %(start)s to %(end)s. "
            "%(total).0f %(uom)s were sold, %(rate).2f a day on average. The best period started on "
            "%(best)s, with %(quantity).0f.",
            count=len(series), periods=periods, start=series[0][0], end=next_period(series[-1][0], self.grain),
            total=total, uom=uom, rate=total / days, best=best[0], quantity=best[1])]
        if empty:
            data.append(_("%(empty)s %(periods)s had no sales.", empty=empty, periods=periods))
        paragraphs.append(' '.join(data))
        paragraphs.append(_("Settings: %s.", self.settings))

        if self.is_fallback:
            paragraphs.append(self._get_warning())
        elif self.learnt:
            paragraphs.append(_("What was learnt:") + '\n- ' + '\n- '.join(self.learnt.split('\n')))
        if self.validation_count:
            paragraphs.append(_(
                "Quality: on the latest %(count)s %(periods)s, hidden from the model, it was %(accuracy)d%% accurate. "
                "Its error was %(gain)d%% %(direction)s than with the plain average, and it expected %(bias)d%% too "
                "%(side)s in total. Result: %(verdict)s.",
                count=self.validation_count, periods=periods, accuracy=round(self.accuracy * 100),
                gain=abs(round(self.gain * 100)), direction=_("smaller") if self.gain >= 0 else _("bigger"),
                bias=abs(round(self.bias * 100)), side=_("much") if self.bias >= 0 else _("little"),
                verdict=dict(self._fields['state']._description_selection(self.env))[self.state]))
        lines = []
        for date, quantity, (_reasons, sentence) in list(zip(future, quantities, why))[:7 if self.grain == 'day' else 3]:
            lines.append(_(
                "From %(date)s: %(quantity).1f %(uom)s, likely between %(low).1f and %(high).1f.",
                date=date, quantity=quantity, uom=uom, low=max(quantity - margin, 0), high=quantity + margin)
                + (f" {sentence}." if sentence else ''))
        paragraphs.append(_("Next %s:", periods) + '\n- ' + '\n- '.join(lines))
        return '\n\n'.join(paragraphs)

    def _get_warning(self):
        self.ensure_one()
        if not self.is_fallback:
            return False
        return _(
            "%(product)s has %(count)s complete periods of sales, and the model needs %(minimum)s. "
            "The average is used until then.",
            product=self.product_id.display_name,
            count=self.period_count,
            minimum=self.model_id._get_min_periods(self.grain))


class DemandForecastTraining(models.Model):
    """One line per training, to follow the metrics over time and settings."""
    _name = 'demand.forecast.training'
    _inherit = ['demand.forecast.metrics']
    _description = 'Demand Model Training'
    _order = 'create_date desc, id desc'
    _rec_name = 'product_id'

    forecast_id = fields.Many2one('demand.forecast', 'Trained Model', required=True, index=True, ondelete='cascade')
    product_id = fields.Many2one(related='forecast_id.product_id', store=True, index=True)
    warehouse_id = fields.Many2one(related='forecast_id.warehouse_id', store=True)
    company_id = fields.Many2one(related='forecast_id.company_id', store=True, index=True)
    model_id = fields.Many2one(related='forecast_id.model_id', store=True, index=True)
    grain = fields.Selection(related='forecast_id.grain', store=True)
    state = fields.Selection(
        lambda self: self.env['demand.forecast']._fields['state'].selection, 'Result', readonly=True)
    origin = fields.Selection([
        ('manual', 'Started by a User'),
        ('scheduled', 'Scheduled'),
        ('upgrade', 'Upgrade'),
    ], 'Started By', default='manual', readonly=True)


class DemandForecastLine(models.Model):
    _name = 'demand.forecast.line'
    _description = 'Demand Forecast Period'
    _order = 'date desc, id desc'
    _rec_name = 'date'

    forecast_id = fields.Many2one('demand.forecast', required=True, index=True, ondelete='cascade')
    product_id = fields.Many2one(related='forecast_id.product_id', store=True, index=True)
    warehouse_id = fields.Many2one(related='forecast_id.warehouse_id', store=True)
    company_id = fields.Many2one(related='forecast_id.company_id', store=True, index=True)
    model_id = fields.Many2one(related='forecast_id.model_id', store=True)
    grain = fields.Selection(related='forecast_id.grain', store=True)
    date = fields.Date('Period Start', required=True)
    period_type = fields.Selection([
        ('history', 'Learnt'),
        ('validation', 'Tested'),
        ('forecast', 'Forecast'),
    ], 'Type', required=True)
    actual_qty = fields.Float('Sold', digits='Product Unit')
    forecast_qty = fields.Float('Expected', digits='Product Unit')
    lower_qty = fields.Float(
        'Likely From', digits='Product Unit', help="The sales should be in the likely range 8 times out of 10.")
    upper_qty = fields.Float(
        'Likely To', digits='Product Unit', help="The sales should be in the likely range 8 times out of 10.")
    reasons = fields.Json(help="What makes the prediction, in units a day. The sum is the expected daily quantity.")
    explanation = fields.Text('Why', help="What makes the prediction, in words.")
