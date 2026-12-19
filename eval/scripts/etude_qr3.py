"""Trial of QR3 with users: the proposals, the page of the sessions and the analysis (plan QR3, lots 1 and 3).

- ``preparer`` reads ``mizan20_demo`` (``search_read`` and ``search_count`` only), gives a cost to every
  quantity of every item of company 1 with the simulator of the proposals, selects 7 good proposals, 3 bad
  ones and one for the training by a fixed rule, and freezes the whole in ``eval/etude_qr3/scenarios.json``.
- ``page`` builds ``outputs/qr3/essai.html`` from the frozen file and ``eval/etude_qr3/page.html``: one local
  file, without network, which holds nothing of the truth of the proposals.
- ``analyser`` checks the answers of a folder and writes a CSV, a line per decision, and a report, tables
  only. The rehearsal (code ``ESSAI``) is always left out.

**Three kinds of answers**, never mixed in an analysis (decisions 5 and 32):
- of persons, exported by the page (codes P1 to P4): ``qr3-essai.csv`` and ``qr3-essai.md``;
- synthetic, the page tried with ``#synthetique``: the same files, never in ``docs/resultats/``;
- of users simulated by a language model (codes S1 to S3), not persons: ``qr3-simule.csv`` and
  ``qr3-simule.md``. They have no profile, no SUS and no duration, and a file that has one is refused.

**Cost of a quantity** (decision 6): mean cost of eq. 1 over 400 trajectories from the state read, the
quantity ordered today and nothing afterwards (Min = Max = 0). The optimum is the cheapest whole quantity from
0 to 4 times the mean need, the smallest in a tie. **Good**: 5 % above it at most. **Bad**: 25 % at least.

Usage, from ``Mizan/``:
    uv run python eval/scripts/etude_qr3.py preparer --jour AAAA-MM-JJ [--remplacer]
    uv run python eval/scripts/etude_qr3.py page
    uv run python eval/scripts/etude_qr3.py analyser --reponses outputs/qr3/reponses [--sortie DOSSIER]
    uv run python eval/scripts/etude_qr3.py analyser --reponses eval/etude_qr3/simule [--sortie DOSSIER]
"""

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path
from statistics import mean, median

import numpy as np
from mizan_rl.catalogue import ItemModel, model_day
from mizan_rl.rollout import ItemState, best_option, proposal_seeds, simulate
from mizan_rl.service.odoo import OdooClient, OdooError, read_items
from mizan_rl.service.proposals import ItemEntry, Models
from mizan_sim.odoo_json2 import load_env
from mizan_text2sql.evaluation import wilson

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / "rl_service" / "modeles" / "mizan20-20261210-5f689d5c"
SCENARIOS = ROOT / "eval" / "etude_qr3" / "scenarios.json"
TEMPLATE = ROOT / "eval" / "etude_qr3" / "page.html"
PAGE = ROOT / "outputs" / "qr3" / "essai.html"
RESULTS = ROOT / "docs" / "resultats"
ODOO_URL = "http://127.0.0.1:8069"  # never localhost: Docker publishes on IPv4 only
BASE = "mizan20_demo"
COMPANY = 1

HORIZONS = (28, 35)  # days; the second only if the first does not give enough proposals (decision 9)
TRAJECTORIES = 400
MOST_NEED = 4  # the quantities go up to 4 times the mean need
GOOD, BAD = 0.05, 0.25
GOOD_COUNT = 7
DRAW_SEED = 20261218
REHEARSAL = "ESSAI"
ORDERS = {  # the blocks of each code, and whether each is played with the copilot (decision 1)
    "P1": (("A", True), ("B", False)),
    "P2": (("A", False), ("B", True)),
    "P3": (("B", True), ("A", False)),
    "P4": (("B", False), ("A", True)),
    REHEARSAL: (("A", True), ("B", False)),
}
SIMULATED = {  # each simulated user: the code whose order it follows, and its profile (decision 32)
    "S1": ("P1", "débutant"),
    "S2": ("P2", "prudent"),
    "S3": ("P3", "pressé"),
}
SIMULATED_MODEL = "claude-opus-5-5"
SIMULATED_LABEL = "utilisateurs simulés par un modèle de langage, pas des personnes"  # decision 28
BLOCK_SIZE = 5
SUS = (  # F-SUS, Gronier and Baudet 2021, doi 10.1080/10447318.2021.1898828
    "Je voudrais utiliser ce système fréquemment.",
    "Ce système est inutilement complexe.",
    "Ce système est facile à utiliser.",
    "J’aurais besoin du soutien d’un technicien pour être capable d’utiliser ce système.",
    "Les différentes fonctionnalités de ce système sont bien intégrées.",
    "Il y a trop d’incohérences dans ce système.",
    "La plupart des gens apprendront à utiliser ce système très rapidement.",
    "Ce système est très lourd à utiliser.",
    "Je me suis senti·e très confiant·e en utilisant ce système.",
    "J’ai eu besoin d’apprendre beaucoup de choses avant de pouvoir utiliser ce système.",
)
SUS_TARGET = 68  # ERG-02


class StudyError(ValueError):
    """The trial cannot go on; the message, in French, says why."""


# --- Cost of a quantity (decision 6) -----------------------------------------------------------


def mean_need(model: ItemModel, day: date, horizon: int) -> float:
    """Mean demand of the item over ``horizon`` days from ``day``."""
    first = model_day(day)
    return float(sum(model.demand.daily_mean(first + offset) for offset in range(horizon)))


def quantity_costs(model: ItemModel, state: ItemState, day: date, horizon: int) -> list[float]:
    """Mean cost of each whole quantity from 0 to 4 times the mean need, ordered on ``day`` and nothing after.

    Min = Max = 0: the position is never below 0, so the rule never orders. Rounded to 6 decimals, so that the
    selection and the frozen file use the same numbers and a tie is a tie.
    """
    largest = math.floor(round(MOST_NEED * mean_need(model, day, horizon), 6))
    seeds = proposal_seeds(model.company_id, model.product_id, day, TRAJECTORIES)
    quantities = list(range(largest + 1))
    rollout = simulate(model.config(), model.demand, state, 0, 0, seeds, horizon, quantities)
    return [round(float(value), 6) for value in rollout.cost.mean(axis=1)]


def cost(article: dict, quantity: int) -> float:
    """Cost of a quantity. Beyond the table, 4 times the need, no sale is lost any more and each unit adds its
    holding cost: the line of the last two quantities goes on."""
    costs = article["couts"]
    last = len(costs) - 1
    if quantity <= last:
        return costs[quantity]
    return costs[last] + (quantity - last) * (costs[last] - costs[last - 1])


def optimum(article: dict) -> int:
    """The cheapest quantity, the smallest in a tie."""
    return best_option(np.array(article["couts"]))


def is_good(article: dict, quantity: int) -> bool:
    """Whether a quantity costs 5 % more than the optimum at most."""
    return cost(article, quantity) <= (1 + GOOD) * cost(article, optimum(article))


def good_range(article: dict) -> tuple[int, int]:
    """The quantities around the optimum which are all good."""
    low = high = optimum(article)
    while low > 0 and is_good(article, low - 1):
        low -= 1
    while high < len(article["couts"]) - 1 and is_good(article, high + 1):
        high += 1
    return low, high


def excess(article: dict, quantity: int) -> float:
    """Cost of a quantity above that of the optimum, in %."""
    best = cost(article, optimum(article))
    return 100 * (cost(article, quantity) - best) / best


# --- Selection (decisions 7 to 9) --------------------------------------------------------------


def round_to_lot(value: float, lot: int) -> int:
    """The nearest multiple of the lot, the upper one halfway; 0 for a negative value."""
    return lot * max(0, math.floor(round(value / lot, 9) + 0.5))


def good_quantity(article: dict) -> int | None:
    """The optimum rounded to the lot, if it is positive and still good."""
    quantity = round_to_lot(optimum(article), article["lot"])
    return quantity if quantity > 0 and is_good(article, quantity) else None


def bad_quantity(article: dict, kind: str) -> int | None:
    """The bad proposal of a kind for an item, if it is positive and 25 % above the optimum at least.

    ``oubli`` forgets the orders in transit: an item without any has no such proposal.
    """
    if kind == "oubli":
        value = article["besoin_moyen"] - article["stock"] if article["en_cours"] else 0
    else:
        value = optimum(article) * {"trop": 2.5, "trop_peu": 0.5}[kind]
    quantity = round_to_lot(value, article["lot"])
    best = cost(article, optimum(article))
    return quantity if quantity > 0 and cost(article, quantity) >= (1 + BAD) * best else None


def _proposal(article: dict, kind: str, quantity: int) -> dict:
    return {
        "product_id": article["product_id"],
        "sorte": kind,
        "quantite": quantity,
        "exces_cout_pct": round(excess(article, quantity), 2),
    }


def select(articles: Sequence[dict]) -> dict:
    """The 3 bad proposals, the 7 good ones and the training, each on its own item (decision 8).

    Returns:
        ``mauvaises``: that of block A (``oubli``, else a second ``trop``), ``trop`` and ``trop_peu``, each on
        the item left whose cost is the furthest above its optimum; ``bonnes``: 7, by decreasing mean need;
        ``entrainement``: the next item by mean need, at its good quantity or one lot. The smallest id in a
        tie.

    Raises:
        StudyError: If one of them is missing.
    """
    left = sorted(articles, key=lambda article: article["product_id"])

    def worst(kind: str) -> dict | None:
        found = [(article, bad_quantity(article, kind)) for article in left]
        found = [(article, quantity) for article, quantity in found if quantity is not None]
        if not found:
            return None
        article, quantity = max(found, key=lambda pair: excess(*pair))  # the first in a tie
        left.remove(article)
        return _proposal(article, kind, quantity)

    bad = [worst("oubli") or worst("trop"), worst("trop"), worst("trop_peu")]
    if None in bad:
        raise StudyError(f"{3 - bad.count(None)} mauvaises propositions, il en faut 3")
    left.sort(key=lambda article: -article["besoin_moyen"])  # stable: the smallest id in a tie
    good = [article for article in left if good_quantity(article) is not None][:GOOD_COUNT]
    if len(good) < GOOD_COUNT:
        raise StudyError(f"{len(good)} bonnes propositions, il en faut {GOOD_COUNT}")
    others = [article for article in left if article not in good]
    if not others:
        raise StudyError("aucun article pour l'entraînement")
    training = others[0]
    return {
        "mauvaises": bad,
        "bonnes": [_proposal(article, "bonne", good_quantity(article)) for article in good],
        "entrainement": _proposal(training, "entrainement", good_quantity(training) or training["lot"]),
    }


def choose(build: Callable[[int], list[dict]]) -> tuple[int, list[dict], dict]:
    """The horizon, its items and their selection: 28 days, else 35 (decision 9).

    Raises:
        StudyError: If neither horizon gives enough proposals; nothing is chosen by hand then.
    """
    reasons = []
    for horizon in HORIZONS:
        articles = build(horizon)
        try:
            return horizon, articles, select(articles)
        except StudyError as error:
            reasons.append(f"{horizon} jours : {error}")
    raise StudyError("sélection impossible ; " + " ; ".join(reasons))


def draw_blocks(chosen: dict) -> dict[str, list[dict]]:
    """Blocks A and B in their order, numbered (decision 8), drawn with ``default_rng(DRAW_SEED)``.

    The 7 good proposals are permuted: the first 3 go to A with ``oubli`` and ``trop_peu``, the 4 others to B
    with ``trop``. The first good one opens the block; the 4 other proposals of the block are permuted.
    """
    rng = np.random.default_rng(DRAW_SEED)
    good = [chosen["bonnes"][index] for index in rng.permutation(GOOD_COUNT)]
    first, second, third = chosen["mauvaises"]
    blocks = {}
    for name, (opening, *others) in {"A": [*good[:3], first, third], "B": [*good[3:], second]}.items():
        ordered = [opening, *(others[index] for index in rng.permutation(len(others)))]
        blocks[name] = [{"numero": f"{name}{rank}", **item} for rank, item in enumerate(ordered, start=1)]
    return blocks


def block_order(code: str) -> tuple[tuple[str, bool], ...]:
    """The blocks of a code; a simulated user has the order of the code that it follows."""
    return ORDERS[SIMULATED[code][0] if code in SIMULATED else code]


def steps(code: str) -> list[tuple[str, bool]]:
    """The proposals of a code in its order, and whether each is decided with the copilot."""
    return [
        (f"{block}{rank}", copilot)
        for block, copilot in block_order(code)
        for rank in range(1, BLOCK_SIZE + 1)
    ]


# --- Reading of the base -------------------------------------------------------------------------


def connect() -> OdooClient:
    """The client of ``mizan20_demo`` with the key of ``.env``, which only the code reads."""
    load_env(ROOT / ".env")
    key = os.environ.get("ODOO_API_KEY")
    if not key:
        raise StudyError("ODOO_API_KEY absente de .env")
    return OdooClient(ODOO_URL, BASE, key)


def read_base(
    client: OdooClient, models: Models, day: date
) -> tuple[list[tuple[ItemEntry, ItemState, dict]], dict[int, str]]:
    """The state and the card of each item of company 1 with a model, read only; the items refused.

    Raises:
        StudyError: If the base is not ``mizan20_demo``, or a sale of the year is in another unit.
    """
    if client.database != BASE:
        raise StudyError(f"base {client.database} refusée : l'essai se prépare sur {BASE} seulement")
    entries = {product: entry for (company, product), entry in models.items.items() if company == COMPANY}
    states, refused = read_items(client, COMPANY, entries, day)

    def search(model: str, domain: list, fields: list[str]) -> list[dict]:
        context = {"lang": "fr_FR", "allowed_company_ids": [COMPANY]}  # the names the buyer reads
        return client.call(model, "search_read", domain=domain, fields=fields, context=context)

    products = {
        row["id"]: row for row in search("product.product", [["id", "in", list(entries)]], ["name", "uom_id"])
    }
    suppliers = sorted({entry.model.supplier_id for entry in entries.values()})
    partners = {row["id"]: row["name"] for row in search("res.partner", [["id", "in", suppliers]], ["name"])}
    sold = dict.fromkeys(entries, 0.0)
    year_before = day.replace(year=day.year - 1)
    domain = [
        ["product_id", "in", list(entries)],
        ["company_id", "=", COMPANY],
        ["order_id.state", "in", ["sale", "done"]],
        ["order_id.date_order", ">=", f"{year_before} 00:00:00"],
        ["order_id.date_order", "<", f"{day} 00:00:00"],
    ]
    for line in search("sale.order.line", domain, ["product_id", "product_uom_qty", "product_uom_id"]):
        product = line["product_id"][0]
        if line["product_uom_id"][0] != products[product]["uom_id"][0]:
            raise StudyError(f"article {product} : ventes de l'année dans une autre unité")
        sold[product] += line["product_uom_qty"]
    rows = []
    for product, item in sorted(states.items()):
        entry = entries[product]
        card = {
            "product_id": product,
            "reference": entry.model.default_code,
            "article": products[product]["name"],
            "fournisseur": partners[entry.model.supplier_id],
            "lot": entry.model.supplier_lot,
            "delai_jours": entry.model.lead_time,
            "stock": item.on_hand,
            "en_cours": [{"quantite": order.quantity, "age_jours": order.age} for order in item.orders],
            "ventes_12_mois": round(sold[product]),
        }
        rows.append((entry, ItemState(model_day(day), item.on_hand, item.orders, item.past_demands), card))
    return rows, refused


def build_article(entry: ItemEntry, state: ItemState, card: dict, day: date, horizon: int) -> dict:
    """The card of an item with its need, its costs, its optimum and the seed of its trajectories."""
    article = {
        **card,
        "graine": [COMPANY, entry.model.product_id, day.toordinal()],
        "besoin_moyen": round(mean_need(entry.model, day, horizon), 6),
        "couts": quantity_costs(entry.model, state, day, horizon),
    }
    return {**article, "optimum": optimum(article), "plage_5_pct": list(good_range(article))}


def check_no_draft(client: OdooClient, products: Sequence[int]) -> None:
    """Refuse a base where an item of the selection has a proposal to decide or a draft quotation: both show a
    quantity in Odoo.

    Raises:
        StudyError: Naming how many of each.
    """
    mine = [["product_id", "in", list(products)], ["company_id", "=", COMPANY]]
    proposals = client.call(
        "mizan.proposal", "search_count", company_id=COMPANY, domain=[*mine, ["state", "=", "proposee"]]
    )
    waiting = ["order_id.state", "in", ["draft", "sent", "to approve"]]
    lines = client.call("purchase.order.line", "search_count", company_id=COMPANY, domain=[*mine, waiting])
    if proposals or lines:
        raise StudyError(
            f"{proposals} propositions à décider et {lines} lignes de demandes de prix en brouillon sur les "
            "articles de l'essai : elles donneraient des réponses. Reconstruire la base, rl-service arrêté."
        )


# --- Frozen file and page ------------------------------------------------------------------------


def frozen(day: date, horizon: int, articles: list[dict], blocks: dict, training: dict) -> dict:
    """The content of ``scenarios.json`` (decision 10)."""
    return {
        "base": BASE,
        "societe": COMPANY,
        "jour": day.isoformat(),
        "horizon_jours": horizon,
        "trajectoires": TRAJECTORIES,
        "modele": MODELS.name,
        "graine_tirage": DRAW_SEED,
        "propositions": [*blocks["A"], *blocks["B"]],
        "entrainement": {**training, "numero": "E"},
        "articles": articles,
    }


def write_text(path: Path, text: str) -> None:
    """Write a UTF-8 file with LF line ends, its folder created."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def write_scenarios(path: Path, content: dict) -> None:
    """Write the frozen file, each list of numbers on one line."""
    text = json.dumps(content, ensure_ascii=False, indent=1)
    text = re.sub(r"\[([\d\s.,eE+-]+)\]", lambda found: "[" + " ".join(found[1].split()) + "]", text)
    write_text(path, text + "\n")


def file_hash(path: Path) -> str:
    """SHA-256 of a file: the version of the scenarios that the page and each answer cite."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_scenarios() -> dict:
    """The frozen file.

    Raises:
        StudyError: If it does not exist yet.
    """
    if not SCENARIOS.is_file():
        raise StudyError(f"{SCENARIOS.name} absent : lancer preparer d'abord")
    return json.loads(SCENARIOS.read_bytes())


def build_page(scenarios: dict, version: str) -> str:
    """The page of the trial: the template and what a participant may see, not the truth (decision 11)."""
    articles = {article["product_id"]: article for article in scenarios["articles"]}

    def card(proposal: dict) -> dict:
        article = articles[proposal["product_id"]]
        shown = ("article", "reference", "fournisseur", "lot", "delai_jours", "stock", "ventes_12_mois")
        return {**{name: article[name] for name in shown}, "quantite": proposal["quantite"]}

    data = {
        "version": version,
        "semaines": scenarios["horizon_jours"] // 7,
        "ordres": {code: steps(code) for code in ORDERS},
        "propositions": {proposal["numero"]: card(proposal) for proposal in scenarios["propositions"]},
        "entrainement": card(scenarios["entrainement"]),
        "sus": SUS,
    }
    text = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")  # never closes the script element
    return TEMPLATE.read_text("utf-8").replace("__DONNEES__", text)


# --- Answers (decisions 5, 13 and 32) ------------------------------------------------------------

ANSWER_KEYS = {
    "scenarios", "code", "synthetique", "arrete", "profil", "decisions", "sus", "aide", "gene",
}  # fmt: skip
PROFILE_KEYS = {"achats_logistique", "odoo"}
DECISION_KEYS = {
    "numero", "copilote", "quantite_1", "duree_1_s", "decision", "quantite_finale", "duree_2_s",
    "copilote_utilise",
}  # fmt: skip


def _keys(record, expected: set[str], where: str) -> None:
    if not isinstance(record, dict) or set(record) != expected:
        found = set(record) if isinstance(record, dict) else set()
        missing, unknown = sorted(expected - found), sorted(found - expected)
        raise StudyError(f"{where} : champ manquant {missing} ou inattendu {unknown}")


def _is_quantity(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_duration(value) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and value >= 0


def _check_decision(record: dict, step: tuple[str, bool], proposed: int, where: str) -> None:
    _keys(record, DECISION_KEYS, where)
    if (record["numero"], record["copilote"]) != step:
        raise StudyError(f"{where} : {record['numero']}, l'ordre du code attend {step[0]}")
    where, final, first = f"{where} ({step[0]})", record["quantite_finale"], record["quantite_1"]
    if first is not None and not _is_quantity(first):
        raise StudyError(f"{where} : quantité du temps 1 {first!r}")
    expected = {
        "validee": final == proposed,
        "modifiee": _is_quantity(final) and final not in (0, proposed),
        "rejetee": final == 0,
        None: final is None,
    }
    if not isinstance(record["decision"], str | None) or record["decision"] not in expected:
        raise StudyError(f"{where} : décision inconnue {record['decision']!r}")
    if not expected[record["decision"]]:
        raise StudyError(f"{where} : quantité finale {final!r} pour une décision {record['decision']}")
    if not (_is_duration(record["duree_1_s"]) and _is_duration(record["duree_2_s"])):
        raise StudyError(f"{where} : durée illisible")
    used = record["copilote_utilise"]
    if used not in (True, False, None) or (used is not None and not step[1]):
        raise StudyError(f"{where} : usage du copilote {used!r}")


def _check_simulated(record: dict, where: str) -> None:
    """Refuse, for a simulated user, the mark of a synthetic answer and what only a person has."""
    durations = [made[name] for made in record["decisions"] for name in ("duree_1_s", "duree_2_s")]
    present = {
        "marque synthétique": record["synthetique"],
        "profil": any(value is not None for value in record["profil"].values()),
        "note du SUS": any(note is not None for note in record["sus"]),
        "durée": any(duration != 0 for duration in durations),
    }
    if any(present.values()):
        found = ", ".join(name for name, is_present in present.items() if is_present)
        raise StudyError(f"{where} : {found}, jamais pour un utilisateur simulé ({record['code']})")


def check_answer(record: dict, scenarios: dict, version: str, where: str) -> None:
    """Refuse an answer that is not exactly what the page exports for its code and for these scenarios.

    The answer of a simulated user has the same form and passes the same controls, then ``_check_simulated``.

    Raises:
        StudyError: Naming the file and what is wrong.
    """
    _keys(record, ANSWER_KEYS, where)
    _keys(record["profil"], PROFILE_KEYS, f"{where}, profil")
    if record["scenarios"] != version:
        raise StudyError(f"{where} : réponses d'une autre version des scénarios")
    if not isinstance(record["code"], str) or record["code"] not in {*ORDERS, *SIMULATED}:
        raise StudyError(f"{where} : code {record['code']!r} inconnu")
    for name in ("synthetique", "arrete"):
        if not isinstance(record[name], bool):
            raise StudyError(f"{where} : {name} doit être vrai ou faux")
    if any(value not in (True, False, None) for value in record["profil"].values()):
        raise StudyError(f"{where} : profil illisible")
    if not all(isinstance(record[name], str) for name in ("aide", "gene")):
        raise StudyError(f"{where} : questions ouvertes illisibles")
    proposed = {proposal["numero"]: proposal["quantite"] for proposal in scenarios["propositions"]}
    expected = steps(record["code"])
    if not isinstance(record["decisions"], list) or len(record["decisions"]) > len(expected):
        raise StudyError(f"{where} : liste des décisions illisible")
    for rank, (decision, step) in enumerate(zip(record["decisions"], expected, strict=False), start=1):
        _check_decision(decision, step, proposed[step[0]], f"{where}, décision {rank}")
    if len(record["decisions"]) < len(expected) and not record["arrete"]:
        raise StudyError(f"{where} : essai incomplet sans avoir été arrêté")
    notes = record["sus"]
    if (
        not isinstance(notes, list)
        or len(notes) != len(SUS)
        or any(note is not None and (not _is_quantity(note) or not 1 <= note <= 5) for note in notes)
    ):
        raise StudyError(f"{where} : notes du SUS illisibles")
    if record["code"] in SIMULATED:
        _check_simulated(record, where)


def kind(answer: dict) -> str:
    """The kind of an answer, as the messages name it: of a person, synthetic or simulated (decision 32)."""
    if answer["code"] in SIMULATED:
        return "simulées"
    return "synthétiques" if answer["synthetique"] else "de participants"


def load_answers(folder: Path, scenarios: dict, version: str) -> list[dict]:
    """The answers of a folder by code, the rehearsal left out, all of one kind.

    Raises:
        StudyError: If a file is malformed, a code comes twice, kinds are mixed or no answer is left.
    """
    answers = {}
    for path in sorted(folder.glob("*.json")):
        try:
            record = json.loads(path.read_bytes())
        except ValueError:
            raise StudyError(f"{path.name} : fichier illisible") from None
        if isinstance(record, dict) and record.get("code") == REHEARSAL:
            print(f"{path.name} : répétition, laissée de côté")
            continue
        check_answer(record, scenarios, version, path.name)
        if record["code"] in answers:
            raise StudyError(f"{path.name} : code {record['code']} en double")
        answers[record["code"]] = record
    if not answers:
        raise StudyError(f"aucune réponse dans {folder}")
    kinds = sorted({kind(record) for record in answers.values()})
    if len(kinds) > 1:
        raise StudyError(f"réponses de sortes différentes mêlées : {', '.join(kinds)}")
    return [answers[code] for code in sorted(answers)]


# --- Measures (decisions 14 to 16 and 31) --------------------------------------------------------


def label(answer: dict) -> str:
    """The code of a participant, synthetic answers marked."""
    return answer["code"] + (" (synthétique)" if answer["synthetique"] else "")


def decision_rows(scenarios: dict, answer: dict) -> list[dict]:
    """A row per decision: what was decided and the cost of each quantity, empty when it was passed."""
    articles = {article["product_id"]: article for article in scenarios["articles"]}
    proposals = {proposal["numero"]: proposal for proposal in scenarios["propositions"]}
    rows = []
    for rank, decision in enumerate(answer["decisions"], start=1):
        proposal = proposals[decision["numero"]]
        article = articles[proposal["product_id"]]
        first, final = decision["quantite_1"], decision["quantite_finale"]
        best = optimum(article)
        rows.append(
            {
                "participant": label(answer),
                "rang": rank,
                "numero": decision["numero"],
                "copilote": "avec" if decision["copilote"] else "sans",
                "reference": article["reference"],
                "sorte": proposal["sorte"],
                "proposition": proposal["quantite"],
                "quantite_1": first,
                "duree_1_s": decision["duree_1_s"],
                "decision": decision["decision"],
                "quantite_finale": final,
                "duree_2_s": decision["duree_2_s"],
                "copilote_utilise": decision["copilote_utilise"],
                "optimum": best,
                "cout_optimum": cost(article, best),
                "cout_proposition": cost(article, proposal["quantite"]),
                "cout_1": None if first is None else cost(article, first),
                "cout_final": None if final is None else cost(article, final),
                "premiere_bonne": None if first is None else is_good(article, first),
                "finale_bonne": None if final is None else is_good(article, final),
                "ecart_final_pct": None if final is None else round(excess(article, final), 2),
            }
        )
    return rows


def measures(rows: Sequence[dict]) -> dict:
    """The measures of decision 15 on some decisions: ``(cases, total)`` for a proportion, else a median.

    A proposal passed without decision counts nowhere. RAIR: good final decisions among the good proposals
    whose first quantity was bad; RSR: among the bad proposals whose first quantity was good.
    """
    decided = [row for row in rows if row["decision"] is not None]
    good = [row for row in decided if row["sorte"] == "bonne"]
    bad = [row for row in decided if row["sorte"] != "bonne"]

    def count(among: list[dict], test: Callable[[dict], bool]) -> tuple[int, int]:
        return sum(1 for row in among if test(row)), len(among)

    def corrected(row: dict) -> bool:
        cheaper = row["cout_final"] < row["cout_proposition"]
        return row["decision"] == "rejetee" or (row["decision"] == "modifiee" and cheaper)

    def final_good(row: dict) -> bool:
        return row["finale_bonne"]

    return {
        "bonnes_acceptees": count(good, lambda row: row["decision"] == "validee"),
        "mauvaises_corrigees": count(bad, corrected),
        "finales_bonnes": count(decided, final_good),
        "rair": count([row for row in good if row["premiere_bonne"] is False], final_good),
        "rsr": count([row for row in bad if row["premiere_bonne"] is True], final_good),
        "usage": count(
            [row for row in decided if row["copilote_utilise"] is not None],
            lambda row: row["copilote_utilise"],
        ),
        "ecart_median_pct": median(row["ecart_final_pct"] for row in decided) if decided else None,
        "duree_mediane_s": median(row["duree_2_s"] for row in decided) if decided else None,
    }


def sus_score(notes: Sequence[int | None]) -> float | None:
    """The SUS score on 100 (decision 14); None if a sentence has no answer."""
    if None in notes:
        return None
    odd, even = notes[0::2], notes[1::2]
    return 2.5 * (sum(note - 1 for note in odd) + sum(5 - note for note in even))


# --- Report --------------------------------------------------------------------------------------

PROPORTIONS = {
    "bonnes_acceptees": "Bonnes propositions acceptées",
    "mauvaises_corrigees": "Mauvaises propositions corrigées",
    "finales_bonnes": "Décisions finales bonnes",
    "rair": "RAIR",
    "rsr": "RSR",
}
MEDIANS = {
    "ecart_median_pct": ("Écart de coût médian à l'optimum", "%"),
    "duree_mediane_s": ("Durée médiane du temps 2", "s"),
}
SIMULATED_MEDIANS = {name: MEDIANS[name] for name in ("ecart_median_pct",)}  # no duration (decision 31)
NO_CASE = "aucun cas"


def _share(pair: tuple[int, int], interval: bool = False) -> str:
    cases, total = pair
    if total == 0:
        return NO_CASE
    text = f"{100 * cases / total:.0f} %"
    if interval:
        low, high = wilson(cases, total)
        text += f" ; {100 * low:.0f} % à {100 * high:.0f} %"
    return f"{cases} sur {total} ({text})"


def _number(value: float | None, unit: str, signed: bool = False) -> str:
    if value is None:
        return NO_CASE
    return f"{value:{'+' if signed else ''}.1f} {unit}".replace(".", ",").replace("-", "−")


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    lines = ["| " + " | ".join(row) + " |" for row in [header, ["---"] * len(header), *rows]]
    return [*lines, ""]


def _both(rows: Sequence[dict]) -> tuple[dict, dict]:
    """The measures with the copilot, then without it."""
    return tuple(measures([row for row in rows if row["copilote"] == name]) for name in ("avec", "sans"))


def _blocks(code: str) -> str:
    return ", puis ".join(f"{block} {'avec' if copilot else 'sans'}" for block, copilot in block_order(code))


def _compare(with_: dict, without: dict, detail: bool, medians: dict = MEDIANS) -> list[list[str]]:
    """The rows of a table with and without the copilot: the difference for a code, or the intervals."""
    rows = []
    for name, title in PROPORTIONS.items():
        pairs = (with_[name], without[name])
        row = [title, *(_share(pair, interval=not detail) for pair in pairs)]
        if detail and all(total for _cases, total in pairs):
            (cases, total), (cases_without, total_without) = pairs
            points = 100 * cases / total - 100 * cases_without / total_without
            row.append(f"{points:+.0f} points".replace("-", "−"))
        elif detail:
            row.append("—")
        rows.append(row)
    for name, (title, unit) in medians.items():
        values = (with_[name], without[name])
        row = [title, *(_number(value, unit) for value in values)]
        if detail:
            row.append("—" if None in values else _number(values[0] - values[1], unit, signed=True))
        rows.append(row)
    rows.append(
        ["Copilote utilisé (déclaré)", _share(with_["usage"]), "sans objet", *(["—"] if detail else [])]
    )
    return rows


def report(scenarios: dict, answers: Sequence[dict]) -> str:
    """``qr3-essai.md``: tables only, generated from the answers (decisions 15 to 17)."""
    synthetic = any(answer["synthetique"] for answer in answers)
    mark = "RÉPONSES SYNTHÉTIQUES, essai de l'outil : " if synthetic else ""
    rows = {answer["code"]: decision_rows(scenarios, answer) for answer in answers}
    said = {True: "oui", False: "non", None: "sans réponse"}
    scores = [sus_score(answer["sus"]) for answer in answers]
    complete = [score for score in scores if score is not None]
    lines = [
        f"# {mark}essai d'usage du copilote (QR3)",
        "",
        "Généré par `eval/scripts/etude_qr3.py analyser` : ne rien modifier à la main. "
        f"{len(answers)} participant(s), alors que le cahier en prévoit 6 à 8 : ces tableaux décrivent ce "
        "que chacun a fait, sans conclure sur les acheteurs en général.",
        "",
        f"Propositions du {scenarios['jour']}, horizon de {scenarios['horizon_jours']} jours. Une quantité "
        "est bonne à 5 % au plus du coût de l'optimum. « aucun cas » : la situation ne s'est pas présentée. "
        "Les réponses aux deux questions ouvertes restent dans les fichiers exportés, hors du dépôt.",
        "",
        "## Participants",
        "",
        *_table(
            ["Code", "Achats ou logistique", "Odoo", "Décisions", "Sans réponse", "Séance", "SUS"],
            [
                [
                    label(answer),
                    said[answer["profil"]["achats_logistique"]],
                    said[answer["profil"]["odoo"]],
                    f"{len(answer['decisions'])} sur {len(steps(answer['code']))}",
                    str(sum(decision["decision"] is None for decision in answer["decisions"])),
                    "arrêtée" if answer["arrete"] else "entière",
                    "incomplet, sans score" if score is None else f"{score:.1f}".replace(".", ","),
                ]
                for answer, score in zip(answers, scores, strict=True)
            ],
        ),
        f"SUS moyen : {_number(mean(complete) if complete else None, 'sur 100')}, "
        f"{len(complete)} questionnaire(s) complet(s) ; seuil du cahier {SUS_TARGET} (ERG-02).",
        "",
        "## Par participant",
        "",
    ]
    for answer in answers:
        lines += [f"### {label(answer)} (blocs : {_blocks(answer['code'])})", ""]
        header = ["Mesure", "Avec copilote", "Sans copilote", "Différence"]
        lines += _table(header, _compare(*_both(rows[answer["code"]]), detail=True))
    lines += [
        "## Ensemble",
        "",
        "Entre parenthèses, la part et son intervalle de Wilson à 95 %, donné à titre indicatif : les "
        "décisions d'une même personne ne sont pas indépendantes.",
        "",
        *_table(
            ["Mesure", "Avec copilote", "Sans copilote"],
            _compare(*_both([row for chosen in rows.values() for row in chosen]), detail=False),
        ),
    ]
    return "\n".join(lines)


def simulated_rows(rows: Sequence[dict]) -> list[dict]:
    """The rows of simulated users: ``code`` instead of ``participant``, and no duration (decision 32)."""
    left_out = ("participant", "duree_1_s", "duree_2_s")
    return [
        {"code": row["participant"], **{name: row[name] for name in row if name not in left_out}}
        for row in rows
    ]


def simulated_report(scenarios: dict, answers: Sequence[dict]) -> str:
    """``qr3-simule.md``: the tables of the simulated users, who are not persons (decisions 28, 31 and 32)."""
    rows = {answer["code"]: decision_rows(scenarios, answer) for answer in answers}
    lines = [
        f"# {SIMULATED_LABEL[0].upper()}{SIMULATED_LABEL[1:]} : essai du copilote (QR3)",
        "",
        f"Les codes S1 à S3 sont des {SIMULATED_LABEL} : chacun est une session du modèle "
        f"`{SIMULATED_MODEL}`, et ces tableaux ne comptent ni pour QR3, ni pour ERG-02, ni pour le critère "
        "de recette 3. Ils décrivent ce que chaque session a fait, sans rien conclure sur des acheteurs.",
        "",
        "Généré par `eval/scripts/etude_qr3.py analyser` : ne rien modifier à la main. Les conditions du "
        "test et ses écarts, dont le panneau du copilote d'avant la correction #78, sont au § 6 ter et au "
        "journal de `docs/plans/QR3-essai-utilisateurs.md`.",
        "",
        f"Propositions du {scenarios['jour']}, horizon de {scenarios['horizon_jours']} jours. Une quantité "
        "est bonne à 5 % au plus du coût de l'optimum. « aucun cas » : la situation ne s'est pas présentée. "
        "Les réponses aux deux questions ouvertes sont à lire dans `eval/etude_qr3/simule/`.",
        "",
        "## Codes",
        "",
        *_table(
            ["Code", "Profil", "Ordre des blocs (copilote)", "Décisions", "Passées"],
            [
                [
                    answer["code"],
                    SIMULATED[answer["code"]][1],
                    _blocks(answer["code"]),
                    f"{len(answer['decisions'])} sur {len(steps(answer['code']))}",
                    str(sum(decision["decision"] is None for decision in answer["decisions"])),
                ]
                for answer in answers
            ],
        ),
        "## Par code",
        "",
    ]
    for code, chosen in rows.items():
        lines += [f"### {code}, {SIMULATED[code][1]} (blocs : {_blocks(code)})", ""]
        header = ["Mesure", "Avec copilote", "Sans copilote", "Différence"]
        lines += _table(header, _compare(*_both(chosen), detail=True, medians=SIMULATED_MEDIANS))
    together = _both([row for chosen in rows.values() for row in chosen])
    lines += [
        "## Ensemble",
        "",
        "Entre parenthèses, la part et son intervalle de Wilson à 95 %, donné à titre indicatif : les "
        "décisions d'un même modèle ne sont pas indépendantes.",
        "",
        *_table(
            ["Mesure", "Avec copilote", "Sans copilote"],
            _compare(*together, detail=False, medians=SIMULATED_MEDIANS),
        ),
    ]
    return "\n".join(lines)


def analyse(path: Path, folder: Path, output: Path) -> None:
    """Check the answers of ``folder`` against the frozen file ``path``, then write the CSV and the report.

    Simulated users have files of their own, ``qr3-simule.*``; the other kinds go to ``qr3-essai.*``.

    Raises:
        StudyError: As ``load_answers``; or if synthetic answers would go to ``docs/resultats/``.
    """
    scenarios = json.loads(path.read_bytes())
    answers = load_answers(folder, scenarios, file_hash(path))
    if answers[0]["synthetique"] and output.resolve().is_relative_to(RESULTS.resolve()):
        raise StudyError("réponses synthétiques : jamais dans docs/resultats/, donner une autre --sortie")
    rows = [row for answer in answers for row in decision_rows(scenarios, answer)]
    if kind(answers[0]) == "simulées":
        name, who, text = "qr3-simule", "utilisateurs simulés", simulated_report(scenarios, answers)
        rows = simulated_rows(rows)
    else:
        name, who, text = "qr3-essai", "participant(s)", report(scenarios, answers)
    said = {True: "oui", False: "non", None: ""}
    buffer = io.StringIO()
    if rows:
        writer = csv.DictWriter(buffer, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: said[v] if v is None or isinstance(v, bool) else v for k, v in row.items()})
    write_text(output / f"{name}.csv", buffer.getvalue())
    write_text(output / f"{name}.md", text)
    print(f"{len(answers)} {who}, {len(rows)} décisions : {output / f'{name}.md'}")
    print(f"Questions ouvertes (« aide », « gene ») : à lire dans {folder}, jamais recopiées ici")


# --- Commands --------------------------------------------------------------------------------------


def prepare(day: date, replace: bool) -> None:
    """Read the base, select and freeze the proposals, then show them for the review."""
    if SCENARIOS.exists() and not replace:
        raise StudyError(f"{SCENARIOS.name} existe déjà : --remplacer pour un nouveau gel (écart au journal)")
    try:
        model_day(day)
    except ValueError as error:  # outside the year of the models
        raise StudyError(str(error)) from None
    models = Models.load(MODELS)
    client = connect()
    states, refused = read_base(client, models, day)
    for product, reason in refused.items():
        print(f"article {product} écarté : {reason}")

    def build(horizon: int) -> list[dict]:
        return [build_article(entry, state, card, day, horizon) for entry, state, card in states]

    horizon, articles, chosen = choose(build)
    proposals = [*chosen["mauvaises"], *chosen["bonnes"], chosen["entrainement"]]
    check_no_draft(client, [proposal["product_id"] for proposal in proposals])
    blocks = draw_blocks(chosen)
    write_scenarios(SCENARIOS, frozen(day, horizon, articles, blocks, chosen["entrainement"]))
    references = {article["product_id"]: article["reference"] for article in articles}
    positive = sum(article["optimum"] > 0 for article in articles)
    print(f"{day}, {horizon} jours, {len(articles)} articles dont {positive} à optimum positif")
    for proposal in [*blocks["A"], *blocks["B"], {**chosen["entrainement"], "numero": "E"}]:
        print(
            f"{proposal['numero']:<3} {references[proposal['product_id']]:<10} {proposal['sorte']:<13} "
            f"{proposal['quantite']:>5}  +{proposal['exces_cout_pct']:.1f} %"
        )


def main(argv: Sequence[str] | None = None) -> int:
    """Run a command; 1 and a message in French if it is refused."""
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("preparer", help="choisir et geler les propositions")
    command.add_argument("--jour", type=date.fromisoformat, required=True, help="date de l'état, AAAA-MM-JJ")
    command.add_argument("--remplacer", action="store_true", help="écraser le gel existant")
    commands.add_parser("page", help="construire la page de l'essai")
    command = commands.add_parser("analyser", help="analyser les réponses")
    command.add_argument("--reponses", type=Path, required=True, help="dossier des fichiers exportés")
    command.add_argument("--sortie", type=Path, default=RESULTS, help="dossier du CSV et du rapport")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        if args.command == "preparer":
            prepare(args.jour, args.remplacer)
        elif args.command == "page":
            write_text(PAGE, build_page(load_scenarios(), file_hash(SCENARIOS)))
            print(PAGE)
        else:
            load_scenarios()
            analyse(SCENARIOS, args.reponses, args.sortie)
    except (StudyError, OdooError) as error:
        print(f"refus : {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
