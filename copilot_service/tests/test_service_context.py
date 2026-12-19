"""Questions pré-remplies of CP-06: five fixed queries by article and supplier (plan HITL-02-CP-06, dec. 8;
plan CP-01, decision 7).

Pure tests: each query passes the analysis of the sandbox; an identifier that is not a positive integer is
refused before any query is written; without a supplier, the question on its reliability is not proposed.
"""

from datetime import date

import pytest
import sqlglot
from mizan_text2sql import sandbox
from mizan_text2sql.service import context

IDS = {"product_id": 12, "supplier_id": 7}


@pytest.mark.parametrize("today", [None, date(2026, 10, 31)])
@pytest.mark.parametrize("preset", [preset.id for preset in context.PRESETS])
def test_each_query_passes_the_analysis_of_the_sandbox(preset, today):
    sql = context.preset_sql(preset, today=today, **IDS)
    regenerated = sandbox.analyse(sql)
    assert "mizan_analytics" in regenerated


def test_the_five_questions_are_those_of_decision_8_then_the_decisions_on_the_article():
    assert [preset.id for preset in context.PRESETS] == [
        "ventes-8-semaines",
        "fiabilite-fournisseur",
        "commandes-en-cours",
        "couverture-stock",
        "historique_decisions",
    ]
    views = {preset.id: preset.views for preset in context.PRESETS}
    assert views == {
        "ventes-8-semaines": ("v_ventes_jour",),
        "fiabilite-fournisseur": ("v_fournisseurs_perf",),
        "commandes-en-cours": ("v_commandes_en_cours",),
        "couverture-stock": ("v_stock_niveau", "v_ventes_jour"),
        "historique_decisions": ("v_propositions",),
    }
    for preset in context.PRESETS:
        regenerated = sandbox.analyse(context.preset_sql(preset.id, **IDS))
        assert {view for view in sandbox.VIEWS if view in regenerated} == set(preset.views), preset.id


def test_five_questions_with_both_identifiers():
    found = context.questions(**IDS)
    assert len(found) == 5 and all(preset.question for preset in found)


def test_the_history_of_the_decisions_is_the_last_ten_proposals_of_the_article():
    """Plan CP-01, decision 7: their date, quantity, confidence, state, final quantity and reason."""
    sql = context.preset_sql("historique_decisions", product_id=12, supplier_id=7)
    tree = sqlglot.parse_one(sql, read="postgres")
    assert tree.named_selects == [
        "date_proposition",
        "quantite_proposee",
        "confiance",
        "etat",
        "quantite_finale",
        "motif",
    ]
    assert "where article_id = 12" in sql
    assert sql.endswith("order by date_proposition desc, proposition_id desc\nlimit 10")


def test_without_a_supplier_the_reliability_is_not_proposed():
    assert [preset.id for preset in context.questions(product_id=12)] == [
        "ventes-8-semaines",
        "commandes-en-cours",
        "couverture-stock",
        "historique_decisions",
    ]
    assert [preset.id for preset in context.questions(supplier_id=7)] == ["fiabilite-fournisseur"]
    assert context.questions() == []


@pytest.mark.parametrize("value", ["12", 12.0, 1.5, True, 0, -3, "12; drop view v_stock_niveau"])
def test_an_identifier_that_is_not_a_positive_integer_is_refused(value):
    with pytest.raises(context.InvalidContext):
        context.preset_sql("ventes-8-semaines", product_id=value)
    with pytest.raises(context.InvalidContext):
        context.preset_sql("fiabilite-fournisseur", supplier_id=value)
    with pytest.raises(context.InvalidContext):
        context.questions(product_id=value)


def test_a_missing_identifier_or_an_unknown_question_is_refused():
    with pytest.raises(context.InvalidContext, match="product_id"):
        context.preset_sql("couverture-stock", supplier_id=7)
    with pytest.raises(context.InvalidContext, match="product_id"):
        context.preset_sql("historique_decisions", supplier_id=7)
    with pytest.raises(context.InvalidContext, match="supplier_id"):
        context.preset_sql("fiabilite-fournisseur", product_id=12)
    with pytest.raises(context.InvalidContext, match="inconnue"):
        context.preset_sql("marges", **IDS)


def test_the_identifier_is_written_as_an_integer_and_the_day_as_a_date():
    sql = context.preset_sql("ventes-8-semaines", product_id=12, today=date(2026, 10, 31))
    assert "article_id = 12" in sql and "date '2026-10-31'" in sql and "current_date" not in sql
    assert "current_date" in context.preset_sql("ventes-8-semaines", product_id=12)
    assert "fournisseur_id = 7" in context.preset_sql("fiabilite-fournisseur", supplier_id=7)
