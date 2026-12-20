"""The reading key: made for one record, able to read only, with the rights of the buyer (plan CP-08).

``TestKeyOfTheClient`` follows the key through the client model, in front of the fake service. ``TestScope``
and ``TestSameRights`` send real JSON-2 requests to Odoo with a key made by the client.
"""

import json
from datetime import timedelta
from unittest.mock import patch

import requests
from odoo.exceptions import AccessDenied, AccessError
from odoo.fields import Datetime
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tools import mute_logger
from odoo.tools.json import json_default

from ..models.res_users_apikeys import READ_METHODS, READ_MODELS
from .common import ANSWER, ANSWER_ID, BUYER, TOKEN, URL, CopilotCase, FakeService

PURCHASER = "purchase.group_purchase_user"
HEADER = "X-Mizan-Odoo-Key"
RECORD = {
    "answer_id": ANSWER_ID,
    "fiches": [
        {
            "modele": "purchase.order",
            "id": 12,
            "titre": "Commande d'achat P00012",
            "champs": [
                {"nom": "name", "libelle": "Référence", "type": "char", "valeur": "P00012", "devise": None}
            ],
            "lignes": [],
            "lignes_tronquees": False,
        }
    ],
    "message": None,
    "appel": "POST /json/2/purchase.order/search_read",
    "latency_s": 0.1,
    "engine": "json-2",
}
# The fields that the service asks, whatever their model (``records.py`` of the service).
SHOWN = """
    name partner_id partner_ref state date_order date_approve date_planned receipt_status user_id origin
    amount_untaxed amount_total company_id product_id product_qty qty_received price_unit price_subtotal
    picking_type_id scheduled_date date_done product_uom_qty quantity default_code barcode categ_id uom_id
    lst_price standard_price qty_available free_qty virtual_available incoming_qty outgoing_qty min_qty price
    delay email phone city country_id vat website currency_id cost_currency_id product_tmpl_id supplier_rank
""".split()  # noqa: SIM905 (forty names)
REQUESTED = ANSWER | {"fiche_demandee": {"type": "commande_achat", "reference": "P00012"}}


class RecordService(FakeService):
    """The fake service recognises a request, then gives ``record``; it looks at the key meanwhile."""

    def setUp(self):
        super().setUp()
        type(self).record = (200, RECORD)
        type(self).seen = []
        type(self).reply = self.recognise

    @classmethod
    def recognise(cls, call):
        if call.url.endswith("/v1/ask"):
            return (200, REQUESTED)
        key = call.headers.get(HEADER)
        keys = cls.env["res.users.apikeys"]
        scopes = ("mizan.consultation", "rpc")
        valid = {scope: keys._check_credentials(scope=scope, key=key) for scope in scopes}
        cls.env.cr.execute("SELECT expiration_date FROM res_users_apikeys WHERE index = %s", [key[:8]])
        cls.seen.append((key, valid, cls.env.cr.fetchone()[0]))
        return cls.record

    def keys_left(self):
        self.env.cr.execute("SELECT count(*) FROM res_users_apikeys")
        return self.env.cr.fetchone()[0]

    def keys_made(self):
        """The last identifier given to a key: a sequence never goes back."""
        self.env.cr.execute("SELECT last_value, is_called FROM res_users_apikeys_id_seq")
        return self.env.cr.fetchone()


class TestKeyOfTheClient(RecordService, CopilotCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.enterClassContext(cls.registry_test_mode())  # a cursor apart sees the users of the test

    def test_a_record(self):
        """Decision 3: one key, of the user, for two minutes, in a header; deleted once the record is read."""
        company = self.env["res.company"].create({"name": "Mizan 2"})
        self.buyer.write({"company_ids": [(4, company.id)], "lang": "en_US"})
        active = [company.id, self.buyer.company_id.id]
        before = self.keys_left()
        with self.assertLogs(level="DEBUG") as logs:
            client = self.client(allowed_company_ids=active, lang="en_US")
            answer = client.ask(question="commande P00012", proposal_id=3)
        self.assertEqual(answer, {"data": RECORD})
        ask, read = self.calls
        self.assertEqual((read.method, read.url), ("POST", f"{URL}/v1/records"))
        self.assertEqual(read.headers["Authorization"], f"Bearer {TOKEN}")
        self.assertLess(read.timeout, 120, "the service answers before the key expires")
        self.assertEqual(
            read.json,
            {
                "type": "commande_achat",
                "reference": "P00012",
                "question": "commande P00012",
                "user_login": "acheteuse@mizan.test",
                "company_ids": active,  # the current company first: Odoo reads it for the cost of an item
                "lang": "en_US",
                "proposal_id": 3,
            },
        )
        [(key, valid, expiration)] = self.seen
        self.assertEqual(valid, {"mizan.consultation": self.buyer.id, "rpc": None})
        self.assertLessEqual(expiration, Datetime.now() + timedelta(minutes=2))
        self.assertGreater(expiration, Datetime.now() + timedelta(minutes=1))
        self.assertEqual(self.keys_left(), before)
        for seen in (answer, read.json, ask.headers, logs.output):
            self.assertNotIn(key, json.dumps(seen))

    def test_no_key_for_another_question(self):
        """Nor for a question pré-remplie, nor when the service names no type and reference."""
        made = self.keys_made()
        for reply in (ANSWER, ANSWER | {"fiche_demandee": None}, ANSWER | {"fiche_demandee": "P00012"}):
            type(self).reply = (200, reply)
            self.assertEqual(self.client().ask(question="Quel stock ?")["data"]["sql"], ANSWER["sql"])
        type(self).reply = (200, REQUESTED)
        self.client().ask(preset_id="stock", product_id=12)
        self.assertEqual(self.keys_made(), made)
        self.assertEqual({call.url for call in self.calls}, {f"{URL}/v1/ask"})

    def test_the_key_is_deleted_in_any_case(self):
        """Decision 3: after a refusal, a failure of Odoo, a timeout, an outage and an unreadable answer."""
        before = self.keys_left()
        refused = RECORD | {"fiches": [], "message": "Aucune fiche « P00012 »."}
        unreadable = {"error": "Erreur du copilote (code 200)."}
        for reply, expected in (
            ((200, refused), {"data": refused}),
            ((502, {"detail": "Odoo n'a pas répondu en 10 s."}), {"error": "Odoo n'a pas répondu en 10 s."}),
            ((502, "<html>corps secret</html>"), {"error": "Erreur du copilote (code 502)."}),
            (requests.exceptions.ReadTimeout(), {"error": "Le copilote n'a pas répondu en 60 s."}),
            (requests.exceptions.ConnectionError(), {"error": "Copilote injoignable."}),
            ((200, RECORD | {"fiches": None}), unreadable),
            ((200, RECORD | {"fiches": [{"modele": "purchase.order"}]}), unreadable),
        ):
            type(self).record = reply
            with self.subTest(reply=reply), mute_logger("odoo.addons.mizan_copilot.models.copilot_client"):
                self.assertEqual(self.client().ask(question="commande P00012"), expected)
                self.assertEqual(self.keys_left(), before)
        self.assertEqual(len({key for key, _, _ in self.seen}), 7, "a key is made for one use")

    def test_a_key_that_cannot_be_deleted(self):
        """Decision 3: the answer is given, the key expires by itself, and the log says so without it."""
        keys = type(self.env["res.users.apikeys"])
        with (
            patch.object(keys, "_remove", side_effect=RuntimeError("détail")),
            self.assertLogs("odoo.addons.mizan_copilot", level="WARNING") as logs,
        ):
            self.assertEqual(self.client().ask(question="commande P00012"), {"data": RECORD})
        [(key, _, _)] = self.seen
        self.assertRegex(logs.output[0], "clé.*expir")
        self.assertNotIn(key, logs.output[0])

    def test_no_key_without_the_group_nor_for_another_company(self):
        made = self.keys_made()
        theirs = self.env["res.company"].create({"name": "Mizan 3"})
        for client in (self.client(self.other), self.client(allowed_company_ids=theirs.ids)):
            with self.assertRaises(AccessError):
                client.ask(question="commande P00012")
        self.assertEqual((self.calls, self.keys_made()), ([], made))


class TestKeyOfTheRoute(RecordService, HttpCase):
    def test_the_browser_never_gets_the_key(self):
        self.authenticate("acheteuse@mizan.test", "acheteuse-test")
        answer = self.make_jsonrpc_request("/mizan_copilot/ask", {"question": "commande P00012"})
        self.assertEqual(answer, {"data": RECORD})
        [(key, _, _)] = self.seen
        self.assertNotIn(key, json.dumps(answer))


class ReadingCase(HttpCase):
    """Two companies with their orders, and real JSON-2 requests (all the modules installed)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.first = cls.env.ref("base.main_company")
        cls.second = cls.env["res.company"].create({"name": "Mizan Chicago"})
        cls.buyer = cls.user("acheteur-1", cls.first, f"{BUYER},{PURCHASER}")
        cls.vendor = cls.env["res.partner"].create({"name": "Bois du Nord", "supplier_rank": 1})
        cls.product = cls.env["product.product"].create(
            {
                "name": "Banc",
                "default_code": "MIZ_B01",
                "type": "consu",
                "seller_ids": [(0, 0, {"partner_id": cls.vendor.id, "price": 12.5, "min_qty": 2})],
            }
        )
        cls.order = cls.new_order(cls.first, cls.buyer)

    @classmethod
    def user(cls, login, company, groups):
        return new_test_user(cls.env, login=login, groups=groups, company_id=company.id, lang="en_US")

    @classmethod
    def new_order(cls, company, user):
        """An order of the same reference in each company."""
        line = {"product_id": cls.product.id, "product_qty": 3, "price_unit": 12.5}
        values = {"name": "P99999", "partner_id": cls.vendor.id, "user_id": user.id, "company_id": company.id}
        return cls.env["purchase.order"].with_company(company).create(values | {"order_line": [(0, 0, line)]})

    def key(self, user=None):
        """The key that the client makes for ``user``, deleted at the end of the test."""
        made = self.env["mizan.copilot.client"].with_user(user or self.buyer)._reading_key()
        key = made.__enter__()
        self.addCleanup(made.__exit__, None, None, None)
        return key

    def post(self, key, path, /, **params):
        headers = {
            "Authorization": f"bearer {key}",
            "X-Odoo-Database": self.env.cr.dbname,
            "Content-Type": "application/json",
        }
        with mute_logger("odoo.http"):
            return self.url_open(path, data=json.dumps(params), headers=headers, allow_redirects=False)


@tagged("post_install", "-at_install")
class TestScope(ReadingCase):
    """Decision 4: what the key opens, and what it does not."""

    def test_it_reads_the_models_of_the_records(self):
        self.assertEqual((len(READ_MODELS), READ_METHODS), (9, ("search_read", "fields_get")))
        key = self.key()
        for model in READ_MODELS:
            for method, params in (("fields_get", {}), ("search_read", {"fields": ["id"], "limit": 1})):
                with self.subTest(model=model, method=method):
                    answer = self.post(key, f"/json/2/{model}/{method}", **params)
                    expected = 200 if model in self.env else 404  # sale is no dependency of the add-ons
                    if method == "search_read" and expected == 200:
                        rights = self.env[model].with_user(self.buyer).has_access("read")
                        expected = 200 if rights else 403
                    self.assertEqual(answer.status_code, expected)
                    self.assertIsInstance(answer.json(), dict | list)  # 404: in JSON, not a page

    def test_it_opens_nothing_else(self):
        key, order = self.key(), self.order
        changed = {"vals": {"partner_ref": "changée"}}
        for path, params in (
            ("purchase.order/write", {"ids": order.ids} | changed),
            ("purchase.order/create", {"vals_list": [{"partner_id": self.vendor.id}]}),
            ("purchase.order/unlink", {"ids": order.ids}),
            ("purchase.order/button_confirm", {"ids": order.ids}),
            ("purchase.order/read", {"ids": order.ids}),
            ("res.partner/write", {"ids": self.vendor.ids, "vals": {"name": "changé"}}),
            ("res.users/search_read", {}),
            ("res.company/search_read", {}),
            ("res.users.apikeys/search_read", {}),
            ("res.users.apikeys/generate", {"key": key, "scope": "rpc", "name": "x", "expiration_date": ""}),
            ("purchase.order/write?__method__=search_read", {"ids": order.ids} | changed),
            ("res.users/search_read?__model__=purchase.order", {"__model__": "purchase.order"}),
            ("res.users/search_read%3F/json/2/purchase.order/search_read", {}),
            ("res.users/write%2F..%2F..%2Fpurchase.order%2Fsearch_read", {"ids": self.buyer.ids}),
            ("/res.users/search_read", {}),
            ("purchase.order/search_read/", {}),
        ):
            with self.subTest(path=path):
                answer = self.post(key, f"/json/2/{path}", **params)
                if answer.is_redirect:  # no address of JSON-2: a page, which asks to log in
                    self.assertIn("/web/login?", answer.headers["Location"])
                else:  # 401: the key does not open it; 404: Odoo has no such address
                    self.assertIn(
                        answer.status_code, (401, 404) if path.count("/") > 1 or "%" in path else (401,)
                    )
        self.env.invalidate_all()
        self.assertEqual((order.exists(), order.partner_ref, order.state), (order, False, "draft"))
        self.assertEqual(self.vendor.name, "Bois du Nord")

    def test_a_key_expired_deleted_or_unknown_is_refused(self):
        path = "/json/2/purchase.order/search_read"
        key = self.key()
        self.assertEqual(self.post(key, path).status_code, 200)
        # PostgreSQL compares with the start of the transaction, which is this test: one second is too short
        past = Datetime.now() - timedelta(hours=1)
        self.env.cr.execute("UPDATE res_users_apikeys SET expiration_date = %s", [past])
        self.assertEqual(self.post(key, path).status_code, 401)
        with self.env["mizan.copilot.client"].with_user(self.buyer)._reading_key() as used:
            self.assertEqual(self.post(used, path).status_code, 200)
        self.assertEqual(self.post(used, path).status_code, 401)
        self.assertEqual(self.post("0" * 40, path).status_code, 401)

    def test_an_ordinary_key_works_as_before(self):
        """The override asks Odoo first, and changes nothing to its answer."""
        tomorrow = Datetime.now() + timedelta(hours=1)
        key = self.env["res.users.apikeys"].with_user(self.buyer)._generate("rpc", "ordinaire", tomorrow)
        for path, params in (
            ("purchase.order/search_read", {"fields": ["name"]}),
            ("res.users/search_read", {"fields": ["name"]}),
            ("purchase.order/write", {"ids": self.order.ids, "vals": {"partner_ref": "changée"}}),
        ):
            self.assertEqual(self.post(key, f"/json/2/{path}", **params).status_code, 200)
        self.env.invalidate_all()
        self.assertEqual(self.order.partner_ref, "changée")

    def test_it_is_no_password(self):
        """A key of scope ``rpc`` stands for the password of a program; this one does not."""
        users = self.env["res.users"]
        credential = {"login": self.buyer.login, "password": self.key(), "type": "password"}
        with self.assertRaises(AccessDenied), mute_logger("odoo.addons.base.models.res_users"):
            users.authenticate(credential, {"interactive": False})


@tagged("post_install", "-at_install")
class TestSameRights(ReadingCase):
    """The criterion of CP-08: JSON-2 with the key gives what the ORM gives to this user, refusals too."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        restricted = cls.env["res.groups"].create({"name": "Achats, ses commandes seulement"})
        access = {"group_id": restricted.id, "operation": "r"}
        for model, domain in (
            ("purchase.order", "[('user_id', '=', user.id)]"),
            ("purchase.order.line", "[('order_id.user_id', '=', user.id)]"),
        ):
            values = {"name": model, "model_id": cls.env["ir.model"]._get_id(model), "domain": domain}
            cls.env["ir.access"].create(access | values)
        # « Acheteur Mizan » brings the rights of purchases with mizan_smart_buyer: these two are without it
        cls.own = cls.user("acheteur-limite", cls.first, "base.group_user")
        cls.own.group_ids += restricted
        cls.profiles = {
            "société 1": cls.buyer,
            "société 2": cls.user("acheteur-2", cls.second, f"{BUYER},{PURCHASER}"),
            "sans droit d'achat": cls.user("sans-achat", cls.first, "base.group_user"),
            "ses commandes": cls.own,
        }
        cls.orders = {
            "société 1": cls.order,
            "société 2": cls.new_order(cls.second, cls.profiles["société 2"]),
            "ses commandes": cls.new_order(cls.first, cls.own),
        }
        for order in (cls.orders["société 1"], cls.orders["société 2"]):
            order.button_confirm()  # with its receipt

    def orm(self, model, user, companies, method, **params):
        """What the ORM gives to ``user`` as JSON writes it, or the status of its refusal."""
        records = self.env[model].with_user(user).with_context(allowed_company_ids=companies, lang="en_US")
        try:
            return json.loads(json.dumps(getattr(records, method)(**params), default=json_default))
        except AccessError:
            return 403

    def json2(self, key, model, method, companies, **params):
        context = {"allowed_company_ids": companies, "lang": "en_US"}
        answer = self.post(key, f"/json/2/{model}/{method}", context=context, **params)
        return answer.json() if answer.status_code == 200 else answer.status_code

    def test_each_profile_reads_the_same_records_fields_and_refusals(self):
        seen = {}
        for profile, user in self.profiles.items():
            key, companies = self.key(user), user.company_ids.ids
            for model in READ_MODELS:
                if model not in self.env:
                    self.assertEqual(self.json2(key, model, "search_read", companies), 404)
                    continue
                with self.subTest(profile=profile, model=model):
                    given = {"attributes": ["string", "type"]}
                    fields = self.json2(key, model, "fields_get", companies, **given)
                    self.assertEqual(fields, self.orm(model, user, companies, "fields_get", **given))
                    shown = [name for name in SHOWN if name in fields]
                    asked = {"domain": [], "fields": shown, "order": "id"}
                    rows = self.json2(key, model, "search_read", companies, **asked)
                    self.assertEqual(rows, self.orm(model, user, companies, "search_read", **asked))
                    seen[profile, model] = rows
                    hidden = [name for name in self.env[model]._fields if name not in fields]
                    for name in hidden[:1]:  # a field reserved to another group: refused, not emptied
                        asked = {"domain": [], "fields": [name]}
                        self.assertEqual(self.json2(key, model, "search_read", companies, **asked), 403)
                        self.assertEqual(self.orm(model, user, companies, "search_read", **asked), 403)
        # the profiles do differ: the comparison above is not one of empty lists
        for profile in self.profiles:
            rows = seen[profile, "purchase.order"]
            if profile == "sans droit d'achat":
                self.assertEqual(rows, 403)
                continue
            ids = {row["id"] for row in rows} & {order.id for order in self.orders.values()}
            theirs = ("société 1", "ses commandes") if profile == "société 1" else (profile,)
            self.assertEqual(ids, {self.orders[name].id for name in theirs})
        if "stock.move" in self.env:
            self.assertTrue(seen["société 1", "stock.move"])

    def test_a_company_that_is_not_theirs(self):
        """The key gives no way around the companies of the user."""
        key, others = self.key(), self.second.ids
        self.assertEqual(self.json2(key, "purchase.order", "search_read", others, domain=[]), 403)
        self.assertEqual(self.orm("purchase.order", self.buyer, others, "search_read", domain=[]), 403)
