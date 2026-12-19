"""Evaluation of the Text-to-SQL copilot: question set, split, comparison of results, fingerprint (CP-05).

Plan CP-05, decisions 4 to 11. The set is two JSONL files, ``eval/text2sql/dev.jsonl`` and ``test.jsonl``, one
question per line with French keys. ``load_questions`` reads a file and checks each question alone;
``check_questions`` checks the two files together: ids, texts, references, views, split. Neither reads a base:
the references are checked by sqlglot and ``sandbox.analyse`` only, and run by the verifier of lot 3.
``check_sources`` traces the questions of third parties and models to the lines of their two sources, read by
``load_source``, or to the lines discarded, read by ``load_discarded`` (amendment of 17 November 2026).

The official measure is strict execution accuracy (decision 10): ``same_result`` compares the result of a
prediction to the expected one, after ``normalize``. ``fingerprint_sql`` is the read-only script whose result
pins the rows of the five views the expected results were computed on (decision 1). ``wilson`` gives the
interval of an accuracy (decision 11).
"""

import codecs
import hashlib
import json
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple, Protocol

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from mizan_text2sql.sandbox import PERIMETER, SCHEMA, VIEWS, Refused, analyse, analyse_raw

UNANSWERABLE = "sans-reponse"
LEVELS = (1, 2, 3, UNANSWERABLE)
COMPANIES = (1, 2, 3)  # the companies the fingerprint of the views covers (decision 1)
_ID_PREFIX = {1: "n1", 2: "n2", 3: "n3", UNANSWERABLE: "sr"}
_ID = re.compile(r"(n[123]|sr)-[0-9]{3}")
# The authors whose questions come from a source, tiers.txt or modeles.txt (amendment of 17 November, 1).
SOURCE_GROUPS = ("tiers", "modele")
_SOURCE_CODE = re.compile(rf"({'|'.join(SOURCE_GROUPS)})-[0-9]{{2}}")
# Decision 5, and modele-NN: a question an external language model wrote from appendix A (13 November 2026).
_AUTHOR = re.compile(rf"executant|marc|{_SOURCE_CODE.pattern}")
# Why a question has no answer (amendment, point 5): out of the domain of the company, or out of the views.
CATEGORIES = ("hors-domaine", "hors-vues")
# Keys of a line of the set (decision 4) and the fields of Question they fill; sql_brut is optional, and
# categorie is set on a question without answer only.
KEYS = {
    "id": "id",
    "question": "question",
    "niveau": "level",
    "societes": "companies",
    "sql": "sql",
    "ordre": "ordered",
    "vues": "views",
    "auteur": "author",
    "note": "note",
}
OPTIONAL_KEYS = {"sql_brut": "raw_sql", "categorie": "category"}
# Relative dates (decision 8): the base stops on 31 October 2026 while the day of reading moves on. sqlglot
# reads now() as CURRENT_TIMESTAMP. PostgreSQL also reads 'now', 'today', 'tomorrow' and 'yesterday' as dates,
# cast or compared to a date column, alone or with a time ('yesterday 00:00'), whatever the form of the
# string; a text such as 'Now Furniture' or '%today%' is no date.
_RELATIVE_NODES = (exp.CurrentDate, exp.CurrentTimestamp, exp.CurrentTime, exp.Localtime, exp.Localtimestamp)
_RELATIVE_FUNCTIONS = frozenset(
    {"now", "transaction_timestamp", "statement_timestamp", "clock_timestamp", "timeofday"}
)
_RELATIVE_STRING = re.compile(r"[\s0-9:.+-]*(now|today|tomorrow|yesterday)[\s0-9:.+-]*", re.IGNORECASE)
_STRINGS = (exp.ByteString, exp.UnicodeString, exp.RawString, exp.National)  # E'', U&'', $$...$$, N''
# Window functions whose value depends on the order of the rows (review of lot 2a): without an order by in
# over, PostgreSQL may give them in any order.
_ORDERED_WINDOWS = (exp.RowNumber, exp.Ntile, exp.Lag, exp.Lead, exp.FirstValue, exp.LastValue, exp.NthValue)
# Decision 9: the tables of Odoo a sql_brut may read, in public, are ``sandbox.PERIMETER``, which the raw
# sandbox of QR2 reads too (lot 2); how many test questions of each level, the first by SHA-256 of their id,
# carry one at least.
RAW_PER_LEVEL = 17
DIGITS = 6  # decimals kept by normalize (decision 10)
Z_95 = 1.959964  # quantile 0.975 of the standard normal law


class InvalidQuestion(ValueError):
    """A question, or the two files of the set, that break a rule of plan CP-05."""


@dataclass(frozen=True)
class Question:
    """One question of the set (decision 4), with English names for its French keys.

    Attributes:
        id: ``n1-001``, ``n2-001``, ``n3-001`` or ``sr-001``: the prefix gives the level.
        question: The French text, word for word.
        level: 1, 2, 3 or ``"sans-reponse"``.
        companies: The companies passed to the sandbox, among 1, 2 and 3.
        sql: Reference on the views; None for a question without answer.
        ordered: Whether the question asks for an order, so that the rows compare in order.
        views: The views ``sql`` reads.
        author: ``executant``, ``marc``, ``tiers-NN`` or ``modele-NN``.
        note: Reading retained, or why there is no answer.
        raw_sql: Optional reference on Odoo's tables (decision 9).
        category: For a question without answer only, ``hors-domaine`` or ``hors-vues`` (amendment, point 5).
    """

    id: str
    question: str
    level: int | str
    companies: tuple[int, ...]
    sql: str | None
    ordered: bool
    views: tuple[str, ...]
    author: str
    note: str
    raw_sql: str | None = None
    category: str | None = None

    @property
    def answerable(self) -> bool:
        return self.level != UNANSWERABLE

    @property
    def group(self) -> str:
        """Group of authors of the strata (decision 7): ``tiers``, ``modele``, or ``equipe`` for the team."""
        return self.author.partition("-")[0] if "-" in self.author else "equipe"

    @classmethod
    def from_record(cls, record: object, where: str = "") -> "Question":
        """Build a question from one line of the set, checked alone.

        Raises:
            InvalidQuestion: naming ``where`` and the first rule ``record`` breaks.
        """
        if not isinstance(record, dict):
            raise InvalidQuestion(f"{where}a question is a JSON object")
        name = record.get("id")

        def refuse(problem: str) -> InvalidQuestion:
            return InvalidQuestion(f"{where}{name!r}: {problem}")

        missing = [key for key in KEYS if key not in record]
        unknown = sorted(record.keys() - KEYS.keys() - OPTIONAL_KEYS.keys())
        if missing or unknown:
            raise refuse(f"missing keys {missing}, unknown keys {unknown}")
        fields = {KEYS[key]: value for key, value in record.items() if key in KEYS}
        fields |= {field: record.get(key) for key, field in OPTIONAL_KEYS.items()}
        level = fields["level"]
        if not (level == UNANSWERABLE or (type(level) is int and level in LEVELS)):  # neither True nor 1.0
            raise refuse(f"niveau {level!r} is not one of {list(LEVELS)}")
        if not isinstance(name, str) or not _ID.fullmatch(name) or name[:2] != _ID_PREFIX[level]:
            raise refuse(f"the id must read {_ID_PREFIX[level]}-NNN for the niveau {level!r}")
        if not isinstance(fields["question"], str) or not fields["question"].strip():
            raise refuse("the question is an empty text")
        companies = fields["companies"]
        if (
            not isinstance(companies, list)
            or not companies
            or not all(_company(c) for c in companies)
            or len(set(companies)) != len(companies)
        ):
            among = list(COMPANIES)
            raise refuse(
                f"societes {companies!r} is not a non-empty list of distinct companies among {among}"
            )
        answerable, sql, raw_sql = level != UNANSWERABLE, fields["sql"], fields["raw_sql"]
        if answerable and not _text(sql):
            raise refuse("a question with an answer needs its sql")
        if answerable and raw_sql is not None and not _text(raw_sql):
            raise refuse("sql_brut is an empty text")
        if not answerable and (sql is not None or raw_sql is not None):
            raise refuse("a question without answer has neither sql nor sql_brut")
        if not isinstance(fields["ordered"], bool):
            raise refuse("ordre is true or false")
        if not answerable and fields["ordered"]:
            raise refuse("a question without answer has no rows to order: ordre is false")
        views = fields["views"]
        if not isinstance(views, list) or not all(isinstance(view, str) for view in views):
            raise refuse("vues is a list of view names")
        if not isinstance(fields["author"], str) or not _AUTHOR.fullmatch(fields["author"]):
            raise refuse(f"auteur {fields['author']!r} is not executant, marc, tiers-NN or modele-NN")
        if not isinstance(fields["note"], str) or (not answerable and not fields["note"].strip()):
            raise refuse("note is a text, which gives the reason of a question without answer")
        if answerable and "categorie" in record:  # even null: only a question without answer has one
            raise refuse("categorie is set on a question without answer only")
        if not answerable and fields["category"] not in CATEGORIES:
            raise refuse(f"categorie {fields['category']!r} is not one of {list(CATEGORIES)}")
        return cls(**{**fields, "companies": tuple(companies), "views": tuple(views)})


def _company(value: object) -> bool:
    return type(value) is int and value in COMPANIES  # neither True nor 1.0


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


class _RepeatedKey(ValueError):
    """A key given twice in one JSON object, whose last value json would keep without a word."""


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    """``object_pairs_hook`` of ``json.loads`` that refuses a key given twice."""
    repeated = sorted(key for key, count in Counter(key for key, _ in pairs).items() if count > 1)
    if repeated:
        raise _RepeatedKey(f"the key {repeated[0]!r} appears twice")
    return dict(pairs)


def load_questions(path: Path) -> list[Question]:
    """Read one file of the set, each question checked alone, each id once.

    The file is UTF-8, with or without a BOM; lines end on ``\\n`` only, never on U+2028, which a text kept
    word for word may hold.

    Raises:
        InvalidQuestion: naming the line: not UTF-8, not JSON, a malformed question, or an id seen twice.
    """
    text = _decode(path, path.read_bytes().removeprefix(codecs.BOM_UTF8))  # PowerShell may write a BOM
    questions, seen = [], set()
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        where = f"{path.name}, line {number}: "
        try:
            record = json.loads(line, object_pairs_hook=_unique_keys)
        except _RepeatedKey as error:
            raise InvalidQuestion(f"{where}{error}") from None
        except (ValueError, RecursionError) as error:  # JSONDecodeError, an integer too long, too deep
            raise InvalidQuestion(
                f"{where}not JSON ({getattr(error, 'msg', type(error).__name__)})"
            ) from None
        question = Question.from_record(record, where)
        if question.id in seen:
            raise InvalidQuestion(f"{where}{question.id} appears twice")
        seen.add(question.id)
        questions.append(question)
    return questions


def _decode(path: Path, data: bytes) -> str:
    """``data`` read from ``path`` as UTF-8.

    Raises:
        InvalidQuestion: naming the line of the first byte that is not UTF-8.
    """
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        line = data.count(b"\n", 0, error.start) + 1
        raise InvalidQuestion(f"{path.name}, line {line}: not UTF-8") from None


def load_source(path: Path, group: str) -> list[tuple[str, str]]:
    """Read ``tiers.txt`` or ``modeles.txt``: ``code<TAB>question`` per line (amendment, point 1).

    The texts are kept word for word, spaces and apostrophes included. Each code belongs to ``group``,
    ``tiers`` or ``modele``; a line given twice could not be both placed and discarded once.

    Raises:
        InvalidQuestion: naming the file and the line, for any break of the format of ``_fields``.
    """
    lines, seen = [], set()
    for where, (code, question) in _fields(path, 2):
        if code.partition("-")[0] != group:
            raise InvalidQuestion(f"{where}the code {code!r} is not one of {group}-NN")
        if (code, question) in seen:
            raise InvalidQuestion(f"{where}this line is given twice")
        seen.add((code, question))
        lines.append((code, question))
    return lines


def load_discarded(path: Path) -> list[tuple[str, str, str]]:
    """Read ``ecartees.tsv``: ``code<TAB>question<TAB>raison`` per line, each a line of a source discarded.

    Raises:
        InvalidQuestion: naming the file and the line, for any break of the format of ``_fields``.
    """
    return [(code, question, reason) for _, (code, question, reason) in _fields(path, 3)]


def _fields(path: Path, width: int) -> list[tuple[str, list[str]]]:
    """The lines of a source or of the discarded ones, split on tabs, each with where it stands.

    UTF-8 without BOM, every line ended by LF alone, none empty; exactly ``width`` fields, none blank, the
    first a code ``tiers-NN`` or ``modele-NN``. The file exists, even empty when nothing is discarded.

    Raises:
        InvalidQuestion: naming the file and the line.
    """
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        raise InvalidQuestion(f"{path.name}: missing, at {path}") from None
    if data.startswith(codecs.BOM_UTF8):
        raise InvalidQuestion(f"{path.name}: UTF-8 without BOM, but a BOM starts the file")
    rows = _decode(path, data).split("\n")
    if rows.pop() != "":  # the text after the last LF
        raise InvalidQuestion(f"{path.name}, line {len(rows) + 1}: the last line ends with LF too")
    found = []
    for number, row in enumerate(rows, start=1):
        where = f"{path.name}, line {number}: "
        fields = row.split("\t")
        if "\r" in row or len(fields) != width or not all(field.strip() for field in fields):
            raise InvalidQuestion(f"{where}{width} fields expected, separated by tabs, none blank, LF ends")
        if not _SOURCE_CODE.fullmatch(fields[0]):
            raise InvalidQuestion(f"{where}the code {fields[0]!r} is not tiers-NN or modele-NN")
        found.append((where, fields))
    return found


def check_questions(dev: Sequence[Question], test: Sequence[Question]) -> None:
    """Check the two files together: ids and texts once, the references (decision 8), the split (decision 7).

    A text is given once over both files, whatever its spaces, case and Unicode form: a test question never
    shows in development, where the pipeline may take its examples. A reference passes ``sandbox.analyse``
    and reads exactly the views listed, at least one; neither ``sql`` nor ``sql_brut`` holds a relative date,
    a limit, an offset, a ``distinct on`` or a window that depends on the order without an order by, nor, if
    ``ordre`` is true, lacks a final order by. A ``sql_brut`` is one SELECT or set operation on the tables of
    ``PERIMETER`` and its own CTEs, with the functions and casts of the sandbox. A reference of level 2 or 3
    with an ordered window or an inner limit has a note that says why its keys are unique (amendment of 17
    November 2026, point 6): the word ``unique`` must be in it. The questions of each file
    are those ``split`` puts there, and the first ``RAW_PER_LEVEL`` test questions of each level, by SHA-256
    of their id, carry a ``sql_brut`` (decision 9).

    Raises:
        InvalidQuestion: naming the questions at fault.
    """
    everyone = [*dev, *test]
    counts = Counter(question.id for question in everyone)
    twice = sorted(name for name, count in counts.items() if count > 1)
    if twice:
        raise InvalidQuestion(f"ids given twice, in one file or in both: {', '.join(twice)}")
    texts: dict[str, list[str]] = {}
    for question in everyone:
        text = "".join(unicodedata.normalize("NFKC", question.question).split()).casefold()
        texts.setdefault(text, []).append(question.id)
    repeated = sorted(", ".join(ids) for ids in texts.values() if len(ids) > 1)
    if repeated:
        raise InvalidQuestion(f"the same question text twice: {'; '.join(repeated)}")
    for question in everyone:
        _check_references(question)
    expected_dev, _ = split(everyone)
    should_dev = {question.id for question in expected_dev}
    to_test = sorted(question.id for question in dev if question.id not in should_dev)
    to_dev = sorted(question.id for question in test if question.id in should_dev)
    if to_test or to_dev:
        raise InvalidQuestion(f"wrong file (decision 7): to test {to_test}, to dev {to_dev}")
    first = [
        question
        for level in (1, 2, 3)
        for question in sorted((q for q in test if q.level == level), key=_sha)[:RAW_PER_LEVEL]
    ]
    missing = sorted(question.id for question in first if question.raw_sql is None)
    if missing:
        raise InvalidQuestion(f"decision 9: these test questions need a sql_brut: {', '.join(missing)}")


def check_sources(
    questions: Sequence[Question],
    sources: Sequence[tuple[str, str]],
    discarded: Sequence[tuple[str, str, str]],
) -> None:
    """Trace the questions of third parties and models to their sources (amendment of 17 November, point 2).

    Each ``tiers-NN`` or ``modele-NN`` question is word for word a line of the sources, under the same code.
    Each line of the sources is either placed or discarded, never both; a line discarded is one of the
    sources, discarded once. The team writes from no source: its questions are not traced.

    Args:
        questions: The questions of both files of the set.
        sources: The lines of ``tiers.txt`` and ``modeles.txt``, ``(code, question)``.
        discarded: The lines of ``ecartees.tsv``, ``(code, question, reason)``.

    Raises:
        InvalidQuestion: naming every question and line at fault.
    """
    lines = set(sources)
    placed: dict[tuple[str, str], list[str]] = {}
    for question in questions:
        if question.group in SOURCE_GROUPS:
            placed.setdefault((question.author, question.question), []).append(question.id)
    out = Counter((code, question) for code, question, _ in discarded)
    problems = {
        "not word for word a line of its source, under its code": [
            name for line, ids in placed.items() if line not in lines for name in ids
        ],
        "placed twice": [name for ids in placed.values() if len(ids) > 1 for name in ids],
        "placed and discarded": [name for line, ids in placed.items() if line in out for name in ids],
        "discarded twice": [_line(line) for line, count in out.items() if count > 1],
        "discarded, but not a line of the sources": [_line(line) for line in out.keys() - lines],
        "lines neither placed nor discarded": [_line(line) for line in lines - placed.keys() - out.keys()],
    }
    found = [f"{problem}: {', '.join(sorted(names))}" for problem, names in problems.items() if names]
    if found:
        raise InvalidQuestion("; ".join(found))


def _line(line: tuple[str, str]) -> str:
    """A line of a source, named by its code and its text: a code has several lines."""
    code, question = line
    return f"{code} « {question} »"


def _check_references(question: Question) -> None:
    """Raise ``InvalidQuestion`` if a reference of ``question`` breaks decision 8 or lists other views."""
    read = []
    if question.sql is not None:
        _check_query(question, "sql", question.sql)
        try:
            executed = analyse(question.sql)
        except Refused as error:
            raise InvalidQuestion(f"{question.id}: sql refused by the sandbox ({error})") from None
        tables = sqlglot.parse_one(executed, read="postgres").find_all(exp.Table)
        read = sorted({table.name for table in tables if table.db == SCHEMA})  # CTEs are not qualified
        if not read:
            raise InvalidQuestion(f"{question.id}: sql reads no view")
    if len(set(question.views)) != len(question.views) or sorted(question.views) != read:
        raise InvalidQuestion(f"{question.id}: vues {list(question.views)}, but sql reads {read}")
    if question.raw_sql is not None:
        _check_query(question, "sql_brut", question.raw_sql)
        try:
            raw_query(question.raw_sql)
        except Refused as error:
            raise InvalidQuestion(f"{question.id}: sql_brut refused ({error})") from None
    references = (("sql", question.sql), ("sql_brut", question.raw_sql))
    inner = [key for key, sql in references if _orders_inside(sql)]
    if question.level in (2, 3) and inner and "unique" not in question.note.casefold():
        raise InvalidQuestion(
            f"{question.id}: {' and '.join(inner)} orders rows inside, by an ordered window or an inner "
            "limit: the note says why their keys are unique (amendment of 17 November 2026, point 6)"
        )


def _orders_inside(sql: str | None) -> bool:
    """Whether ``sql`` has a window with an order by, or a limit or an offset before its final one.

    The verifier looks for ties at the final order by and limit only (review of lot 3, follow-up 3): ties
    inside would leave the rows of the reference to the order PostgreSQL reads them in.
    """
    if sql is None:
        return False
    tree = sqlglot.parse_one(sql, read="postgres")
    windows = any(window.args.get("order") for window in tree.find_all(exp.Window))
    queries = tree.find_all(exp.Select, exp.SetOperation, exp.Subquery)
    limits = any(q is not tree and (q.args.get("limit") or q.args.get("offset")) for q in queries)
    return windows or limits


def raw_query(sql: str) -> str:
    """The SQL of a ``sql_brut`` to run, regenerated from the tree checked: never the text received.

    The rules of ``sandbox.analyse``, tables apart (``sandbox.analyse_raw``): one SELECT or set operation, not
    recursive, of bounded size, that reads only the tables of ``PERIMETER`` in ``public`` and its own CTEs,
    with the functions and casts of the whitelist, without a write, a command or a lock (decision 9 and review
    of lot 2a). The verifier runs it as the superuser.

    Raises:
        Refused: with the first rule ``sql`` breaks.
    """
    return analyse_raw(sql, PERIMETER)


def _check_query(question: Question, key: str, sql: str) -> None:
    """Raise ``InvalidQuestion`` if ``sql`` is not one statement, reads a relative date or lacks an order.

    Determinism (decision 8, reviews of lots 2a and 3): a limit, an offset or a ``distinct on`` comes with an
    order by of its query, and a window whose value depends on the order of the rows (``_ORDERED_WINDOWS``, a
    frame of rows or groups) with an order by in ``over``. An order by on the keys of the ``distinct on`` or
    of the partition alone sorts nothing within them. A sample of the rows is refused.
    """

    def refuse(problem: str) -> InvalidQuestion:
        return InvalidQuestion(f"{question.id}: {key} {problem}")

    try:
        trees = [tree for tree in sqlglot.parse(sql, read="postgres") if tree is not None]
        if len(trees) != 1:
            raise refuse(f"holds {len(trees)} statements, one expected")
        for node in trees[0].walk():
            if _relative(node):
                raise refuse(f"reads a relative date ({node.sql('postgres')}): give a dated period")
        if question.ordered and not trees[0].args.get("order"):
            raise refuse("lacks a final order by, though ordre is true")
        for query in trees[0].find_all(exp.Select, exp.SetOperation, exp.Subquery):  # (...) limit n: Subquery
            if (query.args.get("limit") or query.args.get("offset")) and not query.args.get("order"):
                raise refuse("has a limit or an offset without an order by")
            distinct = query.args.get("distinct")
            on = distinct.args.get("on") if isinstance(distinct, exp.Distinct) else None
            if on is not None and not _sorts(query.args.get("order"), on.expressions or [on]):
                raise refuse("has a distinct on without an order by that sorts the rows of each key")
        for window in trees[0].find_all(exp.Window):
            function = window.this
            if isinstance(function, exp.IgnoreNulls | exp.RespectNulls):
                function = function.this
            spec = window.args.get("spec")
            framed = spec is not None and str(spec.args.get("kind", "")).lower() in ("rows", "groups")
            if (isinstance(function, _ORDERED_WINDOWS) or framed) and not _sorts(
                window.args.get("order"), window.args.get("partition_by") or []
            ):
                name = function.sql_name().lower() if isinstance(function, exp.Func) else "a window"
                raise refuse(f"calls {name} without an order by in over that sorts the rows of its partition")
        if any(trees[0].find_all(exp.TableSample)):
            raise refuse("samples its rows (tablesample): another run reads other rows")
    except SqlglotError as error:
        raise refuse(f"does not parse ({str(error).partition(chr(10))[0]})") from None
    except RecursionError:  # sqlglot parses by recursion, as sandbox.analyse notes
        raise refuse("is nested too deeply") from None


def _sorts(order: exp.Order | None, keys: Sequence[exp.Expression]) -> bool:
    """Whether ``order`` sorts the rows that share ``keys``: an order by on those keys alone sorts nothing."""
    fixed = {key.sql("postgres") for key in keys}
    return order is not None and any(item.this.sql("postgres") not in fixed for item in order.expressions)


def _relative(node: exp.Expression) -> bool:
    """Whether ``node`` reads the current date: a function, ``age(x)``, or a string such as ``'today'``."""
    name = node.name.lower() if isinstance(node, exp.Anonymous) else ""
    string = (
        node.this if isinstance(node, _STRINGS) or (isinstance(node, exp.Literal) and node.is_string) else ""
    )
    return (
        isinstance(node, _RELATIVE_NODES)
        or name in _RELATIVE_FUNCTIONS
        or (name == "age" and len(node.expressions) == 1)  # age(x) counts from the current date
        or bool(_RELATIVE_STRING.fullmatch(string))
    )


def split(questions: Iterable[Question]) -> tuple[list[Question], list[Question]]:
    """Split the questions between development and test (decision 7).

    Strata: level × group of authors. In each stratum, the questions sorted by the SHA-256 of their id; the
    first third, rounded to the nearest, goes to development, the rest to test.

    Returns:
        The development questions, then the test ones, each sorted by id.
    """
    strata: dict[tuple, list[Question]] = {}
    for question in questions:
        strata.setdefault((question.level, question.group), []).append(question)
    dev, test = [], []
    for members in strata.values():
        members = sorted(members, key=_sha)
        cut = (len(members) + 1) // 3  # n/3 rounded to the nearest: a third is never halfway
        dev += members[:cut]
        test += members[cut:]
    return sorted(dev, key=lambda q: q.id), sorted(test, key=lambda q: q.id)


def _sha(question: Question) -> str:
    """The order of decisions 7 and 9: the SHA-256 of the id."""
    return hashlib.sha256(question.id.encode()).hexdigest()


def third_party_share(questions: Sequence[Question]) -> float:
    """Share of the questions written by third parties, ``tiers-NN``, the only ones CP-10 counts."""
    if not questions:
        raise ValueError("no question")
    return sum(question.group == "tiers" for question in questions) / len(questions)


def normalize(value: object) -> object:
    """Normalize one value of a result (decision 10).

    Numbers become floats rounded to ``DIGITS`` decimals, -0 being 0; dates and times their ISO form;
    timestamps as ``_timestamp`` writes them; booleans, texts and None stay as they are; any other value
    becomes its text. Normalizing twice changes nothing.
    """
    if value is None or isinstance(value, bool | str):
        return value
    if isinstance(value, int | float | Decimal):
        return round(float(value), DIGITS) + 0.0  # + 0.0 turns -0.0 into 0.0
    if isinstance(value, datetime):  # before date: a datetime is a date
        return _timestamp(value)
    if isinstance(value, date | time):
        return value.isoformat()
    return str(value)


def _timestamp(value: datetime) -> str:
    """A timestamp in the time of the session, as PostgreSQL writes it (decision 10, completed 13 November).

    Its offset goes without any conversion: psycopg gives the wall-clock time of the session. At midnight, the
    date alone, ``2026-03-01``; otherwise ``2026-03-01 08:30:00``, with its fraction of a second, if any,
    without trailing zeros (``.5``).
    """
    value = value.replace(tzinfo=None)
    if value.time() == time():
        return value.date().isoformat()
    fraction = f".{value.microsecond:06}".rstrip("0") if value.microsecond else ""
    return value.isoformat(sep=" ", timespec="seconds") + fraction


def _key(value: object) -> tuple:
    """The normalized value with its kind: a boolean never equals a number, nor a number a text."""
    value = normalize(value)
    if value is None:
        return ("null",)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, float):
        return ("number", "NaN" if math.isnan(value) else value)  # NaN equals itself here
    return ("text", value)


class Rows(Protocol):
    """A result: ``Table``, or the ``Result`` of the sandbox, whose ``truncated`` makes it wrong."""

    columns: Sequence[str]
    rows: Sequence[Sequence]


class Table(NamedTuple):
    """An expected result: names of its columns, which comparisons ignore, and its rows."""

    columns: list[str]
    rows: list[tuple]


def same_result(expected: Rows, predicted: Rows, *, ordered: bool) -> bool:
    """Strict execution accuracy (decision 10).

    The prediction is right if some permutation of its columns gives the expected rows: the same multiset of
    rows, or the same list if ``ordered``. Names of columns are ignored, their number must be the same. A
    truncated result, expected or predicted, is wrong.
    """
    return _match(expected, predicted, ordered=ordered, lenient=False)


def same_result_lenient(expected: Rows, predicted: Rows, *, ordered: bool) -> bool:
    """Lenient execution accuracy, reported but never optimized: the expected columns, among the predicted."""
    return _match(expected, predicted, ordered=ordered, lenient=True)


def _match(expected: Rows, predicted: Rows, *, ordered: bool, lenient: bool) -> bool:
    if getattr(expected, "truncated", False) or getattr(predicted, "truncated", False):
        return False
    width, available = len(expected.columns), len(predicted.columns)
    if available < width or (available != width and not lenient) or len(expected.rows) != len(predicted.rows):
        return False
    want = [tuple(_key(row[j]) for row in expected.rows) for j in range(width)]  # columns, not rows
    have = [tuple(_key(row[i]) for row in predicted.rows) for i in range(available)]

    def rows(columns: Sequence[tuple]) -> object:
        """The rows these columns make: a list if ``ordered``, a multiset otherwise."""
        made = list(zip(*columns, strict=True))
        return made if ordered else Counter(made)

    # An expected column can only be a predicted column with the same values, checked once for each pair. The
    # expected column with the fewest candidates is mapped first; one without any stops the search at once.
    wanted, alone = ([rows([column]) for column in columns] for columns in (want, have))
    candidates = [[i for i, made in enumerate(alone) if made == target] for target in wanted]
    order = sorted(range(width), key=lambda j: len(candidates[j]))
    targets = [rows([want[j] for j in order[: depth + 1]]) for depth in range(width)]

    def assign(chosen: list[int]) -> bool:
        """Map the expected columns of ``order`` from ``len(chosen)`` on; the mapped ones give their rows."""
        depth = len(chosen)
        if depth == width:
            return True
        tried = set()
        for i in candidates[order[depth]]:
            if i in chosen or have[i] in tried:  # an identical column would give the same rows
                continue
            tried.add(have[i])
            columns = [*chosen, i]
            if rows([have[k] for k in columns]) == targets[depth] and assign(columns):
                return True
        return False

    return all(candidates) and assign([])


def fingerprint_sql() -> str:
    """Read-only script that fingerprints the five views, for the companies 1, 2 and 3 (decision 1).

    For each view of ``sandbox.VIEWS``, its number of rows, the MD5 of its rows as text, sorted bytewise
    (``collate "C"``), and the MD5 of its installed definition (``pg_get_viewdef``, lot 4): a filter by
    company changed in the base, which moves no row of the three companies read together, is seen there. The
    settings that shape the text of a row are fixed, so that two sessions agree; so are ``search_path``, by
    which ``pg_get_viewdef`` qualifies the names it writes, and ``quote_all_identifiers``, by which it quotes
    them. The deparser of the server version is not fixed: a new PostgreSQL may write another definition.
    Run as the owner of the views by
    ``psql -X -q -t -A -v ON_ERROR_STOP=1``, it prints one JSON object, ``{view: [rows, md5, md5]}``, or fails
    with a non-zero code; plain ``psql`` adds headers and command tags.
    """
    entries = ",\n    ".join(
        f"'{view}', (select jsonb_build_array(count(*), md5(coalesce(string_agg(t::text, chr(10) "
        f"order by t::text collate \"C\"), '')), md5(pg_get_viewdef('{SCHEMA}.{view}'::regclass))) "
        f"from {SCHEMA}.{view} t)"
        for view in VIEWS
    )
    companies = ",".join(map(str, COMPANIES))
    return (
        "begin read only;\n"
        f"set local mizan.company_ids = '{companies}';\n"
        "set local timezone = 'UTC';\n"
        "set local datestyle = 'ISO, YMD';\n"
        "set local intervalstyle = 'postgres';\n"
        "set local extra_float_digits = 1;\n"
        "set local search_path = public;\n"
        "set local quote_all_identifiers = off;\n"
        f"select jsonb_build_object(\n    {entries});\n"
        "rollback;\n"
    )


def fingerprint_differences(expected: Mapping[str, object], actual: Mapping[str, object]) -> list[str]:
    """The views whose fingerprint differs between ``expected`` and ``actual``, or is missing from either.

    Every view of ``sandbox.VIEWS`` must be in both: a view missing from both pins nothing, and differs.
    """
    names = [*VIEWS, *sorted((expected.keys() | actual.keys()) - set(VIEWS))]
    return [
        name for name in names if name not in expected or name not in actual or expected[name] != actual[name]
    ]


def wilson(successes: int, n: int, z: float = Z_95) -> tuple[float, float]:
    """Wilson score interval of a proportion ``successes / n`` (decision 11), 95 % by default.

    Raises:
        ValueError: if ``n`` is not positive or ``successes`` is not between 0 and ``n``.
    """
    if n <= 0 or not 0 <= successes <= n:
        raise ValueError(f"{successes} successes out of {n}: no interval")
    p = successes / n
    denominator = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denominator
    half = z / denominator * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    # 0 of n and n of n reach 0 and 1 exactly, which rounding errors would miss by about 1e-16.
    low = 0.0 if successes == 0 else max(0.0, center - half)
    high = 1.0 if successes == n else min(1.0, center + half)
    return low, high
