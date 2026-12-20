import importlib.util
import json
import logging
import subprocess
import tempfile
from datetime import date, timedelta
from pathlib import Path

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.binary import BinaryBytes

from ..tools import replenishment_dataset as datasets
from .replenishment_job import ADDON_PATH, BUSY

_logger = logging.getLogger(__name__)

LIBRARIES = ['numpy', 'gymnasium', 'torch', 'stable_baselines3']
DECISION_TIMEOUT = 90  # seconds, under the limit of the web requests
ALGORITHMS = [
    ('ppo', 'PPO'),
    ('dqn', 'DQN'),
]
# Chosen on the validation period of three components: see docs/PROGRESS.md.
DEFAULT_SETTINGS = {
    'ppo': {
        'total_steps': 200_000, 'learning_rate': 1e-3, 'final_rate': 0.1, 'gamma': 0.99,
        'gae_lambda': 0.95, 'ent_coef': 0.002, 'n_steps': 270, 'batch_size': 540, 'n_epochs': 8,
        'env_count': 16, 'net_arch': [64, 64], 'order_rate': 2.0, 'usual_reward': 0.005,
        'episode_days': 180, 'evaluations': 15, 'evaluation_runs': 30,
    },
    'dqn': {
        'total_steps': 120_000, 'learning_rate': 5e-4, 'final_rate': 0.1, 'gamma': 0.99,
        'n_steps': 5, 'buffer_size': 120_000, 'learning_starts': 4000, 'batch_size': 128,
        'train_freq': 4, 'gradient_steps': 2, 'target_update_interval': 1000,
        'exploration_fraction': 0.4, 'exploration_final_eps': 0.05,
        'env_count': 4, 'net_arch': [64, 64], 'order_rate': 2.0, 'usual_reward': 0.01,
        'episode_days': 180, 'evaluations': 15, 'evaluation_runs': 30,
    },
}
# field: name of the setting
EDITABLE_SETTINGS = {'total_steps': 'total_steps', 'learning_rate': 'learning_rate', 'discount': 'gamma'}
TRAINING_INPUTS = {'product_id', 'warehouse_id', 'algorithm', 'seed', *EDITABLE_SETTINGS}
# What the user chooses. Everything else is only written by the trainings.
EDITABLE_FIELDS = {'active', 'note', 'assign_rule_id', *TRAINING_INPUTS}


class ReplenishmentAgent(models.Model):
    """A deep reinforcement learning agent that decides every day how much to order of a product.

    The training runs in a process of its own: see `replenishment.job`.
    """
    _name = 'replenishment.agent'
    _inherit = ['replenishment.job']
    _description = 'Replenishment Agent'
    _order = 'product_id, algorithm, id desc'

    active = fields.Boolean(default=True)
    product_id = fields.Many2one(
        'product.product', required=True, index=True, ondelete='cascade',
        domain="[('is_storable', '=', True), ('seller_ids', '!=', False)]")
    warehouse_id = fields.Many2one(
        'stock.warehouse', required=True, ondelete='cascade',
        default=lambda self: self.env['stock.warehouse'].search(
            [('company_id', '=', self.env.company.id)], limit=1))
    company_id = fields.Many2one(related='warehouse_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    uom_id = fields.Many2one(related='product_id.uom_id')
    algorithm = fields.Selection(
        ALGORITHMS, required=True, default='ppo',
        help="PPO improves its policy directly, from many simulations played side by side.\n"
             "DQN learns what each order is worth, from a memory of past decisions.")
    total_steps = fields.Integer(
        'Simulated Days', compute='_compute_total_steps', store=True, precompute=True, readonly=False, required=True,
        help="Number of days played in the simulator during the training.")
    learning_rate = fields.Float(
        compute='_compute_learning_rate', store=True, precompute=True, readonly=False, required=True, digits=(16, 6))
    discount = fields.Float(
        compute='_compute_discount', store=True, precompute=True, readonly=False, required=True, digits=(16, 4),
        help="Weight of the cost of a day relative to the day before. At 0.99, what happens in 100 "
             "days still counts for a third.")
    seed = fields.Integer(
        default=0, help="The same seed, data and settings give the same agent.")
    note = fields.Text('Notes')

    state = fields.Selection([
        ('draft', 'Not Trained'),
        ('queued', 'Waiting'),
        ('running', 'Training'),
        ('trained', 'Trained'),
        ('failed', 'Failed'),
    ], default='draft', required=True, readonly=True, copy=False, index=True)
    started_on = fields.Datetime('Training Started On')
    trained_on = fields.Datetime(readonly=True, copy=False)
    duration = fields.Float('Training Time (s)')

    # What the agent is made of. The dataset is kept: it tells what each output of the network means.
    settings = fields.Json('All Settings', readonly=True, copy=False)
    settings_text = fields.Text('Settings Used', compute='_compute_settings_text')
    dataset = fields.Json(readonly=True, copy=False)
    model_file = fields.Binary('Model', attachment=True, readonly=True, copy=False)
    model_filename = fields.Char(compute='_compute_model_filename')
    training_start = fields.Date(readonly=True, copy=False)
    validation_start = fields.Date(readonly=True, copy=False)
    holdout_start = fields.Date(
        'Held Out From', readonly=True, copy=False,
        help="Nothing from this date on was used for the training: it is kept for the final evaluation.")

    learning_curve = fields.Json(
        readonly=True, copy=False,
        help="As the training goes: the days played, the daily cost in the simulator, and the one on "
             "the validation period.")
    results = fields.Json(
        readonly=True, copy=False, help="The agent and the Min-Max policies on the validation period.")
    results_table = fields.Html(compute='_compute_results_table', sanitize=False)
    cost = fields.Float(
        'Daily Cost', readonly=True, copy=False, aggregator=False,
        help="Storage, stockouts and orders, per day of the validation period.")
    formula_cost = fields.Float('Usual Min-Max', readonly=True, copy=False, aggregator=False)
    tuned_cost = fields.Float(
        'Tuned Min-Max', readonly=True, copy=False, aggregator=False,
        help="The static levels with the lowest cost in the simulator of the agent.")
    verdict = fields.Selection([
        ('better', 'Beats Every Min-Max'),
        ('equal', 'Close to the Best Min-Max'),
        ('partial', 'Beats the Usual Min-Max Only'),
        ('worse', 'Loses to the Min-Max'),
    ], readonly=True, copy=False,
        help="On the validation period, which the agent did not learn from but which served to choose the "
             "default settings: only the held-out months can tell for sure.")

    decision_qty = fields.Float('Order Today', digits='Product Unit', readonly=True, copy=False, aggregator=False)
    decision_date = fields.Datetime('Decided On', readonly=True, copy=False)
    decision_state = fields.Json(readonly=True, copy=False)
    decision_text = fields.Text('Situation', compute='_compute_decision_text')
    decision_unreliable = fields.Boolean('Unreliable Decision', compute='_compute_decision_text')
    library_error = fields.Char(compute='_compute_library_error')

    @api.depends('algorithm')
    def _compute_total_steps(self):
        self._set_default_setting('total_steps')

    @api.depends('algorithm')
    def _compute_learning_rate(self):
        self._set_default_setting('learning_rate')

    @api.depends('algorithm')
    def _compute_discount(self):
        self._set_default_setting('discount')

    def _set_default_setting(self, name):
        for agent in self:
            agent[name] = DEFAULT_SETTINGS[agent.algorithm or 'ppo'][EDITABLE_SETTINGS[name]]

    @api.depends('product_id', 'algorithm')
    def _compute_display_name(self):
        algorithms = dict(ALGORITHMS)
        for agent in self:
            agent.display_name = f"{agent.product_id.display_name or ''} · {algorithms.get(agent.algorithm, '')}"

    @api.depends('algorithm', 'product_id')
    def _compute_model_filename(self):
        for agent in self:
            agent.model_filename = f"{agent.algorithm}_{agent.product_id.default_code or agent.product_id.id}.pt"

    @api.depends('settings')
    def _compute_settings_text(self):
        for agent in self:
            agent.settings_text = '\n'.join(f"{name}: {value}" for name, value in (agent.settings or {}).items())

    def _compute_library_error(self):
        self.library_error = self._get_library_error()

    @api.depends('results')
    def _compute_results_table(self):
        for agent in self:
            agent.results_table = agent.results and self.env['ir.qweb']._render(
                'stock_demand_forecast.replenishment_agent_results', {
                    'agent': agent,
                    'rows': [
                        (label, agent.results[name]) for name, label in [
                            ('agent', agent.algorithm.upper()),
                            ('tuned', _("Tuned Min-Max, the best in the simulator")),
                            ('formula', _("Usual Min-Max, from the formula")),
                            ('q_learning', _("Min-Max of the tabular Q-learning")),
                        ] if name in agent.results
                    ],
                })

    @api.depends('decision_state')
    def _compute_decision_text(self):
        for agent in self:
            state = agent.decision_state
            agent.decision_unreliable = bool(state) and not state.get('reliable', True)
            if not state:
                agent.decision_text = False
                continue
            on_order = sum(quantity for _days, quantity in state['incoming'])
            days = (state['stock'] + on_order) / state['forecast'] if state['forecast'] else 0
            agent.decision_text = _(
                "On %(date)s: %(stock).0f %(uom)s in stock and %(order).0f on order, for an expected "
                "demand of %(demand).1f a day, hence about %(days).0f days. Orders take "
                "%(lead).0f days on average.",
                date=state['date'], stock=state['stock'], order=on_order, uom=agent.uom_id.name,
                demand=state['forecast'], days=days, lead=state['lead_mean'])

    @api.constrains('total_steps', 'learning_rate', 'discount')
    def _check_settings(self):
        for agent in self:
            if not 1 <= agent.total_steps <= 5_000_000:
                raise ValidationError(_("An agent plays between 1 and 5,000,000 simulated days."))
            if not 0 < agent.learning_rate <= 1:
                raise ValidationError(_("The learning rate must be above 0, and at most 1."))
            if not 0 < agent.discount <= 1:
                raise ValidationError(_("The discount must be above 0, and at most 1."))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._check_written(vals)
        return super().create(vals_list)

    def write(self, vals):
        self._check_written(vals)
        if TRAINING_INPUTS & vals.keys() and any(agent.state in BUSY for agent in self):
            raise UserError(_("The agent is being trained: stop the training before changing it."))
        # What was learnt is of no use for another product or algorithm.
        obsolete = self.filtered(lambda agent: agent.model_file and any(
            name in vals and agent._fields[name].convert_to_write(agent[name], agent) != vals[name]
            for name in ('product_id', 'warehouse_id', 'algorithm')))
        res = super().write(vals)
        if obsolete:
            obsolete.sudo()._reset_training()
        return res

    @api.model
    def _check_written(self, vals):
        """The results are only written by the trainings: nobody can make up an agent."""
        if not self.env.su and vals.keys() - EDITABLE_FIELDS:
            raise AccessError(_("The results of a training cannot be edited."))

    # === Actions === #

    def action_train(self):
        """Queue the trainings: the scheduled action starts them in the background."""
        self.check_access('write')
        if not self:
            raise UserError(_("There is no agent to train."))
        self._check_libraries()
        agents = self.filtered(lambda agent: agent.state not in BUSY)
        agents.sudo().write({'state': 'queued', 'progress': 0, 'error': False})
        self._trigger_runner()
        return True

    def action_stop(self):
        self.check_access('write')
        for agent in self.sudo().filtered(lambda agent: agent.state in BUSY):
            agent._clean_up()
            # An agent that was trained before is still usable.
            agent.write({'state': 'trained' if agent.model_file else 'draft', 'progress': 0})
        return True

    def action_decide(self):
        """Ask the agents how much to order now. Nothing is ordered."""
        self.check_access('write')
        self._decide()
        return True

    def get_progress(self):
        """What the form displays during a training, read from the files of the process."""
        self.ensure_one()
        self.check_access('read')
        agent = self.sudo()
        result = {'state': agent.state, 'progress': agent.progress / 100, 'curve': agent.learning_curve or []}
        if agent.state == 'running':
            result.update(agent._read_progress())
        return result

    # === Libraries === #

    @api.model
    def _get_library_error(self):
        missing = [name for name in LIBRARIES if not importlib.util.find_spec(name)]
        return bool(missing) and _(
            "The agents need Python libraries that are not installed on this server: %(libraries)s. "
            "Run Odoo with the image of the project (docker compose up -d --build), or install "
            "requirements.txt. The rest of Mizan Buyer works without them.",
            libraries=', '.join(missing))

    @api.model
    def _check_libraries(self):
        if error := self._get_library_error():
            raise UserError(error)

    # === Data === #

    def _get_training_settings(self):
        self.ensure_one()
        return {
            **DEFAULT_SETTINGS[self.algorithm],
            **{setting: self[name] for name, setting in EDITABLE_SETTINGS.items()},
        }

    def _get_replenishment_data(self):
        self.ensure_one()
        return self.product_id._get_replenishment_data(self.warehouse_id, horizon_days=1)

    def _get_dataset(self):
        """What the agent learns from: nothing from the last six months of demand."""
        self.ensure_one()
        data = self._get_replenishment_data()
        sold = [day for day, quantity in enumerate(data['demand']['quantities']) if quantity]
        if not sold:
            raise datasets.NotEnoughData("The product has no demand.")
        last_sale = date.fromisoformat(data['demand']['start']) + timedelta(days=sold[-1])
        return datasets.build_dataset(data, datasets.get_holdout_start(last_sale), *self._get_planning_context())

    def _get_planning_context(self):
        """Days between two replenishments and service level, for the usual Min-Max."""
        self.ensure_one()
        rule = self.env['stock.warehouse.orderpoint'].search([
            ('product_id', '=', self.product_id.id), ('warehouse_id', '=', self.warehouse_id.id),
            ('planning_mode', '!=', 'manual')], limit=1)
        if rule:
            return rule._get_planning_days(), rule.planning_service_level
        return 30, self.company_id.planning_service_level

    # === Training === #

    @api.model
    def _cron_run_trainings(self):
        self._run_jobs()

    def _prepare_job(self):
        return 'train', {
            'algorithm': self.algorithm, 'dataset': self._get_dataset(),
            'settings': self._get_training_settings(), 'seed': self.seed, **self._get_job_options(),
        }, {}

    def _start(self):
        started = super()._start()
        if started:
            self.learning_curve = False
        return started

    def _get_job_options(self):
        """Options of `rl/worker.py`: `tune` and `comparison_runs`."""
        return {}

    def _save_progress(self, progress):
        self.write({'progress': progress['progress'] * 100, 'learning_curve': progress['curve']})

    def _save_result(self, directory, result):
        job = self._read_json(directory / 'job.json')
        dataset, results = job['dataset'], result['results']
        start = date.fromisoformat(dataset['start'])
        self.write({
            'state': 'trained',
            'progress': 100,
            'error': False,
            'settings': {**job['settings'], 'seed': job['seed'], 'best_step': result['best_step']},
            'dataset': dataset,
            'model_file': BinaryBytes((directory / 'model.pt').read_bytes()),
            'training_start': start + timedelta(days=dataset['training'][0]),
            'validation_start': start + timedelta(days=dataset['validation'][0]),
            'holdout_start': dataset['holdout_start'],
            'learning_curve': result['curve'],
            'results': results,
            'cost': results['agent']['cost'],
            'formula_cost': results['formula']['cost'],
            'tuned_cost': results.get('tuned', results['formula'])['cost'],
            'verdict': self._get_verdict(results),
            'trained_on': fields.Datetime.now(),
            'duration': result['duration'],
            'decision_qty': 0,
            'decision_date': False,
            'decision_state': False,
        })

    @api.model
    def _get_verdict(self, results):
        agent = results['agent']
        gaps = []
        for name, result in results.items():
            if name != 'agent':
                # Both averages depend on the delays that were drawn: a smaller gap says nothing.
                margin = max(2 * (agent['error'] ** 2 + result['error'] ** 2) ** 0.5, 0.02 * result['cost'])
                gap = agent['cost'] - result['cost']
                gaps.append(0 if abs(gap) <= margin else gap)
        if max(gaps) < 0:
            return 'better'
        if max(gaps) == 0:
            return 'equal'
        return 'partial' if agent['cost'] < results['formula']['cost'] else 'worse'

    def _reset_training(self):
        self.write({
            'state': 'draft', 'progress': 0, 'error': False, 'model_file': False, 'dataset': False,
            'settings': False, 'learning_curve': False, 'results': False, 'verdict': False,
            'cost': 0, 'formula_cost': 0, 'tuned_cost': 0, 'trained_on': False, 'duration': 0,
            'training_start': False, 'validation_start': False, 'holdout_start': False,
            'decision_qty': 0, 'decision_date': False, 'decision_state': False,
        })

    # === Decisions === #

    def _decide(self, raise_errors=True):
        """Return the quantity that each agent would order now, given the real stock, the real
        orders to receive and the real demand. Nothing is ordered.

        :param raise_errors: otherwise, an agent that cannot decide gets `{'error': message}`, and
            the others decide all the same
        :rtype: dict[replenishment.agent, dict] with the `quantity` (0 for none), the `state` it was
            decided on, and `reliable`: False for an agent that would order nothing today even with
            an empty stock. Its quantity is left as it is, but must not be followed blindly. And
            `min_quantity`, the minimum of the vendor today.
        """
        if not self:
            return {}
        decisions, jobs = {}, {}
        with tempfile.TemporaryDirectory(prefix='replenishment_agents_') as name:
            directory = Path(name)
            for agent in self:
                try:
                    with self.env.cr.savepoint():
                        jobs[agent] = agent.sudo().with_context(bin_size=False)._prepare_decision(directory)
                except (UserError, datasets.NotEnoughData) as error:
                    decisions[agent] = {'error': str(error)}
                except Exception as error:
                    if raise_errors:
                        raise
                    _logger.exception("The situation of the agent %s could not be read", agent.id)
                    decisions[agent] = {'error': _("The situation could not be read: %s", error)}
            results = self._run_decisions(directory, list(jobs.values())) if jobs else []
        now = fields.Datetime.now()
        for (agent, job), result in zip(jobs.items(), results):
            if 'error' in result:
                decisions[agent] = {'error': _("The agent could not decide: %s", result['error'])}
                continue
            state = {name: value for name, value in job['state'].items() if name != 'recent_demand'}
            agent.sudo().write({
                'decision_qty': result['quantity'], 'decision_date': now,
                'decision_state': {**state, 'reliable': result['reliable']}})
            decisions[agent] = {
                'quantity': result['quantity'], 'state': state, 'reliable': result['reliable'],
                'min_quantity': job['min_quantity']}
        errors = [f"{agent.display_name}: {decisions[agent]['error']}" for agent in self if 'error' in decisions[agent]]
        if raise_errors and errors:
            raise UserError('\n'.join(errors))
        return decisions

    @api.model
    def _get_default_agent(self, product, warehouse):
        """The trained agent with the lowest cost on the validation period."""
        return self.search([
            ('product_id', 'in', product.ids), ('warehouse_id', 'in', warehouse.ids), ('state', '=', 'trained'),
        ], order='cost, id', limit=1)

    def _prepare_decision(self, directory):
        """What the process needs to decide: the model, and the situation read by the same code as
        in the trainings (`ReplenishmentEnv.observe`)."""
        self.ensure_one()
        self._check_libraries()
        if self.state in BUSY:
            raise UserError(_("The agent is being trained."))
        if not self.model_file:
            raise UserError(_("The agent is not trained yet."))
        data = self._get_replenishment_data()
        if not data['vendor']:
            raise UserError(_("The product has no vendor: add one on its Purchase tab."))
        if not data['demand']['start']:
            raise UserError(_("The product has no demand."))
        filename = f'{self.id}.pt'
        (directory / filename).write_bytes(self.model_file.content)
        return {
            'algorithm': self.algorithm,
            'dataset': self.dataset,
            'settings': {'net_arch': self.settings['net_arch']},
            'model': filename,
            'state': datasets.get_current_state(data, self.dataset),
            'min_quantity': data['vendor']['min_quantity'],
        }

    def _run_decisions(self, directory, jobs):
        """Return one result per job: `quantity` and `reliable`, or `error`."""
        (directory / 'job.json').write_text(json.dumps(jobs), encoding='utf-8')
        try:
            process = subprocess.run(
                self._get_command('decide', directory), cwd=ADDON_PATH, stdin=subprocess.DEVNULL,
                capture_output=True, timeout=DECISION_TIMEOUT, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            return [{'error': str(error)}] * len(jobs)
        result = self._read_json(directory / 'result.json') or {}
        if 'decisions' not in result:
            _logger.error("The agents could not decide: %s", process.stderr.decode(errors='replace'))
            return [{'error': result.get('error') or _("the process stopped")}] * len(jobs)
        return result['decisions']

    # === Evaluation === #

    def action_evaluate(self):
        """Compare the policies of the selected products on the held-out months."""
        self.check_access('write')
        self._check_libraries()
        evaluations = self.env['replenishment.evaluation']
        for (product, warehouse), agents in self.grouped(lambda a: (a.product_id, a.warehouse_id)).items():
            if not agents.filtered('model_file'):
                raise UserError(_("Train an agent for %s first.", product.display_name))
            evaluations += evaluations.create({'product_id': product.id, 'warehouse_id': warehouse.id})
        evaluations.action_start()
        return self.env['ir.actions.act_window']._for_xml_id('stock_demand_forecast.action_replenishment_evaluation')
