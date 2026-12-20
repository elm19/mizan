from odoo import _, fields, models
from odoo.exceptions import UserError

from ..models.replenishment_agent import ALGORITHMS


class ReplenishmentAgentNew(models.TransientModel):
    """Train an agent from the product it is for, which uses it once it is ready."""
    _name = 'replenishment.agent.new'
    _description = 'Train a New Agent'

    orderpoint_id = fields.Many2one('stock.warehouse.orderpoint', required=True, ondelete='cascade')
    algorithm = fields.Selection([
        ('both', 'Both, and use the cheapest'),
        ('ppo', 'PPO: improves its policy directly, from many simulations side by side'),
        ('dqn', 'DQN: learns what each order is worth, from a memory of past decisions'),
    ], 'Type of Agent', default='both', required=True)

    def action_train(self):
        self.ensure_one()
        rule = self.orderpoint_id
        if block := rule.planning_agent_block:
            raise UserError(block)
        if rule.planning_training_state == 'busy':
            raise UserError(_("An agent is already being trained for this product."))
        Agent = self.env['replenishment.agent']
        algorithms = [name for name, _label in ALGORITHMS if self.algorithm in (name, 'both')]
        agents = Agent
        for algorithm in algorithms:
            # The same seed would give the same agent again.
            last = Agent.with_context(active_test=False).search([
                ('product_id', '=', rule.product_id.id), ('warehouse_id', '=', rule.warehouse_id.id),
                ('algorithm', '=', algorithm),
            ], order='seed desc', limit=1)
            agents += Agent.create({
                'product_id': rule.product_id.id,
                'warehouse_id': rule.warehouse_id.id,
                'algorithm': algorithm,
                'seed': last.seed + 1 if last else 0,
                'assign_rule_id': rule.id,
            })
        rule.planning_mode = 'agent'
        agents.action_train()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success',
                'message': _("The training started in the background: one to three minutes. "
                             "%s will use the agent as soon as it is ready.", rule.product_id.display_name),
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }
