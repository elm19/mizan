"""Raw schema of CP-09: the columns of Odoo granted to ``mizan_copilot_brut``, as Odoo describes them.

Plan QR2, lot 2, decisions 2 and 4. The columns granted are those the views of ``mizan_analytics`` read (the
last definition of each view in the migrations), those the ``sql_brut`` of the set read, and ``id`` and
``company_id`` of each table of ``sandbox.PERIMETER`` that has them. sqlglot qualifies each query against the
catalog of ``mizan20_hist`` and gives each column its table, through aliases, CTEs, laterals and correlated
subqueries; a view of ``mizan_analytics`` read by another view brings no column of Odoo.

``eval/text2sql/schema-brut.json`` keeps, for each table, its columns granted in the order of the table, each
with its PostgreSQL type, the table its foreign key points to, and the English label of its field in Odoo
(``ir_model_fields.field_description``). Nothing more: neither a French comment nor a hint of writing. The
catalog is read by ``psql`` as the owner, in a read-only session (``jeu_text2sql.psql``). The test set is read
to find the columns of its ``sql_brut``, and the script prints only names of columns and counts (decision 1).
Migration ``0006_role_brut.sql`` grants exactly these columns; ``--grants`` prints its grant statements.

Usage:
    uv run python eval/scripts/schema_brut.py [--grants]
"""

import argparse
import importlib.util
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

import sqlglot
from mizan_text2sql import evaluation, sandbox
from mizan_text2sql.migrations import MIGRATIONS_DIR, migration_files
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[1]
SCHEMA_FILE = ROOT / "eval" / "text2sql" / "schema-brut.json"
BASE = sandbox.RAW_BASE
KEYS = ("id", "company_id")  # granted on each table of the perimeter that has them (decision 2)
_VIEW = re.compile(
    r"create\s+or\s+replace\s+view\s+mizan_analytics\.(\w+)(?:\s+with\s*\([^)]*\))?\s+as\s+(.*?);",
    re.I | re.S,
)
_LINE_COMMENT = re.compile(r"--[^\n]*")  # the views hold no '--' in a string
# The columns of the tables of the perimeter, their type, the table of their foreign key and their label.
CATALOG_SQL = """select c.relname, a.attnum, a.attname, format_type(a.atttypid, a.atttypmod),
    (select min(k.confrelid::regclass::text) from pg_constraint k
        where k.conrelid = c.oid and k.contype = 'f' and k.conkey = array[a.attnum]),
    (select min(f.field_description ->> 'en_US') from ir_model_fields f
        where replace(f.model, '.', '_') = c.relname and f.name = a.attname)
from pg_class c join pg_attribute a on a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped
where c.relnamespace = 'public'::regnamespace and c.relkind = 'r' and c.relname in ({tables})
order by c.relname, a.attnum"""


def _load(name: str):
    """Load a sibling script that is not a package, as ``mesure_text2sql`` loads its siblings."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


jeu = _load("jeu_text2sql")


class Problem(ValueError):
    """A column that cannot be found, or that the base does not have: nothing is written."""


def view_queries(directory: Path = MIGRATIONS_DIR) -> dict[str, str]:
    """The query of each view of ``mizan_analytics``, as its last migration defines it."""
    queries: dict[str, str] = {}
    for path in migration_files(directory):
        text = _LINE_COMMENT.sub("", path.read_bytes().decode("utf-8"))
        for name, query in _VIEW.findall(text):
            queries[name] = query.strip()
    return queries


def columns_read(sql: str, catalog: Mapping[str, Sequence[str]]) -> set[tuple[str, str]]:
    """The ``(table, column)`` pairs of the perimeter that ``sql`` reads, qualified against ``catalog``.

    Raises:
        Problem: for a query sqlglot cannot read, or a column it cannot give a table.
    """
    schema = {
        "public": {table: dict.fromkeys(columns, "unknown") for table, columns in catalog.items()},
        sandbox.SCHEMA: {
            view: dict.fromkeys(names.split(), "unknown") for view, names in sandbox.VIEW_COLUMNS.items()
        },
    }
    try:
        parsed = sqlglot.parse_one(sql, read="postgres")
        tree = qualify(
            parsed.copy(),
            schema=schema,
            db="public",
            dialect="postgres",
            validate_qualify_columns=False,
            quote_identifiers=False,
        )
    except SqlglotError as error:
        message = str(error).partition("\n")[0]
        if message.startswith("Unknown column: "):  # a column of a table of the catalog that it does not have
            name = message.removeprefix("Unknown column: ")
            aliases = {table.alias_or_name: table.name for table in parsed.find_all(exp.Table)}
            found = {aliases.get(c.table, c.table) for c in parsed.find_all(exp.Column) if c.name == name}
            names = ", ".join(f"{table}.{name}" for table in sorted(found))
            raise Problem(f"colonnes absentes de la base : {names}") from None
        raise Problem(f"requête illisible : {message}") from None
    found = set()
    for scope in traverse_scope(tree):
        for column in scope.columns:
            source = _source(scope, column.table)
            if source is None:
                raise Problem(f"colonne {column.sql('postgres')} sans table")
            if (
                isinstance(source, exp.Table)
                and source.db in ("", "public")
                and source.name in sandbox.PERIMETER
            ):
                found.add((source.name, column.name))
    return found


def _source(scope: Scope, alias: str):
    """The table or the scope ``alias`` names in ``scope``, a lateral before it or a scope around it."""
    while scope is not None:
        for sources in (scope.sources, getattr(scope, "lateral_sources", {})):
            if alias in sources:
                return sources[alias]
        scope = scope.parent
    return None


def granted_columns(queries: Iterable[str], catalog: Mapping[str, Sequence[str]]) -> dict[str, list[str]]:
    """The columns granted, table by table in the order of ``catalog``: those read, ``id`` and ``company_id``.

    Raises:
        Problem: for a column read that ``catalog`` does not have.
    """
    read: set[tuple[str, str]] = set()
    for query in queries:
        read |= columns_read(query, catalog)
    absent = sorted(f"{table}.{column}" for table, column in read if column not in catalog.get(table, ()))
    if absent:
        raise Problem(f"colonnes absentes de la base : {', '.join(absent)}")
    read |= {
        (t, key) for t, columns in catalog.items() if t in sandbox.PERIMETER for key in KEYS if key in columns
    }
    return {
        table: [column for column in columns if (table, column) in read]
        for table, columns in sorted(catalog.items())
        if any(name == table for name, _ in read)
    }


def describe(granted: Mapping[str, Sequence[str]], catalog: Mapping[str, Sequence[tuple]]) -> dict:
    """The content of ``schema-brut.json``: each column granted, with its type, its key and its label.

    Raises:
        Problem: for a table or a column that ``catalog`` does not have.
    """
    tables = {}
    for table, columns in sorted(granted.items()):
        known = {row[0]: row for row in catalog.get(table, ())}
        absent = [f"{table}.{column}" for column in columns if column not in known]
        if absent:
            raise Problem(f"colonnes absentes de la base : {', '.join(absent)}")
        tables[table] = [
            {"colonne": column, "type": type_, "cle": key, "libelle": label}
            for column, type_, key, label in (known[name] for name in columns)
        ]
    return {"base": BASE, "tables": tables}


def read_catalog() -> dict[str, list[tuple[str, str, str | None, str | None]]]:
    """The columns of each table of the perimeter on ``mizan20_hist``, in order, read only."""
    tables = ", ".join(f"'{table}'" for table in sorted(sandbox.PERIMETER))
    text = jeu.psql(jeu.COPY.format(CATALOG_SQL.format(tables=tables)) + "\n", BASE)
    catalog: dict[str, list] = {}
    for table, _, column, type_, key, label in jeu._copy_rows(text):
        catalog.setdefault(table, []).append((column, type_, key, label))
    return catalog


def grant_statements(content: Mapping) -> str:
    """The grants of migration 0006, one statement per table, from the content of ``schema-brut.json``."""
    return "".join(
        f"    grant select ({', '.join(column['colonne'] for column in columns)}) on public.{table} "
        "to mizan_copilot_brut;\n"
        for table, columns in content["tables"].items()
    )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--grants", action="store_true", help="affiche les grant de la migration 0006")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    catalog = read_catalog()
    columns = {table: [row[0] for row in rows] for table, rows in catalog.items()}
    raw = [
        question.raw_sql
        for path in (jeu.DEV, jeu.TEST)  # read, never shown (decision 1)
        for question in evaluation.load_questions(path)
        if question.raw_sql is not None
    ]
    views = view_queries()
    try:
        content = describe(granted_columns([*views.values(), *raw], columns), catalog)
    except Problem as problem:
        raise SystemExit(f"rien n'est écrit : {problem}") from None
    SCHEMA_FILE.write_bytes((json.dumps(content, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    for table, described in content["tables"].items():
        print(f"{table} : {len(described)} colonnes")
    total = sum(map(len, content["tables"].values()))
    print(f"{total} colonnes de {len(content['tables'])} tables ({len(views)} vues, {len(raw)} sql_brut)")
    if args.grants:
        print(grant_statements(content), end="")


if __name__ == "__main__":
    main()
