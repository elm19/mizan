"""Shared catalogue of fixed queries, lexicon and mention search of systems A and B (plan CP-05, lot 5).

Decisions 3 and 4 of lot 5. The catalogue holds at most 20 entries, each a fixed query on the views with typed
slots: ``articles`` (references or names), ``fournisseur``, ``partenaire``, ``debut`` and ``fin`` (dates
AAAA-MM-JJ, end excluded), ``n`` (1 to 20) and closed lists. ``render`` checks a call against its entry,
resolves its values by the lexicon and renders the query with literals only: article ids as integers, names
resolved by the lexicon, dates and integers, through ``prompts.sql_literal``; the query then passes
``sandbox.analyse``. A call that breaks a rule raises :class:`CallRefused`, with its reason.

The lexicon is read through the sandbox on the companies 1 to 3: references and names of the articles with
their ``article_id``, suppliers, partners of the orders in progress, warehouses. A and B share the
normalization (lower case, accents stripped, apostrophes and spaces unified, simple plurals in s or x
stripped word by word). A reference is recognized as it is, whatever its case; a name designates every
variant that carries it exactly; a supplier or a partner, by its whole name, or by the start of it when only
one entry starts so. San Francisco and Chicago name companies 1 and 3, which the sandbox already filters. An
ambiguous or unknown mention is not resolved. ``Lexicon.mentions`` finds them in a question: B checks that
each article, supplier or partner of a call is mentioned there (anchoring).

Plan CP-01 (decisions 4 and 5) adds two entries on ``v_propositions``, ``PROPOSAL_ENTRIES``, apart from the 15
of ``ENTRIES`` that A and B were measured with: ``tool_schemas`` offers ``ENTRIES`` unless told otherwise, and
``render`` refuses a call out of the entries a system offers.

Dates of these two entries only (plan CP-01, lot 2, decision 17): the prompt of B does not give the day, so
the code computes the period of the relative dates it knows (« ce mois-ci », « hier », « les 3 derniers
mois »…) and puts it in the place of the one of the call. The day is the UTC day of the service, as the dates
of ``v_propositions``. Any other time phrase refuses the call: an abstention, never the figure of every
proposal.
"""

import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from mizan_text2sql import sandbox
from mizan_text2sql.prompts import sql_literal

# Kinds of slot (decision 3).
ARTICLES = "articles"
SUPPLIER = "fournisseur"
PARTNER = "partenaire"
START = "debut"
END = "fin"
NUMBER = "n"
CHOICES = "choix"
N_MIN, N_MAX = 1, 20
MAX_ENTRIES = 20
NO_FUNCTION = "aucune_fonction"
COMPANIES = [1, 2, 3]  # the lexicon reads every company of the fingerprint (decision 4)
CITIES = {"san francisco": 1, "chicago": 3}  # convention 1 of the set

# Reasons of a refused call, kept by B for each null draw (decision 6).
UNKNOWN = "fonction inconnue"
MISSING = "argument manquant"
EXTRA = "argument en trop"
TYPE = "mauvais type"
CHOICE = "hors liste"
DATE = "date mal formée"
PERIOD = "période vide"
RANGE = "n hors bornes"
UNRESOLVED = "non résolu"
ANCHOR = "ancrage"

# --- Normalization (decision 4) ---------------------------------------------

_APOSTROPHES = str.maketrans(dict.fromkeys("’‘`´ʼ′", "'"))
_PLURAL = re.compile(r"(?<=[a-z]{2})[sx](?![a-z0-9_])")  # a final s or x of a word of 3 letters at least
_ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _fold(text: str) -> str:
    """Fold case, strip accents, unify apostrophes and spaces."""
    folded = unicodedata.normalize("NFKD", text.casefold().translate(_APOSTROPHES))
    return " ".join("".join(char for char in folded if not unicodedata.combining(char)).split())


def normalize(text: str) -> str:
    """Fold case, strip accents, unify apostrophes and spaces, strip simple plurals word by word."""
    return _PLURAL.sub("", _fold(text))


def question_key(text: str) -> str:
    """``normalize``, without the final punctuation: what two ways to type the same question share."""
    return normalize(text).rstrip(" ?.!")


def _find(pattern: str, text: str) -> list[tuple[int, int]]:
    """The spans of ``pattern``, a normalized text, in ``text``, as whole words."""
    regex = rf"(?<![a-z0-9_-]){re.escape(pattern)}(?![a-z0-9_-])"
    return [match.span() for match in re.finditer(regex, text)]


# --- Lexicon (decision 4) ---------------------------------------------------

LEXICON_QUERIES = {
    "articles": " union ".join(
        f"select article_id, reference, article from {view}"
        for view in ("v_stock_niveau", "v_ventes_jour", "v_achats_lignes", "v_commandes_en_cours")
    ),
    "fournisseurs": (
        "select fournisseur from v_achats_lignes union select fournisseur from v_fournisseurs_perf"
    ),
    "partenaires": "select distinct partenaire from v_commandes_en_cours",
    "entrepots": "select entrepot from v_stock_niveau union select entrepot from v_ventes_jour",
}


@dataclass(frozen=True)
class ArticleMention:
    """An article named in a question: the text found, the ``article_id`` it designates, and how."""

    text: str
    ids: frozenset[int]
    reference: bool


@dataclass(frozen=True)
class Mentions:
    """What a question names that the lexicon resolves (decision 4)."""

    articles: tuple[ArticleMention, ...] = ()
    suppliers: tuple[str, ...] = ()
    partners: tuple[str, ...] = ()
    warehouses: tuple[str, ...] = ()
    companies: tuple[int, ...] = ()

    @property
    def article_ids(self) -> frozenset[int]:
        """Every ``article_id`` mentioned, by a reference or a name."""
        return frozenset().union(*(mention.ids for mention in self.articles))

    @property
    def anchored(self) -> tuple[ArticleMention, ...]:
        """The references, then the names that no reference given narrows (« chaises de conférence E-COM13 »).

        A reference among the variants of a name says which variant the question means: the name then
        designates no other one.
        """
        references = [mention for mention in self.articles if mention.reference]
        names = [
            mention
            for mention in self.articles
            if not mention.reference and not any(reference.ids <= mention.ids for reference in references)
        ]
        return (*references, *names)

    @property
    def anchored_ids(self) -> frozenset[int]:
        """The ``article_id`` a call may name: those of :attr:`anchored`."""
        return frozenset().union(*(mention.ids for mention in self.anchored))


def _keys(names: Iterable[str]) -> dict[str, str]:
    """Normalized whole names, and starts made of whole words that a single name has, to their name."""
    keys = {normalize(name): name for name in names}
    starts: Counter[str] = Counter()
    owner: dict[str, str] = {}
    for key, name in keys.items():
        words = key.split(" ")
        for size in range(1, len(words)):
            start = " ".join(words[:size])
            starts[start] += 1
            owner[start] = name
    return {**{start: owner[start] for start, count in starts.items() if count == 1}, **keys}


def _longest(keys: Iterable[str], text: str) -> list[tuple[int, str]]:
    """The keys found in ``text``, longest first, a span taken once, in their order of appearance."""
    found, taken = [], set()
    for key in sorted(keys, key=len, reverse=True):
        for start, end in _find(key, text):
            if not taken & set(range(start, end)):
                taken |= set(range(start, end))
                found.append((start, key))
    return sorted(found, key=lambda item: item[0])


class TruncatedLexicon(RuntimeError):
    """A query of the lexicon has more rows than the sandbox returns (``sandbox.MAX_ROWS``)."""


class Lexicon:
    """References, names, suppliers, partners and warehouses read through the sandbox (decision 4).

    Args:
        articles: ``(article_id, reference or None, name)`` rows; a reference or a name shared by several
            articles designates them all.
        suppliers, partners, warehouses: Names; an empty one is dropped.
    """

    def __init__(self, articles: Iterable, suppliers: Iterable, partners: Iterable, warehouses: Iterable):
        self.references: dict[str, frozenset[int]] = {}
        self.names: dict[str, frozenset[int]] = {}
        for article_id, reference, name in articles:
            if reference:
                key = reference.casefold()
                self.references[key] = self.references.get(key, frozenset()) | {int(article_id)}
            if name:
                key = normalize(name)
                self.names[key] = self.names.get(key, frozenset()) | {int(article_id)}
        self.suppliers = sorted({name for name in suppliers if name})
        self.partners = sorted({name for name in partners if name})
        self.warehouses = sorted({name for name in warehouses if name})
        self._supplier_keys, self._partner_keys = _keys(self.suppliers), _keys(self.partners)
        self._warehouse_keys = {normalize(name): name for name in self.warehouses}

    @classmethod
    def read(cls, run: Callable, *, companies: Iterable[int] = COMPANIES) -> "Lexicon":
        """Read the lexicon by ``run(sql, companies)``, the sandbox, on the companies 1 to 3 by default.

        The service reads it on the companies of the question (plan HITL-02-CP-06, decision 5): an article of
        another company is never resolved.

        Raises:
            TruncatedLexicon: if a query has more rows than the sandbox returns: the lexicon would miss some.
        """
        companies = list(companies)
        found = {}
        for name, sql in LEXICON_QUERIES.items():
            result = run(sql, companies)
            if result.truncated:
                raise TruncatedLexicon(
                    f"lexique tronqué : la requête des {name} dépasse {sandbox.MAX_ROWS} lignes"
                )
            found[name] = result.rows
        return cls(
            found["articles"],
            [row[0] for row in found["fournisseurs"]],
            [row[0] for row in found["partenaires"]],
            [row[0] for row in found["entrepots"]],
        )

    def get(self) -> "Lexicon":
        """The lexicon itself, as :class:`LazyLexicon` gives it."""
        return self

    def article(self, value: str) -> frozenset[int] | None:
        """The articles of a reference, whatever its case, or of a name, every variant; None if unknown."""
        return self.references.get(value.casefold()) or self.names.get(normalize(value))

    def supplier(self, value: str) -> str | None:
        """The supplier of a whole name, or of the start of a single one; None if unknown or ambiguous."""
        return self._supplier_keys.get(normalize(value))

    def partner(self, value: str) -> str | None:
        """The partner of an order in progress, as :meth:`supplier` resolves a supplier."""
        return self._partner_keys.get(normalize(value))

    def mentions(self, question: str) -> Mentions:
        """The references, names, suppliers, partners, warehouses and cities of ``question`` (decision 4).

        References first, in the question as it is, whatever the case; then names. Each kind is searched
        longest first, a span taken once, so that « chaise de bureau noire » is not also « chaise de
        bureau », nor « Acme Mobilier » also « Acme ».
        """
        folded, text = question.casefold(), normalize(question)
        references = [
            ArticleMention(key, self.references[key], True) for _, key in _longest(self.references, folded)
        ]
        names = [ArticleMention(key, self.names[key], False) for _, key in _longest(self.names, text)]
        return Mentions(
            articles=(*references, *names),
            suppliers=_named(self._supplier_keys, text),
            partners=_named(self._partner_keys, text),
            warehouses=_named(self._warehouse_keys, text),
            companies=tuple(company for city, company in CITIES.items() if _find(city, text)),
        )


def _named(keys: dict[str, str], text: str) -> tuple[str, ...]:
    """The names whose key is in ``text``, longest key first, in their order of appearance, each once."""
    return tuple(dict.fromkeys(keys[key] for _, key in _longest(keys, text)))


class LazyLexicon:
    """A lexicon read at its first use, as ``HistSandbox`` connects at the first question (decision 2)."""

    def __init__(self, run: Callable) -> None:
        self.run = run
        self._lexicon: Lexicon | None = None

    def get(self) -> Lexicon:
        if self._lexicon is None:
            self._lexicon = Lexicon.read(self.run)
        return self._lexicon


# --- Calls and their checks (decisions 3 and 6) -------------------------------


class CallRefused(ValueError):
    """A call the catalogue refuses; ``reason`` is one of the reasons of this module."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason} : {detail}")
        self.reason = reason


@dataclass(frozen=True)
class Call:
    """A call of an entry: its name and its arguments, as A writes them or B's model gives them."""

    name: str
    arguments: object


@dataclass(frozen=True)
class Slot:
    """A typed slot of an entry; ``options`` for a closed list, ``min_items`` for a list of articles."""

    name: str
    kind: str
    description: str
    required: bool = True
    options: tuple[str, ...] = ()
    min_items: int = 1

    def schema(self) -> dict:
        """The slot as a property of a tool's parameters."""
        if self.kind == ARTICLES:
            return {"type": "array", "items": {"type": "string"}, "description": self.description}
        if self.kind == NUMBER:
            return {"type": "integer", "minimum": N_MIN, "maximum": N_MAX, "description": self.description}
        if self.kind == CHOICES:
            return {"type": "string", "enum": list(self.options), "description": self.description}
        return {"type": "string", "description": self.description}


@dataclass(frozen=True)
class Entry:
    """An entry of the catalogue: a fixed query whose ``build`` takes the resolved values of its slots.

    ``exact_filters``: the filters of the call must be those the question writes (plan CP-01,
    :func:`_check_filters`); False for the 15 entries measured, which B calls as QR2 measured them.
    """

    name: str
    description: str
    slots: tuple[Slot, ...]
    build: Callable[[dict], str]
    exact_filters: bool = False

    def tool_schema(self) -> dict:
        """The entry as a function for ``/api/chat`` (decision 6)."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": {slot.name: slot.schema() for slot in self.slots},
                    "required": [slot.name for slot in self.slots if slot.required],
                },
            },
        }


def _absent(value: object) -> bool:
    return value is None or value == "" or value == []


def _resolve(slot: Slot, value: object, lexicon: Lexicon) -> object:
    """The value of ``slot``, checked and resolved; raises :class:`CallRefused`."""
    name = slot.name
    if slot.kind == ARTICLES:
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            raise CallRefused(TYPE, f"{name} : une liste de références ou de noms")
        if len(value) < slot.min_items:
            raise CallRefused(TYPE, f"{name} : {slot.min_items} articles au moins")
        resolved = [lexicon.article(item) for item in value]
        unknown = [item for item, ids in zip(value, resolved, strict=True) if ids is None]
        if unknown:
            raise CallRefused(UNRESOLVED, f"{name} : {', '.join(unknown)}")
        return resolved
    if slot.kind == NUMBER:
        if type(value) is not int:  # neither True nor "3"
            raise CallRefused(TYPE, f"{name} : un entier")
        if not N_MIN <= value <= N_MAX:
            raise CallRefused(RANGE, f"{name} = {value}, hors de {N_MIN} à {N_MAX}")
        return value
    if not isinstance(value, str):
        raise CallRefused(TYPE, f"{name} : un texte")
    if slot.kind == CHOICES:
        if value not in slot.options:
            raise CallRefused(CHOICE, f"{name} = {value!r}, hors de {', '.join(slot.options)}")
        return value
    if slot.kind in (START, END):
        try:
            if not _ISO.fullmatch(value):
                raise ValueError(value)
            return date.fromisoformat(value)
        except ValueError:
            raise CallRefused(DATE, f"{name} = {value!r}, AAAA-MM-JJ attendu") from None
    found = lexicon.supplier(value) if slot.kind == SUPPLIER else lexicon.partner(value)
    if found is None:
        raise CallRefused(UNRESOLVED, f"{name} : {value}")
    return found


# --- Dates of the questions on the proposals (plan CP-01, lot 2, decision 17) -----------


@dataclass(frozen=True)
class Period:
    """A period computed from the day: ``start`` included, ``end`` excluded."""

    start: date
    end: date


def utc_today() -> date:
    """The UTC day of the service: ``date_proposition`` is a UTC day too."""
    return datetime.now(UTC).date()


def _month(day: date, offset: int = 0) -> date:
    """The first day of the month ``offset`` months after the one of ``day``."""
    months = day.year * 12 + day.month - 1 + offset
    return date(months // 12, months % 12 + 1, 1)


def _monday(day: date, offset: int = 0) -> date:
    """The Monday of the week ``offset`` weeks after the one of ``day``."""
    return day - timedelta(days=day.weekday()) + timedelta(weeks=offset)


def _words(pattern: str) -> re.Pattern:
    """``pattern`` as whole words of a folded text; a hyphen is inside a word, as in « avant-hier »."""
    return re.compile(rf"(?<![a-z0-9_-])(?:{pattern})(?![a-z0-9_-])")


_DAY = timedelta(days=1)
_PERIODS: dict[re.Pattern, Callable[[date], Period]] = {
    _words("aujourd[' ]?hui"): lambda day: Period(day, day + _DAY),
    _words("(?<!avant )hier"): lambda day: Period(day - _DAY, day),
    _words("cette semaine(?:-ci)?"): lambda day: Period(_monday(day), _monday(day, 1)),
    _words("semaine derniere"): lambda day: Period(_monday(day, -1), _monday(day)),
    _words("ce mois(?:-ci)?|mois en cours"): lambda day: Period(_month(day), _month(day, 1)),
    _words("mois dernier"): lambda day: Period(_month(day, -1), _month(day)),
    _words("cette annee(?:-ci)?|annee en cours"): lambda day: Period(
        date(day.year, 1, 1), date(day.year + 1, 1, 1)
    ),
    _words("annee derniere|an dernier"): lambda day: Period(date(day.year - 1, 1, 1), date(day.year, 1, 1)),
}
# « les 3 derniers mois », « les derniers 3 mois »: the current one included, up to the day, as the questions
# pré-remplies of CP-06 count them.
_LAST: dict[str, Callable[[date, int], date]] = {
    "jours": lambda day, n: day - timedelta(days=n - 1),
    "semaines": lambda day, n: _monday(day, 1 - n),
    "mois": lambda day, n: _month(day, 1 - n),
}
_COUNTS = {"deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "sept": 7, "huit": 8, "neuf": 9}
_COUNTS |= {"dix": 10, "onze": 11, "douze": 12, "quinze": 15, "vingt": 20, "trente": 30}
_N_LAST = _words(
    rf"(?:(?P<n>[1-9][0-9]{{0,2}}|{'|'.join(_COUNTS)})|(?P<last>derniere?s)) "
    rf"(?(n)derniere?s|(?P<m>[1-9][0-9]{{0,2}}|{'|'.join(_COUNTS)})) (?P<unit>{'|'.join(_LAST)})"
)
# What makes the number before « derniers » the end of a longer one, or of a choice: « cent trente », « 2,5 ».
_LONGER_NUMBER = re.compile(r"(?:[0-9,.]|\b(?:cents?|mille|vingts?|[a-z]+ante|trente|et|ou|a)) ?$")

_MONTHS = (
    "janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre|novembre|decembre"
    r"|janv|fevr?|avr|juil|sept(?=\.)|oct|nov|dec"  # « déc. 2026 »; « sept propositions » is a number
)
# The dates a question writes in full. « 2000 pièces » is also taken for a year: B abstains.
_WRITTEN_DATE = re.compile(
    rf"(?<![a-z0-9_])(?:20[0-9]{{2}}|[0-9]{{1,2}}/[0-9]{{1,2}}|{_MONTHS})(?![a-z0-9_])"
)
_WRITTEN_DAY = re.compile(
    rf"(?<![a-z0-9_])(?:(?:1er|[0-9]{{1,2}}) (?:{_MONTHS})|[0-9]{{1,2}}/[0-9]{{1,2}}(?![0-9])"
    r"|[0-9]{4}-[0-9]{2}-[0-9]{2})(?![a-z0-9_])"
)
_BARE_DAY = re.compile(r"(?<![a-z0-9_-])(?:le|du|au) (?:1er|[0-9]{1,2})(?![a-z0-9_/-])")  # « du 15 »
# « au mois de mars 2026 », « l'année 2026 »: the unit of a date in full is no time phrase of its own.
_UNIT_OF_A_DATE = re.compile(rf"\b(?:mois (?:de |d')(?=(?:{_MONTHS})\b)|(?:annee|an) (?=20[0-9]{{2}}\b))")
_MARK = "…"  # in the place of a period computed; a folded text never holds it
# Any other phrase of time, « ce mois-là » included, but not « a été », « il y a des » nor « plus récentes ».
_OTHER_TIME = re.compile(
    r"(?<![a-z0-9_-])(?:"
    r"(?:jour|journee|semaine|quinzaine|trimestre|semestre|exercice|annee|an|heure|minute|week-?end)s?|mois"
    r"|matin(?:ee)?s?|soir(?:ee)?s?|nuits?|midi|apres-midi|veille|lendemain|demain|[0-9]{1,2} ?h(?:[0-9]{2})?"
    r"|aujourd[' ]?hui|noel|paques|toussaint|ramadan"
    r"|depuis|(?:avant-)?hier|recemment|dernierement|derniers temps|ces temps(?:-ci)?|bientot"
    r"|(?:lun|mar|mercre|jeu|vendre|same)dis?|dimanches?|[tqs][0-9]{1,2}"
    r"|hivers?|printemps|automnes?|(?:[ld]'|(?:cet|en|un|chaque) )ete|ete (?:dernier|prochain|20[0-9]{2})"
    r"|(?:quotidien|hebdomadaire|mensuel|trimestriel|semestriel|annuel)(?:le)?s?"
    r"|il y a (?:tres )?(?:peu|longtemps|quelques? temps|un (?:certain temps|moment))"
    r")(?![a-z0-9_])"
)
# A bound next to a date asks for another period than this date: « avant décembre 2026 », « fin 2026 », « plus
# anciennes que le mois dernier ». So does what follows a period computed: « les 3 derniers mois complets ».
_BETWEEN = r"(?:[ '-]|\b(?:le|la|les|l|de|du|des|d|au|a|en)\b)*"
_BOUND = re.compile(
    r"(?<![a-z0-9_-])(?:(?:avant|apres|jusque?|a partir|a compter|posterieure?s?|anterieure?s?|debut|mi"
    r"|milieu|moitie|fin|hors|sauf|hormis|exceptee?s?|ici|plus tot|plus tard|(?<!est-ce )que?)\b"
    rf"{_BETWEEN}"
    rf"(?:{_MARK}|(?:1er|[0-9]{{1,2}}) (?:{_MONTHS})\b|[0-9]{{1,2}}/[0-9]|20[0-9]{{2}}\b|(?:{_MONTHS})\b)"
    rf"|(?:1er|[0-9]{{1,2}}) (?:du|de) {_MARK}"  # « le 3 du mois dernier »
    rf"|{_MARK} (?:passee?|ecoulee?|ouvree?|ouvrable|complete?|entiere?|pleine?|revolue?|exclue?)s?\b)"
)
_COMPARED = re.compile(r"\b(?:contre|versus|vs|par rapport|comparee?s?|comparaison|contrairement)\b")


def relative_period(question: str, today: date) -> Period | None:
    """The period that the relative date of ``question`` gives on ``today``, or None if it has none.

    A question that writes its dates in full has none either: they stay those of the call.

    Raises:
        CallRefused: for any other phrase of time, two periods, or a bound on a date: the period asked is not
            known, and the figure of another one would be shown with confidence.
    """
    written = unicodedata.normalize("NFC", question).casefold()
    written = re.sub(r"\bdès\b", "à partir de", written)  # folded, it would be « des »
    text = _fold(re.sub(r"[ -]là\b", "-là", written))  # « ce mois là », never « ce mois la société… »
    found: set[Period] = set()

    def last(match: re.Match) -> str:
        if _LONGER_NUMBER.search(text[: match.start()]):
            return match[0]
        count = match["n"] or match["m"]
        number = _COUNTS.get(count) or int(count)
        found.add(Period(_LAST[match["unit"]](today, number), today + _DAY))
        return _MARK

    rest = _N_LAST.sub(last, text)
    for pattern, period in _PERIODS.items():
        rest, times = pattern.subn(_MARK, rest)
        if times:
            found.add(period(today))
    rest = _UNIT_OF_A_DATE.sub("", rest)
    dated = _WRITTEN_DATE.search(rest)
    if other := _OTHER_TIME.search(rest) or _BOUND.search(rest) or (not dated and _BARE_DAY.search(rest)):
        raise CallRefused(ANCHOR, f"période : « {other[0]} », que le code ne calcule pas")
    if len(found) > 1 or (found and (dated or _COMPARED.search(rest))):
        raise CallRefused(ANCHOR, "période : la question en écrit plusieurs")
    return found.pop() if found else None


def _whole_month(end: date, question: str) -> date:
    """The end of a month or of a year that ``question`` writes without a day: the day after its last one.

    The end is excluded: « en 2026 » read as 31 December would lose the proposals of that day.
    """
    text = _fold(question)
    if (end + _DAY).day == 1 and _WRITTEN_DATE.search(text) and not _WRITTEN_DAY.search(text):
        return end + _DAY
    return end


def _check_filters(values: dict, question: str, mentions: Mentions, period: Period | None) -> None:
    """Refuse a call whose filters are not those the question writes (plan CP-01, the two proposal entries).

    A period the model made up hides proposals; a date, an article or a supplier it leaves out gives the
    figure of every proposal. Both would be shown with confidence: the draw is null instead. A ``period``
    computed by the code needs no check.
    """
    if period is None:
        text = _fold(question)
        if START in values:
            for day in (values[START], values[END] - timedelta(days=1)):
                if not re.search(rf"(?<![0-9a-z]){day.year}(?![0-9a-z])", text):
                    raise CallRefused(ANCHOR, f"période : {day.year}, que la question n'écrit pas")
        elif _WRITTEN_DATE.search(text):
            raise CallRefused(ANCHOR, "période : la question en écrit une, l'appel n'en a pas")
    if not mentions.anchored_ids <= frozenset().union(*values.get(ARTICLES, ())):
        raise CallRefused(ANCHOR, "articles : la question en nomme un que l'appel n'a pas")
    if not set(mentions.suppliers) <= {values.get(SUPPLIER)}:
        raise CallRefused(ANCHOR, "fournisseur : la question en nomme un que l'appel n'a pas")


def _anchor(
    values: dict, entry: Entry, question: str, lexicon: Lexicon, period: Period | None = None
) -> None:
    """Refuse an article, supplier or partner of the call that the question does not mention (decision 6)."""
    mentions = lexicon.mentions(question)
    if entry.exact_filters:
        _check_filters(values, question, mentions, period)
    for slot in entry.slots:
        if slot.name not in values:
            continue
        value = values[slot.name]
        if slot.kind == ARTICLES and any(not ids <= mentions.anchored_ids for ids in value):
            raise CallRefused(ANCHOR, f"{slot.name} : un article que la question ne nomme pas")
        if slot.kind == SUPPLIER and value not in mentions.suppliers:
            raise CallRefused(ANCHOR, f"{slot.name} : {value}, que la question ne nomme pas")
        if slot.kind == PARTNER and value not in mentions.partners:
            raise CallRefused(ANCHOR, f"{slot.name} : {value}, que la question ne nomme pas")


def render(
    call: Call,
    lexicon: Lexicon,
    *,
    question: str | None = None,
    entries: Mapping[str, Entry] | None = None,
    today: date | None = None,
) -> str:
    """Check ``call``, resolve its values by ``lexicon`` and render the query of its entry (decision 3).

    With ``question``, each article, supplier or partner resolved must be mentioned there (anchoring of B).
    ``entries`` are those the system offers, by name, all of ``CATALOG`` by default: a call of any other one
    is an unknown function (plan CP-01, decision 4).
    An optional slot given as null, an empty text or an empty list is absent; a period is given whole or not
    at all, its start before its end.
    For an entry on the proposals (``exact_filters``), the period of a relative date of ``question`` is
    computed from ``today``, the day of the service by default, and takes the place of the one of ``call``,
    which is left as it is (plan CP-01, decision 17).

    Raises:
        CallRefused: with the reason of the first rule ``call`` breaks.
    """
    entry = (CATALOG if entries is None else entries).get(call.name)
    if entry is None:
        raise CallRefused(UNKNOWN, str(call.name))
    if not isinstance(call.arguments, dict):
        raise CallRefused(TYPE, "les arguments forment un objet")
    names = {slot.name for slot in entry.slots}
    extra = sorted(str(key) for key in call.arguments if key not in names)
    if extra:
        raise CallRefused(EXTRA, ", ".join(extra))
    arguments, period = call.arguments, None
    if question is not None and entry.exact_filters:
        period = relative_period(question, today or utc_today())
        if period is not None:  # whatever the call says, a malformed date included
            arguments = {**arguments, START: period.start.isoformat(), END: period.end.isoformat()}
    values = {}
    for slot in entry.slots:
        value = arguments.get(slot.name)
        if not slot.required and _absent(value):
            continue
        if value is None:
            raise CallRefused(MISSING, slot.name)
        values[slot.name] = _resolve(slot, value, lexicon)
    for slot in entry.slots:
        if slot.kind == START:
            end = END + slot.name.removeprefix(START)
            if (slot.name in values) != (end in values):
                raise CallRefused(MISSING, f"{slot.name} et {end} vont ensemble")
            if slot.name in values and values[slot.name] >= values[end]:
                raise CallRefused(PERIOD, f"{slot.name} ne précède pas {end}")
    if question is not None:
        if entry.exact_filters and period is None and END in values:
            values[END] = _whole_month(values[END], question)
        _anchor(values, entry, question, lexicon, period)
    sql = entry.build(values)
    sandbox.analyse(sql)  # never refused for an entry of the catalogue: a test renders each one
    return sql


# --- Query building blocks --------------------------------------------------


def _ids(sets: Iterable[frozenset[int]]) -> str:
    return "(" + ", ".join(map(str, sorted(frozenset().union(*sets)))) + ")"


def _period(column: str, values: dict, suffix: str = "") -> list[str]:
    if START + suffix not in values:
        return []
    start, end = sql_literal(values[START + suffix]), sql_literal(values[END + suffix])
    return [f"{column} >= {start}", f"{column} < {end}"]


def _articles(values: dict, alias: str = "") -> list[str]:
    return [f"{alias}article_id in {_ids(values[ARTICLES])}"] if ARTICLES in values else []


def _named_filter(values: dict, key: str, column: str) -> list[str]:
    return [f"{column} = {sql_literal(values[key])}"] if key in values else []


def _where(conditions: list[str]) -> str:
    return " where " + " and ".join(conditions) if conditions else ""


# --- Entries (decision 3) ---------------------------------------------------

SALES = ("quantite_livree", "quantite_retournee", "quantite_nette", "montant_ht")
STOCK = ("stock_en_main", "stock_reserve", "entrees_prevues", "sorties_prevues", "stock_previsionnel")
PURCHASE = "etat = 'purchase'"  # the purchases count confirmed orders only (rules of the set)


def _sales_total(v: dict) -> str:
    where = _where([*_period("jour", v), *_articles(v)])
    measures = ("quantite_livree", "montant_ht") if v["mesure"] == "quantite_et_montant" else (v["mesure"],)
    columns = ", ".join(f"coalesce(sum({m}), 0) as {m}" for m in measures)
    return f"select {columns} from v_ventes_jour{where}"


def _sales_ranking(v: dict) -> str:
    m, n, where = v["mesure"], v[NUMBER], _where(_period("jour", v))
    if v.get("par") == "societe":
        return (
            f"select societe_id from v_ventes_jour{where} group by societe_id having sum({m}) > 0 "
            f"order by sum({m}) desc, societe_id limit {n}"
        )
    return (
        f"select reference from v_ventes_jour{where} group by article_id, reference having sum({m}) > 0 "
        f"order by sum({m}) desc, article_id limit {n}"
    )


def _sales_series(v: dict) -> str:
    m, where = v["mesure"], _where([*_period("jour", v), *_articles(v)])
    key, alias = ("jour", "jour") if v["pas"] == "jour" else ("date_trunc('month', jour)::date", "mois")
    value = f"sum(sum({m})) over (order by {key})" if v.get("cumul") == "oui" else f"sum({m})"
    direction = " desc" if v.get("ordre") == "antechronologique" else ""
    return (
        f"select {key} as {alias}, {value} as {m} from v_ventes_jour{where} group by 1 order by 1{direction}"
    )


def _sales_comparison(v: dict) -> str:
    m = v["mesure"]
    columns = ", ".join(
        f"coalesce(sum({m}) filter (where article_id in {_ids([ids])}), 0) as article_{k}"
        for k, ids in enumerate(v[ARTICLES], start=1)
    )
    return f"select {columns} from v_ventes_jour{_where(_period('jour', v))}"


def _sales_change(v: dict) -> str:
    m = v["mesure"]
    before, after = " and ".join(_period("jour", v, "_avant")), " and ".join(_period("jour", v, "_apres"))
    old, new = f"sum({m}) filter (where {before})", f"sum({m}) filter (where {after})"
    head = f"select reference from v_ventes_jour where ({before}) or ({after}) group by article_id, reference"
    up = v["sens"] == "hausse"
    if NUMBER in v:
        direction = "desc" if up else "asc"
        change = f"coalesce({new}, 0) - coalesce({old}, 0)"
        return f"{head} order by {change} {direction}, article_id limit {v[NUMBER]}"
    condition = f"{new} > coalesce({old}, 0)" if up else f"coalesce({new}, 0) < {old}"
    return f"{head} having {condition}"


def _delivered_articles(v: dict) -> str:
    where = _where(["quantite_livree > 0", *_period("jour", v)])
    return f"select reference from v_ventes_jour{where} group by article_id, reference"


def _sales_shares(v: dict) -> str:
    m = v["mesure"]
    share = f"100 * sum({m}) / nullif(sum(sum({m})) over (), 0)"
    return (
        f"select reference, {share} as part_pourcent from v_ventes_jour{_where(_period('jour', v))} "
        "group by article_id, reference"
    )


def _orders_in_progress(v: dict) -> str:
    conditions = [
        f"type = {sql_literal(v['type'])}",
        *_articles(v),
        *_named_filter(v, PARTNER, "partenaire"),
    ]
    where = _where(conditions)
    if v["forme"] == "lignes":
        return f"select commande, reference from v_commandes_en_cours{where}"
    if v["forme"] == "par_commande":
        return (
            f"select commande, sum(quantite_restante) as quantite_restante from v_commandes_en_cours{where} "
            "group by commande"
        )
    return f"select coalesce(sum(quantite_restante), 0) as quantite_restante from v_commandes_en_cours{where}"


def _stock(v: dict) -> str:
    m, forme, where = v["mesure"], v["forme"], _where(_articles(v))
    if forme == "par_entrepot":
        return (
            f"select entrepot, sum({m}) as {m} from v_stock_niveau{where} group by entrepot_id, entrepot "
            f"having sum({m}) <> 0"
        )
    if forme == "entrepot_max":
        return (
            f"select entrepot from v_stock_niveau{where} group by entrepot_id, entrepot having sum({m}) > 0 "
            f"order by sum({m}) desc, entrepot_id limit 1"
        )
    if forme == "nombre_articles":
        positive = _where([f"{m} > 0", *_articles(v)])
        return f"select count(distinct article_id) as articles from v_stock_niveau{positive}"
    if forme == "part":
        share = f"100 * sum({m}) / nullif(sum(sum({m})) over (), 0)"
        grouped = "group by article_id, reference"
        return f"select reference, {share} as part_pourcent from v_stock_niveau{where} {grouped}"
    if forme == "minimum_par_entrepot":
        inner = _where(["t.entrepot_id = s.entrepot_id", *_articles(v, "t.")])
        return (
            f"select s.entrepot, s.reference from v_stock_niveau s where s.{m} = "
            f"(select min(t.{m}) from v_stock_niveau t{inner})"
            + "".join(f" and {condition}" for condition in _articles(v, "s."))
        )
    return f"select coalesce(sum({m}), 0) as {m} from v_stock_niveau{where}"


def _late_lines(v: dict) -> str:
    conditions = [PURCHASE, "retard_jours > 0", *_period("date_reception", v)]
    where = _where([*conditions, *_named_filter(v, SUPPLIER, "fournisseur")])
    value = (
        "count(*) as lignes_en_retard"
        if v["mesure"] == "nombre_lignes"
        else "avg(retard_jours) as retard_moyen"
    )
    return f"select fournisseur, {value} from v_achats_lignes{where} group by fournisseur"


_PERFORMANCE = {
    "taux_ponctualite": "100 * sum(quantite_a_temps) / nullif(sum(quantite_commandee), 0)",
    "lignes_recues": "sum(lignes_recues)",
    "quantite_commandee": "sum(quantite_commandee)",
    "quantite_a_temps": "sum(quantite_a_temps)",
    # each month's mean weighted by its lines received: the mean of the lines of the period
    "delai_moyen_jours": "sum(delai_moyen_jours * lignes_recues) / nullif(sum(lignes_recues), 0)",
    "retard_moyen_jours": "sum(retard_moyen_jours * lignes_recues) / nullif(sum(lignes_recues), 0)",
}


def _supplier_performance(v: dict) -> str:
    indicator = v["indicateur"]
    where = _where([*_period("mois", v), *_named_filter(v, SUPPLIER, "fournisseur")])
    value = f"{_PERFORMANCE[indicator]} as {indicator}"
    if v["pas"] == "mois":
        return f"select mois, {value} from v_fournisseurs_perf{where} group by mois order by mois"
    return f"select {value} from v_fournisseurs_perf{where}"


_RANKING = {  # critère: view, date column, value, condition of a supplier ranked
    "retard_moyen": ("v_achats_lignes", "date_commande", "avg(retard_jours)", "count(retard_jours) > 0"),
    "ponctualite": (
        "v_fournisseurs_perf",
        "mois",
        _PERFORMANCE["taux_ponctualite"],
        "sum(quantite_commandee) > 0",
    ),
    "quantite_recue": ("v_achats_lignes", "date_reception", "sum(quantite_recue)", "sum(quantite_recue) > 0"),
    "montant_achats": (
        "v_achats_lignes",
        "date_commande",
        "sum(quantite_commandee * prix_unitaire)",
        "sum(quantite_commandee * prix_unitaire) > 0",
    ),
}


def _supplier_ranking(v: dict) -> str:
    view, column, value, condition = _RANKING[v["critere"]]
    conditions = [*([PURCHASE] if view == "v_achats_lignes" else []), *_period(column, v)]
    direction = "asc" if v.get("sens") == "moins" else "desc nulls last"
    return (
        f"select fournisseur from {view}{_where(conditions)} group by fournisseur having {condition} "
        f"order by {value} {direction}, fournisseur limit {v[NUMBER]}"
    )


_PURCHASES = {
    "quantite_commandee": "coalesce(sum(quantite_commandee), 0)",
    "quantite_recue": "coalesce(sum(quantite_recue), 0)",
    "montant": "coalesce(sum(quantite_commandee * prix_unitaire), 0)",
    "retard_moyen": "avg(retard_jours)",
    "lignes_en_retard": "count(*) filter (where retard_jours > 0)",
    "premiere_commande": "min(date_commande)",
    "derniere_commande": "max(date_commande)",
}


def _purchases_total(v: dict) -> str:
    column = "date_reception" if v["mesure"] == "quantite_recue" else "date_commande"
    conditions = [PURCHASE, *_period(column, v), *_articles(v)]
    where = _where([*conditions, *_named_filter(v, SUPPLIER, "fournisseur")])
    return f"select {_PURCHASES[v['mesure']]} as {v['mesure']} from v_achats_lignes{where}"


def _purchase_prices(v: dict) -> str:
    conditions = [PURCHASE, *_articles(v), *_period("date_commande", v)]
    where = _where([*conditions, *_named_filter(v, SUPPLIER, "fournisseur")])
    if v["forme"] == "moyenne_par_fournisseur":
        value = "avg(prix_unitaire) as prix_moyen"
        return f"select fournisseur, {value} from v_achats_lignes{where} group by fournisseur"
    return f"select distinct prix_unitaire from v_achats_lignes{where}"


_STATES = {"brouillon": "draft", "envoyee": "sent", "confirmee": "purchase", "toutes": None}


def _purchase_orders(v: dict) -> str:
    state = _STATES[v["etat"]]
    conditions = [*([f"etat = {sql_literal(state)}"] if state else []), *_period("date_commande", v)]
    where = _where([*conditions, *_named_filter(v, SUPPLIER, "fournisseur")])
    if v["forme"] == "numeros":
        return f"select distinct commande from v_achats_lignes{where}"
    value = (
        "count(distinct commande) as commandes" if v["forme"] == "nombre_commandes" else "count(*) as lignes"
    )
    return f"select {value} from v_achats_lignes{where}"


_ANY_STATE = "toutes"
_PROPOSAL_STATES = ("proposee", "validee", "modifiee", "rejetee", _ANY_STATE)  # states of mizan.proposal
_LATEST = "date_proposition desc, proposition_id desc"


def _proposals(v: dict) -> str:
    state = v.get("etat", _ANY_STATE)
    conditions = [*([f"etat = {sql_literal(state)}"] if state != _ANY_STATE else []), *_articles(v)]
    conditions += [*_named_filter(v, SUPPLIER, "fournisseur"), *_period("date_proposition", v)]
    order = f"confiance, {_LATEST}" if v.get("ordre") == "confiance_croissante" else _LATEST
    return (
        "select proposition, date_proposition, article, reference, fournisseur, quantite_proposee, "
        f"confiance, etat, quantite_finale, motif from v_propositions{_where(conditions)} "
        f"order by {order}"
    )


_BALANCE_BY = {  # par: the columns shown, and the columns grouped, the articles told apart by their id
    "total": ("", ""),
    "article": ("article, reference, ", "article_id, article, reference"),
    "fournisseur": ("fournisseur, ", "fournisseur_id, fournisseur"),
}


def _proposal_balance(v: dict) -> str:
    shown, grouped = _BALANCE_BY[v.get("par", "total")]
    counts = ", ".join(
        f"count(*) filter (where etat = '{state}') as {alias}"
        for state, alias in (
            ("proposee", "a_decider"),
            ("validee", "validees"),
            ("modifiee", "modifiees"),
            ("rejetee", "rejetees"),
        )
    )
    # Validated as it is, over the proposals decided: one still to decide is neither accepted nor refused.
    share = (
        "100.0 * count(*) filter (where etat = 'validee') "
        "/ nullif(count(*) filter (where etat <> 'proposee'), 0) as part_validee_pourcent"
    )
    tail = f" group by {grouped} order by count(*) desc, {grouped}" if grouped else ""
    return (
        f"select {shown}count(*) as propositions, {counts}, {share} "
        f"from v_propositions{_where(_period('date_proposition', v))}{tail}"
    )


# The descriptions never hold a value of the lexicon (decision 6); their one example of a name is made up.
_ARTICLES_TEXT = (
    "la référence seule si la question l'écrit, sinon le nom tel qu'écrit (« tables basses rondes ») ; "
    "jamais une référence inventée"
)


def _articles_slot(required: bool = False, min_items: int = 1) -> Slot:
    return Slot(ARTICLES, ARTICLES, _ARTICLES_TEXT, required, min_items=min_items)


def _dates(suffix: str = "", required: bool = True, what: str = "") -> tuple[Slot, Slot]:
    return (
        Slot(START + suffix, START, f"premier jour{what}, AAAA-MM-JJ", required),
        Slot(END + suffix, END, f"lendemain du dernier jour{what}, AAAA-MM-JJ", required),
    )


_SUPPLIER = Slot(
    SUPPLIER, SUPPLIER, "nom d'entreprise fournisseur écrit dans la question, sinon absent", required=False
)
_N = Slot(NUMBER, NUMBER, "nombre de lignes du classement")
_SALES_MEASURE = Slot("mesure", CHOICES, "valeur sommée", options=SALES)

ENTRIES = (
    Entry(
        "ventes_total",
        "Total livré aux clients sur une période, pour des articles ou pour tous.",
        (
            Slot(
                "mesure",
                CHOICES,
                "quantite_et_montant : les deux sur une ligne",
                options=(*SALES, "quantite_et_montant"),
            ),
            *_dates(),
            _articles_slot(),
        ),
        _sales_total,
    ),
    Entry(
        "classement_ventes",
        "Les n articles, ou la société, qui ont le plus livré sur une période (« quel article », n = 1).",
        (
            _SALES_MEASURE,
            _N,
            *_dates(),
            Slot("par", CHOICES, "défaut article", False, ("article", "societe")),
        ),
        _sales_ranking,
    ),
    Entry(
        "serie_ventes",
        "Livraisons d'une période jour par jour ou mois par mois, éventuellement cumulées.",
        (
            _SALES_MEASURE,
            Slot("pas", CHOICES, "jour ou mois", options=("jour", "mois")),
            *_dates(),
            _articles_slot(),
            Slot("cumul", CHOICES, "cumul depuis le début", False, ("non", "oui")),
            Slot("ordre", CHOICES, "défaut chronologique", False, ("chronologique", "antechronologique")),
        ),
        _sales_series,
    ),
    Entry(
        "comparaison_ventes",
        "Livraisons de plusieurs articles sur une même période, une colonne par article, sur une ligne.",
        (_articles_slot(required=True, min_items=2), _SALES_MEASURE, *_dates()),
        _sales_comparison,
    ),
    Entry(
        "evolution_ventes",
        "Articles dont les livraisons ont augmenté ou baissé d'une période à une autre ; avec n, "
        "les n plus fortes variations.",
        (
            _SALES_MEASURE,
            Slot("sens", CHOICES, "sens de la variation", options=("hausse", "baisse")),
            *_dates("_avant", what=" de la première période"),
            *_dates("_apres", what=" de la seconde période"),
            Slot(NUMBER, NUMBER, "les n plus fortes variations ; absent : tous les articles", required=False),
        ),
        _sales_change,
    ),
    Entry(
        "articles_livres", "Références des articles livrés sur une période.", _dates(), _delivered_articles
    ),
    Entry(
        "parts_ventes",
        "Part en pourcentage de chaque article dans les livraisons d'une période.",
        (_SALES_MEASURE, *_dates()),
        _sales_shares,
    ),
    Entry(
        "commandes_en_cours",
        "Commandes en cours, état actuel, sans date : quantité restant à livrer (vente) ou attendue en "
        "réception (achat), lignes (commande et référence) ou reste par commande.",
        (
            Slot(
                "type",
                CHOICES,
                "vente : reste à livrer ; achat : reste à recevoir",
                options=("achat", "vente"),
            ),
            Slot(
                "forme",
                CHOICES,
                "forme de la réponse",
                options=("quantite_restante", "lignes", "par_commande"),
            ),
            _articles_slot(),
            Slot(PARTNER, PARTNER, "client ou fournisseur nommé ; jamais une société", required=False),
        ),
        _orders_in_progress,
    ),
    Entry(
        "stock",
        "Stock actuel, sans date. mesure : la quantité ; forme : total, par_entrepot, entrepot_max "
        "(l'entrepôt qui en a le plus), nombre_articles (où la mesure est positive), part (% par article), "
        "minimum_par_entrepot (article le plus bas de chaque entrepôt).",
        (
            Slot(
                "mesure",
                CHOICES,
                "la quantité lue ; prévisionnel = en main + entrées − sorties",
                options=STOCK,
            ),
            Slot(
                "forme",
                CHOICES,
                "la forme de la réponse, jamais une quantité",
                options=(
                    "total",
                    "par_entrepot",
                    "entrepot_max",
                    "nombre_articles",
                    "part",
                    "minimum_par_entrepot",
                ),
            ),
            _articles_slot(),
        ),
        _stock,
    ),
    Entry(
        "retards_fournisseurs",
        "Par fournisseur, ses lignes d'achat reçues après la date promise sur une période de réception : "
        "nombre de lignes ou retard moyen en jours.",
        (
            Slot("mesure", CHOICES, "valeur par fournisseur", options=("nombre_lignes", "retard_moyen")),
            *_dates(),
            _SUPPLIER,
        ),
        _late_lines,
    ),
    Entry(
        "performance_fournisseur",
        "Ponctualité et délais des fournisseurs, par mois de commande ou sur toute la période.",
        (
            Slot(
                "indicateur",
                CHOICES,
                "taux_ponctualite en % ; delai_moyen_jours : de la commande à la réception",
                options=tuple(_PERFORMANCE),
            ),
            Slot(
                "pas",
                CHOICES,
                "mois : une ligne par mois ; periode : une valeur",
                options=("mois", "periode"),
            ),
            *_dates(),
            _SUPPLIER,
        ),
        _supplier_performance,
    ),
    Entry(
        "classement_fournisseurs",
        "Les n fournisseurs en tête, ou en queue, selon un critère sur une période.",
        (
            Slot("critere", CHOICES, "critère du classement", options=tuple(_RANKING)),
            _N,
            *_dates(),
            Slot("sens", CHOICES, "plus : en tête ; moins : en queue", False, ("plus", "moins")),
        ),
        _supplier_ranking,
    ),
    Entry(
        "achats_total",
        "Total ou moyenne des lignes d'achat confirmées sur une période de commande (de réception pour "
        "quantite_recue) ; sans période, tout l'historique.",
        (
            Slot(
                "mesure",
                CHOICES,
                "retard_moyen en jours ; montant = quantité × prix",
                options=tuple(_PURCHASES),
            ),
            *_dates(required=False),
            _articles_slot(),
            _SUPPLIER,
        ),
        _purchases_total,
    ),
    Entry(
        "prix_achat",
        "Prix unitaires d'achat d'articles : prix distincts, ou prix moyen par fournisseur.",
        (
            _articles_slot(required=True),
            Slot(
                "forme", CHOICES, "forme de la réponse", options=("prix_distincts", "moyenne_par_fournisseur")
            ),
            *_dates(required=False),
            _SUPPLIER,
        ),
        _purchase_prices,
    ),
    Entry(
        "commandes_achat",
        "Commandes d'achat selon leur état (brouillon : demande de prix non envoyée) : nombre de lignes, de "
        "commandes, ou leurs numéros.",
        (
            Slot("etat", CHOICES, "état de la commande", options=tuple(_STATES)),
            Slot(
                "forme",
                CHOICES,
                "forme de la réponse",
                options=("nombre_lignes", "nombre_commandes", "numeros"),
            ),
            *_dates(required=False),
            _SUPPLIER,
        ),
        _purchase_orders,
    ),
)
# The queries on the proposals (plan CP-01, decision 5), apart: B measured by QR2 does not offer them. Their
# descriptions are as short as can be: the prompt of B leaves about 370 tokens of its 4 096 for these two
# entries and the question together. The system message already gives the format of the dates, debut included
# and fin excluded, and how to copy an article or a supplier.
_PROPOSAL_DATES = (
    Slot(START, START, "si une date est écrite", False),
    Slot(END, END, "lendemain du dernier jour", False),
)
PROPOSAL_ENTRIES = (
    Entry(
        "propositions",
        "Propositions de commande de l'agent et décisions de l'acheteur, les plus récentes d'abord.",
        (
            Slot("etat", CHOICES, "si écrit ; proposee : à décider", False, _PROPOSAL_STATES),
            *_PROPOSAL_DATES,
            Slot(ARTICLES, ARTICLES, "références ou noms écrits", False),
            Slot(SUPPLIER, SUPPLIER, "fournisseur écrit", False),
            Slot(
                "ordre",
                CHOICES,
                "confiance_croissante : moins sûres d'abord",
                False,
                ("recentes", "confiance_croissante"),
            ),
        ),
        _proposals,
        exact_filters=True,
    ),
    Entry(
        "bilan_propositions",
        "Nombre de propositions de l'agent par état et part validée telle quelle.",
        (*_PROPOSAL_DATES, Slot("par", CHOICES, "défaut total", False, tuple(_BALANCE_BY))),
        _proposal_balance,
        exact_filters=True,
    ),
)
CATALOG: dict[str, Entry] = {entry.name: entry for entry in (*ENTRIES, *PROPOSAL_ENTRIES)}
assert len(CATALOG) == len(ENTRIES) + len(PROPOSAL_ENTRIES) <= MAX_ENTRIES  # decision 3


def no_function_schema() -> dict:
    """The function ``aucune_fonction``, without argument: the model calls it when no entry fits."""
    return {
        "type": "function",
        "function": {
            "name": NO_FUNCTION,
            "description": "Aucune fonction ne répond exactement à la question, ou elle sort des données.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    }


def tool_schemas(entries: Iterable[Entry] = ENTRIES) -> list[dict]:
    """``entries`` as tools, the 15 measured by default, then ``aucune_fonction`` (decision 6)."""
    return [entry.tool_schema() for entry in entries] + [no_function_schema()]
