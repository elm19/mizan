"""Three vendors, and two years of purchases received with random delays.

==================  ========  ===========================================  =======================
Vendor              Promised  Real delays                                  What to expect
==================  ========  ===========================================  =======================
Atlas Steel         7 days    6 to 9 days                                  reliable
Bamboo Trading      14 days   4 to 35 days, right on average               irregular
Global Parts        10 days   on time once in three, then up to a month    often late
==================  ========  ===========================================  =======================

Only what is not manufactured is purchased: the Chair Frame is made from Steel Tubes. What was
received was consumed since then, so that the stock stays what it was.
"""
import math
import random
from datetime import datetime, time, timedelta

from odoo import fields

HISTORY_DAYS = 730
ORDER_REF = "DEMAND-PURCHASE-"


def _reliable(rng):
    return rng.choice((6, 7, 7, 7, 7, 7, 8, 8, 9))


def _irregular(rng):
    return min(max(round(rng.lognormvariate(math.log(13), 0.5)), 4), 35)


def _often_late(rng):
    if rng.random() < 1 / 3:
        return rng.randint(9, 10)
    return min(11 + round(rng.expovariate(1 / 6)), 30)


# email: (name, promised days, real days, {component: (minimum quantity, quantity used per day)})
VENDORS = {
    "demand-demo-vendor-01@example.invalid": ("Atlas Steel", 7, _reliable, {
        "DEMO-COMP-STEEL-BRACKET": (100, 47),
        "DEMO-COMP-STEEL-LEG": (50, 27),
        "DEMO-COMP-STEEL-TUBE": (50, 38),
        "DEMO-COMP-STEEL-SHEET": (25, 30),
    }),
    "demand-demo-vendor-02@example.invalid": ("Bamboo Trading", 14, _irregular, {
        "DEMO-COMP-BAMBOO-PANEL": (50, 39),
        "DEMO-COMP-CUSHION": (20, 9),
        "DEMO-COMP-LAMP-SHADE": (50, 13),
    }),
    "demand-demo-vendor-03@example.invalid": ("Global Parts", 10, _often_late, {
        "DEMO-COMP-SCREW-PACK": (500, 340),
        "DEMO-COMP-LED-MODULE": (50, 13),
        "DEMO-COMP-LOCK": (20, 4),
    }),
}


def seed_purchases(env):
    """Create what is missing: running it again changes nothing."""
    env = env(context=dict(env.context, tracking_disable=True, mail_create_nolog=True))
    products = {
        product.default_code: product for product in env["product.product"].search([
            ("default_code", "in", [code for *_vendor, codes in VENDORS.values() for code in codes])])
    }
    vendors = _create_vendors(env, products)
    _set_buy_route(env, products)
    _create_orders(env, vendors, products)


def _create_vendors(env, products):
    vendors = {}
    for email, (name, promised, _delay, components) in VENDORS.items():
        vendor = env["res.partner"].search([("email", "=", email)], limit=1)
        if not vendor:
            vendor = env["res.partner"].create({
                "name": name,
                "email": email,
                "is_company": True,
                "supplier_rank": 1,
                "company_id": env.company.id,
            })
        vendors[email] = vendor
        for code, (min_qty, _usage) in components.items():
            product = products.get(code)
            if product and vendor not in product.seller_ids.partner_id:
                env["product.supplierinfo"].create({
                    "partner_id": vendor.id,
                    "product_tmpl_id": product.product_tmpl_id.id,
                    "company_id": env.company.id,
                    "price": product.standard_price,
                    "min_qty": min_qty,
                    "delay": promised,
                })
    return vendors


def _set_buy_route(env, products):
    """After the vendors: without any, the Buy route adds 365 days to the lead time."""
    buy_route = env.ref("purchase_stock.route_warehouse0_buy")
    if not buy_route.product_selectable:
        # Otherwise, it can neither be chosen on a product nor be seen there.
        buy_route.product_selectable = True
    changed = env["product.product"]
    for product in products.values():
        if product.seller_ids and buy_route not in product.route_ids:
            product.route_ids = [fields.Command.link(buy_route.id)]
            changed |= product
    # Their lead time is not the same any more: when Demand Planning is installed, ask for a new
    # computation of their minimum and maximum.
    rules = env["stock.warehouse.orderpoint"].search([("product_id", "in", changed.ids)])
    if "planning_status" in rules._fields:
        rules.filtered(lambda rule: rule.planning_mode != "manual")._mark_to_compute()


def _create_orders(env, vendors, products):
    if env["purchase.order"].search_count([("partner_ref", "=like", ORDER_REF + "%")], limit=1):
        return
    rng = random.Random(11)
    today = fields.Date.today()
    values, receipts = [], []
    for email, (_name, promised, delay, components) in VENDORS.items():
        day = today - timedelta(days=HISTORY_DAYS - rng.randrange(10))
        while True:
            interval = rng.randint(12, 16)
            received_on = day + timedelta(days=delay(rng))
            if received_on >= today:
                break
            ordered_at = datetime.combine(day, time(9))
            lines = []
            for code, (min_qty, usage) in components.items():
                if code in products:
                    # What is used until the next order, in multiples of the minimum.
                    quantity = math.ceil(usage * interval * rng.uniform(0.8, 1.2) / min_qty) * min_qty
                    lines.append(fields.Command.create({
                        "product_id": products[code].id,
                        "product_qty": quantity,
                        "price_unit": products[code].standard_price,
                        "date_planned": ordered_at + timedelta(days=promised),
                    }))
            values.append({
                "partner_id": vendors[email].id,
                "partner_ref": "%s%04d" % (ORDER_REF, len(values) + 1),
                "date_order": ordered_at,
                "order_line": lines,
            })
            receipts.append(datetime.combine(received_on, time(rng.randint(8, 15))))
            day += timedelta(days=interval)

    orders = env["purchase.order"].create(values)
    orders.button_confirm()
    for order, received_at in zip(orders, receipts):
        order.date_approve = order.date_order
        _receive(order, received_at)
    _consume(env, orders)


def _receive(order, received_at):
    # The stock is valued at the standard cost: there is nothing to replay when changing the dates.
    pickings = order.picking_ids.with_context(skip_valuation_replay=True)
    for move in pickings.move_ids:
        move.quantity = move.product_uom_qty
        move.picked = True
    pickings._action_done()
    pickings.date_done = received_at


def _consume(env, orders):
    """Take out of the stock what was received, on the same day."""
    receipts = orders.picking_ids.move_ids
    moves = env["stock.move"].create([{
        "product_id": receipt.product_id.id,
        "product_uom_qty": receipt.quantity,
        "uom_id": receipt.uom_id.id,
        "location_id": receipt.location_dest_id.id,
        "location_dest_id": receipt.product_id.with_company(receipt.company_id).property_stock_production.id,
        "company_id": receipt.company_id.id,
        "origin": receipt.purchase_line_id.order_id.partner_ref,
    } for receipt in receipts])
    moves._action_confirm(merge=False)
    for move in moves:
        move.quantity = move.product_uom_qty
        move.picked = True
    moves._action_done()
    for move, receipt in zip(moves, receipts):
        move.with_context(skip_valuation_replay=True).date = receipt.date + timedelta(hours=2)
