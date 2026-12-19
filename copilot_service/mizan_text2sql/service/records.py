"""The records of Odoo that the copilot shows: which ones, how they are asked and read (plan CP-08).

**Recognition** (decision 2). ``recognise`` reads « commande P00012 » or « fiche de l'article E-COM11 » by a
fixed rule, without a model. The whole sentence must ask for one record: any other question goes to the
engine. Case, accents, spaces and final punctuation do not count.

**Reading** (decisions 1, 5 and 6). ``read`` makes the calls of a kind of record, ``fields_get`` then
``search_read`` on the record, then on its lines. ``fields_get`` gives the labels in the language of the user
and leaves out a field that they may not see: it is then neither asked nor shown. A refusal of Odoo is an
answer, in French; a failure is an ``odoo.OdooError``.
"""

import json
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from mizan_text2sql.service import odoo

ENGINE = "json-2"  # the engine of these answers, in the response and the registry
MAX_RECORDS = 5  # the same reference may exist in two companies
MAX_LINES = 50
MAX_REQUEST = 200  # characters: a verb, a kind, the longest name
MAX_REFERENCE = 100

NOTHING = "Aucune fiche « {reference} » que vous puissiez lire dans vos sociétés actives."
FORBIDDEN = "Vos droits dans Odoo ne permettent pas de lire {plural}."
UNKNOWN_KIND = "Ce type de fiche n'existe pas dans cette base d'Odoo."
NO_LINES = "Vos droits dans Odoo ne permettent pas de lire les lignes de cette fiche."
TOO_MANY = f"Plus de {MAX_RECORDS} fiches portent cette référence : voici les {MAX_RECORDS} premières."


# --- The kinds of records (decision 1) ---------------------------------------------------------------


@dataclass(frozen=True)
class Lines:
    """The lines of a record: their model, their fields, and their domain from the row of the record."""

    model: str
    fields: tuple[str, ...]
    domain: Callable[[dict[str, Any]], list]


@dataclass(frozen=True)
class Kind:
    """A kind of record.

    Attributes:
        title: Its name, before the reference in the title of a record.
        plural: Its name in a refusal of Odoo.
        model: Its model.
        key: The field searched, and shown in the title.
        fields: The fields shown, in order.
        lines: Its lines, if it has some.
        hidden: Fields read for the lines, never shown.
        order: The order of the records of the same reference, if it is not that of Odoo.
    """

    title: str
    plural: str
    model: str
    key: str
    fields: tuple[str, ...]
    lines: Lines | None = None
    hidden: tuple[str, ...] = ()
    order: str | None = None


def _of(parent: str, column: str, value: object) -> Callable[[dict[str, Any]], list]:
    """The domain of the lines whose ``parent`` is the record, without those that are no item."""
    return lambda row: [[parent, "=", row["id"]], [column, "=", value]]


def _vendors(row: dict[str, Any]) -> list:
    """The vendors of an item: those of its template for every variant, or for this one."""
    return [["product_tmpl_id", "=", row["product_tmpl_id"][0]], ["product_id", "in", [False, row["id"]]]]


KINDS = {
    "commande_achat": Kind(
        "Commande d'achat",
        "les commandes d'achat",
        "purchase.order",
        "name",
        (
            "name",
            "partner_id",
            "partner_ref",
            "state",
            "date_order",
            "date_approve",
            "date_planned",
            "receipt_status",
            "user_id",
            "origin",
            "amount_untaxed",
            "amount_total",
            "company_id",
        ),
        Lines(
            "purchase.order.line",
            ("product_id", "product_qty", "qty_received", "price_unit", "price_subtotal", "date_planned"),
            _of("order_id", "display_type", False),  # neither the sections nor the notes
        ),
    ),
    "commande_client": Kind(
        "Commande client",
        "les commandes clients",
        "sale.order",
        "name",
        (
            "name",
            "partner_id",
            "state",
            "date_order",
            "commitment_date",
            "delivery_status",
            "user_id",
            "amount_untaxed",
            "amount_total",
            "company_id",
        ),
        Lines(
            "sale.order.line",
            ("product_id", "product_uom_qty", "qty_delivered", "price_unit", "price_subtotal"),
            _of("order_id", "display_type", False),
        ),
    ),
    "transfert": Kind(
        "Transfert",
        "les réceptions, livraisons et transferts",
        "stock.picking",
        "name",
        (
            "name",
            "partner_id",
            "picking_type_id",
            "state",
            "scheduled_date",
            "date_done",
            "origin",
            "company_id",
        ),
        Lines(
            "stock.move",
            ("product_id", "product_uom_qty", "quantity", "state"),
            _of("picking_id", "is_scrap", False),  # the moves of its form
        ),
    ),
    "article": Kind(
        "Article",
        "les articles",
        "product.product",
        "default_code",
        (
            "name",
            "default_code",
            "barcode",
            "categ_id",
            "uom_id",
            "lst_price",
            "standard_price",
            "qty_available",
            "free_qty",
            "virtual_available",
            "incoming_qty",
            "outgoing_qty",
        ),
        Lines("product.supplierinfo", ("partner_id", "min_qty", "price", "delay"), _vendors),
        hidden=("product_tmpl_id",),
    ),
    "fournisseur": Kind(
        "Fournisseur",
        "les fournisseurs",
        "res.partner",
        "name",
        ("name", "email", "phone", "city", "country_id", "vat", "website"),
        # Odoo raises this rank with a bill, not with an order: it sorts the homonyms, and excludes nobody
        order="supplier_rank desc, id",
    ),
}
MODELS = {kind.model for kind in KINDS.values()} | {
    kind.lines.model for kind in KINDS.values() if kind.lines is not None
}
# The currency of a price that Odoo declares as a decimal; that of an amount is in its ``currency_field``.
PRICE_CURRENCIES = {
    "price_unit": "currency_id",
    "lst_price": "currency_id",
    "standard_price": "cost_currency_id",
    "price": "currency_id",
}
CURRENCIES = ("currency_id", "cost_currency_id")


# --- Recognition (decision 2) -------------------------------------------------------------------------


@dataclass(frozen=True)
class Requested:
    """A record asked: its kind, a key of ``KINDS``, and its reference as it was typed."""

    kind: str
    reference: str


# Every pattern below reads a folded text: lower case, without accents, one space between two words.
_VERB = (
    r"(?:(?:montre|affiche|donne|ouvre)[rz]?(?:[ -]moi)? "
    r"|ouvrir |voir |consulter |je (?:veux|voudrais) voir )?"
)
_FICHE = r"(?:(?:la |une )?fiche (?:de la |de l'|du |de |d'une |d'un )?|la |le |l')?"
_NUMBER = r"(?:n[°º] ?|n[o.] |numero )?"
_POLITE = re.compile(r"[ ,]*\b(?:s'il (?:te|vous) plait|svp|stp|merci)$")
_PATTERNS = {
    "commande_achat": r"(?:commande (?:d'achat |fournisseur )?|bon de commande |demande de prix )?",
    "commande_client": r"(?:commande (?:client |de vente )?|bon de commande |devis )?",
    "transfert": r"(?:(?:bon de )?(?:reception|livraison|transfert) )?",
    "article": r"(?:article|produit) ",
}
_REQUESTS = {
    kind: re.compile(f"{_VERB}{_FICHE}{noun}{_NUMBER}(?P<reference>.+)") for kind, noun in _PATTERNS.items()
} | {
    "fournisseur": re.compile(
        rf"{_VERB}(?:(?:la |une )?fiche (?:du |d'un )?|(?:quelles sont )?(?:les )?coordonnees (?:du |d'un )?)"
        r"fournisseur (?P<reference>.+)"
    )
}
_REFERENCES = {
    "commande_achat": re.compile(r"p[0-9]{5,12}"),  # the sequences of Odoo: five digits, then more
    "commande_client": re.compile(r"s[0-9]{5,12}"),
    # the short name of a warehouse, five characters at most, spaces included: « My Co/IN/00038 »
    "transfert": re.compile(
        r"(?!(?:et|ou|si|de|du|en|a|au|la|le|un|une) )[^\s/][^/]{0,4}/[a-z]{2,5}/[0-9]{5,12}"
    ),
    "article": re.compile(r"(?=[^a-z]*[a-z])(?=[^0-9]*[0-9])[a-z0-9][a-z0-9._/-]{0,63}"),
}
# What follows « fiche du fournisseur » in a question, and not in a name. In doubt, the engine answers.
_NOT_A_NAME = re.compile(
    r"(?:.* )?(?:le|la|les) (?:plus|moins|mieux|meilleure?s?|pires?|principa(?:l|le|ux)|premiers?|derniers?) "
    r"|(?:qui|que|dont|de|du|des|avec|sans|pour|par|chez|et|ou|a|en) "
    r"|(?:principa(?:l|ux)|habituels?|actuels?|preferes?|attitres?|unique|ayant|etant|livrant|proposant) "
    r"|.*[,;:?] ?[^ ]"  # a second part
    r"|.* (?:qui|que|dont|ce|cet|cette|ces) "
    r"|.* en (?:cours|retard|attente|[0-9]{4}) "
    r"|.* (?:et|avec) (?:ses|son|sa|leurs?|les|la|le) "
    r"|.* (?:de|pour) (?=[^ ]*[a-z])(?=[^ ]*[0-9])[^ ]+ "  # the reference of an item
    r"|.* (?:du|de la|des|de l'|d'un|d'une) ?(?:articles?|produits?|commandes?) "
)


def _folded(text: str) -> str:
    """``text`` in lower case and without accents, each character in its place."""

    def fold(character: str) -> str:
        if character in "’ʼ":
            return "'"
        parts = unicodedata.normalize("NFD", character)
        plain = "".join(part for part in parts if not unicodedata.combining(part)).lower()
        return plain if len(plain) == 1 else character

    return "".join(map(fold, text))


def recognise(question: str) -> Requested | None:
    """The record that ``question`` asks for, or None if it is any other question.

    The sentence must be a request from its first word to its last. The reference keeps its case and its
    accents; its spaces are single, and a final punctuation is dropped.
    """
    text = " ".join(unicodedata.normalize("NFC", question).split()).rstrip(" ?!.…,;:")
    if not text or len(text) > MAX_REQUEST:  # none is that long, and no pattern then runs for long
        return None
    folded = _folded(text)
    if polite := _POLITE.search(folded):
        folded = folded[: polite.start()].rstrip(" ?!.…,;:")
    for kind, pattern in _REQUESTS.items():
        found = pattern.fullmatch(folded)
        if found is not None and valid(kind, reference := text[found.start("reference") : len(folded)]):
            return Requested(kind, reference)
    return None


def valid(kind: str, reference: str) -> bool:
    """Whether ``reference`` has the shape of a reference of ``kind``, a key of ``KINDS``."""
    if kind not in KINDS or len(reference) > MAX_REFERENCE:
        return False
    folded = _folded(reference)
    if kind in _REFERENCES:
        return _REFERENCES[kind].fullmatch(folded) is not None
    # a vendor has no reference, only a name
    named = reference.isprintable() and any(character.isalpha() for character in reference)
    return named and _NOT_A_NAME.match(f"{folded} ") is None


# --- Reading (decisions 1, 5 and 6) -------------------------------------------------------------------


@dataclass(frozen=True)
class Cell:
    """A field of a record or of a line; ``currency`` is the id of the currency of an amount."""

    name: str
    label: str
    kind: str
    value: Any
    currency: int | None


@dataclass(frozen=True)
class Record:
    """A record as the user may read it: its fields that hold a value, and its lines."""

    model: str
    id: int
    title: str
    cells: list[Cell]
    lines: list[list[Cell]]
    truncated: bool


@dataclass(frozen=True)
class Found:
    """What Odoo answered: the records, what to say about them, and the call that looked for them."""

    records: list[Record]
    message: str | None
    call: str


def read(client: odoo.OdooClient, requested: Requested) -> Found:
    """The records of ``requested``, with the rights of the user of the key of ``client``.

    Raises:
        odoo.OdooError: if Odoo fails. A refusal by the rights, or a model that the base has not, is no
            failure: the message says so.
    """
    kind = KINDS[requested.kind]
    call, params = "fields_get", _labels(kind.fields + kind.hidden)
    try:
        known = _known(client.call(kind.model, call, **params))
        fields = [name for name in params["allfields"] if name in known]
        call, params = (
            "search_read",
            {
                "domain": _domain(requested),
                "fields": fields,
                "limit": MAX_RECORDS + 1,  # one more, to say that some are left out
            }
            | ({"order": kind.order} if kind.order else {}),
        )
        rows = _rows(client.call(kind.model, call, **params))
    except odoo.OdooForbidden:
        return Found([], FORBIDDEN.format(plural=kind.plural), _written(kind.model, call, params))
    except odoo.OdooUnknownModel:
        return Found([], UNKNOWN_KIND, _written(kind.model, call, params))
    written = _written(kind.model, call, params)
    if not rows:
        return Found([], NOTHING.format(reference=requested.reference), written)
    messages = [TOO_MANY] if len(rows) > MAX_RECORDS else []
    rows = rows[:MAX_RECORDS]
    lines: list[tuple[list[list[Cell]], bool]] = [([], False)] * len(rows)
    if kind.lines is not None:
        try:
            lines = _lines(client, kind.lines, rows)
        except (odoo.OdooForbidden, odoo.OdooUnknownModel):
            messages.append(NO_LINES)
    records = [
        Record(
            kind.model,
            row["id"],
            f"{kind.title} {row.get(kind.key) or requested.reference}",
            [cell for cell in _cells(row, kind.fields, known) if cell.value not in (None, "")],
            *found,
        )
        for row, found in zip(rows, lines, strict=True)
    ]
    return Found(records, " ".join(messages) or None, written)


def _lines(client: odoo.OdooClient, lines: Lines, rows: list[dict]) -> list[tuple[list[list[Cell]], bool]]:
    """The lines of each row, and whether some are left out; none if the user may see none of their fields."""
    params = _labels(lines.fields)
    known = _known(client.call(lines.model, "fields_get", **params))
    fields = [name for name in params["allfields"] if name in known]
    found = []
    for row in rows:
        try:
            domain = lines.domain(row) if fields else None
        except (KeyError, TypeError):  # the field that leads to the lines is not for this user
            domain = None
        read = []
        if domain is not None:
            read = _rows(
                client.call(lines.model, "search_read", domain=domain, fields=fields, limit=MAX_LINES + 1)
            )
        found.append(
            ([_cells(line, lines.fields, known) for line in read[:MAX_LINES]], len(read) > MAX_LINES)
        )
    return found


def _labels(fields: Iterable[str]) -> dict[str, list[str]]:
    """The parameters of ``fields_get``: the fields, their currencies, and what is shown of them."""
    return {
        "allfields": [*fields, *CURRENCIES],  # a name that the model has not is left out
        "attributes": ["string", "type", "selection", "currency_field"],
    }


def _domain(requested: Requested) -> list:
    """The search of ``requested``: equal but for the case, its jokers being plain characters."""
    key, reference = KINDS[requested.kind].key, re.sub(r"([\\%_])", r"\\\1", requested.reference)
    if requested.kind != "fournisseur":
        return [[key, "=ilike", reference]]
    # « Acme Inc. »: the final point of a name is dropped with that of the sentence
    return ["|", [key, "=ilike", reference], [key, "=ilike", f"{reference}."]]


def _written(model: str, method: str, params: dict[str, Any]) -> str:
    """The call as the panel shows it and the registry keeps it: never the key nor what Odoo answered."""
    return f"POST /json/2/{model}/{method} {json.dumps(params, ensure_ascii=False)}"


def _known(answer: Any) -> dict[str, dict[str, Any]]:
    """The fields that ``fields_get`` gives, checked."""
    if not isinstance(answer, dict) or not all(
        isinstance(field, dict) and {"string", "type"} <= field.keys() for field in answer.values()
    ):
        raise odoo.OdooError("Réponse d'Odoo illisible.")
    return answer


def _rows(answer: Any) -> list[dict[str, Any]]:
    """The rows that ``search_read`` gives, checked."""
    if not isinstance(answer, list) or not all(isinstance(row, dict) and "id" in row for row in answer):
        raise odoo.OdooError("Réponse d'Odoo illisible.")
    return answer


def _cells(row: dict[str, Any], fields: Iterable[str], known: dict[str, dict[str, Any]]) -> list[Cell]:
    """The ``fields`` of ``row`` that the user may see, in their order."""
    cells = []
    for name in fields:
        if name not in known:
            continue
        field = known[name]
        currency = row.get(field.get("currency_field") or PRICE_CURRENCIES.get(name))
        cells.append(
            Cell(
                name,
                field["string"],
                field["type"],
                _value(row.get(name), field),
                currency[0] if isinstance(currency, list) and currency else None,
            )
        )
    return cells


def _value(value: Any, field: dict[str, Any]) -> Any:
    """A value of Odoo to show: the name of a related record, the label of a choice; ``False`` is nothing."""
    if value is False and field["type"] != "boolean":
        return None
    if field["type"] == "many2one":
        return value[1] if isinstance(value, list) and len(value) == 2 else None
    if field["type"] == "selection":
        return dict(field.get("selection") or []).get(value, value)
    return value
