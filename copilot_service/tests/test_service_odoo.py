"""Questions pré-remplies of CP-06 on ``mizan20_hist`` (plan HITL-02-CP-06, lot 2, step 2.1).

Skipped unless ``MIZAN_ODOO_TESTS=1``. Read only: each query runs in the sandbox, as ``mizan_copilot``, in a
read-only transaction rolled back. The article and the supplier are those of company 1 with the most history;
the day of the questions is the last of the history of SIM-06, so that no test depends on the day it runs.
Nothing but counts is compared or shown.
"""

import os
from datetime import date

import pytest
from mizan_text2sql import sandbox
from mizan_text2sql.service import context, engines
from psycopg.conninfo import make_conninfo

pytestmark = [
    pytest.mark.odoo,
    pytest.mark.skipif(
        os.environ.get("MIZAN_ODOO_TESTS") != "1",
        reason="needs mizan20_hist and MIZAN_COPILOT_DSN (prerequisite of Marc): MIZAN_ODOO_TESTS=1",
    ),
]

BASE = "mizan20_hist"
TODAY = date(2026, 10, 31)  # the last day of the history of SIM-06
ARTICLE = """select o.article_id from v_commandes_en_cours o
where o.article_id in (
    select article_id from v_ventes_jour where jour > date '2026-09-01' and jour <= date '2026-10-31')
group by o.article_id order by count(*) desc, o.article_id limit 1"""
SUPPLIER = """select fournisseur_id from v_fournisseurs_perf where mois >= date '2025-11-01'
group by fournisseur_id order by sum(lignes_recues) desc, fournisseur_id limit 1"""


@pytest.fixture(scope="module")
def run():
    return engines.Sandbox(make_conninfo(sandbox.copilot_dsn(), dbname=BASE))


@pytest.fixture(scope="module")
def ids(run):
    """The article and the supplier of company 1 with the most history, by their identifiers only."""
    product, supplier = run(ARTICLE, [1]).rows, run(SUPPLIER, [1]).rows
    assert product and supplier, "no article or supplier of company 1 with history in mizan20_hist"
    return {"product_id": product[0][0], "supplier_id": supplier[0][0]}


def witness(sql: str) -> str:
    """The same query, restricted to company 1 by hand: each of its conditions starts with a view's column."""
    assert sql.count("where ") >= 1
    return sql.replace("where ", "where societe_id = 1 and ")


@pytest.mark.parametrize("preset", [preset.id for preset in context.PRESETS])
def test_each_question_gives_rows_of_company_1_only(run, ids, preset):
    sql = context.preset_sql(preset, today=TODAY, **ids)
    mine = run(sql, [1])
    if preset == "historique_decisions":  # mizan20_hist has no proposal: see test_propositions_odoo.py
        assert mine.rows == [] and "quantite_proposee" in mine.columns
        return
    assert mine.rows and not mine.truncated
    assert all(value is not None for value in mine.rows[0][:1])
    assert run(witness(sql), [1, 3]).rows == mine.rows  # what company 1 sees, and nothing of company 3


def test_company_3_holds_history_of_the_same_article_so_that_the_filter_is_tested(run, ids):
    differ = []
    for preset in context.PRESETS:
        sql = context.preset_sql(preset.id, today=TODAY, **ids)
        differ.append(run(sql, [1, 3]).rows != run(sql, [1]).rows)
    assert any(differ)


@pytest.mark.parametrize("preset", [preset.id for preset in context.PRESETS])
def test_each_question_runs_on_the_day_it_is_asked(run, ids, preset):
    result = run(context.preset_sql(preset, **ids), [1])
    assert not result.truncated
