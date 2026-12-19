"""The reviewed corrections of the copilot: their file, their rules, what the service does with them.

Plan HITL-04, lot 1, decisions 2 to 6. ``eval/text2sql/corrections.jsonl`` holds one line by report a person
has reviewed: the keys of ``dev.jsonl``, then ``usage``, ``origine``, ``signalement`` and ``relu_le``, never
the name of a user. A correction is an ``exemple`` or an ``evaluation``, never both: the copilot would be
judged on answers it was given.

- The examples are the **reviewed queries** of the service (``served``): the same question, its case, accents,
  spaces, simple plurals and final punctuation apart, gets the reviewed query, without the model. A question
  only close to it, another month or another article, is another question.
- They also join the examples of C and D in the service (``with_examples``), never those of the systems QR2
  measured (``systems.dev_examples``).
- ``check_corrections`` holds the rules of the plan; the review tool applies them before it writes a line, and
  a test to the whole file. It never quotes a question of the test set.
"""

import json
import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

import sqlglot
from sqlglot import exp

from mizan_text2sql import catalog, evaluation, pipeline, prompts, sandbox, systems
from mizan_text2sql.catalog import question_key
from mizan_text2sql.evaluation import KEYS, Question

EXAMPLE, EVALUATION = "exemple", "evaluation"
USAGES = (EXAMPLE, EVALUATION)
REGISTRY, ITERATION = "registre", "iteration"
# Who wrote the question of each origin: a user, never named, or the session that wrote the demonstration.
AUTHORS = {REGISTRY: "utilisateur", ITERATION: "executant"}
ADDED_KEYS = ("usage", "origine", "signalement", "relu_le")
FIRST_NUMBER = 501  # n1-501, n2-501…: far from the ids of dev.jsonl and test.jsonl


class InvalidCorrection(ValueError):
    """A line of the corrections, or the whole file, that breaks a rule of the plan; its message is French."""


@dataclass(frozen=True)
class Correction:
    """A correction reviewed by a person.

    Attributes:
        question: The question understood, its query and the companies of its answer, as in ``dev.jsonl``.
        usage: ``exemple``, served and given to C and D, or ``evaluation``, only asked.
        origin: ``registre`` (a report of a user) or ``iteration`` (the demonstration of the plan).
        report: The number of the report in its registry; None for a question no one reported.
        reviewed_on: The day of the review.
    """

    question: Question
    usage: str
    origin: str
    report: int | None
    reviewed_on: date


# --- The file (decision 3) ------------------------------------------------------------------


def load_corrections(path: Path | None = None) -> list[Correction]:
    """The corrections of ``path``, ``systems.CORRECTIONS`` by default, each line checked, none twice.

    Raises:
        InvalidCorrection: naming the line, if the file is missing, a line is malformed, or an id or a
            question (``question_key``) is already in it.
    """
    path = path if path is not None else systems.CORRECTIONS
    try:
        text = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        raise InvalidCorrection(f"{path.name} absent : {path}") from None
    except UnicodeDecodeError:
        raise InvalidCorrection(f"{path.name} : pas en UTF-8") from None
    found: list[Correction] = []
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            _add(found, _from_record(json.loads(line)))
        except ValueError as error:  # not JSON, InvalidQuestion, a malformed date, InvalidCorrection
            raise InvalidCorrection(f"{path.name}, ligne {number} : {error}") from None
    return found


def _add(found: list[Correction], correction: Correction) -> None:
    """Add ``correction`` to ``found``, unless its id or its question is there already (decision 4)."""
    key = question_key(correction.question.question)
    for other in found:
        if other.question.id == correction.question.id:
            raise InvalidCorrection(f"l'identifiant {other.question.id} est déjà pris")
        if question_key(other.question.question) == key:
            raise InvalidCorrection(
                f"question déjà dans les corrections ({other.question.id}, {other.usage})"
            )
    found.append(correction)


def _from_record(record: object) -> Correction:
    """A correction from one line: the keys of ``dev.jsonl``, checked by ``evaluation``, then the others."""
    if not isinstance(record, dict) or set(record) != {*KEYS, *ADDED_KEYS}:
        raise InvalidCorrection(f"clés attendues : {', '.join((*KEYS, *ADDED_KEYS))}")
    usage, origin, report, day = (record[key] for key in ADDED_KEYS)
    if usage not in USAGES:
        raise InvalidCorrection(f"usage {usage!r} : exemple ou evaluation")
    if origin not in AUTHORS or record["auteur"] != AUTHORS[origin]:
        raise InvalidCorrection("origine ou auteur inattendu : jamais le nom d'un utilisateur")
    if not (type(report) is int and report > 0) and not (report is None and origin == ITERATION):
        raise InvalidCorrection(f"signalement {report!r} : le numéro du signalement au registre")
    if not isinstance(day, str):
        raise InvalidCorrection("relu_le : une date AAAA-MM-JJ")
    asked = {key: record[key] for key in KEYS} | {"auteur": "executant"}  # an author evaluation knows
    question = Question.from_record(asked)
    if not question.answerable:
        raise InvalidCorrection("une correction a une requête")
    return Correction(
        replace(question, author=record["auteur"]), usage, origin, report, date.fromisoformat(day)
    )


def record(correction: Correction) -> dict:
    """The line of ``correction``, as ``load_corrections`` reads it."""
    question = correction.question
    values = {key: getattr(question, field) for key, field in KEYS.items()}
    return {
        **values,
        "societes": list(question.companies),
        "vues": list(question.views),
        "usage": correction.usage,
        "origine": correction.origin,
        "signalement": correction.report,
        "relu_le": correction.reviewed_on.isoformat(),
    }


def lines(corrections: Iterable[Correction]) -> bytes:
    """``corrections`` as lines of the file: UTF-8, LF."""
    return "".join(json.dumps(record(item), ensure_ascii=False) + "\n" for item in corrections).encode()


def new_question(
    text: str, sql: str, companies: Sequence[int], *, author: str, note: str, known: Sequence[Correction]
) -> Question:
    """The question of a new correction: its id, its level, its order and its views come from ``sql``.

    The level follows the cahier, by the form of the query: a window or a subquery, 3; several views or a
    grouping, 2; else 1. An order is asked when the query ends with an order by and no limit, as in every
    reference of ``dev.jsonl``.

    Raises:
        InvalidCorrection: if the sandbox refuses ``sql``.
    """
    tree = _analysed(sql)
    views = sorted({table.name for table in tree.find_all(exp.Table) if table.db == sandbox.SCHEMA})
    nested = any(query is not tree for query in tree.find_all(exp.Select)) or any(tree.find_all(exp.Window))
    level = 3 if nested else 2 if len(views) > 1 or tree.args.get("group") else 1
    ordered = bool(tree.args.get("order")) and not tree.args.get("limit")
    taken = [int(item.question.id[3:]) for item in known if item.question.level == level]
    number = max([FIRST_NUMBER - 1, *taken]) + 1
    return Question(
        f"n{level}-{number}", text, level, tuple(companies), sql, ordered, tuple(views), author, note
    )


def _analysed(sql: str) -> exp.Expression:
    """The tree of ``sql`` as the sandbox would run it, its views qualified.

    Raises:
        InvalidCorrection: with the rule of the sandbox that ``sql`` breaks.
    """
    try:
        return sqlglot.parse_one(sandbox.analyse(sql), read="postgres")
    except sandbox.Refused as refused:
        raise InvalidCorrection(f"requête refusée par le bac à sable ({refused})") from None


# --- What the service does with them (decisions 5 and 6) ---------------------------------------


def served(corrections: Iterable[Correction]) -> dict[str, Correction]:
    """The reviewed queries, by ``question_key``: the examples only, an evaluation being only asked."""
    return {question_key(item.question.question): item for item in corrections if item.usage == EXAMPLE}


def with_examples(
    examples: Sequence[pipeline.Example], corrections: Iterable[Correction]
) -> list[pipeline.Example]:
    """``examples``, then the corrections served, for C and D in the service.

    Neither a question ``examples`` already holds, nor a query on a view the prompt of C does not list.
    """
    known = {question_key(example.question) for example in examples}
    return [
        *examples,
        *(
            pipeline.Example(item.question.question, item.question.sql, item.question.views)
            for key, item in served(corrections).items()
            if key not in known and set(item.question.views) <= set(prompts.PROMPT_VIEWS)
        ),
    ]


# --- The rules (decisions 2 and 4) ---------------------------------------------------------------

_UNITS = r"(?:jour|semaine|week-?end|quinzaine|mois|trimestre|semestre|annee|an|exercice)s?"
_DAYS = r"(?:(?:lun|mar|mercre|jeu|vendre|same)di|dimanche)"
_SEASONS = r"(?:printemps|ete|automne|hiver)"
_COUNT = rf"(?:[0-9]+|une?|{'|'.join(catalog._COUNTS)})"
_NEXT = r"(?:derniere?|passee?|prochaine?)s?"
_END = r"(?![a-z0-9_])"
_DATED = rf" (?:de |du |d')?(?:mois de |mois d'|l'annee |l'an )?(?:{catalog._MONTHS}|20[0-9]{{2}}){_END}"
TODAY = r"aujourd[' ]?hui"
# A period counted from the day of the question, in a folded text. « les 5 derniers jours de mars 2026 » is
# none, « le dernier jour où… » neither, nor « à ce jour », the present state, nor « a été passée ».
_RELATIVE = re.compile(
    rf"(?<![a-z0-9_-])(?:"
    rf"{_UNITS} (?:{_NEXT}|en cours|courante?)"
    rf"|(?:{_DAYS}|{_SEASONS}|{catalog._MONTHS}) (?:dernier|prochain)"
    rf"|(?:{_COUNT} {_NEXT}|{_NEXT} {_COUNT}) {_UNITS}(?!{_DATED})"
    rf"|(?:derniere?|prochaine?)s? (?!jour(?!s)){_UNITS}(?! (?:ou |qui |avec |de |du |d'))"
    rf"|(?:(?<!a )ce jour|(?:ce|cet|cette) (?!jour){_UNITS})(?!-la)|ces jours-ci"
    rf"|(?:depuis|il y a) (?:les )?{_COUNT} {_UNITS}(?!{_DATED})"
    rf"|depuis (?:le )?debut (?:du |de la |de l'|d'){_UNITS}(?!{_DATED})"
    rf"|{TODAY}|(?:avant-)?hier|demain|recemment|dernierement|bientot|prochainement|ces (?:derniers )?temps"
    rf"){_END}"
)
# What only the reviewer can tell: a period to come or a delay (« dans les 7 jours »), the month before the
# day or before another one, a month whose year is not written.
_UNSURE = re.compile(
    rf"(?<![a-z0-9_-])(?:{_UNITS} (?:precedente?|suivante?|ecoulee?)s?"
    rf"|(?:dans|d'ici) (?:les )?{_COUNT} {_UNITS}|(?:debut|fin) (?:du |de la |de l'){_UNITS}(?!{_DATED})"
    rf"|{_DAYS} (?:passe|suivant|precedent)|(?:cet?|l') ?{_SEASONS}(?! 20[0-9]{{2}})){_END}"
)
_MONTH = re.compile(rf"(?<![a-z0-9_])(?:{catalog._MONTHS}){_END}")
_YEAR = re.compile(r"\b20[0-9]{2}\b")
_PRESENT_VIEWS = {"v_stock_niveau", "v_commandes_en_cours"}  # the present state, which has no date


def relative_phrase(question: str) -> str | None:
    """The phrase of ``question`` that counts a period from the day it is asked, or None."""
    found = _RELATIVE.search(catalog._fold(re.sub(r"[ -]là\b", "-là", question)))
    return found[0] if found else None


def _hard_dated(phrase: str, tree: exp.Expression) -> bool:
    """Whether a query of ``phrase``, a relative period, would be wrong another day: it reads no current day.

    « aujourd'hui » on a view of the present state needs none, if the query writes no date.
    """
    if any(evaluation._relative(node) for node in tree.walk()):
        return False
    views = {table.name for table in tree.find_all(exp.Table) if table.db == sandbox.SCHEMA}
    dated = any(catalog._ISO.search(text.name) for text in tree.find_all(exp.Literal))
    return not (re.fullmatch(TODAY, phrase) and views <= _PRESENT_VIEWS and not dated)


def check_corrections(
    corrections: Sequence[Correction], *, dev: Collection[str], test: Collection[str]
) -> None:
    """Check every correction against the sandbox and the two sets, given by their ``question_key``.

    A development question may be served, never evaluate: it is an example of C (decision 4).

    Raises:
        InvalidCorrection: naming the correction and the rule it breaks, never a question of the test set.
    """
    for item in corrections:
        question, key = item.question, question_key(item.question.question)
        where = f"{question.id} : "
        if key in test:
            raise InvalidCorrection(f"{where}présente dans le jeu de test")
        if key in dev and item.usage == EVALUATION:
            raise InvalidCorrection(
                f"{where}question du jeu de développement, donc déjà un exemple : jamais une évaluation"
            )
        if re.match(r"et\b", catalog._fold(question.question)):
            raise InvalidCorrection(f"{where}question de suite incomplète : son sujet est dans la précédente")
        tree = _analysed(question.sql)
        views = {table.name for table in tree.find_all(exp.Table) if table.db == sandbox.SCHEMA}
        if not views or set(question.views) != views:
            raise InvalidCorrection(
                f"{where}vues lues par la requête : {', '.join(sorted(views)) or 'aucune'}"
            )
        phrase = relative_phrase(question.question)
        if phrase is not None and _hard_dated(phrase, tree):
            raise InvalidCorrection(
                f"{where}« {phrase} » est une période relative : la requête doit utiliser current_date, une "
                "date écrite en dur serait fausse plus tard"
            )


def check_addition(
    correction: Correction, known: Sequence[Correction], *, dev: Collection[str], test: Collection[str]
) -> None:
    """Check ``correction`` before it joins ``known``: the service must read its line, its rules hold, and its
    id and its question are new.

    Raises:
        InvalidCorrection: naming the rule it breaks.
    """
    companies = correction.question.companies
    if not set(companies) <= set(evaluation.COMPANIES) or len(set(companies)) < len(companies):
        raise InvalidCorrection(
            f"sociétés {', '.join(map(str, companies))} : le fichier n'admet que les sociétés "
            f"{', '.join(map(str, evaluation.COMPANIES))}, chacune une fois"
        )
    try:
        _add(list(known), _from_record(record(correction)))
    except evaluation.InvalidQuestion as error:
        raise InvalidCorrection(f"ligne que le service ne pourrait pas lire : {error}") from None
    check_corrections([correction], dev=dev, test=test)


def _groupings(tree: exp.Expression) -> list[set[str]]:
    """The columns of each ``GROUP BY`` of a query, one set by select (subqueries and CTE apart).

    A position (``group by 2``), or an alias of the select list (``group by nom``), counts as the columns of
    the expression it names; an expression, a ``ROLLUP`` or a ``CUBE``, as the columns it holds.
    """
    found = []
    for group in tree.find_all(exp.Group):
        shown = group.parent.expressions if isinstance(group.parent, exp.Select) else []
        aliases = {node.alias: node.this for node in shown if isinstance(node, exp.Alias)}
        names = set()
        for node in group.walk():
            if isinstance(node, exp.Literal) and node.parent is group and node.is_int:
                if 0 < int(node.this) <= len(shown):
                    names |= {column.name for column in shown[int(node.this) - 1].find_all(exp.Column)}
            elif isinstance(node, exp.Column) and not node.table and node.name in aliases:
                names |= {column.name for column in aliases[node.name].find_all(exp.Column)}
            elif isinstance(node, exp.Column):
                names.add(node.name)
        found.append(names)
    return found


def cautions(question: str, sql: str) -> list[str]:
    """What the reviewer must check, though no rule refuses it: a query right for one user, or one day, only.

    A question that names a company whose query does not filter it would add the other companies of the user;
    a query that filters a company the question does not name is empty for a user of another one; a phrase
    that may count from the day of the question (``_UNSURE``) asks for another period later; a query grouped
    by the name of an article alone adds two articles of the same name (E-COM12 and E-COM13, review of
    HITL-04).

    Raises:
        InvalidCorrection: if the sandbox refuses ``sql``.
    """
    tree, text = _analysed(sql), catalog._fold(question)
    columns = [column for column in tree.find_all(exp.Column) if column.name == "societe_id"]
    filtered = any(
        isinstance(column.parent, exp.EQ | exp.In) and column.parent.find(exp.Literal) for column in columns
    )
    joins = [column for column in columns if isinstance(column.parent, exp.EQ)]
    city = any(name in text for name in catalog.CITIES)
    found = []
    named = city or re.search(r"\bsocietes? [0-9]", text)
    if named and not filtered and len(joins) == len(columns):  # neither filtered nor shown apart
        found.append(
            "la question nomme une société et la requête ne filtre pas societe_id : pour un utilisateur de "
            "plusieurs sociétés, elle les additionnerait"
        )
    if filtered and not city and not re.search(r"\b(?:societe|ville)s?\b", text):
        found.append(
            "la requête filtre societe_id et la question ne nomme aucune société : pour un utilisateur d'une "
            "autre société, elle serait vide"
        )
    unsure = _UNSURE.search(text) or (None if _YEAR.search(text) else _MONTH.search(text))
    if unsure and not any(evaluation._relative(node) for node in tree.walk()):
        found.append(
            f"« {unsure[0]} » se compte peut-être depuis le jour de la question : la requête devrait alors "
            "utiliser current_date"
        )
    if any("article" in names and not names & {"article_id", "reference"} for names in _groupings(tree)):
        found.append(
            "la requête groupe par le nom de l'article sans article_id ni reference : deux articles du même "
            "nom seraient additionnés"
        )
    return found
