"""Choosing what decides for a product, a forecasting model or an agent, and running only what is needed."""
from statistics import fmean

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..tools.periods import period_start
from .replenishment_job import BUSY
from .stock_orderpoint import COMPUTED_MODES

# Of the states of several trainings, the one to show.
STATES = ['outdated', 'average', 'weak', 'good']


class StockWarehouseOrderpoint(models.Model):
    _inherit = 'stock.warehouse.orderpoint'

    planning_agent_block = fields.Char(compute='_compute_planning_agent_block')
    planning_training_agent_id = fields.Many2one(
        'replenishment.agent', 'Agent in Training', compute='_compute_planning_training')
    planning_training_state = fields.Selection(
        [('busy', 'Training'), ('failed', 'Failed')], compute='_compute_planning_training')

    @api.depends('product_id', 'warehouse_id')
    def _compute_planning_agent_block(self):
        for rule in self:
            rule.planning_agent_block = rule.product_id and rule.product_id._get_agent_block()

    @api.depends('planning_mode', 'planning_agent_id', 'product_id', 'warehouse_id')
    def _compute_planning_training(self):
        """The agent asked for from this rule; or the last one, when it failed and none is used."""
        Agent = self.env['replenishment.agent']
        for rule in self:
            agent = rule._origin and Agent.search(
                [('assign_rule_id', '=', rule._origin.id), ('state', 'in', BUSY)], limit=1)
            state = 'busy' if agent else False
            if not agent and rule.planning_mode == 'agent' and not rule.planning_agent_id:
                agent = Agent.search([
                    ('product_id', 'in', rule.product_id.ids), ('warehouse_id', 'in', rule.warehouse_id.ids),
                ], order='id desc', limit=1).filtered(lambda a: a.state == 'failed')
                state = 'failed' if agent else False
            rule.planning_training_agent_id = agent
            rule.planning_training_state = state

    # === Only what is needed === #

    def _is_training_needed(self, forecast):
        """Never trained, trained with other settings, or due according to the model."""
        self.ensure_one()
        return forecast.state in ('draft', 'outdated') or forecast._is_retraining_due() \
            or not forecast.model_id._is_trained_for(self, forecast)

    def _is_compute_needed(self):
        """Whether something changed since the quantities were computed: the settings, the models,
        or the sales, once another period is complete."""
        self.ensure_one()
        if self.planning_status != 'ready' or not self.planning_updated_on:
            return True
        company, grain = self.company_id, self._get_planning_grain()
        done = period_start(company._get_planning_date(self.planning_updated_on), grain)
        return done < period_start(company._get_planning_today(), grain) or any(
            forecast.trained_on and forecast.trained_on > self.planning_updated_on
            for forecast in self.demand_forecast_ids)

    def action_update_planning(self):
        """Train and compute only what is not up to date, among the rules or among all of them."""
        rules = (self or self.search([('company_id', '=', self.env.company.id)])).filtered(
            lambda rule: rule.planning_mode in COMPUTED_MODES)
        if not rules:
            raise UserError(_(
                "There is nothing to update: choose the Sales History or the Demand Forecast method first."))
        to_train = self.env['demand.forecast']
        to_compute = self.browse()
        for rule in rules:
            needed = self.env['demand.forecast']
            if rule.planning_mode == 'forecast':
                needed = rule._find_forecasts(create=True).filtered(rule._is_training_needed)
            to_train |= needed
            if needed or rule._is_compute_needed():
                to_compute |= rule
        if not to_compute:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'type': 'success',
                    'message': _("Everything is already up to date: there was nothing to train nor to compute."),
                },
            }
        action = to_train._get_training_action(_("Update"), [
            *(forecast._get_training_step() for forecast in to_train),
            *(rule._get_compute_step() for rule in to_compute),
        ])
        action['params']['skipped'] = len(rules - to_compute)
        return action

    # === Choosing a forecasting model === #

    def _get_model_results(self):
        """What each forecasting model is worth for this rule, in the order of the models. A
        component has one training for each product it is used in."""
        self.ensure_one()
        sources = self.env['product.product'].union(self._get_sold_sources())
        Forecast = self.env['demand.forecast']
        results = []
        for model in self.env['demand.forecast.model'].search([]):
            trained = Forecast._find(sources, self.warehouse_id, model, self._get_planning_grain()).filtered(
                lambda f: f.state != 'draft' and f.model_id._is_trained_for(self, f))
            is_trained = bool(sources) and len(trained) == len(sources)
            tested = trained.filtered('validation_count')
            states = set(trained.mapped('state'))
            results.append({
                'model': model,
                'is_trained': is_trained,
                'state': is_trained and next((state for state in STATES if state in states), False),
                'is_tested': is_trained and len(tested) == len(sources),
                'accuracy': fmean(tested.mapped('accuracy')) if tested else 0.0,
                'gain': fmean(tested.mapped('gain')) if tested else 0.0,
                'trained_on': min(trained.mapped('trained_on')) if is_trained else False,
            })
        return results

    def _get_best_model(self, results=None):
        """The most accurate of the trained models; the first one, the simplest, when they are within
        a point. The models that choose the Min and the Max by themselves are left out: their
        accuracy does not tell what their levels are worth."""
        tested = [
            result for result in (self._get_model_results() if results is None else results)
            if result['is_tested'] and result['state'] != 'outdated' and not result['model']._get_hook('stock_levels')
        ]
        return max(tested, key=lambda result: round(result['accuracy'], 2))['model'] if tested \
            else self.env['demand.forecast.model']

    def _get_starting_model(self):
        """The model to propose with the Demand Forecast method: one that is trained already, if any."""
        results = self._get_model_results()
        if any(result['is_trained'] for result in results if result['model'] == self.planning_model_id):
            return self.planning_model_id
        return self._get_best_model(results) or self.planning_model_id

    @api.onchange('planning_mode')
    def _onchange_planning_mode(self):
        res = super()._onchange_planning_mode()
        if self.planning_mode == 'forecast' and self.product_id and self.warehouse_id:
            self.planning_model_id = self._get_starting_model()
        return res

    def action_choose_model(self):
        """Compare the models on this product, to use one of them."""
        self.ensure_one()
        if not self._get_sold_sources():
            raise UserError(_("%s has no complete period of sales to learn from yet.", self.product_id.display_name))
        results = self._get_model_results()
        best = self._get_best_model(results)
        wizard = self.env['demand.forecast.choose'].create({
            'orderpoint_id': self.id,
            'line_ids': [fields.Command.create({
                'model_id': result['model'].id,
                **{name: result[name] for name in (
                    'is_trained', 'is_tested', 'state', 'accuracy', 'gain', 'trained_on')},
                'is_best': result['model'] == best,
                'is_current': self.planning_mode == 'forecast' and result['model'] == self.planning_model_id,
            }) for result in results],
        })
        return {
            'type': 'ir.actions.act_window',
            'name': _("Forecasting Model of %s", self.product_id.display_name),
            'res_model': wizard._name,
            'res_id': wizard.id,
            'views': [(False, 'form')],
            'target': 'new',
        }

    def _use_model(self, model):
        """Use a model, trained first if it has to be, and compute the quantities."""
        self.ensure_one()
        self.write({'planning_mode': 'forecast', 'planning_model_id': model.id})
        forecasts = self._find_forecasts(create=True).filtered(self._is_training_needed)
        return forecasts._get_training_action(model.name, [
            *(forecast._get_training_step() for forecast in forecasts), self._get_compute_step()])

    def _train_and_use_best(self):
        """Train the models that are not up to date, then keep the best."""
        self.ensure_one()
        products = self.env['product.product'].union(self._get_sold_sources())
        Forecast = forecasts = self.env['demand.forecast']
        for model in self.env['demand.forecast.model'].search([]):
            forecasts |= Forecast._find(
                products, self.warehouse_id, model, self._get_planning_grain(), create=True,
            ).filtered(self._is_training_needed)
        return Forecast._get_training_action(_("Compare the Models"), [
            *(forecast._get_training_step() for forecast in forecasts),
            {**self._get_compute_step(), 'kind': 'choose', 'method': 'run_best_model', 'subtitle': _("Best model")},
        ])

    def run_best_model(self):
        """Last step of the comparison: use the best model, and compute the quantities."""
        self.ensure_one()
        results = self._get_model_results()
        best = self._get_best_model(results)
        if best:
            self.write({'planning_mode': 'forecast', 'planning_model_id': best.id})
        result = self.run_planning()
        if best:
            accuracy = next(values['accuracy'] for values in results if values['model'] == best)
            choice = _("%(model)s is used: %(accuracy)s%% accurate", model=best.name, accuracy=round(accuracy * 100))
        else:
            choice = _("Not enough sales to compare the models: %s is kept", self.planning_model_id.name)
        return {**result, 'summary': f"{choice} · {result['summary']}"}

    # === Choosing an agent === #

    def action_new_agent(self):
        self.ensure_one()
        if block := self.planning_agent_block:
            raise UserError(block)
        return {
            'type': 'ir.actions.act_window',
            'name': _("Train an Agent for %s", self.product_id.display_name),
            'res_model': 'replenishment.agent.new',
            'views': [(False, 'form')],
            'target': 'new',
            'context': {'default_orderpoint_id': self.id},
        }

    def action_view_training(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'replenishment.agent',
            'res_id': self.planning_training_agent_id.id,
            'views': [(False, 'form')],
        }


class ReplenishmentAgent(models.Model):
    _inherit = 'replenishment.agent'

    assign_rule_id = fields.Many2one(
        'stock.warehouse.orderpoint', 'Will Be Used By', ondelete='set null', copy=False, readonly=True,
        index='btree_not_null', help="The reordering rule that will use this agent once it is trained.")

    def _save_result(self, directory, result):
        super()._save_result(directory, result)
        self._assign()

    def _fail(self, message):
        super()._fail(message)
        self._assign()

    def action_stop(self):
        res = super().action_stop()
        for agent in self.sudo():
            agent._assign()
        return res

    def _assign(self):
        """Once every agent asked for by a rule is done, use the one with the lowest cost."""
        self.ensure_one()
        rule = self.assign_rule_id
        if not rule:
            return
        agents = self.search([('assign_rule_id', '=', rule.id)])
        if any(agent.state in BUSY for agent in agents):
            return
        trained = agents.filtered(
            lambda a: a.state == 'trained' and a.product_id == rule.product_id and a.warehouse_id == rule.warehouse_id)
        agents.assign_rule_id = False
        if trained and rule.planning_mode == 'agent':
            rule.planning_agent_id = trained.sorted(lambda a: (a.cost, a.id))[0]


class ProductProduct(models.Model):
    _inherit = 'product.product'

    planning_agent_block = fields.Char(compute='_compute_planning_agent_block')
    planning_training_state = fields.Selection(
        [('busy', 'Training'), ('failed', 'Failed')], compute='_compute_planning_training_state')

    @api.depends_context('company')
    def _compute_planning_agent_block(self):
        for product in self:
            product.planning_agent_block = product._origin._get_agent_block()

    @api.depends_context('company')
    def _compute_planning_training_state(self):
        for product in self:
            product.planning_training_state = product.planning_rule_id.planning_training_state

    def _get_agent_block(self):
        """Why no agent can be trained for this product, False when one can."""
        if not self or self.type != 'consu':
            return False
        if not self.is_storable:
            return _("The inventory of this product is not tracked: an agent could not see its stock. "
                     "Choose another method.")
        vendor = self.with_company(self.env.company)._get_vendor_data(
            self.env.company, self._get_planning_rules()[:1])[0]
        if vendor:
            return self.env['replenishment.agent']._get_library_error()
        if self.sudo().bom_ids:
            return _("This product is manufactured, and an agent only decides what to buy: nothing will be "
                     "ordered with this method. Choose Sales History or Demand Forecast here, and use agents "
                     "for its components.")
        return _("This product has no vendor, and an agent learns from the delays of one: nothing will be "
                 "ordered with this method. Add a vendor in the Purchase tab, or choose another method.")

    @api.onchange('planning_mode')
    def _onchange_planning_mode(self):
        res = super()._onchange_planning_mode()
        if self.planning_mode == 'forecast' and self._origin:
            Rule = self.env['stock.warehouse.orderpoint']
            rule = self._origin._get_planning_rules()[:1]
            warehouse = rule.warehouse_id or self.env['stock.warehouse'].search(
                [('company_id', '=', self.env.company.id)], limit=1)
            virtual = Rule._get_virtual(self._origin, warehouse, rule, 'forecast')
            virtual.update({
                'planning_frequency': self.planning_frequency,
                'planning_policy': self.planning_policy,
                'planning_model_id': self.planning_model_id,
            })
            self.planning_model_id = virtual._get_starting_model()
        return res

    # === Actions === #

    def _get_first_rule(self):
        self.ensure_one()
        if not self.planning_rule_id:
            raise UserError(_("Choose a method for this product first."))
        return self.planning_rule_id

    def action_update_planning(self):
        """Train and compute what is not up to date, among all the products without a selection."""
        return self._get_rules_to_run().action_update_planning()

    def action_choose_model(self):
        return self._get_first_rule().action_choose_model()

    def action_new_agent(self):
        return self._get_first_rule().action_new_agent()

    def action_view_training(self):
        return self._get_first_rule().action_view_training()
