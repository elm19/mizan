"""``POST /v1/records``: one record of Odoo, read by JSON-2 with the key of the buyer (plan CP-08).

A fake Odoo stands behind the transport of the client: the fields and the rows of each model, or the answer it
is given. The key is made up; it may reach Odoo only, never a log, the registry, an error, a ``repr`` nor the
response.
"""

import ast
import http.server
import json
import logging
import os
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mizan_text2sql.service import app as service_app
from mizan_text2sql.service import context, engines, odoo, records, registry
from mizan_text2sql.service.settings import Settings

TOKEN = "jeton-de-test-c6d02b71"
KEY = "0123456789abcdef0123456789abcdef01234567"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
HEADERS = {**AUTH, "X-Mizan-Odoo-Key": KEY}
URL = "http://odoo.test:8069"
DSN = "host=127.0.0.1 port=5433 dbname=mizan20 user=mizan_copilot password=pw-de-test"
VALUE = "valeur-de-l-erp-51be"  # a value of a record, which the registry never holds
ADDON = Path(__file__).resolve().parents[2] / "addons" / "mizan_copilot" / "models" / "res_users_apikeys.py"


def field(label, kind="char", **more):
    return {"string": label, "type": kind, **more}


STATES = [["draft", "Demande de prix"], ["purchase", "Commande d'achat"]]
FIELDS = {
    "purchase.order": {
        "name": field("Référence de commande"),
        "partner_id": field("Fournisseur", "many2one"),
        "partner_ref": field("Référence fournisseur"),
        "state": field("Statut", "selection", selection=STATES),
        "date_order": field("Échéance de commande", "datetime"),
        "amount_total": field("Total", "monetary", currency_field="currency_id"),
        "currency_id": field("Devise", "many2one"),
    },
    "purchase.order.line": {
        "product_id": field("Produit", "many2one"),
        "product_qty": field("Quantité", "float"),
        "price_unit": field("Prix unitaire", "float"),
        "currency_id": field("Devise", "many2one"),
    },
    "sale.order": {"name": field("Référence")},
    "sale.order.line": {"product_id": field("Produit", "many2one")},
    "stock.picking": {"name": field("Référence")},
    "stock.move": {"product_id": field("Produit", "many2one")},
    "product.product": {
        "default_code": field("Référence interne"),
        "standard_price": field("Coût", "float"),
        "cost_currency_id": field("Devise du coût", "many2one"),
        "product_tmpl_id": field("Modèle d'article", "many2one"),
    },
    "product.supplierinfo": {"partner_id": field("Fournisseur", "many2one")},
    "res.partner": {"name": field("Nom")},
}
PRODUCT = [5, "[E-COM11] Armoire"]
ROWS = {
    "purchase.order": [
        {
            "name": "P00012",
            "partner_id": [7, VALUE],
            "partner_ref": False,
            "state": "purchase",
            "date_order": "2026-12-01 09:00:00",
            "amount_total": 1250.5,
            "currency_id": [3, "MAD"],
        }
    ],
    "purchase.order.line": [
        {"product_id": PRODUCT, "product_qty": 4.0, "price_unit": 0.125, "currency_id": [3, "MAD"]},
        {"product_id": False, "product_qty": 0.0, "price_unit": 2.0, "currency_id": False},
    ],
    "sale.order": [{"name": "S00045"}],
    "sale.order.line": [{"product_id": PRODUCT}],
    "stock.picking": [{"name": "My Co/IN/00038"}],
    "stock.move": [{"product_id": PRODUCT}],
    "product.product": [
        {
            "default_code": "FURN_0001",
            "standard_price": 12.5,
            "cost_currency_id": [1, "USD"],
            "product_tmpl_id": [9, "Armoire"],
        }
    ],
    "product.supplierinfo": [{"partner_id": [7, "Wood Corner"]}],
    "res.partner": [{"name": "Wood Corner"}],
}
JSON, HTML = "application/json; charset=utf-8", "text/html; charset=utf-8"


class Odoo:
    """A fake Odoo: ``replies`` gives the answer of a model, or the error its call raises."""

    def __init__(self, rows=None, fields=None, **replies):
        self.rows, self.fields = {**ROWS, **(rows or {})}, {**FIELDS, **(fields or {})}
        self.replies = {name.replace("__", "."): reply for name, reply in replies.items()}
        self.sent = []

    def __call__(self, url, headers, body, timeout):
        assert url.startswith(f"{URL}/json/2/") and timeout == 10.0
        model, method = url.removeprefix(f"{URL}/json/2/").split("/")
        params = json.loads(body)
        self.sent.append(types.SimpleNamespace(model=model, method=method, params=params, headers=headers))
        reply = self.replies.get(model)
        if isinstance(reply, Exception):
            raise reply
        if reply is not None:
            return reply
        known = self.fields[model]
        if method == "fields_get":
            found = {name: known[name] for name in params["allfields"] if name in known}
        else:
            assert set(params["fields"]) <= set(known), "Odoo answers 403 to a field it does not give"
            rows = self.rows[model][: params["limit"]]
            found = [
                {"id": i} | {name: row[name] for name in params["fields"]} for i, row in enumerate(rows, 1)
            ]
        return 200, JSON, json.dumps(found).encode()

    @property
    def searches(self):
        return [call.params for call in self.sent if call.method == "search_read"]


class Engine:
    name, model = "fonctions-qwen7b", "qwen2.5-coder:7b"

    def __init__(self):
        self.asked = []

    def answer(self, question, companies):
        self.asked.append(question)
        return engines.Answer(None, None, 0.2, "Je ne sais pas.")


class Registry:
    def __init__(self, error=None):
        self.entries, self.error = [], error

    def log_query(self, entry):
        if self.error is not None:
            raise self.error
        self.entries.append(entry)


def api(fake=None, *, journal=None, engine=None, rewriter=None, transport=None, url=URL):
    built = service_app.Service(
        Settings(token=TOKEN, dsn=DSN, database="mizan20_demo", odoo_url=url),
        engine or Engine(),
        lambda sql, companies: None,
        journal or Registry(),
        rewriter,
        code_commit="abc1234",
        transport=transport or fake or Odoo(),
    )
    return TestClient(service_app.create_app(lambda: built), raise_server_exceptions=False)


def body(kind="commande_achat", reference="P00012", question="commande P00012", **more):
    given = {"type": kind, "reference": reference, "question": question, "user_login": "acheteur"}
    return {**given, "company_ids": [3, 1], "lang": "fr_FR", **more}


KINDS = {
    "commande_achat": ("P00012", "purchase.order", "purchase.order.line"),
    "commande_client": ("S00045", "sale.order", "sale.order.line"),
    "transfert": ("My Co/IN/00038", "stock.picking", "stock.move"),
    "article": ("FURN_0001", "product.product", "product.supplierinfo"),
    "fournisseur": ("Wood Corner", "res.partner", None),
}


# --- The record (decisions 1 and 5) ---------------------------------------------------------


def test_a_purchase_order_is_given_as_odoo_shows_it():
    fake, journal = Odoo(), Registry()
    with api(fake, journal=journal) as client:
        response = client.post("/v1/records", json=body(proposal_id=4), headers=HEADERS)
    assert response.status_code == 200
    found = response.json()
    [fiche] = found["fiches"]
    assert (fiche["modele"], fiche["id"], fiche["titre"]) == ("purchase.order", 1, "Commande d'achat P00012")
    shown = {
        item["nom"]: tuple(item[k] for k in ("libelle", "type", "valeur", "devise"))
        for item in fiche["champs"]
    }
    assert shown == {  # neither the empty reference of the vendor, nor the currency by itself
        "name": ("Référence de commande", "char", "P00012", None),
        "partner_id": ("Fournisseur", "many2one", VALUE, None),
        "state": ("Statut", "selection", "Commande d'achat", None),
        "date_order": ("Échéance de commande", "datetime", "2026-12-01 09:00:00", None),
        "amount_total": ("Total", "monetary", 1250.5, 3),
    }
    cells = [[(cell["nom"], cell["valeur"], cell["devise"]) for cell in line] for line in fiche["lignes"]]
    assert cells == [
        [("product_id", PRODUCT[1], None), ("product_qty", 4.0, None), ("price_unit", 0.125, 3)],
        [("product_id", None, None), ("product_qty", 0.0, None), ("price_unit", 2.0, None)],
    ]
    assert (found["message"], found["engine"], fiche["lignes_tronquees"]) == (None, "json-2", False)
    for call in fake.sent:  # the active companies, the current one first, and the language of the user
        assert call.params["context"] == {"allowed_company_ids": [3, 1], "lang": "fr_FR"}
        assert call.headers["Authorization"] == f"bearer {KEY}"
        assert call.headers["X-Odoo-Database"] == "mizan20_demo"
    main, lines = fake.searches
    assert main["domain"] == [["name", "=ilike", "P00012"]] and lines["domain"][0] == ["order_id", "=", 1]
    assert "/json/2/purchase.order/search_read" in found["appel"] and '"P00012"' in found["appel"]
    [entry] = journal.entries
    assert str(entry.id) == found["answer_id"] and entry.odoo_call == found["appel"]
    assert (entry.engine, entry.model, entry.confidence, entry.row_count) == ("json-2", None, 1.0, 1)
    assert (entry.question, entry.sql, entry.abstained, entry.error) == ("commande P00012", None, False, None)
    assert (entry.user_login, entry.company_ids, entry.proposal_id) == ("acheteur", [3, 1], 4)
    assert VALUE not in repr(entry) and PRODUCT[1] not in repr(entry)


@pytest.mark.parametrize("kind", KINDS)
def test_only_the_two_reading_methods_leave_on_the_models_of_the_kind(kind):
    reference, model, lines = KINDS[kind]
    fake = Odoo()
    with api(fake) as client:
        response = client.post("/v1/records", json=body(kind, reference, "x"), headers=HEADERS)
    assert response.status_code == 200
    assert [item["modele"] for item in response.json()["fiches"]] == [model]
    expected = [(name, method) for name in (model, lines) if name for method in ("fields_get", "search_read")]
    assert [(call.model, call.method) for call in fake.sent] == expected
    assert {name for name, _ in expected} <= records.MODELS


@pytest.mark.parametrize(
    ("kind", "parent", "excluded"),
    [
        ("commande_achat", "order_id", ["display_type", "=", False]),
        ("commande_client", "order_id", ["display_type", "=", False]),
        ("transfert", "picking_id", ["is_scrap", "=", False]),
    ],
)
def test_neither_the_sections_and_notes_nor_the_scraps_are_read_as_lines(kind, parent, excluded):
    """Suite of the review of CP-08: a section or a note of an order, a scrap of a transfer, is no item."""
    reference = KINDS[kind][0]
    fake = Odoo()
    with api(fake) as client:
        assert client.post("/v1/records", json=body(kind, reference, "x"), headers=HEADERS).status_code == 200
    _record, lines = fake.searches
    assert lines["domain"] == [[parent, "=", 1], excluded]


def test_the_add_on_opens_the_key_to_these_models_and_methods_only():
    """Decision 4: the two lists, one in the service and one in Odoo, never drift apart."""
    constants = {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in ast.parse(ADDON.read_text("utf-8")).body
        if isinstance(node, ast.Assign) and node.targets[0].id in ("READ_MODELS", "READ_METHODS")
    }
    expected = {model for _, *models in KINDS.values() for model in models if model}
    assert set(constants["READ_MODELS"]) == records.MODELS == expected
    assert set(constants["READ_METHODS"]) == {"search_read", "fields_get"}


def test_a_field_that_fields_get_does_not_give_is_never_asked():
    """``Odoo.__call__`` fails on an unknown field, as Odoo does (403)."""
    known = {name: FIELDS["purchase.order"][name] for name in ("name", "amount_total")}
    fake = Odoo(fields={"purchase.order": known, "purchase.order.line": {}})
    with api(fake) as client:
        response = client.post("/v1/records", json=body(), headers=HEADERS)
    [fiche] = response.json()["fiches"]
    assert [item["nom"] for item in fiche["champs"]] == ["name", "amount_total"]
    assert fake.searches[0]["fields"] == ["name", "amount_total"] and fiche["lignes"] == []


@pytest.mark.parametrize(
    ("kind", "reference", "domain"),
    [
        ("article", "FURN_0001", [["default_code", "=ilike", "FURN\\_0001"]]),
        (
            "fournisseur",
            "100% Bois \\ Fils",
            [
                "|",
                ["name", "=ilike", "100\\% Bois \\\\ Fils"],
                ["name", "=ilike", "100\\% Bois \\\\ Fils."],
            ],
        ),
    ],
)
def test_the_jokers_of_a_reference_are_escaped(kind, reference, domain):
    """« Acme Inc. »: the recognition drops a final point, which a name may have."""
    fake = Odoo()
    with api(fake) as client:
        client.post("/v1/records", json=body(kind, reference), headers=HEADERS)
    assert fake.searches[0]["domain"] == domain


def test_a_vendor_never_billed_is_found_and_those_billed_come_first():
    """Odoo raises ``supplier_rank`` with a bill, not with an order: it sorts the homonyms, no more."""
    fake = Odoo()
    with api(fake) as client:
        client.post("/v1/records", json=body("fournisseur", "Wood Corner"), headers=HEADERS)
        client.post("/v1/records", json=body(), headers=HEADERS)
    vendor, order = fake.searches[0], fake.searches[1]
    assert "supplier_rank" not in json.dumps([vendor["domain"], vendor["fields"]])
    assert vendor["order"] == "supplier_rank desc, id" and "order" not in order


def test_the_prices_of_an_item_have_their_currency_and_its_vendors_are_those_of_the_variant():
    fake = Odoo()
    with api(fake) as client:
        found = client.post("/v1/records", json=body("article", "FURN_0001"), headers=HEADERS).json()
    [fiche] = found["fiches"]
    [price] = [item for item in fiche["champs"] if item["nom"] == "standard_price"]
    assert (price["type"], price["devise"]) == ("float", 1)
    assert "product_tmpl_id" not in {item["nom"] for item in fiche["champs"]}
    assert fake.searches[1]["domain"] == [["product_tmpl_id", "=", 9], ["product_id", "in", [False, 1]]]


def test_at_most_five_records_and_fifty_lines_and_the_answer_says_so():
    fake = Odoo(rows={name: ROWS[name] * 60 for name in ("purchase.order", "purchase.order.line")})
    with api(fake) as client:
        found = client.post("/v1/records", json=body(), headers=HEADERS).json()
    assert len(found["fiches"]) == 5 and "5 premières" in found["message"]
    assert all(len(item["lignes"]) == 50 and item["lignes_tronquees"] for item in found["fiches"])


# --- Refusals and failures (decision 6) ------------------------------------------------------


@pytest.mark.parametrize(
    ("fake", "message"),
    [
        (
            Odoo(rows={"sale.order": []}),
            "Aucune fiche « S00045 » que vous puissiez lire dans vos sociétés actives.",
        ),
        (
            Odoo(sale__order=(403, JSON, b"")),
            "Vos droits dans Odoo ne permettent pas de lire les commandes clients.",
        ),
        (Odoo(sale__order=(404, JSON, b"")), "Ce type de fiche n'existe pas dans cette base d'Odoo."),
    ],
)
def test_a_refusal_of_odoo_is_an_answer(fake, message):
    journal = Registry()
    with api(fake, journal=journal) as client:
        given = body("commande_client", "S00045", "commande client S00045")
        response = client.post("/v1/records", json=given, headers=HEADERS)
    assert response.status_code == 200
    assert (response.json()["fiches"], response.json()["message"]) == ([], message)
    [entry] = journal.entries
    assert (entry.row_count, entry.abstained, entry.error, entry.confidence) == (0, False, None, 1.0)


@pytest.mark.parametrize("status", [403, 404])
def test_a_record_whose_lines_are_refused_is_shown_without_them(status):
    with api(Odoo(purchase__order__line=(status, JSON, b""))) as client:
        found = client.post("/v1/records", json=body(), headers=HEADERS).json()
    assert [item["lignes"] for item in found["fiches"]] == [[]]
    assert found["message"] == "Vos droits dans Odoo ne permettent pas de lire les lignes de cette fiche."


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        ((401, JSON, b""), "OdooKeyRefused"),
        ((404, HTML, b""), "OdooUnknownDatabase"),
        ((500, JSON, b""), "OdooError"),
        ((302, HTML, b""), "OdooError"),
        ((200, HTML, b"<html>"), "OdooError"),
        ((200, JSON, b"[1]"), "OdooError"),
        (TimeoutError(KEY), "OdooTimeout"),
        (ConnectionRefusedError(KEY), "OdooUnreachable"),
        (ValueError(f"unknown url type: {KEY}"), "OdooUnreachable"),
    ],
)
def test_a_failure_is_a_502_whose_class_the_registry_keeps(reply, error, caplog):
    journal = Registry()
    with caplog.at_level(logging.DEBUG), api(Odoo(purchase__order=reply), journal=journal) as client:
        response = client.post("/v1/records", json=body(), headers=HEADERS)
    assert response.status_code == 502 and len(response.json()["detail"]) < 120
    [entry] = journal.entries
    assert (entry.error, entry.confidence, entry.row_count) == (error, None, None)
    assert KEY not in response.text + repr(entry) + caplog.text


class _Redirect(http.server.BaseHTTPRequestHandler):
    """Answers 303 towards ``target``: urllib follows a 303 even after a POST, as a GET, never a 307 (suite of
    the review of CP-08). The key would go with it: the test fails without ``_NoRedirect``."""

    target, seen = None, []

    def do_POST(self):
        type(self).seen.append(dict(self.headers))
        self.rfile.read(int(self.headers.get("Content-Length") or 0))  # unread, Windows resets the socket
        self.send_response(303)
        self.send_header("Location", type(self).target)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_POST

    def log_message(self, *args):
        pass


def test_a_redirection_is_not_followed_with_the_key():
    first, second = (
        http.server.HTTPServer(("127.0.0.1", 0), type(f"R{i}", (_Redirect,), {"seen": []})) for i in (0, 1)
    )
    first.RequestHandlerClass.target = f"http://127.0.0.1:{second.server_port}/json/2/res.users/write"
    for server in (first, second):
        threading.Thread(target=server.handle_request, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{first.server_port}"
        with api(transport=odoo.urllib_transport, url=url) as client:
            response = client.post("/v1/records", json=body(), headers=HEADERS)
    finally:
        first.server_close()
        second.server_close()
    assert response.status_code == 502
    assert len(first.RequestHandlerClass.seen) == 1 and second.RequestHandlerClass.seen == []


def test_the_key_does_not_go_through_a_proxy():
    """``HTTP_PROXY``, which Docker may give to a container, would see the key in clear."""
    server = http.server.HTTPServer(("127.0.0.1", 0), type("R", (_Redirect,), {"seen": [], "target": "/"}))
    threading.Thread(target=server.handle_request, daemon=True).start()
    code = (
        "import sys; from mizan_text2sql.service import odoo; "
        "print(odoo.urllib_transport(sys.argv[1], {}, b'{}', 5)[0])"
    )
    proxies = {"HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9", "NO_PROXY": ""}
    try:
        done = subprocess.run(
            [sys.executable, "-c", code, f"http://127.0.0.1:{server.server_port}/json/2"],
            env=os.environ | proxies | {"no_proxy": ""},
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        server.server_close()
    assert done.stdout.strip() == "303", done.stderr


def test_the_calls_of_a_record_have_one_time_limit(monkeypatch):
    """Eight slow calls would outlast the wait of the add-on, which then deletes the key."""
    given, now = [], [100.0]

    def slow(url, headers, body, timeout):
        given.append(timeout)
        now[0] += timeout
        return 200, JSON, b"{}"

    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    client = odoo.OdooClient(URL, "mizan20_demo", KEY, context={}, transport=slow)
    with pytest.raises(odoo.OdooTimeout):
        for _ in range(20):
            client.call("purchase.order", "fields_get")
    assert given[0] == odoo.TIMEOUT
    assert sum(given) == odoo.TOTAL < 60  # 60 s: ``RECORDS_TIMEOUT`` of the add-on


def test_no_record_without_a_trace():
    journal = Registry(registry.RegistryError("registre injoignable (OperationalError)"))
    with api(journal=journal) as client:
        response = client.post("/v1/records", json=body(), headers=HEADERS)
    assert response.status_code == 503 and VALUE not in response.text


# --- The key (decision 3) --------------------------------------------------------------------


@pytest.mark.parametrize("key", [KEY, f"{KEY}_oak", f"ro_{KEY}_oak"])
def test_a_key_is_accepted_with_or_without_the_affixes_odoo_adds_since_december_2026(key):
    fake = Odoo()
    with api(fake, journal=Registry()) as client:
        response = client.post("/v1/records", json=body(), headers={**AUTH, "X-Mizan-Odoo-Key": key})
    assert response.status_code == 200
    assert {call.headers["Authorization"] for call in fake.sent} == {f"bearer {key}"}


@pytest.mark.parametrize("key", [None, "", "a-remplacer", KEY[:-1], KEY + "0", KEY.upper(), f"{KEY[:-1]} "])
def test_without_a_key_as_odoo_writes_them_nothing_is_asked_to_odoo(key):
    fake, journal = Odoo(), Registry()
    headers = AUTH if key is None else {**AUTH, "X-Mizan-Odoo-Key": key}
    with api(fake, journal=journal) as client:
        response = client.post("/v1/records", json=body(), headers=headers)
    assert response.status_code == 422 and fake.sent == [] and journal.entries == []
    assert not key or key not in response.text


@pytest.mark.parametrize(
    "change",
    [
        {"type": "facture"},
        {"reference": "S00012"},  # not a reference of this kind: checked again here
        {"reference": ""},
        {"company_ids": []},
        {"lang": "fr_FR; --"},
        {"question": None},
        {"cle": KEY},
    ],
)
def test_a_malformed_request_is_refused_and_never_quotes_the_key_of_the_header(change):
    fake = Odoo()
    with api(fake) as client:
        response = client.post("/v1/records", json=body(**change), headers=HEADERS)
    assert response.status_code == 422 and fake.sent == []
    assert "cle" in change or KEY not in response.text  # only a key put in the body would come back


def test_the_key_is_shown_nowhere(caplog):
    journal = Registry()
    with caplog.at_level(logging.DEBUG), api(journal=journal) as client:
        response = client.post("/v1/records", json=body(), headers=HEADERS)
    assert response.status_code == 200
    assert KEY not in response.text + str(response.headers) + caplog.text + repr(journal.entries)
    client = odoo.OdooClient(URL, "mizan20", KEY, context={}, transport=Odoo())
    assert KEY not in repr(client) + str(client)


def test_the_route_asks_the_token_of_the_service():
    with api() as client:
        assert client.post("/v1/records", json=body(), headers={"X-Mizan-Odoo-Key": KEY}).status_code == 401


# --- /v1/ask (decision 5) ----------------------------------------------------------------------


def test_a_request_of_a_record_is_told_to_odoo_without_the_engine_nor_a_line():
    fake, journal, engine = Odoo(), Registry(), Engine()
    asked = {"question": " Commande P00012 ? ", "user_login": "acheteur", "company_ids": [1]}
    asked["context"] = {"question_precedente": "Quel stock ?"}
    with api(fake, journal=journal, engine=engine) as client, client.app.state.service.turn.hold():
        found = client.post("/v1/ask", json=asked, headers=AUTH).json()
    assert found["fiche_demandee"] == {"type": "commande_achat", "reference": "P00012"}
    assert (found["abstained"], found["sql"], found["rows"], found["engine"]) == (True, None, [], "json-2")
    assert found["message"] and found["question_comprise"] is None  # a panel of before forgets nothing
    assert found["essais"] is None  # no model behind a record (plan ERG-01, decision 1)
    assert engine.asked == [] and journal.entries == [] and fake.sent == []


def test_any_other_question_goes_to_the_engine():
    journal, engine = Registry(), Engine()
    question = "Quel est le montant de la commande P00012 ?"
    with api(journal=journal, engine=engine) as client:
        asked = {"question": question, "user_login": "acheteur", "company_ids": [1]}
        found = client.post("/v1/ask", json=asked, headers=AUTH).json()
    assert found["fiche_demandee"] is None and engine.asked == [question]
    assert [entry.odoo_call for entry in journal.entries] == [None]


def test_no_question_pre_remplie_is_a_request_of_a_record():
    assert [preset.id for preset in context.PRESETS if records.recognise(preset.question)] == []
