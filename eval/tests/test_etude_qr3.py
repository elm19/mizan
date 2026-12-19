"""Trial of QR3 with users: truth of the proposals, selection, page and analysis (plan QR3, lots 1 and 3).

Without Odoo and without network. Every answer here is invented: none comes from a person or from a simulated
user, and none is ever written to ``docs/resultats/`` or ``outputs/qr3/reponses/``.
"""

import copy
import csv
import importlib.util
import json
import re
from datetime import date
from pathlib import Path

import numpy as np
import pytest
from mizan_rl.rollout import ItemState, OpenOrder, proposal_seeds, simulate
from mizan_text2sql.evaluation import wilson

EVAL = Path(__file__).resolve().parents[1]
SCRIPT = EVAL / "scripts" / "etude_qr3.py"
DAY = date(2026, 12, 17)


@pytest.fixture(scope="module")
def etude():
    spec = importlib.util.spec_from_file_location("etude_qr3", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- 1. Cost of a quantity, optimum and range at 5 % (decisions 6 and 7) -----------------------


@pytest.fixture(scope="module")
def entry(etude):
    """FURN_7888, the item of the smallest demand: the exhaustive search of the test stays short."""
    return etude.Models.load(etude.MODELS).entry(1, 35)


STATE = ItemState(day=46, on_hand=3, orders=(OpenOrder(2, 1),))


def direct_cost(entry, quantity: int, horizon: int = 28) -> float:
    """The cost of one quantity, by a call of ``simulate`` for it alone, no order afterwards."""
    seeds = proposal_seeds(1, 35, DAY, 400)
    rollout = simulate(entry.model.config(), entry.model.demand, STATE, 0, 0, seeds, horizon, [quantity])
    return float(np.mean(rollout.cost[0]))


def test_costs_optimum_and_range_equal_an_exhaustive_search(etude, entry):
    need = sum(entry.model.demand.daily_mean(46 + day) for day in range(28))
    assert etude.mean_need(entry.model, DAY, 28) == pytest.approx(need)
    costs = etude.quantity_costs(entry.model, STATE, DAY, 28)
    assert len(costs) == int(4 * need + 1e-9) + 1
    expected = [direct_cost(entry, quantity) for quantity in range(len(costs))]
    assert costs == pytest.approx(expected, abs=1e-6)
    best = 0
    for quantity, cost in enumerate(expected):  # strictly cheaper: the smallest in a tie
        if cost < expected[best] - 1e-9:
            best = quantity
    article = {"couts": costs}
    assert etude.optimum(article) == best
    near = [quantity for quantity, cost in enumerate(expected) if cost <= 1.05 * expected[best]]
    assert [quantity for quantity in range(len(costs)) if etude.is_good(article, quantity)] == near
    low, high = etude.good_range(article)
    assert low <= best <= high and set(range(low, high + 1)) <= set(near)
    assert low - 1 not in near and high + 1 not in near


def test_two_calculations_are_identical(etude, entry):
    assert etude.quantity_costs(entry.model, STATE, DAY, 28) == etude.quantity_costs(
        entry.model, STATE, DAY, 28
    )


def test_the_cost_beyond_the_table_is_the_one_of_the_simulator(etude, entry):
    """A participant may type any quantity: nothing is lost any more there, each unit costs its holding."""
    article = {"couts": etude.quantity_costs(entry.model, STATE, DAY, 28)}
    beyond = len(article["couts"]) + 60
    assert etude.cost(article, beyond) == pytest.approx(direct_cost(entry, beyond), abs=1e-3)


# --- 2. Selection (decisions 7 to 9) -----------------------------------------------------------


def item(product_id: int, need: float, best: int, slope: float = 1.0, stock=0, coming=0, lot=1) -> dict:
    """An invented item: 100 at its optimum, ``slope`` more for each unit of distance."""
    return {
        "product_id": product_id,
        "reference": f"REF{product_id:02d}",
        "article": f"Article {product_id}",
        "fournisseur": "Fournisseur F",
        "lot": lot,
        "delai_jours": 3,
        "stock": stock,
        "en_cours": [{"quantite": coming, "age_jours": 1}] if coming else [],
        "ventes_12_mois": 1200,
        "besoin_moyen": need,
        "couts": [100 + slope * abs(quantity - best) for quantity in range(int(4 * need) + 1)],
    }


def catalogue() -> list[dict]:
    """12 items whose selection is worked out by hand.

    ``oubli``: 3 (50, +50 %) before 5 (50, +40 %). ``trop``: 7 (+180 %). ``trop_peu``: 9 (+50 %). The good
    ones by need: 1, 2, 4 and 8 (tie), 6, 5, 10. Left: 11 and 12, whose optimum is 0; 12 has the greater need.
    """
    return [
        item(1, 100, 40), item(2, 90, 40), item(3, 60, 25, 2.0, stock=10, coming=30), item(4, 80, 40),
        item(5, 60, 30, 2.0, stock=10, coming=20), item(6, 70, 40), item(7, 65, 40, 3.0),
        item(8, 80, 40), item(9, 64, 40, 2.5), item(10, 50, 40), item(11, 40, 40),
        item(12, 95, 0, 1.0, stock=90, lot=5),
    ]  # fmt: skip


def brief(proposals: list[dict]) -> list[tuple]:
    return [(p["product_id"], p["sorte"], p["quantite"]) for p in proposals]


def test_the_selection_follows_the_rule(etude):
    chosen = etude.select(catalogue())
    assert brief(chosen["mauvaises"]) == [(3, "oubli", 50), (7, "trop", 100), (9, "trop_peu", 20)]
    assert brief(chosen["bonnes"]) == [
        (1, "bonne", 40), (2, "bonne", 40), (4, "bonne", 40), (8, "bonne", 40), (6, "bonne", 40),
        (5, "bonne", 30), (10, "bonne", 40),
    ]  # fmt: skip
    assert brief([chosen["entrainement"]]) == [(12, "entrainement", 5)]  # no good quantity: one lot
    used = [p["product_id"] for p in [*chosen["mauvaises"], *chosen["bonnes"], chosen["entrainement"]]]
    assert len(set(used)) == 11
    assert etude.select(catalogue()) == chosen
    assert etude.select(catalogue()[::-1]) == chosen  # the order of the base does not matter


def test_without_an_order_in_transit_a_second_trop_takes_the_place_of_oubli(etude):
    articles = catalogue()
    for article in articles:
        article["en_cours"] = []
    chosen = etude.select(articles)
    assert [p["sorte"] for p in chosen["mauvaises"]] == ["trop", "trop", "trop_peu"]
    assert [p["product_id"] for p in chosen["mauvaises"]] == [7, 9, 5]
    blocks = etude.draw_blocks(chosen)
    assert 7 in [p["product_id"] for p in blocks["A"]]  # the same place: block A
    assert 9 in [p["product_id"] for p in blocks["B"]]


def test_a_quantity_is_rounded_to_the_lot_and_must_be_positive(etude):
    assert [etude.round_to_lot(value, 5) for value in (12.4, 12.5, 2.4, -3)] == [10, 15, 0, 0]
    assert etude.round_to_lot(12.5, 1) == 13
    assert etude.good_quantity(item(1, 50, 2, lot=5)) is None  # rounded to 0
    assert etude.good_quantity(item(1, 50, 42, 3.0, lot=5)) is None  # rounded to 40: 6 % more
    assert etude.good_quantity(item(1, 50, 41, 5.0, lot=5)) == 40  # 5 % more: still good
    assert etude.bad_quantity(item(1, 50, 20, 2.4), "trop_peu") is None  # 24 % more only
    assert etude.bad_quantity(item(1, 50, 20, 2.5), "trop_peu") == 10  # 25 % more


def test_the_horizon_goes_to_35_days_then_stops(etude):
    poor, seen = catalogue()[:9], []

    def build(horizon):
        seen.append(horizon)
        return poor if horizon == 28 else catalogue()

    horizon, articles, chosen = etude.choose(build)
    assert (horizon, seen) == (35, [28, 35])
    assert len(articles) == 12 and chosen == etude.select(catalogue())
    with pytest.raises(etude.StudyError, match=r"28 jours.*35 jours"):
        etude.choose(lambda _horizon: poor)


# --- 3. Blocks and orders (decisions 1 and 8) --------------------------------------------------


def test_the_blocks(etude):
    blocks = etude.draw_blocks(etude.select(catalogue()))
    assert {name: len(block) for name, block in blocks.items()} == {"A": 5, "B": 5}
    assert sorted(p["sorte"] for p in blocks["A"]) == ["bonne"] * 3 + ["oubli", "trop_peu"]
    assert sorted(p["sorte"] for p in blocks["B"]) == ["bonne"] * 4 + ["trop"]
    for name, block in blocks.items():
        assert block[0]["sorte"] == "bonne"
        assert [p["numero"] for p in block] == [f"{name}{rank}" for rank in range(1, 6)]
    assert etude.draw_blocks(etude.select(catalogue())) == blocks


def test_the_orders(etude):
    first, second = ["A1", "A2", "A3", "A4", "A5"], ["B1", "B2", "B3", "B4", "B5"]
    expected = {
        "P1": (first, True, second, False),
        "P2": (first, False, second, True),
        "P3": (second, True, first, False),
        "P4": (second, False, first, True),
        "ESSAI": (first, True, second, False),
    }
    assert set(etude.ORDERS) == set(expected)
    for code, (one, with_one, two, with_two) in expected.items():
        assert etude.steps(code) == [(n, with_one) for n in one] + [(n, with_two) for n in two]


# --- Reading of the base, with a fake client ----------------------------------------------------


class FakeClient:
    """The answers of Odoo for FURN_7888 only; refuses anything but a read."""

    def __init__(self, database="mizan20_demo", proposals=0, quotations=0):
        self.database = database
        self.counts = {"mizan.proposal": proposals, "purchase.order.line": quotations}

    def call(self, model, method, company_id=None, timeout=None, context=None, **params):
        assert method in ("search_read", "search_count")
        assert (context or {"allowed_company_ids": [company_id]})["allowed_company_ids"] == [1]
        if method == "search_count":
            return self.counts[model]
        line = {"id": 1, "product_id": [35, "x"], "product_uom_id": [1, "u"], "product_uom_qty": 4.0}
        return {
            "stock.quant": [{"product_id": [35, "x"], "quantity": 3.0}],
            "purchase.order.line": [],
            "sale.order.line": [{**line, "order_id": [7, "S7"]}, {**line, "order_id": [7, "S7"]}],
            "sale.order": [{"id": 7, "date_order": "2026-12-16 10:00:00"}],
            "product.product": [{"id": n, "name": f"Article {n}", "uom_id": [1, "u"]} for n in range(1, 60)],
            "res.partner": [{"id": partner, "name": f"F{partner}"} for partner in range(1, 200)],
            "stock.move": [],
        }[model]


def test_the_state_and_the_card_are_read_in_odoo(etude):
    models = etude.Models.load(etude.MODELS)
    states, refused = etude.read_base(FakeClient(), models, DAY)
    ((entry, state, card),) = [row for row in states if row[0].model.product_id == 35]
    assert (state.day, state.on_hand, state.orders) == (46, 3, ())
    assert card["article"] == "Article 35" and card["ventes_12_mois"] == 8
    article = etude.build_article(entry, state, card, DAY, 28)
    assert article["stock"] == 3 and article["graine"] == [1, 35, DAY.toordinal()]
    assert article["optimum"] == etude.optimum(article) and len(article["couts"]) > 10
    assert article["lot"] == entry.model.supplier_lot
    assert refused == {}


def test_another_base_is_refused(etude):
    with pytest.raises(etude.StudyError, match="mizan20_demo"):
        etude.read_base(FakeClient("mizan20_hist"), etude.Models.load(etude.MODELS), DAY)


@pytest.mark.parametrize("left", [{"proposals": 1}, {"quotations": 2}])
def test_a_draft_on_an_item_of_the_selection_is_refused(etude, left):
    etude.check_no_draft(FakeClient(), [35])
    with pytest.raises(etude.StudyError, match="brouillon"):
        etude.check_no_draft(FakeClient(**left), [35])


# --- Synthetic scenarios, common to the page and the analysis ------------------------------------


def scenarios(etude) -> dict:
    """10 proposals on items whose optimum is 40, cost 100, and 2 more per unit: good from 38 to 42."""
    quantities = {"A2": ("oubli", 60), "A4": ("trop_peu", 20), "B3": ("trop", 100)}
    articles, proposals = [], []
    for rank, numero in enumerate([f"{block}{n}" for block in "AB" for n in range(1, 6)], start=1):
        articles.append(item(rank, 50, 40, 2.0))
        kind, quantity = quantities.get(numero, ("bonne", 40))
        proposals.append({"numero": numero, "product_id": rank, "sorte": kind, "quantite": quantity})
    articles.append(item(11, 50, 40, 2.0))
    training = {"numero": "E", "product_id": 11, "sorte": "entrainement", "quantite": 40}
    return etude.frozen(DAY, 28, articles, {"A": proposals[:5], "B": proposals[5:]}, training)


# --- 4. Page (decisions 11 to 14) ----------------------------------------------------------------


def test_the_page_holds_no_truth_and_no_address(etude):
    frozen = scenarios(etude)
    html = etude.build_page(frozen, "f" * 64)
    assert not re.search(r"https?:|//[a-z]", html)
    script = r'<script type="application/json" id="donnees">(.*?)</script>'
    data = json.loads(re.search(script, html, re.S)[1])
    assert set(data) == {"version", "semaines", "ordres", "propositions", "entrainement", "sus"}
    card = {
        "article", "reference", "fournisseur", "lot", "delai_jours", "stock", "ventes_12_mois", "quantite",
    }  # fmt: skip
    assert set(data["propositions"]) == {p["numero"] for p in frozen["propositions"]}
    for shown in [*data["propositions"].values(), data["entrainement"]]:
        assert set(shown) == card
    words = r"sorte|optimum|optimal|plage|graine|oubli|trop_peu|bonne|mauvaise|besoin|exces|excès|en_cours"
    without_sus = html
    for sentence in etude.SUS:
        without_sus = without_sus.replace(json.dumps(sentence, ensure_ascii=False), "")
    assert not re.search(words, without_sus, re.I)
    assert not re.search(r"\bco[uû]ts?\b|_cout|cout_", html, re.I)  # « coûte », of the instruction, stays


def test_the_page_says_with_without_and_holds_the_sus(etude):
    html = etude.build_page(scenarios(etude), "f" * 64)
    assert "AVEC le copilote" in html and "SANS le copilote" in html
    assert len(etude.SUS) == 10 and all(sentence in html for sentence in etude.SUS)
    assert "Aucune autre commande ne sera possible pendant" in html
    assert "Arrêter l'essai" in html and "localStorage" in html
    assert "__DONNEES__" not in html


# --- 5. Analysis: each measure worked out by hand (decisions 13 to 16) ---------------------------


def decision(numero, copilot, first, choice, final, seconds, used=None) -> dict:
    return {
        "numero": numero, "copilote": copilot, "quantite_1": first, "duree_1_s": 12.0, "decision": choice,
        "quantite_finale": final, "duree_2_s": seconds, "copilote_utilise": used,
    }  # fmt: skip


def answer(code="P1", decisions=(), sus=(3,) * 10, stopped=False) -> dict:
    return {
        "scenarios": "f" * 64, "code": code, "synthetique": True, "arrete": stopped,
        "profil": {"achats_logistique": True, "odoo": None}, "decisions": list(decisions),
        "sus": list(sus), "aide": "réponse synthétique", "gene": "",
    }  # fmt: skip


def first_answer() -> dict:
    """P1, block A with the copilot then B without; costs in the comments, 100 being the least."""
    return answer("P1", [
        decision("A1", True, 30, "validee", 40, 60.0, True),  # good, first 120: RAIR, final good
        decision("A2", True, 40, "validee", 60, 50.0, False),  # bad kept, first good: RSR, final 140
        decision("A3", True, 40, "modifiee", 50, 40.0, True),  # good changed to 120
        decision("A4", True, 41, "rejetee", 0, 30.0),  # bad rejected: 0 unit, 180; RSR, final bad
        decision("A5", True, None, "validee", 40, 20.0, True),  # no first quantity: neither RAIR nor RSR
        decision("B1", False, 10, "modifiee", 39, 10.0),  # good changed to 102: still good; RAIR
        decision("B2", False, 20, "rejetee", 0, 20.0),  # good rejected: 180; RAIR, final bad
        decision("B3", False, 39, "modifiee", 60, 30.0),  # bad changed from 220 to 140: corrected; RSR
        decision("B4", False, 40, None, None, 5.0),  # passed: counts nowhere
        decision("B5", False, 40, "validee", 40, 50.0),
    ])  # fmt: skip


def test_each_measure_of_a_participant(etude):
    rows = etude.decision_rows(scenarios(etude), first_answer())
    with_copilot = etude.measures([row for row in rows if row["copilote"] == "avec"])
    assert with_copilot == {
        "bonnes_acceptees": (2, 3), "mauvaises_corrigees": (1, 2), "finales_bonnes": (2, 5),
        "rair": (1, 1), "rsr": (0, 2), "usage": (3, 4), "ecart_median_pct": 20.0, "duree_mediane_s": 40.0,
    }  # fmt: skip
    without = etude.measures([row for row in rows if row["copilote"] == "sans"])
    assert without == {
        "bonnes_acceptees": (1, 3), "mauvaises_corrigees": (1, 1), "finales_bonnes": (2, 4),
        "rair": (1, 2), "rsr": (0, 1), "usage": (0, 0), "ecart_median_pct": 21.0, "duree_mediane_s": 25.0,
    }  # fmt: skip


def test_a_change_to_a_costlier_quantity_corrects_nothing(etude):
    stopped = answer("P2", [
        decision("A1", False, 40, "validee", 40, 10.0),
        decision("A2", False, 40, "modifiee", 90, 10.0),
    ], sus=[None] * 10, stopped=True)  # fmt: skip
    rows = etude.decision_rows(scenarios(etude), stopped)
    assert etude.measures(rows)["mauvaises_corrigees"] == (0, 1)
    assert etude.measures([])["bonnes_acceptees"] == (0, 0)
    assert etude.measures([])["ecart_median_pct"] is None


def test_sus(etude):
    assert etude.sus_score([3] * 10) == 50
    assert etude.sus_score([5, 1] * 5) == 100
    assert etude.sus_score([1, 5] * 5) == 0
    assert etude.sus_score([4, 2, 5, 1, 4, 2, 5, 1, 3, 3]) == 80  # 3+3+4+4+3+3+4+4+2+2 = 32
    assert etude.sus_score([3] * 9 + [None]) is None


def test_the_report(etude):
    stopped = answer("P2", [
        decision("A1", False, 40, "validee", 40, 10.0),
        decision("A2", False, 40, "modifiee", 90, 10.0),
    ], sus=[3] * 9 + [None], stopped=True)  # fmt: skip
    report = etude.report(scenarios(etude), [first_answer(), stopped])
    assert "SYNTHÉTIQUE" in report.splitlines()[0]
    assert "aucun cas" in report  # P2 decided nothing with the copilot
    assert "2 sur 3" in report and "1 sur 3" in report and "+33 points" in report
    low, high = wilson(2, 4)  # accepted without the copilot: 1 of 3 for P1, 1 of 1 for P2
    assert f"2 sur 4 (50 % ; {low:.0%} à {high:.0%})".replace("%", " %").replace("  %", " %") in report
    assert "incomplet" in report and "6 à 8" in report
    assert "questions ouvertes" in report and "réponse synthétique" not in report  # they stay out of Git
    assert not re.search(r"améliore|significati|p\s*<", report)


# --- 6. Refusals (decision 5, 1 and 13) ----------------------------------------------------------


def write(folder: Path, name: str, record: dict) -> None:
    folder.mkdir(exist_ok=True)
    (folder / name).write_bytes(json.dumps(record, ensure_ascii=False).encode("utf-8"))


@pytest.fixture
def study(etude, tmp_path):
    """A frozen file of scenarios and a folder of answers that cite its hash; ``run`` analyses them."""
    path = tmp_path / "scenarios.json"
    etude.write_scenarios(path, scenarios(etude))

    def run(records: dict[str, dict], output: Path | None = None) -> Path:
        answers, output = tmp_path / "reponses", output or tmp_path / "sortie"
        for name, record in records.items():
            if record["scenarios"] == "f" * 64:
                record = {**record, "scenarios": etude.file_hash(path)}
            write(answers, name, record)
        etude.analyse(path, answers, output)
        return output

    return run


def test_the_analysis_writes_a_line_per_decision_and_leaves_the_rehearsal_out(study):
    output = study({"P1.json": first_answer(), "ESSAI.json": {**first_answer(), "code": "ESSAI"}})
    raw = (output / "qr3-essai.csv").read_bytes()
    assert b"\r" not in raw
    rows = list(csv.DictReader(raw.decode("utf-8").splitlines()))
    assert len(rows) == 10 and {row["participant"] for row in rows} == {"P1 (synthétique)"}
    assert (rows[3]["decision"], rows[3]["quantite_finale"], rows[3]["sorte"]) == ("rejetee", "0", "trop_peu")
    report = (output / "qr3-essai.md").read_bytes()
    assert b"\r" not in report and b"| ESSAI" not in report


def test_the_rehearsal_alone_gives_no_result(etude, study):
    with pytest.raises(etude.StudyError, match="aucune réponse"):
        study({"ESSAI.json": {**first_answer(), "code": "ESSAI"}})


def test_synthetic_answers_never_reach_the_results(etude, study, results):
    before = sorted(results.glob("qr3-essai*"))
    for output in (results, results / "sous-dossier", results / ".." / "resultats"):
        with pytest.raises(etude.StudyError, match="synthétique"):
            study({"P1.json": first_answer()}, output)
    assert sorted(results.glob("qr3-essai*")) == before and not (results / "sous-dossier").exists()


def test_synthetic_and_real_answers_never_mix(etude, study):
    other = answer("P2", [], stopped=True)
    with pytest.raises(etude.StudyError, match="mêl"):
        study({"P1.json": first_answer(), "P2.json": {**other, "synthetique": False}})


def test_a_code_given_twice_is_refused(etude, study):
    with pytest.raises(etude.StudyError, match="en double"):
        study({"P1.json": first_answer(), "P1 (1).json": first_answer()})


def change(path: tuple, value) -> dict:
    record = copy.deepcopy(first_answer())
    target = record
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return record


def without(path: tuple) -> dict:
    record = copy.deepcopy(first_answer())
    target = record
    for key in path[:-1]:
        target = target[key]
    del target[path[-1]]
    return record


@pytest.mark.parametrize(
    ("record", "message"),
    [
        (lambda: change(("scenarios",), "0" * 64), "autre version"),
        (lambda: without(("sus",)), "champ"),
        (lambda: change(("nom",), "x"), "champ"),
        (lambda: without(("decisions", 2, "duree_2_s")), "champ"),
        (lambda: change(("decisions", 2, "sorte"), "bonne"), "champ"),
        (lambda: change(("profil", "age"), 30), "champ"),
        (lambda: change(("code",), "P9"), "code"),
        (lambda: change(("code",), ["P1"]), "P1.json.*code"),
        (lambda: change(("decisions", 0, "decision"), ["validee"]), "P1.json.*décision"),
        (lambda: change(("synthetique",), "non"), "synthetique"),
        (lambda: change(("decisions", 0, "numero"), "A2"), "ordre"),
        (lambda: change(("decisions", 0, "copilote"), False), "ordre"),
        (lambda: change(("decisions", 0, "quantite_finale"), 41), "quantité"),
        (lambda: change(("decisions", 3, "quantite_finale"), 5), "quantité"),
        (lambda: change(("decisions", 2, "quantite_finale"), 40), "quantité"),
        (lambda: change(("decisions", 2, "quantite_finale"), 4.5), "quantité"),
        (lambda: change(("decisions", 0, "quantite_1"), -1), "quantité"),
        (lambda: change(("decisions", 0, "decision"), "ok"), "décision"),
        (lambda: change(("decisions", 0, "duree_2_s"), "60"), "durée"),
        (lambda: change(("decisions", 6, "copilote_utilise"), True), "copilote"),
        (lambda: change(("sus", 0), 6), "SUS"),
        (lambda: change(("decisions",), first_answer()["decisions"][:4]), "incomplet"),
    ],
)
def test_a_malformed_answer_is_refused(etude, study, record, message):
    with pytest.raises(etude.StudyError, match=message):
        study({"P1.json": record()})


# --- 7. Simulated users, a kind of their own (decision 32) ---------------------------------------


def simulated(code="S1", decisions=None, **changes) -> dict:
    """What a session of a language model left: no profile, no SUS, no duration, not marked synthetic."""
    decisions = first_answer()["decisions"] if decisions is None else decisions
    return {
        **answer(code, [{**made, "duree_1_s": 0, "duree_2_s": 0} for made in decisions], sus=[None] * 10),
        "profil": {"achats_logistique": None, "odoo": None}, "synthetique": False, **changes,
    }  # fmt: skip


def second_simulated() -> dict:
    """S2, in the order of P2 (A without the copilot, B with it): all accepted, the last one passed."""
    quantities = {"A2": 60, "A4": 20, "B3": 100}
    made = [
        decision(f"{block}{rank}", block == "B", 40, "validee", quantities.get(f"{block}{rank}", 40), 0)
        for block in "AB"
        for rank in range(1, 6)
    ]
    made[9] |= {"decision": None, "quantite_finale": None}
    return simulated("S2", made)


@pytest.fixture
def results(etude, tmp_path, monkeypatch) -> Path:
    """A stand-in for ``docs/resultats/``: no test writes to the real folder."""
    monkeypatch.setattr(etude, "RESULTS", tmp_path / "resultats")
    return etude.RESULTS


def names(folder: Path) -> set[str]:
    return {path.name for path in folder.iterdir()}


def test_simulated_users_are_written_to_files_of_their_own(study, results, tmp_path, capsys):
    for output in (tmp_path / "sortie", results):
        study({"S1.json": simulated(), "S2.json": second_simulated()}, output)
        assert names(output) == {"qr3-simule.csv", "qr3-simule.md"}
        assert all(b"\r" not in path.read_bytes() for path in output.iterdir())
    shown = capsys.readouterr().out
    assert "2 utilisateurs simulés, 20 décisions" in shown and "participant" not in shown


def test_a_simulated_user_follows_the_order_of_its_code(etude, study):
    assert {code: order for code, (order, _profile) in etude.SIMULATED.items()} == {
        "S1": "P1", "S2": "P2", "S3": "P3",
    }  # fmt: skip
    for code, (order, _profile) in etude.SIMULATED.items():
        assert etude.steps(code) == etude.steps(order)
    with pytest.raises(etude.StudyError, match="ordre"):
        study({"S2.json": simulated("S2")})  # the decisions of S1


def test_the_page_offers_no_code_of_a_simulated_user(etude):
    html = etude.build_page(scenarios(etude), "f" * 64)
    data = json.loads(re.search(r'id="donnees">(.*?)</script>', html, re.S)[1])
    assert set(data["ordres"]) == {"P1", "P2", "P3", "P4", "ESSAI"}


def with_duration(name: str) -> dict:
    record = simulated()
    record["decisions"][4][name] = 0.5
    return record


@pytest.mark.parametrize(
    ("record", "message"),
    [
        (lambda: simulated(synthetique=True), "marque synthétique"),
        (lambda: simulated(sus=[None] * 9 + [3]), "SUS"),
        (lambda: with_duration("duree_1_s"), "durée"),
        (lambda: with_duration("duree_2_s"), "durée"),
        (lambda: simulated(profil={"achats_logistique": None, "odoo": False}), "profil"),
        (lambda: simulated(profil={"achats_logistique": True, "odoo": None}), "profil"),
        (lambda: simulated(scenarios="0" * 64), "autre version"),  # the other controls apply as they are
    ],
)
def test_a_simulated_user_with_what_only_a_person_has_is_refused(etude, study, record, message):
    with pytest.raises(etude.StudyError, match=f"S1.json.*{message}"):
        study({"S1.json": record()})


def test_an_unknown_simulated_code_is_refused(etude, study):
    with pytest.raises(etude.StudyError, match="S4.json.*code 'S4' inconnu"):
        study({"S1.json": simulated(), "S4.json": simulated("S4")})


def person() -> dict:
    """An invented answer with the mark of a real one."""
    return {**first_answer(), "synthetique": False}


@pytest.mark.parametrize("other", [person, first_answer])
def test_simulated_users_never_mix_with_another_kind(etude, study, tmp_path, other):
    with pytest.raises(etude.StudyError, match="mêl.*simulé"):
        study({"P1.json": other(), "S2.json": second_simulated()})
    assert not (tmp_path / "sortie").exists()


def test_the_rules_of_the_two_other_kinds_stay(etude, study, results):
    with pytest.raises(etude.StudyError, match="synthétique"):
        study({"P1.json": first_answer()}, results)
    assert not results.exists()
    study({"P1.json": person()}, results)
    assert names(results) == {"qr3-essai.csv", "qr3-essai.md"}
    row = next(csv.DictReader((results / "qr3-essai.csv").read_text("utf-8").splitlines()))
    assert (row["participant"], row["duree_2_s"]) == ("P1", "60.0") and "code" not in row
    report = (results / "qr3-essai.md").read_text("utf-8")
    assert "SUS moyen" in report and "Durée médiane" in report and "simulé" not in report


def test_the_report_of_the_simulated_users(study):
    output = study({"S1.json": simulated(), "S2.json": second_simulated()})
    report = (output / "qr3-simule.md").read_text("utf-8")
    title, _, text = report.splitlines()[:3]
    label = "tilisateurs simulés par un modèle de langage, pas des personnes"
    assert title == f"# U{label} : essai du copilote (QR3)"
    sentence = text.split(". ")[0]
    assert label in sentence and "`claude-opus-5-5`" in sentence
    assert "ni pour QR3, ni pour ERG-02, ni pour le critère de recette 3" in sentence
    assert "| S1 | débutant | A avec, puis B sans | 10 sur 10 | 1 |" in report
    assert "| S2 | prudent | A sans, puis B avec | 10 sur 10 | 1 |" in report
    for word in ("participant", "sus", "durée", "synthétique", "améliore", "significati"):
        assert word not in report.lower(), word
    assert not re.search(r"\bP[1-4]\b", report)
    assert "`eval/etude_qr3/simule/`" in report and "réponse synthétique" not in report


def test_the_measures_of_the_simulated_users(study):
    """By code, then together: with the copilot, A for S1 and B for S2; costs as for ``first_answer``."""
    output = study({"S1.json": simulated(), "S2.json": second_simulated()})
    by_code, together = (output / "qr3-simule.md").read_text("utf-8").split("## Ensemble")
    first, second = by_code.split("### S2")
    assert "| Bonnes propositions acceptées | 2 sur 3 (67 %) | 1 sur 3 (33 %) | +33 points |" in first
    assert "| Écart de coût médian à l'optimum | 20,0 % | 21,0 % | −1,0 % |" in first
    assert "| Copilote utilisé (déclaré) | 3 sur 4 (75 %) | sans objet | — |" in first
    assert "| Mauvaises propositions corrigées | 0 sur 1 (0 %) | 0 sur 2 (0 %) | +0 points |" in second
    assert "| RAIR | aucun cas | aucun cas | — |" in second
    low, high = wilson(5, 6)  # 2 of 3 for S1, 3 of 3 for S2, whose B5 was passed
    share = f"5 sur 6 (83 % ; {100 * low:.0f} % à {100 * high:.0f} %)"
    assert f"| Bonnes propositions acceptées | {share} |" in together
    assert "ne sont pas indépendantes" in together


def test_the_table_of_the_simulated_users(study):
    output = study({"S1.json": simulated(), "S2.json": second_simulated()})
    rows = list(csv.DictReader((output / "qr3-simule.csv").read_text("utf-8").splitlines()))
    assert list(rows[0]) == [
        "code", "rang", "numero", "copilote", "reference", "sorte", "proposition", "quantite_1", "decision",
        "quantite_finale", "copilote_utilise", "optimum", "cout_optimum", "cout_proposition", "cout_1",
        "cout_final", "premiere_bonne", "finale_bonne", "ecart_final_pct",
    ]  # fmt: skip
    assert [row["code"] for row in rows] == ["S1"] * 10 + ["S2"] * 10
    assert (rows[3]["decision"], rows[3]["quantite_finale"], rows[3]["sorte"]) == ("rejetee", "0", "trop_peu")
    assert (rows[19]["numero"], rows[19]["decision"], rows[19]["cout_final"]) == ("B5", "", "")


# --- Frozen file and command line ----------------------------------------------------------------


def test_a_frozen_file_is_not_overwritten(etude, tmp_path, monkeypatch, capsys):
    path = tmp_path / "scenarios.json"
    etude.write_scenarios(path, scenarios(etude))
    raw = path.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n") and json.loads(raw) == scenarios(etude)
    monkeypatch.setattr(etude, "SCENARIOS", path)
    monkeypatch.setattr(etude, "connect", lambda: pytest.fail("Odoo must not be asked"))
    assert etude.main(["preparer", "--jour", "2026-12-17"]) == 1
    assert "--remplacer" in capsys.readouterr().err
    assert path.read_bytes() == raw


def test_a_date_outside_the_year_of_the_models_is_refused_before_odoo(etude, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(etude, "SCENARIOS", tmp_path / "scenarios.json")
    monkeypatch.setattr(etude, "connect", lambda: pytest.fail("Odoo must not be asked"))
    assert etude.main(["preparer", "--jour", "2025-12-17"]) == 1
    assert "refus : Date hors de l'année du modèle" in capsys.readouterr().err


def test_the_page_is_built_from_the_frozen_file(etude, tmp_path, monkeypatch):
    path, page = tmp_path / "scenarios.json", tmp_path / "qr3" / "essai.html"
    etude.write_scenarios(path, scenarios(etude))
    monkeypatch.setattr(etude, "SCENARIOS", path)
    monkeypatch.setattr(etude, "PAGE", page)
    assert etude.main(["page"]) == 0
    assert etude.file_hash(path) in page.read_text("utf-8") and b"\r" not in page.read_bytes()
