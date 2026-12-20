"""The explanation of the forecasting models and of the agents, from what Odoo stored of them."""

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user

from .common import BUYER, CopilotCase

EXPLAINED = {
    "answer_id": "0b0f1f2e-6b0a-4a55-9a3e-6a1f4f3f2d12",
    "reponse": "Les ventes montent de 0,04 unité par jour chaque année.",
    "engine": "explication",
    "model": "openai/gpt-oss-120b",
    "latency_s": 2.1,
}
STORY = "Trend: +0.04 Units a day every year."


class TestExplainer(CopilotCase):
    def setUp(self):
        super().setUp()
        if "demand.forecast" not in self.env:
            self.skipTest("stock_demand_forecast is not installed")
        type(self).reply = (200, EXPLAINED)
        self.planner = new_test_user(
            self.env, login="stock@mizan.test", password="stock-test", groups=f"{BUYER},stock.group_stock_user"
        )
        self.product = self.env["product.product"].create({"name": "Lampe 7c2f", "type": "consu"})
        self.model = self.env["demand.forecast.model"].create({"name": "Régression 7c2f"})
        self.forecast = self.env["demand.forecast"].create({"product_id": self.product.id, "model_id": self.model.id})
        self.forecast.write(
            {
                "state": "good",
                "explanation": STORY,
                "validation_count": 5,
                "accuracy": 0.85,
                "line_ids": [
                    (0, 0, {"date": "2026-11-01", "period_type": "validation", "actual_qty": 40, "forecast_qty": 36}),
                    (0, 0, {"date": "2026-12-01", "period_type": "forecast", "forecast_qty": 37.9}),
                ],
            }
        )

    def choice(self, user):
        choices = self.client(user).explain_choices()["data"]
        return next((c for c in choices if c["key"] == f"forecast_model:{self.model.id}"), None)

    def test_choices(self):
        """Each model with the products it was trained on; a model never trained for a product has no target."""
        choice = self.choice(self.planner)
        self.assertEqual((choice["kind"], choice["target_kind"]), ("forecast_model", "forecast"))
        self.assertEqual([target["id"] for target in choice["targets"]], self.forecast.ids)
        self.assertIn("Lampe 7c2f", choice["targets"][0]["label"])
        self.forecast.state = "draft"
        self.assertEqual(self.choice(self.planner)["targets"], [])
        self.assertEqual(self.calls, [], "read in Odoo, without the service")

    def test_rights(self):
        """What the user cannot read in Odoo is neither listed nor sent."""
        self.assertIsNone(self.choice(self.buyer))
        with self.assertRaises(AccessError):
            self.client(self.buyer).explain("Pourquoi ?", "forecast", self.forecast.id)
        with self.assertRaises(AccessError):
            self.client(self.other).explain_choices()
        self.assertEqual(self.calls, [])

    def test_explain(self):
        """The facts stored by the training, with the question and the engine of the settings, and a chart."""
        answer = self.client(self.planner).explain("Pourquoi ?", "forecast", self.forecast.id)["data"]
        self.assertEqual(answer["reponse"], EXPLAINED["reponse"])
        self.assertIn("Lampe 7c2f", answer["sujet"])
        self.assertEqual(answer["chart"]["data"]["labels"], ["2026-11-01", "2026-12-01"])
        sold, expected = (dataset["data"] for dataset in answer["chart"]["data"]["datasets"])
        self.assertEqual((sold, expected), ([40.0, None], [36.0, 37.9]))
        (call,) = self.calls
        self.assertTrue(call.url.endswith("/v1/explain"))
        self.assertEqual(call.json["user_login"], "stock@mizan.test")
        for fact in (STORY, "accuracy 85%", "expected 36.0, sold 40.0 (hidden from the model)", "2026-12-01: 37.9"):
            self.assertIn(fact, call.json["faits"])

    def test_explain_in_general(self):
        """A model in general: how it works, and its result on each product."""
        self.client(self.planner).explain("Comment ?", "forecast_model", self.model.id)
        facts = self.calls[0].json["faits"]
        self.assertIn("ordinary least squares", facts)
        self.assertIn("Lampe 7c2f", facts)

    def test_explain_agents(self):
        """An agent: its costs against the Min-Max, its situation; an algorithm: its agents."""
        agent = self.env["replenishment.agent"].sudo().create({"product_id": self.product.id, "algorithm": "ppo"})
        result = {
            "cost": 1.5, "holding": 1, "stockout": 0.25, "ordering": 0.25, "served": 0.99, "stock": 12,
            "orders": 3, "days": 182,
        }
        agent.write(
            {
                "state": "trained",
                "trained_on": "2026-12-18 10:00:00",
                "cost": 1.5,
                "tuned_cost": 2,
                "formula_cost": 3,
                "verdict": "better",
                "results": {"agent": result, "tuned": {**result, "cost": 2, "levels": [5, 20]}},
            }
        )
        answer = self.client(self.planner).explain("Pourquoi ?", "agent", agent.id)["data"]
        self.assertEqual(answer["chart"]["data"]["datasets"][0]["data"], [1.5, 2.0, 3.0])
        facts = self.calls[0].json["faits"]
        for fact in ("Beats Every Min-Max", "Min 5 and Max 20", "99% of the demand served"):
            self.assertIn(fact, facts)
        self.assertIsNone(self.client(self.planner).explain("Comment ?", "algorithm", "ppo")["data"]["chart"])
        self.assertIn("Lampe 7c2f: 1.50", self.calls[1].json["faits"])

    def test_malformed(self):
        """Neither another model of Odoo nor a key of another type is ever read."""
        client = self.client(self.planner)
        for kind, key in (
            ("res.users", 1), ("forecast", "1"), ("forecast", True), ("algorithm", "sarsa"), ("agent", None),
        ):
            with self.subTest(kind=kind, key=key), self.assertRaises(ValidationError):
                client.explain("?", kind, key)
        gone = self.forecast.id
        self.forecast.unlink()
        with self.assertRaises(ValidationError):
            client.explain("?", "forecast", gone)
        self.assertEqual(self.calls, [])
