from datetime import date

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .model_guides import CATEGORIES, GUIDES, METRICS_GUIDE
from ..tools import (
    exponential_smoothing, intermittent_demand, linear_regression, rl_bandit, rl_policy_gradient,
    rl_q_learning,
)
from ..tools.periods import period_days

GUIDE_FIELDS = ['category', 'description', 'how_it_works', 'when_to_use', 'limitations', 'reading_guide']
# Days between two automatic trainings, with a few hours of margin: the runs do not last the same.
RETRAIN_DAYS = {'run': 0, 'week': 6.5, 'month': 27.5, 'quarter': 89.5}


class DemandForecastModel(models.Model):
    """A configured forecasting model.

    To plug in a new family of models, extend `algorithm` with `selection_add`, describe it in
    `_get_guides`, and implement on this model:

    * `_<algorithm>_fit(forecast, series)`: train on `series`, a chronological list of
      `(period start, quantity sold)`, and return a JSON-serialisable state. Its optional key
      `learning_curve`, a list of `[step, error]`, is stored apart. Artifacts too big for JSON
      can be stored in fields added on `forecast`. With `demand_holdout` in the context, the
      state is only used to measure the predictions.
    * `_<algorithm>_explain(forecast, state, date)`: return the daily quantity expected in the
      period of `date`, split by reason: `{reason: quantity}`. The sum is the prediction, and the
      reasons are stored with it. Their labels are in `demand.forecast._get_reasons`.
    * or `_<algorithm>_predict(forecast, state, periods)`, for the models that cannot tell why:
      return the quantity expected in each of `periods`, a list of period starts.
    * `_<algorithm>_fitted(forecast, state, series)`, optional: what was expected for the past
      periods, when it is not simply the prediction for their dates.
    * `_<algorithm>_min_periods(grain)`, optional: the history needed to train.
    * `_<algorithm>_describe(forecast, state)`, optional: return sentences telling what was learnt.
    * `_<algorithm>_settings()`, optional: return the settings used, in words.
    * `_<algorithm>_stock_levels(orderpoint, profile)`, optional: return the stock levels
      directly, for policies that decide on quantities rather than predict a demand. See
      `stock.warehouse.orderpoint._get_stock_levels` for the expected values. The optional key
      `note` is added to the explanation.
    * `_<algorithm>_is_trained_for(orderpoint, forecast)`, optional: whether the training still
      suits the settings of the reordering rule.

    The settings of the new algorithm must be added to `_get_training_settings`, so that
    changing them makes the trained models outdated.
    """
    _name = 'demand.forecast.model'
    _description = 'Demand Forecasting Model'
    _order = 'sequence, id'

    name = fields.Char(required=True, translate=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    algorithm = fields.Selection([
        ('linear_regression', 'Linear Regression'),
        ('exponential_smoothing', 'Exponential Smoothing'),
        ('intermittent_demand', 'Intermittent Demand'),
        ('rl_bandit', 'Strategy Mix (Bandit)'),
        ('rl_policy_gradient', 'Trial-and-Error Forecast (Policy Gradient)'),
        ('rl_q_learning', 'Learnt Min/Max (Q-Learning)'),
    ], required=True, default='linear_regression')
    training_months = fields.Integer(
        'Training History', default=36, required=True,
        help="How many months of confirmed sales the model learns from.")
    use_trend = fields.Boolean(
        'Trend', default=True, help="Learn how the sales grow or decline.")
    use_seasonality = fields.Boolean(
        'Seasonality', default=True,
        help="Learn the yearly cycle, once enough sales are available, and the weekday "
             "pattern when planning daily.")
    has_pattern_settings = fields.Boolean(compute='_compute_has_pattern_settings')
    retrain_frequency = fields.Selection([
        ('never', 'Only when I click Train Again'),
        ('run', 'Before every scheduled prediction'),
        ('week', 'Every week'),
        ('month', 'Every month'),
        ('quarter', 'Every quarter'),
    ], 'Train Again', default='month', required=True,
        help="How often the trained models learn the latest sales by themselves, just before a "
             "scheduled prediction. A model is never trained automatically on a product for "
             "which you have not trained it yourself first.")
    note = fields.Text('Notes')

    # Stored, for the tools that read the database to explain the results.
    category = fields.Selection(
        CATEGORIES, 'Family', compute='_compute_guide', store=True, readonly=False)
    description = fields.Text(
        compute='_compute_guide', store=True, readonly=False, help="What the model is, in a few words.")
    how_it_works = fields.Text(compute='_compute_guide', store=True, readonly=False)
    when_to_use = fields.Text(compute='_compute_guide', store=True, readonly=False)
    limitations = fields.Text(compute='_compute_guide', store=True, readonly=False)
    reading_guide = fields.Text(
        'Reading the Results', compute='_compute_guide', store=True, readonly=False,
        help="Meaning of the parameters and of the metrics stored on the trained models.")

    training_ids = fields.One2many('demand.forecast.training', 'model_id', 'Trainings', readonly=True)
    forecast_count = fields.Integer('Trained Models', compute='_compute_forecast_stats')
    outdated_count = fields.Integer('To Retrain', compute='_compute_forecast_stats')
    good_count = fields.Integer('Good', compute='_compute_forecast_stats')
    weak_count = fields.Integer('Weak', compute='_compute_forecast_stats')
    average_count = fields.Integer('Not Enough Sales', compute='_compute_forecast_stats')
    accuracy = fields.Float('Average Accuracy', compute='_compute_forecast_stats')
    gain = fields.Float('Average Gain', compute='_compute_forecast_stats')

    _training_months_positive = models.Constraint(
        'CHECK (training_months > 0)', 'The training history must be at least one month.')

    @api.model
    def _get_guides(self):
        return GUIDES

    @api.depends('algorithm')
    def _compute_guide(self):
        guides = self._get_guides()
        for model in self:
            guide = guides.get(model.algorithm, {'category': 'other'})
            for name in GUIDE_FIELDS:
                model[name] = guide.get(name, False)
            if model.reading_guide:
                model.reading_guide += '\n\n' + METRICS_GUIDE

    @api.depends('algorithm')
    def _compute_has_pattern_settings(self):
        for model in self:
            model.has_pattern_settings = model.algorithm in (
                'linear_regression', 'exponential_smoothing', 'rl_policy_gradient', 'rl_q_learning')

    def _compute_forecast_stats(self):
        Forecast = self.env['demand.forecast']
        counts = {
            (model.id, state): count
            for model, state, count in Forecast._read_group(
                [('model_id', 'in', self.ids), ('state', '!=', 'draft')], ['model_id', 'state'], ['__count'])
        }
        metrics = {
            model.id: values
            for model, *values in Forecast._read_group(
                [('model_id', 'in', self.ids), ('validation_count', '>', 0)],
                ['model_id'], ['accuracy:avg', 'gain:avg'])
        }
        for model in self:
            for state in ('outdated', 'good', 'weak', 'average'):
                model[f'{state}_count'] = counts.get((model.id, state), 0)
            model.forecast_count = sum(
                count for (model_id, _state), count in counts.items() if model_id == model.id)
            model.accuracy, model.gain = metrics.get(model.id, (0.0, 0.0))

    def write(self, vals):
        changed = self.filtered(lambda m: 'algorithm' in vals and m.algorithm != vals['algorithm'])
        res = super().write(vals)
        if set(self._get_training_settings()) & vals.keys():
            # Trained again by the next scheduled run, or on demand.
            forecasts = self.env['demand.forecast'].search([
                ('model_id', 'in', self.ids), ('state', '!=', 'draft'),
            ])
            forecasts.write({'state': 'outdated'})
            # What another algorithm learnt cannot be used, even in the meantime.
            replaced = forecasts.filtered(lambda f: f.model_id in changed)
            replaced.write({'state': 'draft', 'parameters': False, 'is_fallback': False})
            replaced._refresh_rules()
        return res

    def action_view_forecasts(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id('stock_demand_forecast.action_demand_forecast')
        action['domain'] = [('model_id', '=', self.id)]
        action['context'] = {'default_model_id': self.id}
        return action

    def action_train_products(self):
        self.ensure_one()
        action = self.env['ir.actions.actions']._for_xml_id('stock_demand_forecast.action_demand_forecast_train')
        action['context'] = {'default_model_id': self.id}
        return action

    def action_retrain(self):
        return self.env['demand.forecast'].search([
            ('model_id', 'in', self.ids), ('state', '!=', 'draft'),
        ]).action_train()

    # === Settings === #

    @api.model
    def _get_training_settings(self):
        """Names of the fields that change the outcome of a training."""
        return ['algorithm', 'training_months', 'use_trend', 'use_seasonality']

    def _get_settings_description(self):
        self.ensure_one()
        hook = self._get_hook('settings')
        return ', '.join([_("%s months", self.training_months), *(hook() if hook else [])])

    def _get_retraining_limit(self):
        """Return the date before which the trainings are to be renewed, False for never."""
        self.ensure_one()
        if self.retrain_frequency not in RETRAIN_DAYS:
            return False
        return fields.Datetime.now() - relativedelta(hours=RETRAIN_DAYS[self.retrain_frequency] * 24)

    # === Algorithm dispatch === #

    def _get_hook(self, name):
        self.ensure_one()
        return getattr(self, f'_{self.algorithm}_{name}', None)

    def _fit(self, forecast, series):
        hook = self._get_hook('fit')
        if not hook:
            raise UserError(_("The algorithm of “%s” is not installed.", self.name))
        return hook(forecast, series)

    def _predict(self, forecast, state, periods):
        hook = self._get_hook('predict')
        quantities = hook(forecast, state, periods) if hook else [
            sum(self._explain(forecast, state, date).values()) * period_days(date, forecast.grain)
            for date in periods
        ]
        return [max(quantity, 0.0) for quantity in quantities]

    def _explain(self, forecast, state, date):
        hook = self._get_hook('explain')
        return hook(forecast, state, date) if hook else {}

    def _fitted(self, forecast, state, series):
        hook = self._get_hook('fitted')
        if not hook:
            return self._predict(forecast, state, [date for date, _quantity in series])
        return [max(quantity, 0.0) for quantity in hook(forecast, state, series)]

    def _get_min_periods(self, grain):
        hook = self._get_hook('min_periods')
        return hook(grain) if hook else {'day': 28, 'week': 8, 'month': 6}[grain]

    def _is_trained_for(self, orderpoint, forecast):
        hook = self._get_hook('is_trained_for')
        return not hook or forecast.is_fallback or hook(orderpoint, forecast)

    def _get_pattern_settings(self):
        return [
            _("trend") if self.use_trend else _("no trend"),
            _("seasonality") if self.use_seasonality else _("no seasonality"),
        ]

    def _describe_week(self, forecast, effects):
        """`effects`: units a day added by each weekday, from Monday to Sunday."""
        # 2024-01-01 was a Monday.
        names = [date(2024, 1, day + 1).strftime('%A') for day in range(7)]
        best, worst = max(range(7), key=effects.__getitem__), min(range(7), key=effects.__getitem__)
        return _(
            "Week: %(best)s sells the most and %(worst)s the least, %(gap).2f %(uom)s apart.",
            best=names[best], worst=names[worst], gap=effects[best] - effects[worst],
            uom=forecast.uom_id.name)

    # === Linear regression === #

    def _linear_regression_fit(self, forecast, series):
        return linear_regression.fit(
            series, forecast.grain, trend=self.use_trend, seasonality=self.use_seasonality)

    def _linear_regression_settings(self):
        return self._get_pattern_settings()

    def _linear_regression_explain(self, forecast, state, date):
        return linear_regression.explain(state, date, forecast.grain)

    def _linear_regression_describe(self, forecast, state):
        learnt = dict(zip(state['columns'], state['coefficients']))
        uom = forecast.uom_id.name
        sentences = []
        if 'trend' in learnt:
            sentences.append(_(
                "Trend: %(change)+.2f %(uom)s a day every year.", change=learnt['trend'], uom=uom))
        if 'year_sin' in learnt:
            peak, swing = linear_regression.yearly_peak(state)
            sentences.append(_(
                "Yearly cycle: ±%(swing).2f %(uom)s a day, the highest around %(month)s.",
                swing=swing, uom=uom, month=peak.strftime('%B')))
        else:
            sentences.append(_("No yearly cycle: it needs 18 months of sales, and the Seasonality setting."))
        if 'weekday_1' in learnt:
            sentences.append(self._describe_week(
                forecast, [0.0] + [learnt[f'weekday_{day}'] for day in range(1, 7)]))
        return sentences

    # === Exponential smoothing === #

    def _exponential_smoothing_fit(self, forecast, series):
        return exponential_smoothing.fit(
            series, forecast.grain, trend=self.use_trend, seasonality=self.use_seasonality)

    def _exponential_smoothing_settings(self):
        return self._get_pattern_settings()

    def _exponential_smoothing_fitted(self, forecast, state, series):
        return exponential_smoothing.fitted(state, series, forecast.grain)

    def _exponential_smoothing_explain(self, forecast, state, date):
        return exponential_smoothing.explain(state, date, forecast.grain)

    def _exponential_smoothing_describe(self, forecast, state):
        uom = forecast.uom_id.name
        sentences = [_(
            "Level: %(level).2f %(uom)s a day at the end of the history. Each period moves it by "
            "%(speed)d%% of the surprise.", level=state['level'], uom=uom, speed=round(state['alpha'] * 100))]
        if state['beta']:
            sentences.append(_(
                "Trend: %(trend)+.2f %(uom)s a day at the next period, fading afterwards.",
                trend=state['trend'] * state['damping'], uom=uom))
        else:
            sentences.append(_("No trend worth following was found."))
        if not state['season_length']:
            sentences.append(_("No season: it needs two complete cycles, and the Seasonality setting."))
        elif forecast.grain == 'day':
            # The season starts on the weekday of the first sale.
            first = date.fromisoformat(state['last_period']).toordinal() - state['period_count'] + 1
            monday = -date.fromordinal(first).weekday()
            sentences.append(self._describe_week(
                forecast, [state['seasonal'][(monday + day) % 7] for day in range(7)]))
        else:
            sentences.append(_(
                "Yearly cycle: from %(low)+.2f to %(high)+.2f %(uom)s a day around the level.",
                low=min(state['seasonal']), high=max(state['seasonal']), uom=uom))
        return sentences

    # === Intermittent demand === #

    def _intermittent_demand_fit(self, forecast, series):
        return intermittent_demand.fit(series, forecast.grain)

    def _intermittent_demand_fitted(self, forecast, state, series):
        return intermittent_demand.fitted(state, series, forecast.grain)

    def _intermittent_demand_explain(self, forecast, state, date):
        return intermittent_demand.explain(state, date, forecast.grain)

    def _intermittent_demand_describe(self, forecast, state):
        days = {'day': 1, 'week': 7, 'month': 30.4}[forecast.grain]
        return [
            _("Frequency: %(busy)s of the %(count)s periods had sales. The chance for a period to "
              "have some is now %(chance)d%%.",
              busy=state['busy_periods'], count=state['period_count'],
              chance=round(state['sale_chance'] * 100)),
            _("Size: about %(size).1f %(uom)s are sold in a period with sales.",
              size=state['sale_size_per_day'] * days, uom=forecast.uom_id.name),
        ]

    # === Reinforcement learning: strategy bandit === #

    def _rl_bandit_fit(self, forecast, series):
        return rl_bandit.fit(series, forecast.grain, seed=forecast.product_id.id)

    def _rl_bandit_min_periods(self, grain):
        return {'day': 56, 'week': 16, 'month': 9}[grain]

    def _rl_bandit_fitted(self, forecast, state, series):
        return rl_bandit.fitted(state, series, forecast.grain)

    def _rl_bandit_explain(self, forecast, state, date):
        return rl_bandit.explain(state, date, forecast.grain)

    def _rl_bandit_describe(self, forecast, state):
        reasons = forecast._get_reasons()
        sentences = [_(
            "The model replayed %(decisions)s past decisions %(passes)s times.",
            decisions=state['decisions'], passes=state['passes'])]
        for name, weight in sorted(state['weights'].items(), key=lambda item: -item[1]):
            label = reasons[name]
            sentences.append(_(
                "%(strategy)s: trusted at %(weight)d%%, missed by %(error)d%% on average.",
                strategy=label[:1].upper() + label[1:], weight=round(weight * 100),
                error=round(state['average_error'][name] * 100)))
        if 'weekday_factors' in state:
            sentences.append(self._describe_week(
                forecast, [factor * state['rates']['recent'] for factor in state['weekday_factors']]))
        return sentences

    # === Reinforcement learning: policy gradient === #

    def _rl_policy_gradient_fit(self, forecast, series):
        return rl_policy_gradient.fit(
            series, forecast.grain, trend=self.use_trend, seasonality=self.use_seasonality,
            seed=forecast.product_id.id)

    def _rl_policy_gradient_min_periods(self, grain):
        return self._rl_bandit_min_periods(grain)

    def _rl_policy_gradient_settings(self):
        return self._get_pattern_settings()

    def _rl_policy_gradient_fitted(self, forecast, state, series):
        return rl_policy_gradient.fitted(state, series, forecast.grain)

    def _rl_policy_gradient_explain(self, forecast, state, date):
        return rl_policy_gradient.explain(state, date, forecast.grain)

    def _rl_policy_gradient_describe(self, forecast, state):
        policy = dict(zip(state['columns'], state['policy']))
        uom = forecast.uom_id.name
        sentences = [
            _("The model made %(attempts)s attempts. Its base answer is %(base).2f %(uom)s a day.",
              attempts=f"{state['attempts']:,}", base=policy['base'] * state['scale'], uom=uom),
            _("Recent sales 10%% above the average change its answer by %(recent)+.1f%%, and sales "
              "of the past year 10%% above by %(long)+.1f%%.",
              recent=policy['recent'] * 10, long=policy['long'] * 10),
        ]
        if 'year_sin' in policy:
            peak, swing = linear_regression.yearly_peak({
                'columns': state['columns'], 'coefficients': state['policy']})
            sentences.append(_(
                "Yearly cycle: ±%(swing).2f %(uom)s a day, the highest around %(month)s.",
                swing=swing * state['scale'], uom=uom, month=peak.strftime('%B')))
        if 'weekday_0' in policy:
            sentences.append(self._describe_week(
                forecast, [policy[f'weekday_{day}'] * state['scale'] for day in range(7)]))
        return sentences

    # === Reinforcement learning: stock policy === #

    def _rl_q_learning_fit(self, forecast, series):
        demand = self._linear_regression_fit(forecast, series)
        if self.env.context.get('demand_holdout'):
            return {'demand': demand}
        days = forecast.product_id._get_sales_series(
            forecast.warehouse_id, 'day', min(self.training_months, 24))[forecast.product_id]
        sold = sum(quantity for _day, quantity in days)
        if len(days) < 14 or not sold:
            return {'demand': demand}
        # Keeps the days for which nearly nothing was expected from weighing too much.
        floor = 0.2 * sold / len(days)
        ratios = [
            quantity / max(sum(linear_regression.explain(demand, day, 'day').values()), floor)
            for day, quantity in days
        ]
        context = forecast._get_policy_context()
        levels = context['protection_days'], context['cycle_days'], context['service_level']
        policy = rl_q_learning.fit(ratios, *levels, seed=forecast.product_id.id)
        curve = policy.pop('learning_curve')
        last_year = ratios[-365:]
        policy['replay'] = {
            'days': len(last_year),
            'policy': rl_q_learning.replay(last_year, levels[0], policy['min_days'], policy['max_days']),
            'formula': rl_q_learning.replay(
                last_year, levels[0], *rl_q_learning.formula_levels(ratios, *levels)),
        }
        # What was asked for, even if there are too few sales to simulate such a long lead time.
        policy['protection_days'] = levels[0]
        return {'demand': demand, 'policy': policy, 'learning_curve': curve}

    def _rl_q_learning_settings(self):
        return self._get_pattern_settings()

    def _rl_q_learning_explain(self, forecast, state, date):
        return linear_regression.explain(state['demand'], date, forecast.grain)

    def _rl_q_learning_describe(self, forecast, state):
        sentences = self._linear_regression_describe(forecast, state['demand'])
        policy = state.get('policy')
        if not policy:
            return [*sentences, _(
                "There are not enough days of sales to learn a stock policy: the usual formula is used.")]
        return [
            *sentences,
            _("Policy: order when less than %(low).1f days of demand are in stock or on order, up "
              "to %(high).1f days. Learnt from %(decisions)s simulated decisions, for orders "
              "received after %(lead)s day(s), placed about every %(cycle)s day(s), with a service "
              "level of %(service).1f%%.",
              low=policy['min_days'], high=policy['max_days'], decisions=f"{policy['decisions']:,}",
              lead=policy['protection_days'], cycle=policy['cycle_days'],
              service=policy['service_level'] * 100),
            self._describe_replay(policy['replay']),
        ]

    def _describe_replay(self, replay):
        learnt, formula = replay['policy'], replay['formula']
        return _(
            "Replayed on the last %(days)s days of sales: %(served).1f%% of the demand served with "
            "%(stock).1f days of stock on average, against %(formula_served).1f%% with "
            "%(formula_stock).1f days using the usual formula.",
            days=replay['days'], served=learnt['served'] * 100, stock=learnt['average_stock_days'],
            formula_served=formula['served'] * 100, formula_stock=formula['average_stock_days'])

    def _rl_q_learning_is_trained_for(self, orderpoint, forecast):
        policy = (forecast.parameters or {}).get('policy')
        if not policy or not orderpoint._can_use_policy(forecast):
            return True
        return all(policy[name] == value for name, value in orderpoint._get_policy_context().items())

    def _rl_q_learning_stock_levels(self, orderpoint, profile):
        levels = orderpoint._get_stock_levels(profile)
        forecast = profile['forecasts']
        policy = len(forecast) == 1 and not forecast.is_fallback and forecast.parameters.get('policy')
        if policy and orderpoint._uses_costs():
            return {**levels, 'note': _(
                "This model normally sets the Min and the Max by itself, with the promised delay and without your "
                "costs. As your costs and the real delays are used, only its prediction of the demand is.")}
        if not policy or not orderpoint._can_use_policy(forecast):
            return {**levels, 'note': _(
                "The model has no Min/Max of its own for this product, as it learns from the product's "
                "own sales: the usual formula was applied to its demand prediction.")}
        served = {name: policy['replay'][name]['served'] for name in ('policy', 'formula')}
        if served['policy'] < served['formula'] - 0.05:
            # With rare sales, keeping nothing is enough to be short on few days only.
            return {**levels, 'note': _(
                "The usual formula was used instead of the learnt Min and Max, which would have served "
                "much less of the demand.") + ' ' + self._describe_replay(policy['replay'])}
        rate = levels['daily_demand']
        min_qty = orderpoint._round_up(policy['min_days'] * rate)
        max_qty = max(orderpoint._round_up(policy['max_days'] * rate), min_qty)
        return {
            **levels,
            'safety_stock_qty': max(min_qty - levels['lead_demand_qty'], 0.0),
            'cycle_demand_qty': max_qty - min_qty,
            'product_min_qty': min_qty,
            'product_max_qty': max_qty,
            'note': _(
                "The model learnt the Min and the Max by itself: %(low).1f and "
                "%(high).1f days of an expected demand of %(rate).2f a day.",
                low=policy['min_days'], high=policy['max_days'], rate=rate,
            ) + ' ' + self._describe_replay(policy['replay']),
        }
