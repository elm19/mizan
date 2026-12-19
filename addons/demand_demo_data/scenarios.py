"""Three years of sales up to yesterday, one product per sales pattern.

Each product is meant to put the replenishment methods in a different situation:

=====================  ==========================================  =================================
Product                Sales pattern                               What to expect
=====================  ==========================================  =================================
Ergonomic Chair        steady growth                               the trend beats the average
Bamboo Garden Table    strong yearly cycle, peak in summer         seasonality matters
LED Desk Lamp          high volume, busy Fridays, quiet weekends   good daily and weekly models
Filing Cabinet         slow decline                                the average expects too much
Executive Desk         a big order once in a while                 hard to predict, weak model
Dual Monitor Arm       launched 10 weeks ago                       too recent for a monthly model
Cable Tray             erratic, with promotions                    big safety stock
Laptop Riser           never sold                                  no sales to learn from
=====================  ==========================================  =================================

The stock goes from out of stock to overstocked. The components are shared between products, and
the chair contains a sub-assembly. Nothing is planned: the methods are left to choose.
"""
import math
import random
from datetime import datetime, time, timedelta

from odoo import fields

from .hooks import _get_or_create_product, _set_stock

DAYS = 1095
LAUNCH_DAYS = 70
PENDING_DAYS = 4
ORDER_REF = "DEMAND-SCENARIO-"


def _poisson(rng, mean):
    if mean <= 0:
        return 0
    if mean > 30:
        return max(0, round(rng.gauss(mean, math.sqrt(mean))))
    limit, count, product = math.exp(-mean), 0, rng.random()
    while product > limit:
        count += 1
        product *= rng.random()
    return count


def _chair(rng, age, day):
    return _poisson(rng, 4 + 6 * age / DAYS)


def _garden_table(rng, age, day):
    # Peak in mid-July.
    return _poisson(rng, 5 * (1 + 0.9 * math.cos(2 * math.pi * (day.timetuple().tm_yday - 196) / 365.25)))


def _lamp(rng, age, day):
    return _poisson(rng, (14, 13, 15, 16, 24, 3, 2)[day.weekday()])


def _cabinet(rng, age, day):
    return _poisson(rng, 9 - 7 * age / DAYS)


def _executive_desk(rng, age, day):
    return rng.randint(5, 20) if rng.random() < 0.04 else 0


def _monitor_arm(rng, age, day):
    return _poisson(rng, 5) if age >= DAYS - LAUNCH_DAYS else 0


def _cable_tray(rng, age, day):
    if rng.random() < 0.02:
        return rng.randint(40, 90)
    return _poisson(rng, rng.lognormvariate(1.5, 0.9))


# code: (name, price, stock, daily sales)
PRODUCTS = {
    "DEMO-CHAIR": ("Ergonomic Chair", 189.0, 15, _chair),
    "DEMO-GARDEN-TABLE": ("Bamboo Garden Table", 249.0, 900, _garden_table),
    "DEMO-LAMP": ("LED Desk Lamp", 39.0, 0, _lamp),
    "DEMO-CABINET": ("Filing Cabinet", 159.0, 60, _cabinet),
    "DEMO-EXECUTIVE-DESK": ("Executive Desk", 890.0, 10, _executive_desk),
    "DEMO-MONITOR-ARM": ("Dual Monitor Arm", 119.0, 25, _monitor_arm),
    "DEMO-CABLE-TRAY": ("Cable Tray", 25.0, 120, _cable_tray),
    "DEMO-LAPTOP-RISER": ("Laptop Riser", 45.0, 50, None),
}
# code: (name, price, stock); the components of hooks.py are reused as well.
COMPONENTS = {
    "DEMO-COMP-CHAIR-FRAME": ("Chair Frame", 40.0, 30),
    "DEMO-COMP-STEEL-TUBE": ("Steel Tube", 5.0, 150),
    "DEMO-COMP-CUSHION": ("Seat Cushion", 12.0, 600),
    "DEMO-COMP-LED-MODULE": ("LED Module", 6.0, 0),
    "DEMO-COMP-LAMP-SHADE": ("Lamp Shade", 4.0, 2500),
    "DEMO-COMP-STEEL-SHEET": ("Steel Sheet", 9.0, 80),
    "DEMO-COMP-LOCK": ("Cabinet Lock", 3.0, 40),
}
# product: (manufacturing days, {component: quantity})
BOMS = {
    "DEMO-COMP-CHAIR-FRAME": (2, {"DEMO-COMP-STEEL-TUBE": 4, "DEMO-COMP-SCREW-PACK": 8}),
    "DEMO-CHAIR": (1, {"DEMO-COMP-CHAIR-FRAME": 1, "DEMO-COMP-CUSHION": 1, "DEMO-COMP-SCREW-PACK": 12}),
    "DEMO-GARDEN-TABLE": (5, {"DEMO-COMP-BAMBOO-PANEL": 6, "DEMO-COMP-STEEL-LEG": 4, "DEMO-COMP-SCREW-PACK": 16}),
    "DEMO-LAMP": (1, {"DEMO-COMP-LED-MODULE": 1, "DEMO-COMP-LAMP-SHADE": 1, "DEMO-COMP-STEEL-BRACKET": 1}),
    "DEMO-CABINET": (3, {"DEMO-COMP-STEEL-SHEET": 5, "DEMO-COMP-LOCK": 1, "DEMO-COMP-SCREW-PACK": 20}),
    "DEMO-EXECUTIVE-DESK": (10, {"DEMO-COMP-BAMBOO-PANEL": 8, "DEMO-COMP-STEEL-LEG": 4, "DEMO-COMP-LOCK": 1}),
    "DEMO-MONITOR-ARM": (2, {"DEMO-COMP-STEEL-TUBE": 3, "DEMO-COMP-STEEL-BRACKET": 2, "DEMO-COMP-SCREW-PACK": 8}),
    "DEMO-CABLE-TRAY": (1, {"DEMO-COMP-STEEL-SHEET": 2, "DEMO-COMP-STEEL-BRACKET": 4}),
    "DEMO-LAPTOP-RISER": (1, {"DEMO-COMP-BAMBOO-PANEL": 2}),
}


def seed_scenarios(env):
    """Create the scenarios once; `seed_demo_data` must have run before."""
    env = env(context=dict(env.context, tracking_disable=True, mail_create_nolog=True))
    if env["sale.order"].search_count([("client_order_ref", "=like", ORDER_REF + "%")], limit=1):
        return
    products = _create_products(env)
    _create_boms(env, products)
    _create_orders(env, products)


def _create_products(env):
    company = env.company
    unit = env.ref("uom.product_uom_unit")
    stock_location = env.ref("stock.stock_location_stock")
    category = env["product.category"].search([("name", "=", "Demand Forecast Demo")], limit=1)
    products = {}
    for code, (name, price, stock, *_sales) in [*PRODUCTS.items(), *COMPONENTS.items()]:
        is_component = code in COMPONENTS
        products[code] = _get_or_create_product(
            env, company, unit, category, code, name, price, not is_component, is_component)
        if stock:
            _set_stock(env, products[code], stock_location, stock)
    return products


def _create_boms(env, products):
    for code, (days, components) in BOMS.items():
        product = products[code]
        if product.bom_ids:
            continue
        env["mrp.bom"].create({
            "product_tmpl_id": product.product_tmpl_id.id,
            "product_id": product.id,
            "company_id": env.company.id,
            "product_qty": 1,
            "produce_delay": days,
            "bom_line_ids": [fields.Command.create({
                "product_id": (products.get(component) or env["product.product"].search(
                    [("default_code", "=", component)], limit=1)).id,
                "product_qty": quantity,
            }) for component, quantity in components.items()],
        })


def _create_orders(env, products):
    rng = random.Random(42)
    customers = env["res.partner"].search([("email", "=like", "demand-demo-customer-%")])
    today = fields.Date.today()
    past_values, pending_values = [], []
    for age in range(DAYS):
        day = today - timedelta(days=DAYS - age)
        lines = []
        for code, (_name, price, _stock, sales) in PRODUCTS.items():
            quantity = sales(rng, age, day) if sales else 0
            if quantity:
                lines.append({"product_id": products[code].id, "product_uom_qty": quantity, "price_unit": price})
        if not lines:
            continue
        is_pending = age >= DAYS - PENDING_DAYS
        values = {
            "partner_id": rng.choice(customers).id,
            "client_order_ref": "%s%04d" % (ORDER_REF, age + 1),
            "date_order": datetime.combine(day, time(10)),
        }
        if is_pending:
            pending_values.append({**values, "order_line": [fields.Command.create(line) for line in lines]})
        else:
            # Old orders are recorded as delivered, without replaying three years of transfers.
            past_values.append({**values, "state": "sale", "order_line": [
                fields.Command.create({**line, "qty_delivered": line["product_uom_qty"]}) for line in lines]})

    Order = env["sale.order"].with_context(skip_procurement=True)
    for start in range(0, len(past_values), 200):
        Order.create(past_values[start:start + 200])
        env.flush_all()
        env.invalidate_all()

    # The latest orders are waiting for their delivery.
    orders = env["sale.order"].create(pending_values)
    orders.action_confirm()
    for order, values in zip(orders, pending_values):
        order.date_order = values["date_order"]
