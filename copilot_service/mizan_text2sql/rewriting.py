"""Rewriting of a follow-up question into a complete one (plan CP-01, lot 2, decisions 12 and 13).

The engine reads one question alone. When the panel gives the previous question understood, one call to the
local model writes the new one in full, « Et en novembre ? » after « Quel montant avons-nous livré en mars
2026 ? » becoming « Quel montant avons-nous livré en novembre 2026 ? »; the engine then answers it, unchanged.

- **Always a local model**, whatever the engine served: ``Rewriter`` refuses the client of an API. By default
  ``systems.REFERENCE_MODEL``, else the local model the question names (plan CP-02/ODO-08, decision 3).
  Temperature 0 and a fixed seed.
- **Two texts and the day.** The prompt holds the two questions and the date of the day, never a row, a query
  or an answer. The periods of the day (« le mois dernier »: novembre 2026) are written by the code: a model
  of 7 billion parameters counts badly.
- **Never an error for the rewriting alone.** An empty, too long or unreadable reply, one that loses a
  number of the question typed, or a model too slow or out of reach, gives the question as it was typed, with
  the reason, which the answer tells.
"""

import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta

from mizan_text2sql import llm, systems
from mizan_text2sql.catalog import question_key, utc_today

logger = logging.getLogger(__name__)

MODEL = systems.REFERENCE_MODEL
NUM_PREDICT = 384  # a question of 1 000 characters is about 300 tokens
MAX_LENGTH = 1000  # the longest question of the API
# Seconds, the load of the model included: the engine answers after it, and Odoo waits 180 s in all.
TIMEOUT = 60.0

# Reasons of a rewriting that cannot be used, told by the answer.
EMPTY = "vide"
TOO_LONG = "trop longue"
UNREADABLE = "illisible"
LOST_NUMBER = "nombre perdu"
TOO_SLOW = "modèle trop lent"
UNREACHABLE = "modèle injoignable"

_DAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
_MONTHS = (
    *("janvier", "février", "mars", "avril", "mai", "juin"),
    *("juillet", "août", "septembre", "octobre", "novembre", "décembre"),
)
_LABEL = re.compile(r"^(?:nouvelle )?question(?: complète| réécrite| comprise)?\s*:\s*", re.IGNORECASE)
_QUOTES = {"«": "»", "“": "”", '"': '"', "'": "'"}
_CODE = ("```", "{", "[{", '["')  # a block or JSON; « [E-COM11] Armoire » is the name of an article in Odoo
# « 1 000 » is one number; « E-COM08 100 » is two, and so is « 2025 100 ».
_GROUPED = re.compile(r"(?<!\w)[1-9][0-9]{0,2}(?: [0-9]{3})+(?![0-9])")
_QUERY = re.compile(r"^(?:select|with|insert|update|delete)\b", re.IGNORECASE)

SYSTEM = """\
Tu réécris la nouvelle question d'un acheteur pour qu'elle se comprenne seule, sans la question précédente.
Nous sommes le {day}.

Règles :
- Si la nouvelle question est une suite (« et… », « et pour… », « le même… », un mot ou une date seuls), \
reprends la question précédente mot pour mot et n'y change que ce que la suite demande : une date, un \
article, un fournisseur, une société, un tri ou un nombre.
- Si la nouvelle question se comprend déjà seule, recopie-la mot pour mot : n'y ajoute rien de la question \
précédente.
- Dans une suite, écris la période en toutes lettres, avec son année. {periods}.
- Garde les références d'articles et les noms tels qu'ils sont écrits.
- Réponds par une seule question, courte, en français, sans explication ni guillemets."""

# Made-up names, close to none of the base: the model must copy a structure, never a value. The relative dates
# are those of the day, in braces: without an example, the model keeps « hier » or writes another month.
EXAMPLES = (
    (
        "Combien de tabourets ZX-12 avons-nous livrés en avril 2024 ?",
        "Et en mai ?",
        "Combien de tabourets ZX-12 avons-nous livrés en mai 2024 ?",
    ),
    (
        "Quel est le retard moyen du fournisseur Dubois en 2024 ?",
        "Et pour Martin & Fils ?",
        "Quel est le retard moyen du fournisseur Martin & Fils en 2024 ?",
    ),
    (
        "Quels sont les 5 articles les plus vendus en 2024 à Lyon ?",
        "Donne le nombre de lampes ZX-40 en stock.",
        "Donne le nombre de lampes ZX-40 en stock.",
    ),
    (
        "Combien de lampes ZX-40 avons-nous vendues en avril 2024 ?",
        "Pareil pour le mois dernier",
        "Combien de lampes ZX-40 avons-nous vendues en {Le mois dernier} ?",
    ),
    (
        "Combien de lampes ZX-40 avons-nous vendues ce mois-ci ?",
        "Et hier, combien ?",
        "Combien de lampes ZX-40 avons-nous vendues le {Hier} ?",
    ),
    (
        "Quel est le retard moyen du fournisseur Dubois en 2024 ?",
        "Pareil pour l'année dernière",
        "Quel est le retard moyen du fournisseur Dubois en {L'année dernière} ?",
    ),
    (
        "Combien de lampes ZX-40 avons-nous vendues ce mois-ci ?",
        "Quels clients ont commandé la semaine dernière ?",
        "Quels clients ont commandé la semaine dernière ?",
    ),
    (
        "Quels sont les 5 articles les plus vendus en 2024 à Lyon ?",
        "Seulement les 2 premiers",
        "Quels sont les 2 articles les plus vendus en 2024 à Lyon ?",
    ),
)


@dataclass(frozen=True)
class Understood:
    """The question given to the engine; ``failure``, why it is the one typed and not a rewriting."""

    question: str
    failure: str | None = None


def _written(day: date, *, month: bool = True, year: bool = True) -> str:
    """« 7 décembre 2026 », without its month or its year when a period writes them once."""
    number = "1er" if day.day == 1 else str(day.day)
    return f"{number}{f' {_MONTHS[day.month - 1]}' if month else ''}{f' {day.year}' if year else ''}"


def _week(monday: date) -> str:
    """« du 7 au 13 décembre 2026 »."""
    sunday = monday + timedelta(days=6)
    same_year = monday.year == sunday.year
    start = _written(monday, month=monday.month != sunday.month, year=not same_year)
    return f"du {start} au {_written(sunday)}"


def _month(day: date) -> str:
    return f"{_MONTHS[day.month - 1]} {day.year}"


def periods(today: date) -> dict[str, str]:
    """The relative dates and how ``today`` writes them, without a day of the week: the entries on the
    proposals refuse « mardi » (``catalog.relative_period``)."""
    monday = today - timedelta(days=today.weekday())
    return {
        "Aujourd'hui": _written(today),
        "Hier": _written(today - timedelta(days=1)),
        "Cette semaine": _week(monday),
        "La semaine dernière": _week(monday - timedelta(weeks=1)),
        "Ce mois-ci": _month(today),
        "Le mois dernier": _month(today.replace(day=1) - timedelta(days=1)),
        "Cette année": str(today.year),
        "L'année dernière": str(today.year - 1),
    }


def build_messages(question: str, previous: str, today: date) -> list[dict]:
    """The prompt: the rules with the day and its periods, the examples, then the two questions."""
    written = periods(today)
    system = SYSTEM.format(
        day=f"{_DAYS[today.weekday()]} {_written(today)}",
        periods=". ".join(f"{phrase} : {period}" for phrase, period in written.items()),
    )
    messages = [{"role": "system", "content": system}]
    for before, asked, complete in EXAMPLES:
        messages += [
            {"role": "user", "content": _turn(before, asked)},
            {"role": "assistant", "content": complete.format_map(written)},
        ]
    return [*messages, {"role": "user", "content": _turn(previous, question)}]


def _turn(previous: str, question: str) -> str:
    """The two questions, each on one line, however they were typed."""
    previous, question = " ".join(previous.split()), " ".join(question.split())
    return f"Question précédente : {previous}\nNouvelle question : {question}"


def _unquoted(text: str) -> str:
    """``text`` without the quotes around the whole of it; those of a name it quotes are kept."""
    text = text.strip()
    while len(text) > 1 and _QUOTES.get(text[0]) == text[-1]:
        opening, closing, inside = text[0], text[-1], text[1:-1]
        depth = 0
        for char in inside:
            depth += (char == opening) - (char == closing) if opening != closing else -(char == opening)
            if depth < 0:  # the first quote closes before the end: « Chaises » et « lampes »
                return text
        text = inside.strip()
    return text


def read_question(reply: llm.Reply) -> Understood:
    """The question that ``reply`` writes, without the label or the quotes around it; or why it has none.

    On a failure, ``question`` is empty: ``Rewriter`` keeps the one typed.
    """
    text = _unquoted(_LABEL.sub("", _unquoted(reply.text)))
    if not text:
        return Understood("", EMPTY)
    if reply.done_reason == "length" or len(text) > MAX_LENGTH:
        return Understood("", TOO_LONG)
    if len(text.splitlines()) > 1 or text.startswith(_CODE) or _QUERY.match(text):
        return Understood("", UNREADABLE)
    if not re.search(r"[^\W\d_]", text):  # not a letter
        return Understood("", UNREADABLE)
    return Understood(text)


class Rewriter:
    """The rewriting of a follow-up question by the local model (decision 13).

    Raises:
        ValueError: for the client of an API: the questions of the session never leave for the rewriting.
    """

    def __init__(self, client: llm.Client, model: str = MODEL) -> None:
        if isinstance(client, llm.ApiClient | llm.ServiceClient):
            raise ValueError("la réécriture demande le modèle local, jamais une API")
        self.client = client
        self.model = model

    def with_model(self, model: str) -> "Rewriter":
        """The same rewriting by another local model."""
        return Rewriter(self.client, model)

    def rewrite(self, question: str, previous: str, *, today: date | None = None) -> Understood:
        """``question`` written in full, from ``previous``; itself if it is complete, or if it fails.

        Args:
            question: The question typed.
            previous: The last question understood of the panel.
            today: The day of the relative dates; the UTC day of the service by default.
        """
        messages = build_messages(question, previous, today or utc_today())
        options = llm.Options(num_predict=NUM_PREDICT)  # the num_ctx of the engine: the model stays loaded
        try:
            found = read_question(self.client.chat(self.model, messages, options=options))
        except (llm.PromptTooLong, llm.Truncated):
            found = Understood("", TOO_LONG)
        except llm.LlmTimeout:
            found = Understood("", TOO_SLOW)
        except llm.LlmError as error:
            logger.warning("réécriture impossible : %s", type(error).__name__)
            found = Understood("", UNREACHABLE)
        except Exception as error:  # a reply that is no JSON, or not the one of /api/chat
            logger.warning("réécriture illisible : %s", type(error).__name__)
            found = Understood("", UNREADABLE)
        if found.failure is not None:
            return Understood(question, found.failure)
        if same_text(found.question, question):
            return Understood(question)
        if not _numbers(question) <= _numbers(found.question):  # « la société 1 » lost: every company asked
            return Understood(question, LOST_NUMBER)
        return found


def _numbers(text: str) -> set[str]:
    """The numbers of ``text``, as written: its runs of digits, those of the references included.

    « 1 000 » is « 1000 », whatever its space. A number written otherwise is another one: « 03/2025 » become
    « mars 2025 », or « 3 » become « trois », is a number lost, and the question typed is kept.
    """
    text = " ".join(text.split())  # a no-break or a thin space becomes a simple one
    return set(re.findall(r"[0-9]+", _GROUPED.sub(lambda match: match[0].replace(" ", ""), text)))


def same_text(one: str, other: str) -> bool:
    """Whether two texts differ only by their case, accents, spaces, apostrophes, simple plurals or end."""
    return question_key(one) == question_key(other)
