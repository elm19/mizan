"""Prompts of the Text-to-SQL copilot: view descriptions, templates, SQL extraction, literals (CP-02).

Plan CP-02, decision 3. The model is told the schema by the comments of the views, read from the migrations:
``view_descriptions`` collects the latest ``comment on view`` and ``comment on column`` of each view and
column, a later migration overriding an earlier one, and refuses a column that ``VIEW_COLUMNS`` lists with no
comment. ``views_ddl`` renders them as a commented DDL. Two templates build the messages: "SQL only" for the
four models, "reasoning then SQL" on top for OmniSQL and Arctic, trained to reason first. Neither template
ever holds a line of result. ``extract_sql`` reads the query back: the last ```sql block, else ``<answer>``.
``sql_literal`` renders an argument of a function call as a single, escaped SQL literal (decision 14).
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from mizan_text2sql import sandbox
from mizan_text2sql.migrations import MIGRATIONS_DIR, migration_files

# Header of a ``comment on view`` or ``comment on column`` statement; the value (string literals) follows.
_COMMENT = re.compile(
    r"comment\s+on\s+(?P<kind>column|view)\s+mizan_analytics\.(?P<view>\w+)(?:\.(?P<column>\w+))?\s+is\s+",
    re.IGNORECASE,
)

# The five views of the systems QR2 measured, in their order (plan CP-01, decision 4): the prompts list these,
# never ``sandbox.VIEWS``, to which a view added later would change every system measured.
PROMPT_VIEWS = (
    "v_stock_niveau",
    "v_ventes_jour",
    "v_achats_lignes",
    "v_fournisseurs_perf",
    "v_commandes_en_cours",
)
SQL_ONLY = "sql"
REASONING = "raisonnement"
TEMPLATES = (SQL_ONLY, REASONING)
# The last instruction of each template: the query alone, or a reasoning first (OmniSQL, Arctic).
FINAL_INSTRUCTION = {
    SQL_ONLY: "Réponds uniquement par la requête, dans un bloc ```sql```.",
    REASONING: (
        "Raisonne pas à pas, puis donne la requête finale dans un unique bloc ```sql``` "
        "(ou dans une balise <answer>…</answer>)."
    ),
}


@dataclass(frozen=True)
class ViewDescription:
    """A view and its columns, described by their French comments (CP-01).

    Attributes:
        name: The view name, without its schema.
        comment: The comment of the view.
        columns: The comment of each column, in the order of ``VIEW_COLUMNS``.
    """

    name: str
    comment: str
    columns: dict[str, str]


def view_descriptions(
    directory: Path = MIGRATIONS_DIR, *, required: dict[str, str] | None = None
) -> dict[str, ViewDescription]:
    """Read the comments of the views and columns from the migrations of ``directory``.

    Each migration is read in order; a later ``comment on`` overrides an earlier one (section 2). Every view
    of ``required`` and each of its columns must end with a comment.

    Args:
        directory: Where the ``NNNN_*.sql`` migrations are.
        required: ``{view: "col col ..."}`` whose comments must all be present; ``sandbox.VIEW_COLUMNS`` by
            default.

    Raises:
        ValueError: if a required view or column has no comment, naming it.
    """
    required = sandbox.VIEW_COLUMNS if required is None else required
    views: dict[str, str] = {}
    columns: dict[tuple[str, str], str] = {}
    for path in migration_files(directory):
        text = path.read_text("utf-8")
        for match in _COMMENT.finditer(text):
            value = _read_value(text, match.end())
            if match["kind"].lower() == "view":
                views[match["view"]] = value
            else:
                columns[(match["view"], match["column"])] = value
    descriptions = {}
    for view, names in required.items():
        described = {}
        for column in names.split():
            comment = columns.get((view, column))
            if not comment:
                raise ValueError(f"{view}.{column} sans commentaire dans les migrations de {directory}")
            described[column] = comment
        descriptions[view] = ViewDescription(view, views.get(view, ""), described)
    return descriptions


def _read_value(text: str, pos: int) -> str:
    """Read the string literals of a ``comment on`` value from ``pos``, joined as SQL concatenates them."""
    parts = []
    while pos < len(text):
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos >= len(text) or text[pos] != "'":
            break
        value, pos = _read_literal(text, pos)
        parts.append(value)
    return "".join(parts)


def _read_literal(text: str, pos: int) -> tuple[str, int]:
    """Read one ``'...'`` literal from ``pos`` (on the opening quote), a doubled quote standing for one."""
    pos += 1
    chars = []
    while pos < len(text):
        if text[pos] == "'":
            if text[pos : pos + 2] == "''":
                chars.append("'")
                pos += 2
                continue
            return "".join(chars), pos + 1
        chars.append(text[pos])
        pos += 1
    return "".join(chars), pos


def views_ddl(
    descriptions: dict[str, ViewDescription] | None = None, *, views: Sequence[str] | None = None
) -> str:
    """Render the views as a commented DDL, for the model to read (decision 3).

    ``views`` restricts the rendering to a subset (the selection of the pipeline, decision 7); the five of
    ``PROMPT_VIEWS`` by default. Whatever the subset, the views keep the order of ``PROMPT_VIEWS``, for
    reproducibility.
    """
    descriptions = view_descriptions() if descriptions is None else descriptions
    chosen = PROMPT_VIEWS if views is None else [view for view in PROMPT_VIEWS if view in set(views)]
    blocks = []
    for view in chosen:
        description = descriptions[view]
        lines = [f"-- {view} : {description.comment}", f"create view mizan_analytics.{view} ("]
        columns = list(description.columns.items())
        for index, (column, comment) in enumerate(columns):
            comma = "," if index < len(columns) - 1 else ""
            lines.append(f"    {column}{comma}  -- {comment}")
        lines.append(");")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def build_messages(question: str, *, template: str, descriptions: dict[str, ViewDescription] | None = None):
    """The chat messages for ``question`` (decision 3), without a single line of result.

    Args:
        question: The user question, word for word.
        template: ``SQL_ONLY`` for the four models, ``REASONING`` for OmniSQL and Arctic.
        descriptions: The view descriptions; read from the migrations by default.

    Raises:
        ValueError: for an unknown template.
    """
    if template not in TEMPLATES:
        raise ValueError(f"gabarit inconnu : {template!r} ; connus : {', '.join(TEMPLATES)}")
    views = ", ".join(PROMPT_VIEWS)
    rules = [
        "Tu écris une requête SQL pour le dialecte PostgreSQL.",
        f"Tu ne lis que ces cinq vues du schéma mizan_analytics : {views}. "
        "Aucune autre table, aucune écriture.",
        "Une seule instruction SELECT. Les vues filtrent déjà les sociétés de la session.",
        "Voici les vues, décrites par leurs commentaires :",
        "",
        views_ddl(descriptions),
    ]
    rules += ["", FINAL_INSTRUCTION[template]]
    return [
        {"role": "system", "content": "\n".join(rules)},
        {"role": "user", "content": question},
    ]


def build_pipeline_messages(
    question: str,
    *,
    views: Sequence[str],
    examples: Sequence[tuple[str, str]],
    descriptions: dict[str, ViewDescription] | None = None,
    template: str = SQL_ONLY,
    extra_rules: Sequence[str] = (),
) -> list[dict]:
    """The chat messages of the pipeline (decision 7): the selected views, the examples, then the question.

    The rules of the reference model, with the DDL of the ``views`` selected and, for each of the
    ``examples``, its question and its reference query, then the last instruction of ``template``: the query
    alone, or a reasoning first for Arctic (``pipeline-arctic``, plan QR2, lot 1, decision 4). Never a line
    of result.

    Args:
        question: The user question, word for word.
        views: The views selected by the pipeline, a subset of ``PROMPT_VIEWS``.
        examples: ``(question, sql)`` pairs of the retained examples, closest first.
        descriptions: The view descriptions; read from the migrations by default.
        template: ``SQL_ONLY`` (default) or ``REASONING``.
        extra_rules: Rules added by the service, none in the systems evaluated.

    Raises:
        ValueError: for an unknown template.
    """
    if template not in TEMPLATES:
        raise ValueError(f"gabarit inconnu : {template!r} ; connus : {', '.join(TEMPLATES)}")
    view_names = ", ".join(view for view in PROMPT_VIEWS if view in set(views))
    rules = [
        "Tu écris une requête SQL pour le dialecte PostgreSQL.",
        f"Tu ne lis que ces vues du schéma mizan_analytics : {view_names}. "
        "Aucune autre table, aucune écriture.",
        "Une seule instruction SELECT. La vue ne montre déjà que les sociétés autorisées : "
        "ne filtre pas sur societe_id.",
        "Quand la question donne la référence d'un article (un code comme E-COM13 ou FURN_8888), "
        "filtre sur la colonne reference, jamais sur le nom de l'article, que tu pourrais mal deviner.",
        *extra_rules,
        "Voici les vues, décrites par leurs commentaires :",
        "",
        views_ddl(descriptions, views=views),
    ]
    if examples:
        rules += ["", "Exemples de questions et de la requête attendue :"]
        for example_question, example_sql in examples:
            rules += ["", f"Question : {example_question}", f"```sql\n{example_sql}\n```"]
    rules += ["", FINAL_INSTRUCTION[template]]
    return [
        {"role": "system", "content": "\n".join(rules)},
        {"role": "user", "content": question},
    ]


def correction_messages(base: Sequence[dict], *, faulty_sql: str, error: str) -> list[dict]:
    """Append a correction turn to ``base``: the faulty query and the error message (decision 7).

    The model sees its faulty query again and the error of the sandbox or of PostgreSQL, never a line of
    result. ``base`` is left as it is; the two turns are appended.
    """
    assistant = {"role": "assistant", "content": f"```sql\n{faulty_sql}\n```"}
    user = {
        "role": "user",
        "content": (
            "Cette requête a échoué à l'exécution.\n"
            f"Erreur : {error}\n"
            "Corrige la requête et renvoie uniquement la requête corrigée dans un bloc ```sql```. "
            "Garde le dialecte PostgreSQL et les mêmes vues."
        ),
    }
    return [*base, assistant, user]


_SQL_BLOCK = re.compile(r"```sql\s*(.*?)```", re.IGNORECASE | re.DOTALL)
_ANSWER = re.compile(r"<answer>(.*?)</answer>", re.IGNORECASE | re.DOTALL)


def extract_sql(text: str) -> str | None:
    """The query of a reply: the last ```sql block, else the last ``<answer>`` tag, else None (decision 3)."""
    blocks = _SQL_BLOCK.findall(text)
    if blocks:
        return blocks[-1].strip() or None
    answers = _ANSWER.findall(text)
    if answers:
        return answers[-1].strip() or None
    return None


def sql_literal(value: object) -> str:
    """Render ``value`` as one PostgreSQL literal, a quote doubled (decision 14).

    ``standard_conforming_strings`` is on in the sandbox, so a backslash is no escape: only the quote matters.

    Raises:
        TypeError: for a type with no literal here.
    """
    if isinstance(value, bool):  # before int: a bool is an int
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, date):
        return f"date '{value.isoformat()}'"
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    raise TypeError(f"pas de littéral SQL pour {type(value).__name__}")
