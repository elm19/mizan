"""The memory of the panel (plan CP-01, lot 2, decisions 12 and 14), run by Node: see ``panel_harness.js``."""

import json
import re
import subprocess
from pathlib import Path

from odoo.fields import Command
from odoo.tests import TransactionCase

HARNESS = Path(__file__).with_name("panel_harness.js")
PANEL = Path(__file__).parents[1] / "static" / "src" / "copilot_panel"
SETTINGS = PANEL.with_name("settings")


class TestPanel(TransactionCase):
    def test_memory_of_the_panel(self):
        """The text of the last question understood, and nothing else, goes with the next one."""
        done = subprocess.run(
            ["node", str(HARNESS), str(PANEL)], capture_output=True, text=True, encoding="utf-8", timeout=60
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        results = json.loads(done.stdout)
        self.assertEqual(len(results), 23)
        for scenario, error in results.items():
            with self.subTest(scenario=scenario):
                self.assertIsNone(error, error)

    def test_templates(self):
        """Decision 14: the card shows the question understood and the warning, the report its question."""
        card = (PANEL / "copilot_answer.xml").read_text(encoding="utf-8")
        self.assertIn("Question comprise : ", card)
        self.assertIn('t-if="this.understood"', card)
        self.assertIn('t-if="answer.avertissement"', card)
        dialog = (PANEL / "feedback_dialog.xml").read_text(encoding="utf-8")
        self.assertIn('t-out="this.props.question"', dialog)

    def test_templates_of_plan_erg_01(self):
        """Decisions 1, 2 and 5: the help of the confidence, the labels with the names of the columns in their
        help, and the details under each answer."""
        card = (PANEL / "copilot_answer.xml").read_text(encoding="utf-8")
        self.assertIn('t-att-title="this.confidenceHelp"', card)
        self.assertIn('t-att-title="column" t-out="this.label(column_index)"', card)
        self.assertIn("this.format(value, answer.columns[value_index])", card, "the raw name for the logic")
        self.assertIn('t-out="this.details"', card)

    def test_header(self):
        """Plan CP-02/ODO-08, decision 9: the choice of the settings, in orange when the question leaves the
        company; never the engine of the requests that name none, which ``/health`` gives."""
        panel = " ".join((PANEL / "copilot_panel.xml").read_text(encoding="utf-8").split())
        header = panel[panel.index("Copilote prêt") : panel.index("Connexion au copilote")]
        self.assertIn('t-set="choice" t-value="this.state.health.choice"', panel)
        self.assertIn("choice.api ? 'badge text-bg-warning text-wrap text-start' : ''", header)
        self.assertLess(header.index('t-out="choice.label"'), header.index('t-out="choice.model"'))
        for other in ("health.engine", "health.model", "health.mode"):
            self.assertNotIn(other, panel)
        self.assertIn('t-on-focus="() => this.loadHealth()"', panel, "read again before the question")

    def test_template_of_the_models(self):
        """Plan CP-02/ODO-08, decision 3: the list of Odoo, and under it why it is incomplete."""
        field = (SETTINGS / "copilot_model_field.xml").read_text(encoding="utf-8")
        self.assertIn('t-call="web.SelectionField"', field)
        self.assertIn('t-out="this.list.notice"', field)

    def test_a_vendor_without_a_bill_can_be_chosen(self):
        """Odoo raises ``supplier_rank`` with a bill, not with an order: the field searches as the vendor of a
        purchase order does, without a filter on this rank, the vendors already billed first."""
        ordered, billed = self.env["res.partner"].create(
            [{"name": "Bois du Rif 7c2f, atelier"}, {"name": "Bois du Rif 7c2f, scierie", "supplier_rank": 1}]
        )
        line = {"product_id": self.env["product.product"].create({"name": "Planche"}).id, "product_qty": 1}
        order = self.env["purchase.order"].create(
            {"partner_id": ordered.id, "order_line": [Command.create(line)]}
        )
        order.button_confirm()
        self.assertEqual((order.state, ordered.supplier_rank), ("purchase", 0))
        contacts = self.env["res.partner"].with_context(res_partner_search_mode="supplier")
        found = [contact_id for contact_id, _name in contacts.name_search("Bois du Rif 7c2f", limit=8)]
        self.assertEqual(found, [billed.id, ordered.id])

        panel = (PANEL / "copilot_panel.xml").read_text(encoding="utf-8")
        field = re.search(r"<RecordSelector resModel=\"'res.partner'\".*?/>", panel, re.DOTALL)[0]
        self.assertIn('context="this.supplierContext"', field)
        self.assertNotIn("domain=", field)

    def test_template_of_a_record(self):
        """Plan CP-08, decision 8: where it comes from in place of the confidence, its call, its buttons."""
        card = (PANEL / "copilot_record.xml").read_text(encoding="utf-8")
        for shown in (
            "Fiche d'Odoo, lue avec vos droits",
            "Ouvrir dans Odoo",
            "Signaler",
            't-out="answer.appel"',
            't-out="answer.message"',
            "fiche.lignes_tronquees",
        ):
            self.assertIn(shown, card)
        panel = (PANEL / "copilot_panel.xml").read_text(encoding="utf-8")
        self.assertIn('<CopilotRecord t-if="entry.answer?.fiches"', panel)
        code = (PANEL / "copilot_panel.js").read_text(encoding="utf-8")
        self.assertIn("commande P00012", code, "the help of the field gives an example")
