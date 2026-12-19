"""Regex baseline, system A of QR2 (CP-05; plan CP-05, decision 12 and lot 5, decision 5).

The question is normalized as the catalogue does it (lower case, accents stripped, apostrophes and spaces
unified, simple plurals stripped). Patterns with slots link it to an entry of the shared catalogue: the slots
are the articles (references and names of the lexicon), the supplier or partner, the periods (a month, a
quarter, a semester, a year, « entre … et … », days) and the number of a ranking. Without a pattern
recognized, A abstains. A is deterministic, without confidence; its lexicon is read at the first question.

The patterns were written on the development set only, in a session that never opened the test set. Every
keyword below is written in plain French and normalized at import, so that a pattern reads as the question.
"""

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta

from mizan_text2sql import catalog
from mizan_text2sql.catalog import Call, normalize

END_OF_HISTORY = date(2026, 10, 31)  # the frozen base: « au 31 octobre 2026 » is its present state
GAP = r"(?:[^ ]*)(?: [^ ]+){0,6} "  # a gap of a few words inside a pattern, written « … »


def _words(*phrases: str) -> re.Pattern:
    """A pattern matching any of ``phrases``, normalized; ``*`` ends a stem, ``…`` is a gap of a few words."""
    alternatives = []
    for phrase in phrases:
        pieces = [re.escape(normalize(piece)).replace(r"\*", "[a-z']*") for piece in phrase.split("…")]
        alternatives.append(GAP.join(piece for piece in pieces if piece))
    return re.compile(rf"(?<![a-z0-9_])(?:{'|'.join(alternatives)})(?![a-z0-9_])")


MONTHS = {
    normalize(name): number
    for number, name in enumerate(
        ["janvier", "février", "mars", "avril", "mai", "juin"]
        + ["juillet", "août", "septembre", "octobre", "novembre", "décembre"],
        start=1,
    )
}
ORDINALS = {
    normalize(word): rank
    for words, rank in (
        ("premier 1er t1", 1),
        ("deuxième 2e 2ème second seconde t2", 2),
        ("troisième 3e 3ème t3", 3),
        ("quatrième 4e 4ème t4", 4),
    )
    for word in words.split()
}
NUMBERS = {
    normalize(word): number
    for number, word in enumerate(
        ["un", "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf", "dix"], start=1
    )
}
_MONTH = rf"({'|'.join(MONTHS)})"
_YEAR = r"(20[0-9]{2})"
_DAY = r"([0-9]{1,2})(?:er)?"
_ORD = rf"({'|'.join(sorted(ORDINALS, key=len, reverse=True))})"
_OF = r"(?:de |d')?"


@dataclass(frozen=True)
class Period:
    """A period of the question: its first day and the day after its last (end excluded)."""

    start: date
    end: date


def _month(year: int, month: int) -> Period:
    return Period(date(year, month, 1), date(year + month // 12, month % 12 + 1, 1))


def _span(year: int, first: int, last: int) -> Period:
    return Period(_month(year, first).start, _month(year, last).end)


def _part(rank: str, unit: str, year: str) -> Period:
    months = 3 if unit == "trimestre" else 6
    first = (ORDINALS[rank] - 1) * months + 1
    return _span(int(year), first, first + months - 1)


def _days(first: tuple, last: tuple) -> Period:
    return Period(date(*first), date(*last) + timedelta(days=1))


# Patterns of periods, the most specific first; each match takes its span. A state date (« au 31 octobre
# 2026 ») gives no period: it says which state of the base the question reads.
_PATTERNS = [
    (
        rf"du {_DAY}(?: {_MONTH}(?: {_YEAR})?)? au {_DAY} {_MONTH} {_YEAR}",
        lambda d1, m1, y1, d2, m2, y2: [
            _days((int(y1 or y2), MONTHS[m1 or m2], int(d1)), (int(y2), MONTHS[m2], int(d2)))
        ],
    ),
    (rf"(?:au|a la fin|fin|en date du)(?: de | d'| du | )(?:{_DAY} )?{_MONTH} {_YEAR}", None),
    (rf"(?:le|du) {_DAY} {_MONTH} {_YEAR}", lambda d, m, y: [_days(*[(int(y), MONTHS[m], int(d))] * 2)]),
    (
        rf"entre {_MONTH}(?: {_YEAR})? et {_MONTH} {_YEAR}",
        lambda m1, y1, m2, y2: [
            Period(_month(int(y1 or y2), MONTHS[m1]).start, _month(int(y2), MONTHS[m2]).end)
        ],
    ),
    (
        rf"{_ORD} et (?:le |la )?{_ORD} (trimestre|semestre) {_OF}{_YEAR}",
        lambda r1, r2, unit, y: [_part(r1, unit, y), _part(r2, unit, y)],
    ),
    (rf"{_ORD} (trimestre|semestre) {_OF}{_YEAR}", lambda r, unit, y: [_part(r, unit, y)]),
    (rf"{_ORD} {_YEAR}", lambda r, y: [_part(r, "trimestre", y)]),  # T3 2025
    (rf"{_MONTH} {_OF}{_YEAR}", lambda m, y: [_month(int(y), MONTHS[m])]),
    (_YEAR, lambda y: [_span(int(y), 1, 12)]),
]
_COMPILED = [(re.compile(rf"(?<![a-z0-9_]){pattern}(?![a-z0-9_])"), make) for pattern, make in _PATTERNS]


def _scan(text: str) -> tuple[list[Period], list[date]]:
    """The periods of a normalized text in their order, and its state dates."""
    found, states, taken = [], [], set()
    for regex, make in _COMPILED:
        for match in regex.finditer(text):
            span = set(range(*match.span()))
            if span & taken:
                continue
            groups = match.groups()
            try:
                if make is None:
                    day, month, year = groups
                    last = calendar.monthrange(int(year), MONTHS[month])[1]
                    states.append(date(int(year), MONTHS[month], int(day) if day else last))
                else:
                    found += [(match.start(), index, period) for index, period in enumerate(make(*groups))]
            except ValueError:  # 31 février: no period, and no broader pattern reads it either
                pass
            taken |= span
    return [period for _, _, period in sorted(found, key=lambda item: item[:2])], states


def periods(text: str) -> list[Period]:
    """The periods a question names, in their order of appearance (decision 12)."""
    return _scan(normalize(text))[0]


# --- Keywords, in plain French ----------------------------------------------

OUT_OF_SCOPE = _words(
    "commercial",
    "vendeur",
    "marge",
    "bénéfice",
    "couleur",
    "client final",
    "prévision",
    "prévoir",
    "pourquoi",
    "raisons",
    "rupture",
)
TO_AN_AVERAGE = _words("supérieur*", "inférieur*", "s'écart*", "écart", "rapport entre")
SUPPLIER_SIDE = _words("fournisseur*")
CUSTOMER_SIDE = _words("client*")
# A price is a price of purchase: the views give no selling price.
PURCHASES = _words("achat*", "achet*", "commande*", "reçu*", "réception*", "fournisseur*", "prix")
AMOUNT = _words("montant*", "chiffre d'affaires")
QUANTITY = _words("combien", "quantité*", "nombre")
SUPERLATIVE = _words(
    "le plus", "la plus", "les plus", "plus fort*", "plus élevé*", "plus gros", "plus grand*"
)
WHICH_LIST = _words("quelles sont", "quels sont")


@dataclass(frozen=True)
class _Question:
    """A question being read: its normalized text, its mentions, its periods and the lexicon."""

    text: str
    mentions: catalog.Mentions
    periods: tuple[Period, ...]

    def has(self, pattern: re.Pattern) -> bool:
        return pattern.search(self.text) is not None

    def articles(self) -> list[str]:
        """References, then the names that no reference narrows (« chaise de conférence E-COM13 »)."""
        return [mention.text for mention in self.mentions.anchored]

    def period(self, suffix: str = "", index: int = 0) -> dict:
        found = self.periods[index]
        return {f"debut{suffix}": found.start.isoformat(), f"fin{suffix}": found.end.isoformat()}

    def with_articles(self, arguments: dict) -> dict:
        articles = self.articles()
        return {**arguments, "articles": articles} if articles else arguments

    def rank(self) -> int:
        """The n of « les cinq articles », 1 for « quel article » or a superlative alone."""
        match = _RANK.search(self.text)
        if match is None:
            return 1
        word = match.group(1)
        return int(word) if word.isdigit() else NUMBERS[word]


_RANK = re.compile(
    rf"(?<![a-z0-9_])le ([0-9]{{1,2}}|{'|'.join(NUMBERS)}) (?:[^ ]+ ){{0,2}}"  # les trois plus gros articles
    r"(?:article|produit|reference|fournisseur|societe)(?![a-z0-9_])"
)


# --- Rules, tried in order: orders in progress, stock, suppliers, purchases, sales ---

IN_PROGRESS = _words(
    "en cours",
    "en attente de réception",
    "encore livrer",
    "encore recevoir",
    "à livrer",
    "à recevoir",
    "attendu* en entrée",
)
PROMISED = _words("promise*", "dépass*", "retard*")  # v_commandes_en_cours gives no promised date


def _in_progress(q: _Question) -> Call | None:
    if not q.has(IN_PROGRESS) or q.periods or len(q.mentions.partners) > 1 or q.has(PROMISED):
        return None
    kind = "achat" if q.has(_words("achat*", "recevoir", "réception", "fournisseur*", "entrée*")) else "vente"
    if q.has(_words("quel* commande*")):
        form = "par_commande" if q.has(QUANTITY) else "lignes"
    elif q.has(QUANTITY) or q.has(_words("reste")):
        form = "quantite_restante"
    else:
        return None
    arguments = q.with_articles({"type": kind, "forme": form})
    if q.mentions.partners:
        arguments["partenaire"] = q.mentions.partners[0]
    return Call("commandes_en_cours", arguments)


STOCK_WORDS = _words("stock*", "disponible*", "entrée* prévue*", "sortie* prévue*", "réservé*")
NOW = _words("stock actuel", "en stock", "en main", "disponible*")


def _stock(q: _Question) -> Call | None:
    if not q.has(STOCK_WORDS) or q.periods:
        return None
    inflow, outflow = q.has(_words("entrée*")), q.has(_words("sortie*"))
    if q.has(_words("prévisionnel*", "en tenant compte", "tenir compte")):
        measure = "stock_previsionnel"
    elif (inflow or outflow) and (q.has(NOW) or (inflow and outflow)):
        return None  # two quantities to compare: no entry gives them
    elif inflow or outflow:
        measure = "entrees_prevues" if inflow else "sorties_prevues"
    else:
        measure = "stock_reserve" if q.has(_words("réservé*")) else "stock_en_main"
    if q.has(_words("part", "pourcentage")):
        form = "part"
    elif q.has(_words("plus faible", "plus bas", "minimum")) and q.has(_words("chaque entrepôt")):
        form = "minimum_par_entrepot"
    elif q.has(_words("chaque entrepôt", "chaque ville", "par entrepôt")) or q.has(WHICH_LIST):
        form = "par_entrepot"
    elif q.has(_words("quel entrepôt", "quelle ville")):
        form = "entrepot_max"
    elif q.has(_words("combien d'articles", "nombre d'articles")):
        form = "nombre_articles"
    elif q.has(_words("combien", "quel est", "quelle est", "quelle quantité")):
        form = "total"
    else:
        return None
    return Call("stock", q.with_articles({"mesure": measure, "forme": form}))


def _late_lines(q: _Question) -> Call | None:
    """« Quels fournisseurs ont eu des retards… » : a line per supplier (by date of reception)."""
    asked = q.has(_words("quel fournisseur ont", "fournisseur* … concerné*"))
    if not q.has(_words("retard*")) or not asked or len(q.periods) != 1:
        return None
    measure = "retard_moyen" if q.has(_words("moyen*")) else "nombre_lignes"
    return Call("retards_fournisseurs", {"mesure": measure, **q.period()})


RANKING_CRITERIA = (
    ("retard_moyen", _words("retard*")),
    ("ponctualite", _words("ponctu*")),
    ("montant_achats", AMOUNT),
    ("quantite_recue", _words("livr*", "reçu*", "quantité*")),
)


def _supplier_ranking(q: _Question) -> Call | None:
    if (
        not q.has(_words("quel fournisseur", "le … fournisseur"))
        or not q.has(SUPERLATIVE)
        or len(q.periods) != 1
    ):
        return None
    if q.has(_words("chacun", "chaque")):
        return None
    criterion = next((name for name, pattern in RANKING_CRITERIA if q.has(pattern)), None)
    if criterion is None:
        return None
    arguments = {"critere": criterion, "n": q.rank(), **q.period()}
    if q.has(_words("le moins", "la moins")):
        arguments["sens"] = "moins"
    return Call("classement_fournisseurs", arguments)


PERFORMANCE = (
    ("taux_ponctualite", _words("ponctu*")),
    ("lignes_recues", _words("lignes reçues")),
    ("delai_moyen_jours", _words("délai moyen")),
)
MONTH_BY_MONTH = _words("mois par mois", "chaque mois", "mensuel*", "évolu*")


def _performance(q: _Question) -> Call | None:
    indicator = next((name for name, pattern in PERFORMANCE if q.has(pattern)), None)
    if indicator is None or len(q.periods) != 1 or q.has(_words("promise*")):
        return None
    arguments = {"indicateur": indicator, "pas": "mois" if q.has(MONTH_BY_MONTH) else "periode", **q.period()}
    if q.mentions.suppliers:
        arguments["fournisseur"] = q.mentions.suppliers[0]
    return Call("performance_fournisseur", arguments)


STATES = (
    ("brouillon", _words("demande* de prix", "non envoyé*", "brouillon*")),
    ("envoyee", _words("envoyé*")),
)


def _orders(q: _Question) -> Call | None:
    state = next((name for name, pattern in STATES if q.has(pattern)), None)
    counted = q.has(_words("combien de commandes", "nombre de commandes"))
    if (state is None and not counted) or len(q.periods) > 1:
        return None
    if q.has(_words("numéro*")):
        form = "numeros"
    elif counted:
        form = "nombre_commandes"
    elif q.has(_words("lignes")) and q.has(QUANTITY):
        form = "nombre_lignes"
    else:
        return None
    arguments = {"etat": state or "toutes", "forme": form, **(q.period() if q.periods else {})}
    if q.mentions.suppliers:
        arguments["fournisseur"] = q.mentions.suppliers[0]
    return Call("commandes_achat", arguments)


def _prices(q: _Question) -> Call | None:
    if not q.has(_words("prix")) or not q.articles() or len(q.periods) > 1:
        return None
    each = q.has(_words("chacun", "chaque fournisseur", "par fournisseur"))
    arguments = {"articles": q.articles(), "forme": "moyenne_par_fournisseur" if each else "prix_distincts"}
    if q.periods:
        arguments.update(q.period())
    if q.mentions.suppliers and not each:
        arguments["fournisseur"] = q.mentions.suppliers[0]
    return Call("prix_achat", arguments)


PURCHASE_MEASURES = (
    ("retard_moyen", _words("retard moyen", "délai … promise")),
    ("lignes_en_retard", _words("après la date promise", "en retard")),
    ("premiere_commande", _words("plus ancienne commande", "première commande")),
    ("derniere_commande", _words("plus récente commande", "dernière commande")),
    ("montant", AMOUNT),
    ("quantite_recue", _words("reçu*")),
    ("quantite_commandee", _words("commandé*")),
)


def _purchases(q: _Question) -> Call | None:
    if not q.has(PURCHASES) or len(q.periods) > 1:
        return None
    measure = next((name for name, pattern in PURCHASE_MEASURES if q.has(pattern)), None)
    if measure is None or (measure in ("quantite_recue", "quantite_commandee") and not q.has(QUANTITY)):
        return None
    arguments = q.with_articles({"mesure": measure, **(q.period() if q.periods else {})})
    if q.mentions.suppliers:
        arguments["fournisseur"] = q.mentions.suppliers[0]
    return Call("achats_total", arguments)


def _sales_measure(q: _Question, *, both: bool = False) -> str:
    if both and q.has(AMOUNT) and q.has(_words("combien", "quantité*")):
        return "quantite_et_montant"
    if q.has(AMOUNT):
        return "montant_ht"
    if q.has(_words("retours déduits", "net des retours", "moins les retours")):
        return "quantite_nette"
    if q.has(_words("combien de retours", "nombre de retours", "retourné*", "retours clients")):
        return "quantite_retournee"
    return "quantite_livree"


RISE, FALL = _words("augment*", "hausse", "progress*"), _words("baiss*", "diminu*")


def _sales_change(q: _Question) -> Call | None:
    if len(q.periods) != 2 or not (q.has(RISE) or q.has(FALL)):
        return None
    first, second = sorted(range(2), key=lambda index: q.periods[index].start)  # the earlier is « avant »
    arguments = {
        "mesure": _sales_measure(q),
        "sens": "baisse" if q.has(FALL) else "hausse",
        **q.period("_avant", first),
        **q.period("_apres", second),
    }
    if q.has(SUPERLATIVE):
        arguments["n"] = q.rank()
    return Call("evolution_ventes", arguments)


def _sales_comparison(q: _Question) -> Call | None:
    articles = q.articles()
    if (
        len(articles) < 2
        or len(q.periods) != 1
        or not q.has(_words("compar*", "ou", "contre", "par rapport"))
    ):
        return None
    return Call("comparaison_ventes", {"articles": articles, "mesure": _sales_measure(q), **q.period()})


def _sales_ranking(q: _Question) -> Call | None:
    company = q.has(_words("quelle société"))
    if (
        len(q.periods) != 1
        or not q.has(SUPERLATIVE)
        or not (company or q.has(_words("article*", "produit*")))
    ):
        return None
    arguments = {"mesure": _sales_measure(q), "n": q.rank(), **q.period()}
    if company:
        arguments["par"] = "societe"
    return Call("classement_ventes", arguments)


def _sales_series(q: _Question) -> Call | None:
    days = q.has(_words("jour par jour", "chaque jour", "les jours"))
    if len(q.periods) != 1 or not (days or q.has(MONTH_BY_MONTH) or q.has(_words("cumul*"))):
        return None
    if q.has(_words("ville*")):
        return None  # no entry splits the sales by city
    arguments = q.with_articles(
        {"mesure": _sales_measure(q), "pas": "jour" if days else "mois", **q.period()}
    )
    if q.has(_words("cumul*")):
        arguments["cumul"] = "oui"
    if q.has(_words("plus récent au plus ancien", "antéchronologique", "décroissant")):
        arguments["ordre"] = "antechronologique"
    return Call("serie_ventes", arguments)


def _sales_shares(q: _Question) -> Call | None:
    if len(q.periods) != 1 or not q.has(_words("part", "pourcentage")):
        return None
    return Call("parts_ventes", {"mesure": _sales_measure(q), **q.period()})


def _sales_list(q: _Question) -> Call | None:
    asked = q.has(_words("quel* références", "quel* articles", "quel* produits")) and q.has(_words("livr*"))
    if len(q.periods) != 1 or not asked or q.has(SUPERLATIVE):
        return None
    return Call("articles_livres", q.period())


SALES_TOTAL = _words("combien", "quel* montant*", "quel … chiffre d'affaires", "quelle quantité", "total*")
GENERIC = _words("unités", "articles", "produits", "livraisons", "ventes", "montant*", "chiffre d'affaires")


def _sales_total(q: _Question) -> Call | None:
    if len(q.periods) != 1 or not q.has(SALES_TOTAL) or not (q.articles() or q.has(GENERIC)):
        return None
    return Call("ventes_total", q.with_articles({"mesure": _sales_measure(q, both=True), **q.period()}))


def _sales(rule):
    """A rule of the sales, which a question on the purchases never reaches."""

    def guarded(q: _Question) -> Call | None:
        return None if q.has(PURCHASES) else rule(q)

    return guarded


RULES = (
    _in_progress,
    _stock,
    _late_lines,
    _supplier_ranking,
    _performance,
    _orders,
    _prices,
    _purchases,
    *map(
        _sales,
        (
            _sales_change,
            _sales_comparison,
            _sales_ranking,
            _sales_series,
            _sales_shares,
            _sales_list,
            _sales_total,
        ),
    ),
)


class RegexBaseline:
    """System A (decision 12): patterns over the normalized question, the queries of the catalogue.

    Built from nothing by ``systemes_text2sql.py``: ``lexicon`` is a :class:`catalog.Lexicon`, or a
    :class:`catalog.LazyLexicon` read at the first question. ``answer(question, companies)`` gives the query
    of the entry recognized, or None to abstain.
    """

    def __init__(self, lexicon) -> None:
        self.lexicon = lexicon

    def call(self, question: str) -> Call | None:
        """The call a pattern recognizes in ``question``, or None."""
        text = normalize(question)
        found, states = _scan(text)
        mentions = self.lexicon.get().mentions(question)
        if any(state != END_OF_HISTORY for state in states) or len(mentions.suppliers) > 1:
            return None  # a past state, or several suppliers on one line: no entry gives them
        if OUT_OF_SCOPE.search(text) or TO_AN_AVERAGE.search(text):
            return None
        if SUPPLIER_SIDE.search(text) and CUSTOMER_SIDE.search(text):
            return None  # what was received against what was delivered: no entry gives both
        question_read = _Question(text, mentions, tuple(found))
        return next((call for rule in RULES if (call := rule(question_read)) is not None), None)

    def answer(self, question: str, companies: list[int]) -> str | None:
        """The SQL of the entry recognized, rendered by the catalogue, or None (decision 13 of CP-05)."""
        call = self.call(question)
        if call is None:
            return None
        try:
            return catalog.render(call, self.lexicon.get(), question=question)
        except catalog.CallRefused:
            return None
