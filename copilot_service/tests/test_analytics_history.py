"""Views of ``mizan_analytics`` on ``mizan20_hist``: 24 months of SIM-06 in companies 1 and 3 (plan SIM-06).

Lot 3. Skipped unless ``MIZAN_ODOO_TESTS=1``. To run once ``migrate.py --base mizan20_hist`` has committed the
migrations there: the tests read the views as they are in the base, by psql in the ``db`` container, as the
owner ``odoo``, in a read-only transaction rolled back. They write nothing and never connect as
``mizan_copilot``.

The views do not filter ``SIM06/``: by company, product and month, they hold the history and the moves of the
demonstration, the columns ``*_odoo`` and ``*_other`` of ``docs/resultats/sim06-historique.csv``. Every value
compared is dated: no test depends on the day it runs.
"""

import csv
import json
import os
from collections import Counter
from pathlib import Path

import pytest
from mizan_sim.history import PurchaseOrder, builtin_history_spec, simulate_history
from mizan_sim.injection import purchase_ref
from mizan_text2sql.migrations import run_psql
from mizan_text2sql.sandbox import VIEWS

pytestmark = [
    pytest.mark.odoo,
    pytest.mark.skipif(
        os.environ.get("MIZAN_ODOO_TESTS") != "1",
        reason="needs the local Odoo 20 instance: MIZAN_ODOO_TESTS=1",
    ),
]

BASE = "mizan20_hist"
HISTORY = Path(__file__).resolve().parents[2] / "docs" / "resultats" / "sim06-historique.csv"
COMPANIES = "set local mizan.company_ids = '1,3';\n"  # the companies of the history; 2 stays empty
SALES = "select coalesce(jsonb_agg(v), '[]') from mizan_analytics.v_ventes_jour v;\n"
# The external key of the purchase of each line, which the view does not show.
LINES = """select coalesce(jsonb_agg(to_jsonb(v) || jsonb_build_object('cle', o.partner_ref)), '[]')
from mizan_analytics.v_achats_lignes v join purchase_order_line l on l.id = v.ligne_id
join purchase_order o on o.id = l.order_id;
"""
# Each open line with the external key of its order: SIM06/... for the history, none or another for the demo.
OPEN = """select coalesce(jsonb_agg(jsonb_build_array(v.type, coalesce(so.client_order_ref, po.partner_ref))),
    '[]')
from mizan_analytics.v_commandes_en_cours v
left join sale_order_line sl on v.type = 'vente' and sl.id = v.ligne_id
left join sale_order so on so.id = sl.order_id
left join purchase_order_line pl on v.type = 'achat' and pl.id = v.ligne_id
left join purchase_order po on po.id = pl.order_id;
"""
RIGHTS = """select jsonb_build_array(
    has_database_privilege('mizan_copilot', current_database(), 'CONNECT'),
    has_database_privilege('mizan_copilot', current_database(), 'TEMPORARY'),
    has_database_privilege('mizan_copilot', current_database(), 'CREATE'),
    has_schema_privilege('mizan_copilot', 'public', 'CREATE'),
    has_schema_privilege('mizan_copilot', 'mizan_analytics', 'CREATE'),
    (select count(*) from pg_database d, aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) a
        where d.datname = current_database() and a.grantee = 0));
"""


@pytest.fixture(scope="module", autouse=True)
def history_injected():
    """Skip on an instance without the copy: the history of SIM-06 is not injected there."""
    if run_psql(f"select count(*) from pg_database where datname = '{BASE}';\n").stdout.strip() != "1":
        pytest.skip(f"no base {BASE} on this instance")


def read_json(sql: str) -> list:
    """Run ``sql`` on ``mizan20_hist`` in a read-only transaction rolled back (one JSON value per line)."""
    result = run_psql(f"begin read only;\n{sql}rollback;\n", database=BASE)
    assert result.returncode == 0, result.stderr
    return [json.loads(line) for line in result.stdout.splitlines()]


@pytest.fixture(scope="module")
def history() -> dict[tuple[int, int, str], dict[str, float]]:
    """The columns of the CSV by company, product and month."""
    with HISTORY.open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    return {
        (int(row["company_id"]), int(row["product_id"]), row["month"]): {
            column: float(value) for column, value in row.items() if column.endswith(("_odoo", "_other"))
        }
        for row in rows
    }


@pytest.fixture(scope="module")
def views() -> tuple[list[dict], list[dict]]:
    sales, lines = read_json(COMPANIES + SALES + LINES)
    return sales, lines


@pytest.fixture(scope="module")
def simulated():
    return simulate_history(builtin_history_spec())


def test_daily_sales_add_up_to_the_units_delivered_each_month(views, history):
    products = {product for _, product, _ in history}
    delivered = Counter()
    for row in views[0]:
        if row["article_id"] in products:
            delivered[row["societe_id"], row["article_id"], row["jour"][:7]] += row["quantite_livree"]
    assert delivered.keys() <= history.keys()
    assert {key: delivered[key] for key in history} == {
        key: row["delivered_odoo"] + row["delivered_other"] for key, row in history.items()
    }


def test_purchase_lines_add_up_to_the_units_received_and_the_lateness_drawn(views, history, simulated):
    orders = [event for event in simulated.events if isinstance(event, PurchaseOrder)]
    drawn = {purchase_ref(simulated, order): order.lateness for order in orders if order.received}
    products = {product for _, product, _ in history}
    received, late, lateness, still_open = Counter(), Counter(), {}, set()
    for line in views[1]:
        key = (line["societe_id"], line["article_id"], (line["date_reception"] or "")[:7])
        if line["article_id"] in products and line["date_reception"]:
            received[key] += line["quantite_recue"]  # month of the receipt
        if (line["cle"] or "").startswith("SIM06/"):
            if line["date_reception"] is None:
                still_open.add(line["cle"])
            else:
                lateness[line["cle"]] = line["retard_jours"]
                late[key] += line["retard_jours"]
    assert received.keys() <= history.keys()
    assert {key: received[key] for key in history} == {
        key: row["received_odoo"] + row["received_other"] for key, row in history.items()
    }
    assert lateness == drawn  # each receipt of the history, as late as drawn
    assert {key: late[key] for key in history} == {key: row["late_days_odoo"] for key, row in history.items()}
    assert still_open == {purchase_ref(simulated, order) for order in orders if not order.received}
    assert len(still_open) == 3


def test_only_the_lines_odoo_shows_open_are_in_progress(simulated):
    """A line is open while one of its moves is neither done nor cancelled (0005, plan CP-05, decision 2).

    The rest of a SIM06/ sale was refused or cancelled: no move is pending, Odoo shows the order delivered.
    """
    (lines,) = read_json(COMPANIES + OPEN)
    history = sorted(line for line in lines if (line[1] or "").startswith("SIM06/"))
    still_open = [
        purchase_ref(simulated, e)
        for e in simulated.events
        if isinstance(e, PurchaseOrder) and not e.received
    ]
    assert history == sorted(["achat", ref] for ref in still_open)  # no sale, one line per open purchase
    assert len(still_open) == 3
    demo = Counter(kind for kind, ref in lines if not (ref or "").startswith("SIM06/"))
    assert demo == {"vente": 36, "achat": 7}


def test_the_views_show_nothing_in_company_2():
    counts = read_json(
        "set local mizan.company_ids = '2';\n"
        + "".join(f"select count(*) from mizan_analytics.{view};\n" for view in VIEWS)
    )
    assert counts == [0] * len(VIEWS)


def test_the_copy_has_the_rights_of_mizan20_back():
    """``CREATE DATABASE ... TEMPLATE`` does not copy them: the migration 0001, replayed on the copy, does."""
    (rights,) = read_json(RIGHTS)
    connect, temporary, create, *schemas, public = rights
    assert (connect, temporary, create, schemas) == (True, False, False, [False, False])
    assert public == 0  # PUBLIC has no right left on the base, CONNECT included
