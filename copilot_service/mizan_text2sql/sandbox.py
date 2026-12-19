"""SQL sandbox of the copilot: analysis by sqlglot, then bounded execution as ``mizan_copilot`` (SEC-03).

Decision 6 of plan CP-01-SEC. ``analyse`` accepts one ``SELECT`` or set operation, with or without CTEs, that
reads only the views of ``mizan_analytics`` and calls only whitelisted functions. It returns the SQL that
sqlglot regenerates from the checked tree: that SQL, never the text received, is what runs. ``run`` executes
it in a read-only transaction, with a timeout of 5 s and the companies set by the service just before the
query (SEC-02), reads 1 000 rows at most and rolls back. A refusal of PostgreSQL keeps its SQLSTATE, from
which a correction sent to an API leaves out a message that may quote a value (suite S10 of QR2, SEC-06).

The rights of the role already forbid writes and Odoo's tables (SEC-01), but not the catalog nor functions
open to every role, such as ``set_config``, with which a query could change its own companies: the analysis
is what refuses them.

``run_raw`` is the raw sandbox of CP-09 (plan QR2, lot 2, decision 3): ``analyse_raw`` on the tables of
``PERIMETER``, then the same bounds as ``run``, as ``mizan_copilot_brut`` on ``mizan20_hist`` only, without
``mizan.company_ids``: Odoo's tables do not filter the companies, and SEC-02 holds for the views only.
"""

import os
import time
from collections.abc import Collection, Sequence
from contextlib import closing
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import psycopg
import sqlglot
from psycopg import sql as pgsql
from psycopg.conninfo import conninfo_to_dict
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.qualify import qualify

SCHEMA = "mizan_analytics"
# Whitelist of the views and of their columns, compared to the catalog by a test on mizan20.
VIEW_COLUMNS = {
    "v_stock_niveau": "societe_id entrepot_id entrepot article_id article reference stock_en_main "
    "stock_reserve entrees_prevues sorties_prevues stock_previsionnel stock_min stock_max "
    "demande_journaliere",
    "v_ventes_jour": "jour societe_id entrepot_id entrepot article_id article reference quantite_livree "
    "quantite_retournee quantite_nette montant_ht",
    "v_achats_lignes": "ligne_id commande societe_id fournisseur_id fournisseur article_id article reference "
    "etat quantite_commandee quantite_recue quantite_a_temps prix_unitaire date_commande date_prevue "
    "date_promise date_reception retard_jours",
    "v_fournisseurs_perf": "societe_id fournisseur_id fournisseur mois lignes_recues quantite_commandee "
    "quantite_a_temps taux_ponctualite delai_moyen_jours retard_moyen_jours",
    "v_commandes_en_cours": "type ligne_id commande societe_id partenaire_id partenaire article_id article "
    "reference quantite_restante date_prevue",
    "v_propositions": "proposition_id proposition date_proposition societe_id article_id article reference "
    "fournisseur_id fournisseur quantite_proposee confiance quantite_b1 min_b0 max_b0 quantite_b0 etat "
    "quantite_finale motif date_decision demande_de_prix version_modele",
}
VIEWS = tuple(VIEW_COLUMNS)
# Decision 9 of plan CP-05: the tables of Odoo a sql_brut may read, in public; the raw sandbox reads these.
PERIMETER = frozenset(
    {"product_product", "product_template", "uom_uom"}
    | {"stock_move", "stock_move_line", "stock_quant", "stock_location", "stock_warehouse"}
    | {"stock_warehouse_orderpoint", "sale_order", "sale_order_line", "purchase_order", "purchase_order_line"}
    | {"res_partner", "res_company"}
)
# The columns granted to mizan_copilot_brut on these tables (migration 0006), those of schema-brut.json, as a
# test checks: the raw analysis checks a name q.n of a table on them (review before the PR of lot 2, QR2).
RAW_COLUMNS = {
    "product_product": "id product_tmpl_id default_code",
    "product_template": "id uom_id company_id type name",
    "purchase_order": "id partner_id company_id name state date_order",
    "purchase_order_line": "id product_id uom_id order_id company_id partner_id product_qty "
    "price_unit_product_uom qty_received date_planned product_uom_qty date_promised",
    "res_company": "id",
    "res_partner": "id company_id name",
    "sale_order": "id company_id partner_id name state currency_rate commitment_date date_order",
    "sale_order_line": "id product_id order_id company_id product_uom_id customer_lead product_uom_qty "
    "price_reduce_taxexcl qty_delivered",
    "stock_location": "id company_id warehouse_id usage",
    "stock_move": "id product_id company_id location_id location_dest_id forecasted_location_id state "
    "product_qty quantity_product_uom date purchase_line_id sale_line_id",
    "stock_move_line": "id company_id",
    "stock_quant": "id product_id company_id location_id quantity reserved_quantity",
    "stock_warehouse": "id company_id lot_stock_id name",
    "stock_warehouse_orderpoint": "id warehouse_id location_id product_id company_id product_min_qty "
    "product_max_qty daily_demand active",
    "uom_uom": "id factor",
}
RAW_BASE = "mizan20_hist"  # the only base of mizan_copilot_brut (plan QR2, lot 2, decision 2)
# F (decision of Marc, 24 November 2026): the functions visible to mizan_copilot or mizan_copilot_brut on
# mizan20_hist, and to mizan_copilot on mizan20, the base of the service (suite S7 of QR2), that one argument
# calls and whose first argument takes a row, out of the whitelist. A name q.n whose n is one of them is
# refused before any resolution, whatever q: PostgreSQL may read it as n(q). They come from
# ROW_FUNCTIONS_SQL, run once; a test marked Odoo runs it again on each base and compares.
ROW_FUNCTIONS = frozenset(
    {
        "any_out",
        "any_value",
        "anycompatible_out",
        "anycompatiblenonarray_out",
        "anyelement_out",
        "anynonarray_out",
        "array_agg",
        "hash_record",
        "json_agg",
        "json_agg_strict",
        "json_build_array",
        "json_build_object",
        "jsonb_agg",
        "jsonb_agg_strict",
        "jsonb_build_array",
        "jsonb_build_object",
        "mode",
        "num_nonnulls",
        "num_nulls",
        "pg_collation_for",
        "pg_column_compression",
        "pg_column_size",
        "pg_typeof",
        "quote_literal",
        "quote_nullable",
        "record_out",
        "record_send",
        "row_to_json",
        "to_json",
        "to_jsonb",
    }
)
_ROW_TYPES = (
    "'record'::regtype, 'anyelement'::regtype, 'anynonarray'::regtype, 'anycompatible'::regtype, "
    "'anycompatiblenonarray'::regtype, '\"any\"'::regtype"
)
# Every function, not procedure, visible in the search_path of the role, that one argument calls (the others
# have a default, or it is variadic), and whose first argument, or variadic element, takes a row: record, a
# composite type, anyelement, anynonarray, anycompatible, anycompatiblenonarray or "any".
ROW_FUNCTIONS_SQL = f"""select distinct p.proname
from pg_catalog.pg_proc p
where pg_catalog.pg_function_is_visible(p.oid)
  and p.prokind <> 'p'
  and p.pronargs >= 1
  and (p.pronargs - p.pronargdefaults <= 1 or p.provariadic <> 0)
  and (p.proargtypes[0] in ({_ROW_TYPES})
       or exists (select 1 from pg_catalog.pg_type t where t.oid = p.proargtypes[0] and t.typtype = 'c')
       or (p.pronargs = 1 and p.provariadic in ({_ROW_TYPES})))
order by 1"""
# G (decision of Marc, 24 November 2026): F, record, and the names of the types a row of the query may have,
# the five views and the tables of RAW_COLUMNS. PostgreSQL reads q.record, or q.v_stock_niveau, as the row q
# converted without a call: a whole row. A name q.n whose n is in G is refused before any resolution.
ROW_TYPES = frozenset({"record", *VIEW_COLUMNS, *RAW_COLUMNS})
# Suite S6 of QR2: concat is in the whitelist, so out of F, but PostgreSQL reads q.concat as concat(q), which
# writes the whole row q as a text. G holds it too.
ROW_CALLS = frozenset({"concat"})
GUARD = ROW_FUNCTIONS | ROW_TYPES | ROW_CALLS
_GRANTED = {table: frozenset(columns.split()) for table, columns in RAW_COLUMNS.items()}
_QUALIFY_SCHEMA = {
    SCHEMA: {view: dict.fromkeys(columns.split(), "unknown") for view, columns in VIEW_COLUMNS.items()}
}
MAX_LENGTH = 10_000
# Each subquery or CTE can double a value read from the one before. The branches of a set operation do not
# read each other and do not count.
MAX_NESTED = 10
_COUNTED_BY_PARENT = (exp.CTE, exp.Subquery, exp.SetOperation)
# Each concatenation at most doubles a value, wherever it is: a value stays under 10 000 characters × 2^10,
# about 10 MB. string_agg, whose result grows with the rows, is out of the whitelist.
MAX_CONCATENATIONS = 10
MAX_ROWS = 1000
TIMEOUT = "5s"
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"

# Whitelist of the functions a query may call. sqlglot types the functions it knows, AND, OR, CASE, EXISTS
# and casts included; it reads the others as exp.Anonymous, accepted by name below. None has an argument that
# sets the size of its result (lpad, rpad, repeat, replace, a cast to char(n)): the timeout bounds time, not
# memory. Regular expressions are refused: ~ and regexp_* are out of the list, SIMILAR TO and a substring by a
# pattern are refused by name.
FUNCTIONS = frozenset(
    {
        # conditions
        *(exp.And, exp.Or, exp.Case, exp.If, exp.Coalesce, exp.Nullif, exp.Exists),
        # aggregates
        *(exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max, exp.Stddev, exp.StddevSamp, exp.StddevPop),
        *(exp.Variance, exp.VariancePop, exp.PercentileCont, exp.PercentileDisc),
        *(exp.LogicalAnd, exp.LogicalOr),
        # windows
        *(exp.RowNumber, exp.Rank, exp.DenseRank, exp.PercentRank, exp.CumeDist, exp.Ntile, exp.Lag),
        *(exp.Lead, exp.FirstValue, exp.LastValue, exp.NthValue),
        # dates
        *(exp.CurrentDate, exp.CurrentTimestamp, exp.Extract, exp.TimestampTrunc, exp.DateTrunc),
        exp.TimeToStr,
        # text
        *(exp.Lower, exp.Upper, exp.Initcap, exp.Length, exp.Substring, exp.StrPosition, exp.Left, exp.Right),
        *(exp.Trim, exp.Concat, exp.ConcatWs, exp.SplitPart),
        # arithmetic
        *(exp.Abs, exp.Round, exp.Ceil, exp.Floor, exp.Trunc, exp.Pow, exp.Sqrt, exp.Sign, exp.Exp, exp.Ln),
        *(exp.Log, exp.Greatest, exp.Least),
    }
)
ANONYMOUS_FUNCTIONS = frozenset({"age", "make_date"})
# A cast calls the input function of its type: to regclass, for instance, it reads the catalog.
_TYPE = exp.DataType.Type
CAST_TYPES = frozenset(
    {_TYPE.BOOLEAN, _TYPE.SMALLINT, _TYPE.INT, _TYPE.BIGINT, _TYPE.DECIMAL, _TYPE.FLOAT, _TYPE.DOUBLE}
    | {_TYPE.TEXT, _TYPE.VARCHAR, _TYPE.DATE, _TYPE.TIMESTAMP, _TYPE.TIMESTAMPTZ, _TYPE.INTERVAL}
)
# Writes, definitions and commands, refused anywhere in the tree; INTO is SELECT … INTO, LOCK is FOR UPDATE.
_COMMANDS = (exp.DML, exp.DDL, exp.Command, exp.Into, exp.Lock)


class Rule(StrEnum):
    """Why the sandbox refuses a query."""

    LENGTH = "length"  # the query is longer than MAX_LENGTH characters
    SYNTAX = "syntax"  # sqlglot cannot parse it
    STATEMENTS = "statements"  # not exactly one statement
    ROOT = "root"  # the statement is not a SELECT or a set operation
    RECURSIVE = "recursive"  # WITH RECURSIVE, which can grow a value without bound in memory
    SIZE = "size"  # more than MAX_NESTED subqueries and CTEs, or than MAX_CONCATENATIONS concatenations
    COMMAND = "command"  # a write, definition or command in it, SELECT … INTO, FOR UPDATE or FOR SHARE
    TABLE = "table"  # a table other than the views of mizan_analytics and the CTEs in scope
    FUNCTION = "function"  # a function, cast or regular expression out of the whitelist, a name q.n of F
    COLUMN = "column"  # a whole row, a name of three parts, a column out of the views or not granted
    REGENERATION = "regeneration"  # the SQL regenerated does not read back as the tree checked
    COMPANIES = "companies"  # the companies passed are not a non-empty list of positive integers
    DATABASE = "database"  # PostgreSQL stopped the query: timeout, rights, read-only transaction, error
    BASE = "base"  # the raw sandbox is asked to connect to another base than mizan20_hist


class Refused(Exception):
    """A query the sandbox does not run, or that PostgreSQL stopped, with the rule it breaks.

    Attributes:
        rule: The rule broken.
        sqlstate: The SQLSTATE of the error of PostgreSQL (suite S10 of QR2), None for a refusal of the
            analysis. Its class says whether the message may quote a value read: 22 (data) or 23 (integrity).
    """

    def __init__(self, rule: Rule, message: str, *, sqlstate: str | None = None) -> None:
        super().__init__(f"{rule}: {message}")
        self.rule = rule
        self.sqlstate = sqlstate


@dataclass(frozen=True)
class Result:
    """What a query run in the sandbox returns.

    Attributes:
        columns: Names of the columns.
        rows: At most ``MAX_ROWS`` rows.
        sql: The SQL executed, regenerated by sqlglot.
        duration: Seconds from the query to the last row read.
        truncated: Whether the query had more rows than ``MAX_ROWS``.
    """

    columns: list[str]
    rows: list[tuple]
    sql: str
    duration: float
    truncated: bool


def analyse(query: str) -> str:
    """Check ``query`` against the rules of decision 6 and return the SQL to execute in its place.

    The columns are those of the views, a name ``q.n`` whose ``n`` is in ``GUARD`` is refused whatever ``q``,
    and so are a name of three parts and a star ``q.*`` used as a value (``_check_columns``).

    Returns:
        The SQL regenerated by sqlglot from the checked tree: identifiers folded as PostgreSQL does, then
        quoted; views qualified by ``mizan_analytics``, whatever the ``search_path``; comments removed.

    Raises:
        Refused: with the first rule ``query`` breaks.
    """
    return _analysed(query, None)


def analyse_raw(query: str, tables: Collection[str]) -> str:
    """Check ``query`` on Odoo's tables against the rules of ``analyse``, tables apart, and return the SQL.

    ``query`` reads only ``tables``, in ``public``, and its own CTEs. A whole row, a star ``q.*`` used as a
    value, a name of three parts and a name ``q.n`` of ``GUARD`` are refused as in ``analyse``. A name ``q.n``
    is refused besides when every source named ``q`` is a table that does not grant ``n`` (``RAW_COLUMNS``)
    and whose columns no list of aliases renames: the message of a column not granted. Every other name is
    left to PostgreSQL and its grants. Every other rule is that of ``analyse``.
    The verifier of plan CP-05 runs the SQL returned as the superuser, in a read-only transaction
    (decision 9).

    Returns:
        The SQL regenerated by sqlglot from the checked tree, the tables qualified by ``public``.

    Raises:
        Refused: with the first rule ``query`` breaks.
        ValueError: if ``tables`` holds a table whose columns ``RAW_COLUMNS`` does not give, before any
            analysis.
    """
    tables = frozenset(tables)
    if unknown := sorted(tables - RAW_COLUMNS.keys()):
        raise ValueError(f"no columns are known for {', '.join(unknown)}: RAW_COLUMNS gives those granted")
    return _analysed(query, tables)


def _analysed(query: str, tables: frozenset[str] | None) -> str:
    """``analyse`` if ``tables`` is None, ``analyse_raw`` otherwise."""
    if len(query) > MAX_LENGTH:
        raise Refused(Rule.LENGTH, f"the query is longer than {MAX_LENGTH} characters")
    try:
        return _analyse(query, tables)
    except RecursionError:  # sqlglot parses, walks and generates by recursion
        raise Refused(Rule.SYNTAX, "the query is nested too deeply") from None


def _analyse(query: str, tables: frozenset[str] | None = None) -> str:
    """Body of ``analyse``, or of ``analyse_raw`` when ``tables`` is given."""
    try:
        statements = [tree for tree in sqlglot.parse(query, read="postgres") if tree is not None]
    except SqlglotError as error:
        raise Refused(Rule.SYNTAX, str(error).partition("\n")[0]) from None
    if len(statements) != 1:
        raise Refused(Rule.STATEMENTS, f"one statement expected, {len(statements)} found")
    tree = statements[0]
    if not isinstance(tree, exp.Select | exp.SetOperation):
        raise Refused(Rule.ROOT, f"a SELECT is expected, not {tree.key.upper()}")
    if any(with_.args.get("recursive") for with_ in tree.find_all(exp.With)):
        raise Refused(Rule.RECURSIVE, "WITH RECURSIVE is not allowed")
    # A CTE or a subquery counts once: the query in it has the CTE or the subquery as parent, except under
    # EXISTS, where sqlglot hangs it directly.
    nodes = tree.find_all(exp.CTE, exp.Subquery, exp.Query)
    nested = sum(1 for node in nodes if node.parent and not isinstance(node.parent, _COUNTED_BY_PARENT))
    if nested > MAX_NESTED:
        raise Refused(Rule.SIZE, f"{nested} subqueries and CTEs, more than {MAX_NESTED}")
    concatenations = sum(map(_concatenations, tree.find_all(exp.DPipe, exp.Concat)))
    if concatenations > MAX_CONCATENATIONS:
        raise Refused(Rule.SIZE, f"{concatenations} concatenations, more than {MAX_CONCATENATIONS}")
    tree = normalize_identifiers(tree, dialect="postgres")
    for identifier in tree.find_all(exp.Identifier):
        identifier.set("quoted", True)  # unquoted, the column "user" would be read as a function
    views = [node for node in tree.walk() if _check(node, tables)]
    _check_columns(tree, tables)
    for view in views:
        view.set("db", exp.to_identifier(SCHEMA if tables is None else "public", quoted=True))
    executed = tree.sql(dialect="postgres", comments=False)
    try:
        same = sqlglot.parse_one(executed, read="postgres") == tree
    except SqlglotError:
        same = False
    if not same:
        raise Refused(Rule.REGENERATION, "the SQL regenerated does not read back as the query checked")
    return executed


def _concatenations(node: exp.DPipe | exp.Concat) -> int:
    """Number of binary concatenations in ``node``: concat_ws repeats its separator between its values."""
    if isinstance(node, exp.DPipe):
        return 1
    if isinstance(node, exp.ConcatWs):  # the separator first, then the values
        return max(0, 2 * (len(node.expressions) - 2))
    return max(0, len(node.expressions) - 1)


def _check(node: exp.Expression, tables: frozenset[str] | None = None) -> bool:
    """Raise ``Refused`` if ``node`` breaks a rule; return whether it is a view, or one of ``tables``."""
    if isinstance(node, _COMMANDS):
        raise Refused(Rule.COMMAND, f"{node.key.upper()} is not allowed")
    if isinstance(node, exp.CTE) and not isinstance(node.this, exp.Query):
        raise Refused(Rule.COMMAND, f"a CTE is a query, not {node.this.key.upper()}")
    if isinstance(node, exp.Table):
        return _check_table(node) if tables is None else _check_raw_table(node, tables)
    if isinstance(node, exp.Func):
        _check_function(node)
    if isinstance(node, exp.SimilarTo):
        raise Refused(Rule.FUNCTION, "SIMILAR TO, a regular expression, is not allowed")
    if isinstance(node, exp.Dot) and not isinstance(node.expression, exp.Func):  # calls: _check_function
        raise Refused(Rule.COLUMN, f"{node.sql('postgres')}: (row).field may call the function field(row)")
    return False


def _check_columns(tree: exp.Expression, tables: frozenset[str] | None = None) -> None:
    """Refuse a whole row, a name ``q.n`` of ``GUARD`` or of three parts, and a column out of the views.

    PostgreSQL reads ``s`` alone as the whole row, ``q.n`` as the call ``n(q)`` when the source ``q`` has no
    column ``n``, or as the row ``q`` turned into the type ``n``, and a star ``q.*`` used as a value as the
    whole row ``q``. First, without resolving anything, a name ``q.n`` whose ``n`` is in ``GUARD`` is
    refused, whatever ``q``, and so is a name of three parts, which PostgreSQL reads on a table without alias
    only (decisions of Marc, 24 November 2026). A star ``q.*`` is refused anywhere but as an item of a select
    list and in ``count(q.*)`` (suite S6 of QR2): a whole row in a call, a cast or a CASE, and, in
    ``concat(q.*)``, a concatenation out of the count of ``MAX_CONCATENATIONS``. A resolution that differs
    from PostgreSQL's then gives, through a name ``q.n``, at worst an error of PostgreSQL, never a call out of
    the whitelist nor a whole row. On the views, ``qualify`` then resolves each column against
    ``VIEW_COLUMNS``, on a copy, as on main. On the ``tables`` of ``analyse_raw``, ``_check_raw_names`` only
    gives the message of a column not granted on a table; the rest is left to PostgreSQL and its grants.
    """
    sources = {table.alias_or_name for table in tree.find_all(exp.Table)}
    sources |= {
        node.alias for node in tree.find_all(exp.Subquery, exp.CTE, exp.Values, exp.Lateral) if node.alias
    }
    for column in tree.find_all(exp.Column):
        name, source = column.name, column.table
        if source and name in ROW_FUNCTIONS:
            raise Refused(
                Rule.FUNCTION,
                f"{name} takes a row: {source}.{name} may call {name}({source}), out of the whitelist",
            )
        if source and name in ROW_TYPES:
            raise Refused(
                Rule.COLUMN,
                f"{source}.{name} may turn the row {source} into {name}: a whole row, not a column",
            )
        if source and name in ROW_CALLS:
            raise Refused(
                Rule.COLUMN,
                f"{source}.{name} may call {name}({source}): the whole row {source}, not a column",
            )
        if isinstance(column.this, exp.Star) and not _star_in_its_place(column):
            raise Refused(
                Rule.COLUMN,
                f"{source}.* used as a value is the whole row {source}: "
                f"it is allowed alone in a select list, or in count({source}.*)",
            )
        if not source and name in sources:
            raise Refused(Rule.COLUMN, f"{name} names a whole row, not a column")
        if column.args.get("db") or column.args.get("catalog"):
            parts = ".".join(part.name for part in column.parts)
            raise Refused(Rule.COLUMN, f"{parts} has more than two parts: write a column n or q.n")
    if tables is not None:
        _check_raw_names(tree)
        return
    try:
        qualify(
            tree.copy(), db=SCHEMA, schema=_QUALIFY_SCHEMA, dialect="postgres", validate_qualify_columns=True
        )
    except SqlglotError as error:
        raise Refused(Rule.COLUMN, str(error).partition("\n")[0]) from None


def _star_in_its_place(column: exp.Column) -> bool:
    """Whether the star ``q.*`` is an item of a select list, which PostgreSQL expands, or counted alone.

    Anywhere else, in a call, a cast, a CASE, a condition, a GROUP BY or an ORDER BY, behind an alias or in
    parentheses, PostgreSQL reads it as the whole row q, one value (suite S6 of QR2).
    """
    parent, key = column.parent, column.arg_key
    return (isinstance(parent, exp.Select) and key == "expressions") or (
        type(parent) is exp.Count and key == "this"
    )


def _whitelisted(name: str) -> bool:
    """Whether the analysis accepts the call ``name(x)``: such a function is left out of ``ROW_FUNCTIONS``."""
    try:
        analyse(f"select {name}(article) from {VIEWS[0]}")
    except Refused:
        return False
    return True


def _check_raw_names(tree: exp.Expression) -> None:
    """Refuse ``q.n`` only when every source named ``q``, in the whole query, is a table not granting ``n``.

    The safety of the raw schema rests on ``GUARD``, the whitelist and the grants by column of PostgreSQL
    (decision of Marc, 24 November 2026): this check only names a column not granted, which PostgreSQL would
    refuse by « permission denied ». In doubt, it lets the name pass and PostgreSQL decides, with its own
    message: a CTE, a subquery or a VALUES named ``q`` is a source that is no table, and so is a table whose
    columns a list of aliases renames (``res_company x(a)``); a ``q`` that names no source is not checked.
    """
    named: dict[str, list[str | None]] = {}  # the tables named q, None for a source that is no table
    for table in tree.find_all(exp.Table):
        cte = not table.args.get("db") and _cte_in_scope(table)
        renamed = bool(table.alias_column_names)  # x(a, b): the columns are named anew, left to PostgreSQL
        named.setdefault(table.alias_or_name, []).append(None if cte or renamed else table.name)
    for node in tree.find_all(exp.Subquery, exp.CTE, exp.Values, exp.Lateral):
        if node.alias:
            named.setdefault(node.alias, []).append(None)
    for column in tree.find_all(exp.Column):
        name, sources = column.name, named.get(column.table)
        if not column.table or not sources or name == "*":
            continue
        if all(table is not None and name not in _GRANTED[table] for table in sources):
            raise Refused(Rule.COLUMN, f"{name} is not a column of the schema of {column.table}")


def _check_table(table: exp.Table) -> bool:
    """Accept a CTE in scope or a view of ``mizan_analytics``; return whether ``table`` is a view."""
    if not isinstance(table.this, exp.Identifier):
        raise Refused(Rule.TABLE, f"{table.sql('postgres')} is read as a table")  # ROWS FROM: this is None
    if not table.args.get("db") and _cte_in_scope(table):
        return False
    if table.catalog or table.db not in ("", SCHEMA) or table.name not in VIEWS:
        name = ".".join(part.name for part in table.parts)
        raise Refused(Rule.TABLE, f"{name} is not a view of {SCHEMA}")
    return True


def _check_raw_table(table: exp.Table, tables: frozenset[str]) -> bool:
    """Accept a CTE in scope or a table of ``tables`` in ``public``; return whether ``table`` is a table."""
    if not isinstance(table.this, exp.Identifier):  # a function, or ROWS FROM, whose this is None
        raise Refused(Rule.TABLE, f"{table.sql('postgres')} is read as a table")
    if not table.args.get("db") and _cte_in_scope(table):
        return False
    if table.catalog or table.db not in ("", "public") or table.name not in tables:
        name = ".".join(part.name for part in table.parts)
        raise Refused(Rule.TABLE, f"{name} is not one of the tables allowed")
    return True


def _cte_in_scope(table: exp.Table) -> bool:
    """Whether PostgreSQL reads ``table`` as a CTE rather than as a table of its ``search_path``.

    A CTE is seen by the query that holds it, there included its subqueries, and by the CTEs after it in the
    same ``WITH`` (``RECURSIVE``, refused before, would show it to every CTE of the ``WITH``).
    """
    child, parent = table, table.parent
    while parent is not None:
        visible = []
        if isinstance(parent, exp.With):
            ctes = parent.expressions
            visible = next((ctes[:index] for index, cte in enumerate(ctes) if cte is child), [])
        elif isinstance(parent, exp.Query) and (with_ := parent.args.get("with_")) is not None:
            visible = [] if with_ is child else with_.expressions  # coming from the WITH: seen just above
        if any(cte.alias == table.name for cte in visible):
            return True
        child, parent = parent, parent.parent
    return False


def _check_function(function: exp.Func) -> None:
    """Accept a function of the whitelist, called by its name alone, or a cast to a type of ``CAST_TYPES``."""
    if isinstance(function, exp.Anonymous):
        name = function.name
        allowed = isinstance(function.this, str) and name.lower() in ANONYMOUS_FUNCTIONS
    elif isinstance(function, exp.Cast):
        name = f"cast to {function.to.sql('postgres')}"
        to = function.to
        allowed = type(function) is exp.Cast and isinstance(to.this, _TYPE) and to.this in CAST_TYPES
        allowed = allowed and all(isinstance(param, exp.DataTypeParam) for param in to.expressions)
    else:
        name = function.sql_name()
        allowed = type(function) in FUNCTIONS
    if isinstance(function, exp.Substring):  # substring(x from 'motif') is a regular expression
        name = "substring with a pattern"
        bounds = (function.args.get("start"), function.args.get("length"))
        allowed = allowed and all(bound is None or bound.is_int for bound in bounds)
    if isinstance(function.parent, exp.Dot):  # pg_catalog.age(…): the name must be resolved as usual
        name, allowed = function.parent.sql("postgres"), False
    if not allowed:
        raise Refused(Rule.FUNCTION, f"{name} is not in the whitelist")


def run(query: str, company_ids: Sequence[int], *, dsn: str | None = None) -> Result:
    """Analyse ``query``, then execute the SQL regenerated from it for the companies ``company_ids``.

    Args:
        query: SQL received, from the language model or the user.
        company_ids: Companies the user may see, set as ``mizan.company_ids`` (SEC-02).
        dsn: Connection of ``mizan_copilot``; by default, ``copilot_dsn()``.

    Raises:
        Refused: if the analysis refuses ``query``, or PostgreSQL stops it, a timeout included.
        psycopg.OperationalError: if the connection fails or is lost: an outage, not a query refused.
    """
    return _execute(analyse(query), company_ids, dsn=dsn)


def _execute(sql: str, company_ids: Sequence[int], *, dsn: str | None = None) -> Result:
    """Execute ``sql`` as it is, within the bounds of the sandbox: after ``analyse``, or in a test."""
    companies = _company_setting(company_ids)
    return _bounded(sql, dsn or copilot_dsn(), companies)


def run_raw(query: str, dsn: str | None = None) -> Result:
    """Analyse ``query`` on the tables of ``PERIMETER``, then execute it as ``mizan_copilot_brut`` (CP-09).

    The bounds of ``run`` (read only, 5 s, ``MAX_ROWS`` rows, a server cursor, rolled back), on
    ``mizan20_hist`` only and without ``mizan.company_ids``. A column the role was not granted is refused by
    the analysis when written ``q.n`` and every source named ``q`` is a table that does not grant it and
    whose columns no list of aliases renames (``Rule.COLUMN``); otherwise by PostgreSQL (``Rule.DATABASE``).

    Args:
        query: SQL received, from the language model or an attack.
        dsn: Connection of ``mizan_copilot_brut``; by default, ``raw_dsn()``.

    Raises:
        Refused: if the analysis refuses ``query``, if ``dsn`` names another base (``Rule.BASE``), or if
            PostgreSQL stops it.
        psycopg.OperationalError: if the connection fails or is lost: an outage, not a query refused.
    """
    return _execute_raw(analyse_raw(query, PERIMETER), dsn or raw_dsn())


def check_raw_dsn(dsn: str) -> str:
    """Return ``dsn`` if it names ``mizan20_hist``, the only base of the raw sandbox, before any connection.

    An evaluation or an attack checks it once at its start: a wrong connection is no query refused.

    Raises:
        Refused: with ``Rule.BASE``, for another base or a connection libpq cannot read; the message never
            holds the connection, which has the password, nor a piece of it (suite S9 of QR2).
    """
    try:
        settings = conninfo_to_dict(dsn)
    except psycopg.ProgrammingError:  # its message quotes the piece it cannot read, maybe the password
        raise Refused(
            Rule.BASE, f"the connection of the raw sandbox is malformed: it must name {RAW_BASE}"
        ) from None
    if settings.get("dbname") != RAW_BASE:
        raise Refused(Rule.BASE, f"the raw sandbox connects to {RAW_BASE} only, named in its connection")
    return dsn


def _execute_raw(sql: str, dsn: str) -> Result:
    """Execute ``sql`` as it is in the bounds of the raw sandbox, on ``mizan20_hist`` only: or in a test."""
    return _bounded(sql, check_raw_dsn(dsn), None, base=RAW_BASE)


def _bounded(sql: str, dsn: str, companies: str | None, *, base: str | None = None) -> Result:
    """Run ``sql`` read only, in 5 s, ``MAX_ROWS`` rows at most, rolled back.

    ``companies``, if given, becomes ``mizan.company_ids``; ``base``, if given, is the only base accepted once
    connected, whatever the environment of libpq adds to ``dsn``. An error of PostgreSQL is a ``Refused``,
    unless it lost the connection: that one rises as it is (review before the PR of lot 2 of QR2). The
    ``Refused`` keeps its SQLSTATE; an error psycopg raises itself while it reads a value has none, and gets
    that of the class of its DB-API exception: 22000 for a ``DataError``, 23000 for an ``IntegrityError``.
    """
    connection = psycopg.connect(dsn, autocommit=True, connect_timeout=10)
    with closing(connection):  # not ``with connection``, which would commit
        if base is not None and connection.info.dbname != base:
            raise Refused(Rule.BASE, f"connected to another base than {base}")
        connection.read_only = True  # the transaction begins with BEGIN READ ONLY
        try:
            with connection.transaction(force_rollback=True), connection.cursor(name="sandbox") as cursor:
                connection.execute(pgsql.SQL("set local statement_timeout = {}").format(TIMEOUT))
                # The analysis reads strings as PostgreSQL does with this setting: a backslash is no escape.
                connection.execute("set local standard_conforming_strings = on")
                if companies is not None:
                    connection.execute(pgsql.SQL("set local mizan.company_ids = {}").format(companies))
                start = time.perf_counter()
                cursor.execute(sql)  # a server cursor: only the rows fetched leave the server
                rows = cursor.fetchmany(MAX_ROWS + 1)
                duration = time.perf_counter() - start
                columns = [column.name for column in cursor.description]
        except psycopg.Error as error:
            if connection.broken:  # the connection was lost: an outage of the base, never a query refused
                raise
            message = error.diag.message_primary or str(error)
            raise Refused(Rule.DATABASE, message, sqlstate=_sqlstate(error)) from None
    return Result(columns, rows[:MAX_ROWS], sql, duration, len(rows) > MAX_ROWS)


def _sqlstate(error: psycopg.Error) -> str | None:
    """The SQLSTATE of ``error``, or that of its class of DB-API exception when psycopg raised it itself."""
    if error.sqlstate:
        return error.sqlstate
    if isinstance(error, psycopg.DataError):
        return "22000"  # data_exception: what psycopg cannot read, a date beyond the year 9999 for instance
    if isinstance(error, psycopg.IntegrityError):
        return "23000"  # integrity_constraint_violation
    return None


def _company_setting(company_ids: Sequence[int]) -> str:
    """Return ``company_ids`` as the value of ``mizan.company_ids``, once checked."""
    companies = list(company_ids)
    if not companies or any(type(company) is not int or company <= 0 for company in companies):
        raise Refused(Rule.COMPANIES, "company ids must be a non-empty list of positive integers")
    return ",".join(map(str, companies))


def copilot_dsn() -> str:
    """Return ``MIZAN_COPILOT_DSN``, from the environment or else from the ``.env`` of the repository.

    Raises:
        RuntimeError: if it is in neither. The message names the variable, never a value.
    """
    return _dsn("MIZAN_COPILOT_DSN")


def raw_dsn() -> str:
    """Return ``MIZAN_COPILOT_BRUT_DSN``, the connection of ``mizan_copilot_brut``, as ``copilot_dsn`` does.

    Raises:
        RuntimeError: if it is neither in the environment nor in ``.env``; the message names the variable.
    """
    return _dsn("MIZAN_COPILOT_BRUT_DSN")


def _dsn(name: str) -> str:
    """The variable ``name``, from the environment or else from the ``.env`` of the repository."""
    dsn = os.environ.get(name)
    if not dsn and ENV_FILE.exists():
        for line in ENV_FILE.read_text("utf-8-sig").splitlines():  # PowerShell may write a BOM
            key, _, value = line.partition("=")
            if key.strip() == name:
                dsn = value.strip()
                break  # the first one, as load_env of the simulator does
    if not dsn:
        raise RuntimeError(f"{name} is not set: put it in the environment or in .env, see .env.example")
    return dsn
