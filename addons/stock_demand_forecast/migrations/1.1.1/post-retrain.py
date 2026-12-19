from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Give the models trained before 1.1.1 their metrics, and keep the planned rules up to date."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['demand.forecast'].search([]).action_train()
