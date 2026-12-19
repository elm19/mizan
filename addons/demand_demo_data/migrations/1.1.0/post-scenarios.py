from odoo import SUPERUSER_ID, api
from odoo.addons.demand_demo_data.scenarios import seed_scenarios


def migrate(cr, version):
    seed_scenarios(api.Environment(cr, SUPERUSER_ID, {}))
