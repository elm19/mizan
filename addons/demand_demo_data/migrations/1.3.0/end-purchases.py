from odoo import SUPERUSER_ID, api
from odoo.addons.demand_demo_data.purchases import seed_purchases


def migrate(cr, version):
    """Once every module is loaded, since the planning comes from another one."""
    seed_purchases(api.Environment(cr, SUPERUSER_ID, {}))
