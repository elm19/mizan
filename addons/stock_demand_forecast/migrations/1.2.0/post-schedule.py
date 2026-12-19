from dateutil.relativedelta import relativedelta

from odoo import SUPERUSER_ID, api, fields


def migrate(cr, version):
    """Run the schedule every hour, and give the existing trainings their explanations."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env.ref('stock_demand_forecast.ir_cron_update_stock_levels').write({
        'name': 'Demand Planning: scheduled trainings and computations',
        'interval_number': 1,
        'interval_type': 'hours',
        'nextcall': fields.Datetime.now().replace(minute=0, second=0) + relativedelta(hours=1),
    })
    # Only the models that the users already trained.
    env['demand.forecast'].search([('state', '!=', 'draft')])._train(origin='upgrade')
    env['stock.warehouse.orderpoint'].search([('planning_mode', '!=', 'manual')])._update_stock_levels()
