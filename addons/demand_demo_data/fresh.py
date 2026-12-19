"""Products that cannot wait on a shelf, sold every day for a bit more than two years.

======================  ==========  ===========  =================================================
Product                 Shelf life  Inventory    What to expect
======================  ==========  ===========  =================================================
Fresh Croissant         1 day       not tracked  busy weekends: an order a day, for the next day
Fresh Orange Juice      3 days      tracked      peak in summer: an order covers three days
======================  ==========  ===========  =================================================
"""
import math
import random
from datetime import datetime, time, timedelta

from odoo import fields

from .scenarios import _poisson

DAYS = 760
ORDER_REF = "DEMAND-FRESH-"


def _croissant(rng, day):
    return _poisson(rng, (22, 20, 21, 24, 32, 48, 41)[day.weekday()])


def _juice(rng, day):
    season = 1 + 0.4 * math.cos(2 * math.pi * (day.timetuple().tm_yday - 196) / 365.25)
    return _poisson(rng, (9, 9, 10, 10, 13, 16, 14)[day.weekday()] * season)


# code: (name, price, tracked, shelf life in days, daily sales)
PRODUCTS = {
    "DEMO-CROISSANT": ("Fresh Croissant", 1.5, False, 1, _croissant),
    "DEMO-ORANGE-JUICE": ("Fresh Orange Juice", 4.0, True, 3, _juice),
}


def _get_products(env):
    return {
        product.default_code: product
        for product in env["product.product"].search([("default_code", "in", list(PRODUCTS))])
    }


def seed_fresh_products(env):
    """Create the products and their sales once."""
    env = env(context=dict(env.context, tracking_disable=True, mail_create_nolog=True))
    if env["sale.order"].search_count([("client_order_ref", "=like", ORDER_REF + "%")], limit=1):
        return
    category = env["product.category"].search([("name", "=", "Demand Forecast Demo")], limit=1)
    products = _get_products(env)
    for code, (name, price, tracked, _shelf_life, _sales) in PRODUCTS.items():
        if code not in products:
            products[code] = env["product.product"].create({
                "name": name,
                "default_code": code,
                "type": "consu",
                "is_storable": tracked,
                "list_price": price,
                "standard_price": price * 0.4,
                "categ_id": category.id,
                "company_id": env.company.id,
            })

    rng = random.Random(7)
    customers = env["res.partner"].search([("email", "=like", "demand-demo-customer-%")])
    today = fields.Date.today()
    values = []
    for age in range(DAYS):
        day = today - timedelta(days=DAYS - age)
        lines = [
            fields.Command.create({
                "product_id": products[code].id, "product_uom_qty": quantity, "qty_delivered": quantity,
                "price_unit": price,
            })
            for code, (_name, price, _tracked, _shelf_life, sales) in PRODUCTS.items()
            if (quantity := sales(rng, day))
        ]
        # Recorded as delivered, without replaying two years of transfers.
        values.append({
            "partner_id": rng.choice(customers).id,
            "client_order_ref": "%s%04d" % (ORDER_REF, age + 1),
            "date_order": datetime.combine(day, time(10)),
            "state": "sale",
            "order_line": lines,
        })
    env["sale.order"].with_context(skip_procurement=True).create(values)


def plan_fresh_products(env):
    """Choose a method when Demand Planning is installed. The models are left to train."""
    if "planning_policy" not in env["product.product"]._fields:
        return
    for code, product in _get_products(env).items():
        if not product.planning_mode:
            product.write({
                "planning_mode": "forecast",
                "planning_policy": "fresh",
                "planning_shelf_life_days": PRODUCTS[code][3],
                "planning_frequency": "custom",
                "planning_frequency_days": PRODUCTS[code][3],
            })
