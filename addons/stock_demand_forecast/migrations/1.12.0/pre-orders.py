"""The setting that confirmed the orders of all the agents is now a choice of each product.

Where it was on, the agents keep ordering by themselves. Elsewhere, they follow the choice that
their product already has."""


def migrate(cr, version):
    cr.execute("""
        UPDATE stock_warehouse_orderpoint rule SET trigger = 'auto'
          FROM res_company company
         WHERE company.id = rule.company_id AND company.planning_auto_confirm AND rule.planning_mode = 'agent'
    """)
