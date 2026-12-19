from odoo import SUPERUSER_ID, api
from odoo.addons.demand_demo_data.fresh import plan_fresh_products, seed_fresh_products


def migrate(cr, version):
    """Once every module is loaded, since the planning comes from another one."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    seed_fresh_products(env)
    plan_fresh_products(env)
