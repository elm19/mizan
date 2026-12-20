"""The client of the copilot service (plan ODO-05, decisions 4, 6, 7, 8 and 10)."""

import requests
from odoo.exceptions import AccessError, ValidationError

from .common import (
    ANSWER,
    ANSWER_ID,
    BUYER,
    CHOICE,
    DEFAULT_ENGINE,
    HEALTH,
    REFERENCE_MODEL,
    TIMEOUT,
    TOKEN,
    URL,
    CopilotCase,
)

NOT_CONFIGURED = "Copilote non configuré : renseigner l'URL et le jeton dans Paramètres > Mizan."
MANAGER = "mizan_copilot.group_mizan_manager"


class TestRequests(CopilotCase):
    """What leaves Odoo (decision 4)."""

    def test_not_configured(self):
        """Decision 6: without the URL or the token, the message and no request."""
        for url, token in ((None, TOKEN), (URL, None), (None, None)):
            self.configure(url=url, token=token)
            client = self.client()
            for answer in (
                client.health(),
                client.context_questions(1, 2),
                client.ask(question="Quel stock ?"),
                client.feedback(ANSWER_ID, "correcte"),
            ):
                self.assertEqual(answer, {"error": NOT_CONFIGURED})
        self.assertEqual(self.calls, [])

    def test_ask(self):
        """Decision 4: one request, with the token, the timeout of the settings and the current login."""
        answer = self.client().ask(
            question=" Quel stock ? ", product_id=12, supplier_id=2**31 - 1, proposal_id=3
        )
        self.assertEqual(answer["data"]["sql"], ANSWER["sql"])
        (call,) = self.calls
        self.assertEqual((call.method, call.url), ("POST", f"{URL}/v1/ask"))
        self.assertEqual(call.headers["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(call.timeout, TIMEOUT)
        self.assertEqual(
            call.json,
            {
                "question": " Quel stock ? ",
                "user_login": "acheteuse@mizan.test",
                "company_ids": self.buyer.company_ids.ids,
                "context": {"product_id": 12, "supplier_id": 2**31 - 1, "proposal_id": 3},
                "moteur": DEFAULT_ENGINE,
                "modele_local": REFERENCE_MODEL,
            },
        )

    def test_ask_with_the_choice_of_the_settings(self):
        """Plan CP-02/ODO-08, decision 5: the engine and the local model of the settings leave with a
        question, at once and with no other request, for a buyer who cannot read the settings."""
        parameters = self.env["ir.config_parameter"].sudo()
        for engine, model, sent in (
            ("hybride", "autre:7b", ("hybride", "autre:7b")),
            ("copilote-api", None, ("copilote-api", REFERENCE_MODEL)),
            (None, None, (DEFAULT_ENGINE, REFERENCE_MODEL)),
        ):
            parameters.set_str("mizan_copilot.engine", engine)
            parameters.set_str("mizan_copilot.local_model", model)
            self.client().ask(question="Quel stock ?")
            self.assertEqual((self.calls[-1].json["moteur"], self.calls[-1].json["modele_local"]), sent)
        self.client().ask(preset_id="couverture-stock", product_id=12)  # the engine writes its answer
        self.assertEqual((self.calls[-1].json["moteur"], self.calls[-1].json["modele_local"]), sent)
        sent_before = len(self.calls)
        self.client().feedback(ANSWER_ID, "correcte")
        for call in self.calls[sent_before:]:
            self.assertFalse({"moteur", "modele_local"} & call.json.keys())

    def test_choice_refused_by_the_service(self):
        """Decision 5: the reason of the service is shown as it is."""
        reason = "Le moteur par API n'est pas activé sur le serveur du copilote."
        type(self).reply = (422, {"detail": reason})
        self.assertEqual(self.client().ask(question="Quel stock ?"), {"error": reason})

    def test_labels(self):
        """Plan ERG-01, decision 2: the headers in French beside the names of the columns, which stay as the
        query wrote them."""
        columns, rows = ["mois", "quantite_livree", "article_id", "a_temps"], [["2026-01", 3, 27, 2]]
        type(self).reply = (200, ANSWER | {"columns": columns, "rows": rows})
        answer = self.client().ask(question="Quelles livraisons ?")["data"]
        self.assertEqual(answer["columns"], ["mois", "quantite_livree", "article_id", "a_temps"])
        self.assertEqual(answer["labels"], ["Mois", "Quantité livrée", "Article (identifiant)", "À temps"])
        type(self).reply = (200, ANSWER | {"columns": [], "rows": []})
        self.assertEqual(self.client().ask(question="Rien ?")["data"]["labels"], [])

    def test_ask_preset(self):
        """Decision 4: a question pré-remplie leaves by its identifier, with its context."""
        self.client().ask(preset_id="p" * 64, product_id=12)
        self.assertEqual(self.calls[0].json["preset_id"], "p" * 64)
        self.assertEqual(self.calls[0].json["context"], {"product_id": 12})
        self.assertNotIn("question", self.calls[0].json)

    def test_ask_follow_up(self):
        """Plan CP-01, decision 12: the text of the previous question, in the context of a free question."""
        client = self.client()
        previous = "Quel montant avons-nous livré en mars 2026 ?"
        client.ask(question="Et en novembre ?", proposal_id=3, question_precedente=previous)
        self.assertEqual(self.calls[0].json["context"], {"proposal_id": 3, "question_precedente": previous})
        client.ask(question="Quel stock ?")
        client.ask(preset_id="couverture-stock", product_id=12, question_precedente=previous)
        self.assertEqual([call.json["context"] for call in self.calls[1:]], [{}, {"product_id": 12}])

    def test_question_understood(self):
        """Decision 14: what the service understood, and its warning, reach the panel; a service of before,
        which gives neither, is still read."""
        given = {"question_comprise": "Quel stock ?", "avertissement": None}
        type(self).reply = (200, ANSWER | given)
        answer = self.client().ask(question="Et le stock ?", question_precedente="Quelles ventes ?")
        self.assertEqual({key: answer["data"][key] for key in given}, given)
        type(self).reply = (200, ANSWER)
        self.assertNotIn("question_comprise", self.client().ask(question="Quel stock ?")["data"])

    def test_default_timeout(self):
        """Decision 5: 180 seconds without a setting, or with a setting written by hand below 1."""
        for timeout in (None, 0, -3):
            self.configure(timeout=timeout)
            self.client().ask(question="Quel stock ?")
            self.assertEqual(self.calls[-1].timeout, 180)

    def test_context_questions(self):
        """Decision 4: the identifiers given, and only them."""
        questions = [{"preset_id": "stock", "question": "Stock de l'article 12 ?"}]
        type(self).reply = (200, questions)
        self.assertEqual(self.client().context_questions(12, 34), {"data": questions})
        self.client().context_questions(product_id=12)
        self.client().context_questions()
        path = f"{URL}/v1/context-questions"
        self.assertEqual(
            [call.url for call in self.calls],
            [f"{path}?product_id=12&supplier_id=34", f"{path}?product_id=12", path],
        )
        for call in self.calls:
            self.assertEqual((call.method, call.timeout), ("GET", TIMEOUT))
            self.assertEqual(call.headers["Authorization"], f"Bearer {TOKEN}")

    def test_health(self):
        """Decision 6: 5 seconds, and the token stays in Odoo."""
        type(self).reply = (200, HEALTH)
        self.assertEqual(self.client().health(), {"data": HEALTH | {"choice": CHOICE}})
        (call,) = self.calls
        self.assertEqual((call.method, call.url, call.timeout), ("GET", f"{URL}/health", 5))
        self.assertNotIn("Authorization", call.headers)

    def test_health_says_what_answers(self):
        """Plan CP-02/ODO-08, decision 9: the choice of the settings, whatever the service serves by default;
        the model of the API with the engine by API."""
        type(self).reply = (200, HEALTH)
        parameters = self.env["ir.config_parameter"].sudo()
        parameters.set_str("mizan_copilot.local_model", "autre:7b")
        self.assertEqual(self.client().health()["data"]["choice"], CHOICE | {"model": "autre:7b"})
        parameters.set_str("mizan_copilot.engine", "copilote-api")
        choice = self.client().health()["data"]["choice"]
        self.assertEqual((choice["model"], choice["api"]), ("openai/gpt-oss-120b", True))
        self.assertTrue(choice["label"].startswith("Modèle externe par API (Groq)"))

    def test_feedback(self):
        """Decision 4: the report leaves with the current login (HITL-02)."""
        type(self).reply = (201, {"correction_id": 7, "review_status": "a_relire"})
        answer = self.client().feedback(ANSWER_ID, "erronee", "SELECT 1", "Mauvais mois")
        self.assertEqual(answer["data"]["correction_id"], 7)
        self.client().feedback(ANSWER_ID, "correcte", "", "")
        report = {"answer_id": ANSWER_ID, "user_login": "acheteuse@mizan.test"}
        self.assertEqual(
            [(call.method, call.url, call.timeout, call.json) for call in self.calls],
            [
                ("POST", f"{URL}/v1/feedback", TIMEOUT, report | given)
                for given in (
                    {"verdict": "erronee", "corrected_sql": "SELECT 1", "comment": "Mauvais mois"},
                    {"verdict": "correcte", "corrected_sql": None, "comment": None},
                )
            ],
        )
        self.assertEqual(self.calls[0].headers["Authorization"], f"Bearer {TOKEN}")

    def test_url_written_by_hand(self):
        """Plan ODO-01, decision 15 (review of PR #60): the final slash of a URL written in the system
        parameters, not by the settings page, is removed at reading: no double slash in the request."""
        self.env["ir.config_parameter"].sudo().set_str("mizan_copilot.service_url", f" {URL}/ ")
        self.client().ask(question="Quel stock ?")
        self.assertEqual(self.calls[-1].url, f"{URL}/v1/ask")

    def test_redirect_not_followed(self):
        """Plan ODO-01, decision 15 (review of PR #60): a 302 is an error, in one request."""
        type(self).reply = (302, "", {"Location": f"{URL}/v1/ailleurs"})
        self.assertEqual(
            self.client().ask(question="Quel stock ?"), {"error": "Erreur du copilote (code 302)."}
        )
        (call,) = self.calls
        self.assertIs(call.send_options["allow_redirects"], False, "review of PR #61")


class TestAccess(CopilotCase):
    """Companies, groups and identifiers (decisions 4 and 8): refused before any request."""

    def calls_of(self, client):
        """Each method of the client, ready to be called."""
        return (
            client.health,
            lambda: client.context_questions(1, 2),
            lambda: client.ask(question="Quel stock ?"),
            lambda: client.feedback(ANSWER_ID, "correcte"),
        )

    def test_companies(self):
        """Decision 4: the sorted companies of the user, or the active ones; a forged one is refused."""
        first, second, third = self.env["res.company"].create([{"name": f"Mizan {n}"} for n in "123"])
        self.buyer.write({"company_id": second.id, "company_ids": [(6, 0, [second.id, first.id])]})
        for active, sent in (
            (None, [first.id, second.id]),
            ([second.id, first.id], [first.id, second.id]),
            ([second.id], [second.id]),
        ):
            context = {} if active is None else {"allowed_company_ids": active}
            self.client(**context).ask(question="Quel stock ?")
            self.assertEqual(self.calls[-1].json["company_ids"], sent)
        sent_before = len(self.calls)
        for forged in ([third.id], [first.id, third.id], [0], ["1"]):
            with self.assertRaises(AccessError):
                self.client(allowed_company_ids=forged).ask(question="Quel stock ?")
        self.assertEqual(len(self.calls), sent_before)

    def test_groups(self):
        """Decision 8: no method without « Acheteur Mizan »."""
        for call in self.calls_of(self.client(self.other)):
            with self.assertRaises(AccessError):
                call()
        self.assertEqual(self.calls, [])
        self.assertTrue(self.client(self.buyer).ask(question="Quel stock ?")["data"])
        self.other.group_ids += self.env.ref(MANAGER)
        self.assertTrue(self.other.has_group(BUYER), "« Responsable Mizan » implies « Acheteur Mizan »")
        self.assertTrue(self.client(self.other).ask(question="Quel stock ?")["data"])
        for user in ("base.user_admin", "base.user_root"):
            self.assertTrue(self.env.ref(user).has_group(MANAGER))

    def test_buyer_is_internal_user(self):
        """Plan ODO-01, decision 15 (review of PR #60): « Acheteur Mizan » implies « Utilisateur interne »."""
        self.assertIn(self.env.ref("base.group_user"), self.env.ref(BUYER).implied_ids)
        self.assertTrue(self.buyer.has_group("base.group_user"))

    def test_identifiers(self):
        """Decision 4: an identifier that is not an integer of PostgreSQL is refused before the request."""
        client = self.client()
        for value in ("12", -1, 0, True, False, 1.0, 2**31, [1]):
            for name in ("product_id", "supplier_id", "proposal_id"):
                with self.subTest(value=value, name=name), self.assertRaises(ValidationError):
                    client.ask(question="Quel stock ?", **{name: value})
            for name in ("product_id", "supplier_id"):
                with self.subTest(value=value, name=name), self.assertRaises(ValidationError):
                    client.context_questions(**{name: value})
        for preset_id in ("p" * 65, "", 12, True):
            with self.subTest(preset_id=preset_id), self.assertRaises(ValidationError):
                client.ask(preset_id=preset_id)
        self.assertEqual(self.calls, [])


class TestErrors(CopilotCase):
    """The messages of decision 6 (PERF-03): short, without a trace nor the token."""

    def check(self, reply, message):
        """``ask`` gives ``message`` for ``reply``, and neither it nor the log holds the token or the body."""
        type(self).reply = reply
        with self.subTest(reply=reply), self.assertLogs(level="DEBUG") as logs:
            self.assertEqual(self.client().ask(question="Quel stock ?"), {"error": message})
            self.assertNotIn(TOKEN, message)
            text = "\n".join(logs.output)
            self.assertIn("/v1/ask", text)
            self.assertNotIn(TOKEN, text)
            self.assertNotIn("corps secret", text)

    def test_messages(self):
        """Decision 6: each line of the table."""
        leak = f"Invalid header: Bearer {TOKEN}"
        self.check(requests.exceptions.ReadTimeout(leak), f"Le copilote n'a pas répondu en {TIMEOUT} s.")
        self.check(requests.exceptions.ConnectTimeout(leak), f"Le copilote n'a pas répondu en {TIMEOUT} s.")
        self.check(requests.exceptions.ConnectionError(leak), "Copilote injoignable.")
        self.check(requests.exceptions.InvalidHeader(leak), "Copilote injoignable.")
        self.check(UnicodeEncodeError("latin-1", TOKEN, 0, 1, leak), "Copilote injoignable.")
        detail = {"detail": "corps secret"}
        refused = "Jeton refusé par le copilote : vérifier les réglages."
        self.check((401, detail, {"WWW-Authenticate": "Bearer"}), refused)
        self.check((503, detail, {"Retry-After": "7"}), "Copilote occupé : réessayer dans 7 s.")
        limited = "Limite d'utilisation des modèles atteinte : réessayer dans 15 min environ."
        self.check((503, detail, {"Retry-After": "864"}), limited)
        unavailable = "Copilote indisponible pour le moment."
        self.check((503, detail), unavailable)
        self.check((503, detail, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}), unavailable)
        self.check((422, {"detail": "requête refusée : delete"}), "requête refusée : delete")
        self.check((404, {"detail": "Réponse inconnue du registre."}), "Réponse inconnue du registre.")
        fields = [{"msg": "trop long", "input": "corps secret"}, {"msg": "donner une question"}]
        self.check((422, {"detail": fields}), "trop long ; donner une question")

    def test_unreadable(self):
        """Decision 6: any other status, or a body the add-on cannot read."""
        for status, body in (
            (500, {"detail": "corps secret"}),
            (302, ""),
            (204, ""),
            (200, "<html>corps secret</html>"),
            (200, [ANSWER]),
            (200, {"corps secret": 1}),
            (422, "corps secret"),
            (422, {"detail": {"corps secret": 1}}),
            (404, ["corps secret"]),
            (200, ANSWER | {"columns": None}),
            (200, ANSWER | {"columns": ["mois", 2]}),
            (200, ANSWER | {"rows": None}),
            (200, ANSWER | {"rows": [None]}),
            (200, ANSWER | {"rows": [["2026-01", 3]]}),
        ):
            self.check((status, body), f"Erreur du copilote (code {status}).")

    def test_column_names(self):
        """Plan ODO-01, decision 15 (review of PR #60): names of columns that are not texts give the
        unreadable answer, with as many names as values in each row."""
        for columns in (["mois", 2, "montant"], ["mois", None, "montant"], [["mois"], "quantite", "montant"]):
            self.check((200, ANSWER | {"columns": columns}), "Erreur du copilote (code 200).")

    def test_every_method(self):
        """Decision 6: a failure is a message for each method, with the 5 s of ``health``."""
        client = self.client()
        type(self).reply = requests.exceptions.ReadTimeout()
        self.assertEqual(client.health(), {"error": "Le copilote n'a pas répondu en 5 s."})
        type(self).reply = (422, {"detail": "requête corrigée refusée"})
        self.assertEqual(
            client.feedback(ANSWER_ID, "erronee", "DELETE"), {"error": "requête corrigée refusée"}
        )
        type(self).reply = (404, {"detail": "Réponse inconnue du registre."})
        self.assertEqual(client.feedback(ANSWER_ID, "correcte"), {"error": "Réponse inconnue du registre."})
        for body in (ANSWER, [1], [{"preset_id": "stock"}]):
            type(self).reply = (200, body)
            self.assertEqual(client.context_questions(1), {"error": "Erreur du copilote (code 200)."})

    def test_log_of_an_answer(self):
        """Decision 6: the log notes the route and the status, never the token nor the rows."""
        with self.assertLogs(level="DEBUG") as logs:
            self.client().ask(question="Quel stock ?")
        text = "\n".join(logs.output)
        self.assertRegex(text, r"/v1/ask.*200")
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("2026-01", text)


class TestChart(CopilotCase):
    """The suggestion of the service in data for Chart.js (decision 7, CP-03)."""

    def chart(self, suggestion, columns=ANSWER["columns"], rows=ANSWER["rows"]):
        type(self).reply = (200, ANSWER | {"columns": columns, "rows": rows, "chart": suggestion})
        answer = self.client().ask(question="Quel stock ?")["data"]
        self.assertEqual((answer["columns"], answer["rows"]), (columns, rows), "the table stays")
        return answer["chart"]

    def test_line(self):
        self.assertEqual(
            self.chart({"type": "line", "x": "mois", "y": ["quantite", "montant"]}),
            {
                "type": "line",
                "data": {
                    "labels": ["2026-01", "2026-02"],
                    "datasets": [
                        {"label": "Quantité", "data": [3, None]},
                        {"label": "Montant", "data": [10.5, 4]},
                    ],
                },
            },
        )

    def test_bar(self):
        """Numbers or ``None``: a text (the NaN of the service) and a boolean are no numbers."""
        rows = [["A", 1], ["B", "NaN"], ["C", True], [None, -2.5]]
        chart = self.chart({"type": "bar", "x": "article", "y": ["stock"]}, ["article", "stock"], rows)
        self.assertEqual(chart["type"], "bar")
        self.assertEqual(chart["data"]["labels"], ["A", "B", "C", None])
        self.assertEqual(chart["data"]["datasets"], [{"label": "Stock", "data": [1, None, None, -2.5]}])

    def test_none(self):
        """No suggestion, or an incomplete one: no chart."""
        for suggestion in (
            None,
            {},
            {"type": "line", "x": "absente", "y": ["montant"]},
            {"type": "line", "x": "mois", "y": ["montant", "absente"]},
            {"type": "line", "x": "mois", "y": []},
            {"type": "line", "x": "mois"},
            {"type": "pie", "x": "mois", "y": ["montant"]},
        ):
            with self.subTest(suggestion=suggestion):
                self.assertIsNone(self.chart(suggestion))

    def test_column_named_twice(self):
        """Plan ODO-01, decision 15 (review of PR #60): a column whose name is written twice gives no chart,
        as ``x`` or in ``y``; the table stays."""
        rows = [["2026-01", 3, 10.5], ["2026-02", 4, 4]]
        for columns, suggestion in (
            (["mois", "quantite", "quantite"], {"type": "line", "x": "mois", "y": ["quantite"]}),
            (["mois", "mois", "montant"], {"type": "bar", "x": "mois", "y": ["montant"]}),
        ):
            with self.subTest(columns=columns):
                self.assertIsNone(self.chart(suggestion, columns, rows))
