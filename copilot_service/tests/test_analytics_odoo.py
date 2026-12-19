"""Schema ``mizan_analytics`` on the local Odoo 20 instance (CP-01, SEC-01, SEC-02).

Skipped unless ``MIZAN_ODOO_TESTS=1``: it needs Docker and the instance of ``../odoo`` (base ``mizan20``).
Each check sends psql, in the ``db`` container, one transaction that applies the migrations and ends with
``rollback``: nothing is committed on ``mizan20``, which the first test checks. Odoo's reference values come
from ``odoo shell``, which only reads.
"""

import json
import os
import subprocess
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import pytest
from mizan_text2sql.migrations import COMPOSE_FILE, migration_sql, run_psql

pytestmark = [
    pytest.mark.odoo,
    pytest.mark.skipif(
        os.environ.get("MIZAN_ODOO_TESTS") != "1",
        reason="needs the local Odoo 20 instance: MIZAN_ODOO_TESTS=1",
    ),
]

MIGRATE = Path(__file__).resolve().parents[1] / "scripts" / "migrate.py"
ODOO_SHELL = ["docker", "compose", "-f", str(COMPOSE_FILE), "exec", "-T", "odoo"]
ODOO_SHELL += ["odoo", "shell", "-d", "mizan20", "--no-http", "--log-level=warn"]
MARKER = "MIZAN_ANALYTICS "
VIEWS = ("v_stock_niveau", "v_ventes_jour", "v_achats_lignes", "v_fournisseurs_perf", "v_commandes_en_cours")
VIEWS += ("v_propositions",)  # 0007: empty on mizan20, which has no mizan_smart_buyer (plan CP-01)
ALL_COMPANIES = (
    "do $$ begin perform set_config('mizan.company_ids', "
    "(select string_agg(id::text, ',') from res_company), true); end $$;\n"
)

STATE = """select jsonb_build_array(
    (select count(*) from pg_namespace where nspname = 'mizan_analytics'),
    (select count(*) from pg_roles where rolname = 'mizan_copilot'),
    (select nspacl::text from pg_namespace where nspname = 'public'));
"""
CATALOG = """select jsonb_build_object(
    'views', (select jsonb_object_agg(relname, jsonb_build_array(relkind, reloptions, relacl::text,
        obj_description(oid, 'pg_class'), pg_get_viewdef(oid)))
        from pg_class where relnamespace = 'mizan_analytics'::regnamespace),
    'columns', (select jsonb_object_agg(c.relname || '.' || a.attname, col_description(c.oid, a.attnum))
        from pg_class c join pg_attribute a on a.attrelid = c.oid and a.attnum > 0
        where c.relnamespace = 'mizan_analytics'::regnamespace),
    'schemas', (select jsonb_object_agg(nspname, jsonb_build_array(nspacl::text,
        obj_description(oid, 'pg_namespace'))) from pg_namespace
        where nspname in ('mizan_analytics', 'public')),
    'role', (select jsonb_build_array(rolcanlogin, rolconfig) from pg_roles where rolname = 'mizan_copilot'));
"""
PRIVILEGES = """select jsonb_build_object(
    'views', (select jsonb_agg(c.relname || ' ' || p) from pg_class c,
        unnest(array['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER']) p
        where c.relnamespace = 'mizan_analytics'::regnamespace
        and has_table_privilege('mizan_copilot', c.oid, p)),
    'odoo_tables', (select count(*) from pg_class where relnamespace = 'public'::regnamespace
        and relkind in ('r', 'v', 'm', 'p', 'f') and (has_table_privilege('mizan_copilot', oid, 'SELECT')
        or has_any_column_privilege('mizan_copilot', oid, 'SELECT'))),
    'create', (select jsonb_agg(has_schema_privilege('mizan_copilot', s, 'CREATE'))
        from unnest(array['mizan_analytics', 'public']) s),
    'databases', jsonb_build_array(has_database_privilege('mizan_copilot', current_database(), 'CONNECT'),
        has_database_privilege('mizan_copilot', current_database(), 'TEMPORARY'),
        has_database_privilege('mizan_copilot', 'postgres', 'CONNECT'),
        has_database_privilege('mizan_copilot', 'template1', 'CONNECT')));
"""
ATTEMPTS = {
    "select 1 from public.purchase_order": "permission denied for table purchase_order",
    "delete from mizan_analytics.v_achats_lignes": 'cannot delete from view "v_achats_lignes"',
    "create table mizan_analytics.t (x int)": "permission denied for schema mizan_analytics",
    "create table public.t (x int)": "permission denied for schema public",
    "select pg_read_file('/etc/passwd')": "permission denied for function pg_read_file",
    "create temp table t (x int)": 'permission denied to create temporary tables in database "mizan20"',
    "set local temp_file_limit = '1GB'": 'permission denied to set parameter "temp_file_limit"',  # 0003
}
# Odd lines and moves of the base go to company 3, quants and deliveries into its warehouse.
TO_COMPANY_3 = """update purchase_order_line set company_id = 3 where id % 2 = 1;
update sale_order_line set company_id = 3 where id % 2 = 1;
update stock_move m set company_id = 3, location_id = w.lot_stock_id from stock_warehouse w
    where w.company_id = 3 and m.id % 2 = 1 and m.state = 'done'
    and m.location_dest_id in (select id from stock_location where usage = 'customer');
update stock_quant q set company_id = 3, location_id = w.lot_stock_id from stock_warehouse w
    where w.company_id = 3 and q.id % 2 = 1
    and q.location_id in (select id from stock_location where warehouse_id is not null);
"""
# Two done deliveries go to the first sale line, the second one turned into a return. The line is sold by the
# dozen, 150 less 20 %, in euros at a rate of 2 to the company currency: montant_ht.
ON_A_SALE_LINE = """update sale_order_line set price_unit = 150, discount = 20, price_reduce_taxexcl = 120,
    product_uom_id = (select id from uom_uom where name ->> 'en_US' = 'Dozens')
    where id = (select min(id) from sale_order_line);
update sale_order set currency_rate = 2, currency_id = (select id from res_currency where name = 'EUR')
    where id = (select order_id from sale_order_line order by id limit 1);
update stock_move set sale_line_id = (select min(id) from sale_order_line)
    where id in (select id from stock_move where state = 'done'
    and location_dest_id in (select id from stock_location where usage = 'customer') order by id limit 2);
update stock_move set location_id = location_dest_id, location_dest_id = location_id
    where id = (select max(id) from stock_move where state = 'done' and sale_line_id = (select min(id)
    from sale_order_line));
"""
# The first two done deliveries ask 1 unit more than they moved, the second one turned into a return: a
# partial delivery and a partial return, the rest refused (plan SIM-06, decision 14). Returns their keys.
PARTIAL = """with partial as (select id from stock_move where state = 'done'
    and location_dest_id in (select id from stock_location where usage = 'customer') order by id limit 2),
returned as (select max(id) as id from partial)
update stock_move m set product_uom_qty = m.product_uom_qty + 1, product_qty = m.product_qty + 1,
    location_id = case when m.id = r.id then m.location_dest_id else m.location_id end,
    location_dest_id = case when m.id = r.id then m.location_id else m.location_dest_id end
from partial, returned r where m.id = partial.id
returning jsonb_build_array(m.date::date, m.product_id, m.company_id);
"""
# The first open sale line and the first open purchase line of the view, before and after their pending moves
# are cancelled: the rest of each line, then the moves cancelled (plan CP-05, decision 2).
OPEN_LINES = """select jsonb_build_object(
    'vue', (select jsonb_agg(jsonb_build_array(type, ligne_id, quantite_restante) order by type)
        from mizan_analytics.v_commandes_en_cours
        where (type, ligne_id) in (('vente', :vente), ('achat', :achat))),
    'reste', jsonb_build_array(
        (select product_uom_qty - qty_delivered from sale_order_line where id = :vente),
        (select product_qty - qty_received from purchase_order_line where id = :achat)));
"""
CANCEL_PENDING = (
    "select min(ligne_id) filter (where type = 'vente') as vente,\n"
    "    min(ligne_id) filter (where type = 'achat') as achat\n"
    "from mizan_analytics.v_commandes_en_cours \\gset\n"
    + OPEN_LINES
    + """with cancelled as (update stock_move set state = 'cancel' where state not in ('done', 'cancel')
    and (sale_line_id = :vente or purchase_line_id = :achat) returning sale_line_id, purchase_line_id)
select jsonb_build_array(count(sale_line_id), count(purchase_line_id)) from cancelled;
"""
    + OPEN_LINES
)
# Quantity moved, in the unit of the product (decision 14 of plan SIM-06).
DONE_MOVES = """select jsonb_agg(jsonb_build_array(m.date::date, m.product_id, m.company_id,
    m.quantity_product_uom, src.usage, dest.usage, src.warehouse_id, dest.warehouse_id, pu.factor, su.factor,
    s.price_reduce_taxexcl, o.currency_rate))
from stock_move m join stock_location src on src.id = m.location_id
join stock_location dest on dest.id = m.location_dest_id
join product_product p on p.id = m.product_id join product_template t on t.id = p.product_tmpl_id
join uom_uom pu on pu.id = t.uom_id left join sale_order_line s on s.id = m.sale_line_id
left join uom_uom su on su.id = s.product_uom_id left join sale_order o on o.id = s.order_id
where m.state = 'done';
"""

SCRIPT = (
    f"MARKER = {MARKER!r}\n"
    + r"""
import json

from odoo import fields

try:
    goods = ("product_id.type", "=", "consu")

    def pending(line):  # sale_stock hides the rest of a line once all its moves are done or cancelled
        return any(move.state not in ("done", "cancel") for move in line.move_ids)

    remaining = [
        ["achat", line.id, line.uom_id._compute_quantity(
            line.product_qty - line.qty_received, line.product_id.uom_id
        )]
        for line in env["purchase.order.line"].search([("order_id.state", "=", "purchase"), goods])
        if pending(line)
    ] + [
        ["vente", line.id, line.product_uom_id._compute_quantity(
            line.product_uom_qty - line.qty_delivered, line.product_id.uom_id
        )]
        for line in env["sale.order.line"].search([("state", "=", "sale"), goods])
        if pending(line)
    ]
    # What Odoo itself shows: the stock widget of a sale line, the receipt status of a purchase order.
    sold = env["sale.order.line"].search([("state", "=", "sale")])
    widget = [line.id for line in sold if line.display_qty_widget]
    receipt = {
        line.id: line.order_id.receipt_status
        for line in env["purchase.order.line"].search([("order_id.state", "=", "purchase")])
    }
    products = env["product.product"].with_context(active_test=False).search([("type", "!=", "service")])
    stock = [
        [product.id, warehouse.id, product.qty_available, product.virtual_available]
        for warehouse in env["stock.warehouse"].with_context(active_test=False).search([])
        for product in products.with_context(warehouse_id=warehouse.id)
        if product.qty_available or product.virtual_available
    ]
    orderpoints = [
        [point.product_id.id, point.warehouse_id.id, point.product_min_qty, point.product_max_qty,
         point.daily_demand]
        for point in env["stock.warehouse.orderpoint"].search([])
    ]
    partners = env["purchase.order.line"].search([]).partner_id
    days = env["ir.config_parameter"].sudo().get_int("purchase_stock.on_time_delivery_days") or 365
    print(MARKER + json.dumps({
        "digits": env["decimal.precision"].precision_get("Product Unit"),
        "today": fields.Date.today().isoformat(),
        "on_time_days": days,
        "on_time": {partner.id: partner.on_time_rate for partner in partners},
        "orderpoints": orderpoints,
        "remaining": [row for row in remaining if row[2] > 0],
        "receipt": receipt,
        "stock": stock,
        "widget": widget,
    }))
finally:
    env.cr.rollback()
"""
)


def read_json(sql: str) -> list:
    """Apply the migrations, run ``sql`` (one JSON value per output line) and roll back."""
    result = run_psql(f"begin;\n{migration_sql()}{sql}rollback;\n")
    assert result.returncode == 0, result.stderr
    return [json.loads(line) for line in result.stdout.splitlines()]


@pytest.fixture(scope="module")
def catalogs():
    """The catalog after the migrations, then after applying them a second time in the same transaction."""
    return read_json(CATALOG + migration_sql() + CATALOG)


@pytest.fixture(scope="module")
def views():
    """Every row of the six views, read as ``mizan_copilot`` with every company passed."""
    queries = "".join(
        f"select coalesce(jsonb_agg(v), '[]') from mizan_analytics.{view} v;\n" for view in VIEWS
    )
    return dict(
        zip(VIEWS, read_json(ALL_COMPANIES + "set local role mizan_copilot;\n" + queries), strict=True)
    )


@pytest.fixture(scope="module")
def odoo():
    result = subprocess.run(
        ODOO_SHELL, input=SCRIPT, capture_output=True, text=True, encoding="utf-8", timeout=300
    )
    assert result.returncode == 0, result.stderr
    line = next((line for line in result.stdout.splitlines() if line.startswith(MARKER)), None)
    assert line is not None, f"no {MARKER.strip()} line in the output of odoo shell:\n{result.stdout}"
    return json.loads(line.removeprefix(MARKER))


def test_migrate_rollback_twice_leaves_the_database_unchanged():
    before = run_psql(STATE).stdout
    for _ in range(2):
        result = subprocess.run(
            [sys.executable, str(MIGRATE), "--rollback"], capture_output=True, timeout=300
        )
        assert result.returncode == 0, result.stderr.decode()
    assert run_psql(STATE).stdout == before


def test_migrations_replay_to_the_same_catalog(catalogs):
    first, second = catalogs
    assert first == second


def test_every_view_and_column_is_documented(catalogs):
    catalog = catalogs[0]
    assert sorted(catalog["views"]) == sorted(VIEWS)
    for name, (kind, options, _, comment, _) in catalog["views"].items():
        assert (kind, options) == ("v", ["security_barrier=true"]), name
        assert comment and comment.strip(), name
    assert all(comment and comment.strip() for comment in catalog["schemas"]["mizan_analytics"][1:])
    assert [column for column, comment in catalog["columns"].items() if not (comment or "").strip()] == []


def test_role_reads_the_views_and_nothing_else(catalogs):
    login, settings = catalogs[0]["role"]
    assert settings == [
        "default_transaction_read_only=on",
        "statement_timeout=5s",
        "search_path=mizan_analytics",
        "temp_file_limit=256MB",
    ]
    if run_psql("select count(*) from pg_roles where rolname = 'mizan_copilot';").stdout.strip() == "0":
        assert login is False  # created NOLOGIN; the prerequisite of lot 2 gives it the login
    reads = "".join(f"select count(*) from mizan_analytics.{view};\n" for view in VIEWS)
    attempts = "".join(f"savepoint s;\n{sql};\nrollback to savepoint s;\n" for sql in ATTEMPTS)
    result = run_psql(
        f"begin;\n{migration_sql()}{PRIVILEGES}set local role mizan_copilot;\n{reads}"
        f"\\set ON_ERROR_STOP 0\n{attempts}rollback;\n"
    )
    assert result.stdout, result.stderr
    privileges, *counts = result.stdout.splitlines()
    assert counts == ["0"] * len(VIEWS)  # readable, and empty while no company is passed
    privileges = json.loads(privileges)
    assert sorted(privileges.pop("views")) == sorted(f"{view} SELECT" for view in VIEWS)
    assert privileges == {
        "odoo_tables": 0,
        "create": [False, False],
        "databases": [True, False, False, False],
    }
    errors = [
        line.removeprefix("ERROR:").strip()
        for line in result.stderr.splitlines()
        if line.startswith("ERROR:")
    ]
    assert errors == list(ATTEMPTS.values())


def test_views_show_only_the_companies_passed():
    settings = [None, "", "1", "3", "1,3"]  # None: the variable is not set
    count = "(select jsonb_build_array(count(*), coalesce(jsonb_agg(distinct societe_id), '[]')) from {})"
    query = ", ".join(f"'{view}', " + count.format(f"mizan_analytics.{view}") for view in VIEWS)
    script = TO_COMPANY_3 + "set local role mizan_copilot;\n"
    for setting in settings:
        script += "" if setting is None else f"set local mizan.company_ids = '{setting}';\n"
        script += f"select jsonb_build_object({query});\n"
    seen = dict(zip(map(str, settings), read_json(script), strict=True))
    for view in VIEWS:
        counts = {setting: seen[setting][view][0] for setting in seen}
        companies = {setting: sorted(seen[setting][view][1]) for setting in seen}
        assert counts["None"] == counts[""] == 0, view
        if view == "v_propositions":  # its companies are checked on mizan20_demo: test_propositions_odoo.py
            assert set(counts.values()) == {0}
            continue
        assert (companies["1"], companies["3"], companies["1,3"]) == ([1], [3], [1, 3]), view
        assert counts["1"] + counts["3"] == counts["1,3"], view


def test_stock_levels_and_orderpoints_match_odoo(views, odoo):
    tolerance = 10 ** -odoo["digits"]  # Odoo rounds quantities to the precision 'Product Unit', views do not
    rows = {(row["article_id"], row["entrepot_id"]): row for row in views["v_stock_niveau"]}
    expected = {(product, warehouse): values for product, warehouse, *values in odoo["stock"]}
    assert expected
    for key in rows.keys() | expected.keys():
        row = rows.get(key, {"stock_en_main": 0, "stock_previsionnel": 0})
        actual = [row["stock_en_main"], row["stock_previsionnel"]]
        assert actual == pytest.approx(expected.get(key, [0, 0]), abs=tolerance), key
    orderpoints = {
        key: [row["stock_min"], row["stock_max"], row["demande_journaliere"]] for key, row in rows.items()
    }
    assert {key: values for key, values in orderpoints.items() if values[0] is not None} == {
        (product, warehouse): values for product, warehouse, *values in odoo["orderpoints"]
    }


def test_on_time_rate_matches_odoo(views, odoo):
    cutoff = date.fromisoformat(odoo["today"]) - timedelta(days=odoo["on_time_days"])
    received = [
        line
        for line in views["v_achats_lignes"]
        if line["etat"] == "purchase" and line["quantite_recue"] != 0 and line["date_promise"] is not None
    ]
    totals = defaultdict(lambda: [0.0, 0.0])
    for line in received:
        if date.fromisoformat(line["date_commande"]) > cutoff:
            totals[line["fournisseur_id"]][0] += line["quantite_a_temps"]
            totals[line["fournisseur_id"]][1] += line["quantite_commandee"]
    rates = {
        str(partner): 100 * on_time / ordered for partner, (on_time, ordered) in totals.items() if ordered
    }
    assert any(rate >= 0 for rate in odoo["on_time"].values())
    assert odoo["on_time"] == pytest.approx({partner: rates.get(partner, -1) for partner in odoo["on_time"]})
    months = defaultdict(lambda: [0, 0.0, 0.0])  # the months of v_fournisseurs_perf add up their lines
    for line in received:
        month = months[line["societe_id"], line["fournisseur_id"], line["date_commande"][:7] + "-01"]
        month[:] = [month[0] + 1, month[1] + line["quantite_a_temps"], month[2] + line["quantite_commandee"]]
    perf = {
        (row["societe_id"], row["fournisseur_id"], row["mois"]): row for row in views["v_fournisseurs_perf"]
    }
    assert perf.keys() == months.keys()
    for key, (count, on_time, ordered) in months.items():
        row = perf[key]
        assert [row["lignes_recues"], row["quantite_a_temps"], row["quantite_commandee"]] == pytest.approx(
            [count, on_time, ordered]
        ), key
        assert row["taux_ponctualite"] == pytest.approx(100 * on_time / ordered), key


def test_remaining_quantities_match_odoo(views, odoo):
    rows = {(row["type"], row["ligne_id"]): row["quantite_restante"] for row in views["v_commandes_en_cours"]}
    expected = {(kind, line): quantity for kind, line, quantity in odoo["remaining"]}
    assert {kind for kind, _ in expected} == {"achat", "vente"}
    assert rows == pytest.approx(expected, abs=10 ** -odoo["digits"])
    # The same lines as Odoo's own fields: a sale line open exactly when its stock widget shows, a purchase
    # line only on an order Odoo still expects to receive.
    assert {line for kind, line in rows if kind == "vente"} == set(odoo["widget"])
    assert {odoo["receipt"][str(line)] for kind, line in rows if kind == "achat"} <= {"pending", "partial"}


def test_a_line_whose_pending_moves_are_cancelled_leaves_the_view_with_the_same_rest():
    before, cancelled, after = read_json(ALL_COMPANIES + CANCEL_PENDING)
    assert [kind for kind, _, rest in before["vue"] if rest > 0] == ["achat", "vente"]
    assert all(count > 0 for count in cancelled)  # each line had pending moves
    assert after["vue"] is None  # Odoo no longer shows them open
    assert all(
        rest > 0 for rest in after["reste"]
    )  # though their rest, which 0002 kept them on, is unchanged


def test_daily_sales_and_amounts_match_an_independent_count():
    read = "select coalesce(jsonb_agg(v), '[]') from mizan_analytics.v_ventes_jour v;\n"
    moves, view = read_json(
        ON_A_SALE_LINE + DONE_MOVES + ALL_COMPANIES + "set local role mizan_copilot;\n" + read
    )
    expected = defaultdict(lambda: [0.0, 0.0, None])
    priced = []
    for day, product, company, quantity, source, destination, source_wh, dest_wh, *sale in moves:
        product_factor, line_factor, price, rate = sale
        sides = [(source_wh, 1)] * (destination == "customer") + [(dest_wh, -1)] * (source == "customer")
        for warehouse, sign in sides:  # a delivery leaves a warehouse, a return comes back to one
            row = expected[day, product, company, warehouse]
            row[sign < 0] += quantity
            if price is not None:  # sale.report: price per line unit, uom_ratio, order_rate (1 if unset)
                row[2] = (row[2] or 0) + sign * quantity * price * product_factor / line_factor / (rate or 1)
                priced.append((sign, line_factor != product_factor, rate))
    assert sorted(priced) == [(-1, True, 2), (1, True, 2)]  # one delivery, one return, dozens, rate 2
    rows = {(r["jour"], r["article_id"], r["societe_id"], r["entrepot_id"]): r for r in view}
    assert expected and rows.keys() == expected.keys()
    for key, (delivered, returned, amount) in expected.items():
        row = rows[key]
        actual = [row["quantite_livree"], row["quantite_retournee"], row["quantite_nette"], row["montant_ht"]]
        assert actual == pytest.approx([delivered, returned, delivered - returned, amount]), key


def test_a_partial_delivery_or_return_counts_the_quantity_moved_not_the_demand():
    read = "select coalesce(jsonb_agg(v), '[]') from mizan_analytics.v_ventes_jour v;\n"
    *partial, moves, view = read_json(
        PARTIAL + DONE_MOVES + ALL_COMPANIES + "set local role mizan_copilot;\n" + read
    )
    assert len(partial) == 2
    expected, actual = defaultdict(lambda: [0.0, 0.0]), defaultdict(lambda: [0.0, 0.0])
    for day, product, company, moved, source, destination, *_ in moves:
        sides = expected[day, product, company]
        sides[:] = [sides[0] + moved * (destination == "customer"), sides[1] + moved * (source == "customer")]
    for row in view:  # summed over the warehouses
        sides = actual[row["jour"], row["article_id"], row["societe_id"]]
        sides[:] = [sides[0] + row["quantite_livree"], sides[1] + row["quantite_retournee"]]
    for key in map(tuple, partial):
        assert actual[key] == pytest.approx(expected[key]), key
