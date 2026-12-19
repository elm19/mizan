"""The JSON-RPC routes of the panel (plan ODO-05, decision 4)."""

from odoo.tests import HttpCase
from odoo.tests.common import JsonRpcException
from odoo.tools import mute_logger

from .common import ANSWER, ANSWER_ID, CHOICE, HEALTH, URL, FakeService


class TestRoutes(FakeService, HttpCase):
    def test_ask(self):
        """Without the group, or for a company that is not theirs, refused; else the active companies sent."""
        company, not_theirs = self.env["res.company"].create([{"name": "Mizan 2"}, {"name": "Mizan 3"}])
        self.buyer.company_ids += company
        params = {"question": "Quel stock ?", "product_id": 12}
        self.authenticate("autre@mizan.test", "autre-test")
        with self.assertRaisesRegex(JsonRpcException, "AccessError"), mute_logger("odoo.http"):
            self.make_jsonrpc_request("/mizan_copilot/ask", params)
        self.assertEqual(self.calls, [])

        self.authenticate("acheteuse@mizan.test", "acheteuse-test")
        with mute_logger("odoo.http"):  # the parameters it has not are ignored, with a warning
            forged = {"user_login": "admin", "company_ids": [99]}
            active = {"context": {"allowed_company_ids": company.ids}}
            answer = self.make_jsonrpc_request("/mizan_copilot/ask", params | forged | active)
        self.assertEqual(answer["data"]["sql"], ANSWER["sql"])
        (call,) = self.calls
        self.assertEqual(call.json["user_login"], "acheteuse@mizan.test")
        self.assertEqual(call.json["company_ids"], company.ids)
        self.assertEqual(call.json["context"], {"product_id": 12})

        for ids in (not_theirs.ids, [company.id, not_theirs.id], [not_theirs.id + 1]):
            forged = {"context": {"allowed_company_ids": ids}}
            with self.assertRaisesRegex(JsonRpcException, "AccessError"), mute_logger("odoo.http"):
                self.make_jsonrpc_request("/mizan_copilot/ask", params | forged)
        self.assertEqual(len(self.calls), 1)

    def test_ask_follow_up(self):
        """Plan CP-01, decision 12: the previous question of the panel reaches the service."""
        self.authenticate("acheteuse@mizan.test", "acheteuse-test")
        previous = "Quel montant avons-nous livré en mars 2026 ?"
        params = {"question": "Et en novembre ?", "question_precedente": previous}
        self.make_jsonrpc_request("/mizan_copilot/ask", params)
        self.assertEqual(self.calls[-1].json["context"], {"question_precedente": previous})

    def test_companies_sorted(self):
        """Plan ODO-01, decision 15 (review of PR #60): the active companies of the web client, not sorted,
        leave sorted."""
        first, second = self.env["res.company"].create([{"name": "Mizan 2"}, {"name": "Mizan 3"}])
        self.buyer.company_ids += first + second
        self.authenticate("acheteuse@mizan.test", "acheteuse-test")
        active = [second.id, self.buyer.company_id.id, first.id]
        params = {"question": "Quel stock ?", "context": {"allowed_company_ids": active}}
        self.make_jsonrpc_request("/mizan_copilot/ask", params)
        self.assertEqual(self.calls[-1].json["company_ids"], sorted(active))

    def test_other_routes(self):
        """Each route reaches its method, and its request the service."""
        self.authenticate("acheteuse@mizan.test", "acheteuse-test")
        questions = [{"preset_id": "stock", "question": "Stock ?"}]
        report = {"answer_id": ANSWER_ID, "verdict": "erronee", "corrected_sql": "SELECT 1", "comment": "Non"}
        for route, params, reply, url in (
            ("health", {}, HEALTH, "/health"),
            (
                "context_questions",
                {"product_id": 1, "supplier_id": 2},
                questions,
                "/v1/context-questions?product_id=1&supplier_id=2",
            ),
            ("feedback", report, {"correction_id": 7}, "/v1/feedback"),
        ):
            type(self).reply = (200, reply)
            given = reply | {"choice": CHOICE} if route == "health" else reply
            self.assertEqual(self.make_jsonrpc_request(f"/mizan_copilot/{route}", params), {"data": given})
            self.assertEqual(self.calls[-1].url, URL + url)
