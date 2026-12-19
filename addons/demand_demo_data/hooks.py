from datetime import datetime, timedelta
from math import ceil

from odoo import fields


def _get_or_create_product(env, company, uom, category, code, name, price, sale_ok, purchase_ok):
    product = env["product.product"].search([("default_code", "=", code)], limit=1)
    if product:
        return product

    template = env["product.template"].create({
        "name": name,
        "type": "consu",
        "is_storable": True,
        "sale_ok": sale_ok,
        "purchase_ok": purchase_ok,
        "list_price": price,
        "standard_price": price * 0.45,
        "uom_id": uom.id,
        "categ_id": category.id,
        "company_id": company.id,
    })
    product = template.product_variant_id
    product.default_code = code
    return product


def _set_stock(env, product, location, quantity):
    quant = env["stock.quant"].search([
        ("product_id", "=", product.id),
        ("location_id", "=", location.id),
        ("lot_id", "=", False),
        ("package_id", "=", False),
        ("owner_id", "=", False),
    ], limit=1)
    if quant:
        quant.inventory_quantity = quantity
    else:
        quant = env["stock.quant"].create({
            "product_id": product.id,
            "location_id": location.id,
            "inventory_quantity": quantity,
        })
    quant.action_apply_inventory()


def seed_demo_data(env):
    company = env.company
    unit = env.ref("uom.product_uom_unit")
    stock_location = env.ref("stock.stock_location_stock")
    category = env["product.category"].search([("name", "=", "Demand Forecast Demo")], limit=1)
    if not category:
        category = env["product.category"].create({"name": "Demand Forecast Demo"})

    products = {
        "organizer": _get_or_create_product(
            env, company, unit, category, "DEMO-DESK-ORGANIZER",
            "Modular Bamboo Desk Organizer", 49.00, True, False,
        ),
        "monitor_stand": _get_or_create_product(
            env, company, unit, category, "DEMO-MONITOR-STAND",
            "Bamboo Monitor Stand", 69.00, True, False,
        ),
    }
    components = {
        "bamboo_panel": _get_or_create_product(
            env, company, unit, category, "DEMO-COMP-BAMBOO-PANEL",
            "Bamboo Panel", 6.00, False, True,
        ),
        "steel_bracket": _get_or_create_product(
            env, company, unit, category, "DEMO-COMP-STEEL-BRACKET",
            "Steel Bracket", 2.50, False, True,
        ),
        "steel_leg": _get_or_create_product(
            env, company, unit, category, "DEMO-COMP-STEEL-LEG",
            "Steel Stand Leg", 4.00, False, True,
        ),
        "screw_pack": _get_or_create_product(
            env, company, unit, category, "DEMO-COMP-SCREW-PACK",
            "Assembly Screw", 0.10, False, True,
        ),
    }

    bom_specs = (
        (products["organizer"], (
            (components["bamboo_panel"], 3),
            (components["steel_bracket"], 2),
            (components["screw_pack"], 8),
        )),
        (products["monitor_stand"], (
            (components["bamboo_panel"], 2),
            (components["steel_leg"], 4),
            (components["screw_pack"], 6),
        )),
    )
    for product, lines in bom_specs:
        bom = env["mrp.bom"].search([
            ("product_tmpl_id", "=", product.product_tmpl_id.id),
            ("company_id", "=", company.id),
        ], limit=1)
        if not bom:
            env["mrp.bom"].create({
                "product_tmpl_id": product.product_tmpl_id.id,
                "product_id": product.id,
                "company_id": company.id,
                "product_qty": 1,
                "uom_id": unit.id,
                "bom_line_ids": [
                    (0, 0, {
                        "product_id": component.id,
                        "product_qty": quantity,
                        "uom_id": unit.id,
                    })
                    for component, quantity in lines
                ],
            })

    for product in products.values():
        _set_stock(env, product, stock_location, 5000)
    for component in components.values():
        _set_stock(env, component, stock_location, 20000)

    customers = []
    for index in range(1, 21):
        email = "demand-demo-customer-%02d@example.invalid" % index
        partner = env["res.partner"].search([("email", "=", email)], limit=1)
        if not partner:
            partner = env["res.partner"].create({
                "name": "Demo Customer %02d" % index,
                "email": email,
                "is_company": True,
                "customer_rank": 1,
                "company_id": company.id,
            })
        customers.append(partner)

    order_model = env["sale.order"]
    existing_refs = set(order_model.search([
        ("client_order_ref", "like", "DEMAND-DEMO-%"),
    ]).mapped("client_order_ref"))
    first_day = datetime(2025, 1, 1, 10)
    day_span = 715
    order_values = []
    order_dates = []
    for index in range(200):
        client_ref = "DEMAND-DEMO-%03d" % (index + 1)
        if client_ref in existing_refs:
            continue

        order_date = first_day + timedelta(days=(index * day_span) // 199)
        seasonal_factor = 1.25 if order_date.month in (11, 12) else (
            1.15 if order_date.month in (3, 9) else (
                0.8 if order_date.month in (7, 8) else 1.0
            )
        )
        growth_factor = 1 + 0.12 * ((order_date - first_day).days / day_span)
        organizer_qty = max(1, ceil((2 + (index * 7 + 1) % 7) * seasonal_factor * growth_factor))
        stand_qty = max(1, ceil((1 + (index * 5 + 2) % 6) * seasonal_factor * growth_factor))
        customer = customers[(index * 7) % len(customers)]
        order_values.append({
            "partner_id": customer.id,
            "company_id": company.id,
            "client_order_ref": client_ref,
            "date_order": fields.Datetime.to_string(order_date),
            "order_line": [
                (0, 0, {
                    "product_id": products["organizer"].id,
                    "product_uom_qty": organizer_qty,
                    "product_uom_id": unit.id,
                    "price_unit": 49.00,
                }),
                (0, 0, {
                    "product_id": products["monitor_stand"].id,
                    "product_uom_qty": stand_qty,
                    "product_uom_id": unit.id,
                    "price_unit": 69.00,
                }),
            ],
        })
        order_dates.append(order_date)

    if order_values:
        orders = order_model.create(order_values)
        orders.action_confirm()
        for order, order_date in zip(orders, order_dates):
            order.date_order = fields.Datetime.to_string(order_date)
