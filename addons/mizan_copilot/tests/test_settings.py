"""The settings of the copilot (plan ODO-05, decision 5, ODO-08), and the choice of its engine and of its
local model (plan CP-02/ODO-08, T9 to T11)."""

from urllib.parse import parse_qs, urlsplit

import requests
from lxml import etree
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase

from .common import DEFAULT_ENGINE, ENGINES, HEALTH, REFERENCE_MODEL, TOKEN, URL, CopilotCase

API_OFF = "Le moteur par API n'est pas activé sur le serveur du copilote."


class TestSettings(TransactionCase):
    def save(self, **values):
        """Save the settings as the settings page does; the three parameters after that."""
        fields = {f"mizan_copilot_{name}": value for name, value in values.items()}
        self.env["res.config.settings"].create(fields).execute()
        parameters = self.env["ir.config_parameter"].sudo()
        return (
            parameters.get_str("mizan_copilot.service_url"),
            parameters.get_str("mizan_copilot.token"),
            parameters.get_int("mizan_copilot.timeout"),
        )

    def test_save(self):
        """The three parameters are written, the final slash of the URL and the outer spaces removed."""
        self.assertEqual(
            self.save(service_url=" https://copilote.test:8010/mizan// ", token=" jeton ", timeout=90),
            ("https://copilote.test:8010/mizan", "jeton", 90),
        )
        self.assertEqual(self.save(service_url=False, token=False)[:2], ("", ""))

    def test_default(self):
        """No URL nor token by default; 180 seconds."""
        settings = self.env["res.config.settings"].create({})
        self.assertFalse(settings.mizan_copilot_service_url or settings.mizan_copilot_token)
        self.assertEqual(settings.mizan_copilot_timeout, 180)

    def test_refused(self):
        """Another scheme than http or https, a URL without a host, a timeout below 1 second."""
        for values in (
            {"service_url": "ftp://copilote.test"},
            {"service_url": "copilote.test:8010"},
            {"service_url": "http://"},
            {"service_url": "http://[copilote.test"},
            {"timeout": 0},
            {"timeout": -5},
        ):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                self.save(**values)


class TestChoice(CopilotCase):
    """The engine and the local model, as the settings page saves them."""

    def save(self, **values):
        """Save the settings as the page does: every field of the page, those not given as they are."""
        fields = {f"mizan_copilot_{name}": value for name, value in values.items()}
        self.env["res.config.settings"].create(fields).execute()

    def saved(self):
        """The two parameters, read in the base, whatever the cache of Odoo holds."""
        self.env.transaction.invalidate_ormcache("stable")
        parameters = self.env["ir.config_parameter"].sudo()
        return tuple(parameters.get_str(f"mizan_copilot.{name}") for name in ("engine", "local_model"))

    def test_default(self):
        """T9: the engine and the model of before the choice, among five; no request to the service."""
        settings = self.env["res.config.settings"].create({})
        self.assertEqual(
            (settings.mizan_copilot_engine, settings.mizan_copilot_local_model),
            (DEFAULT_ENGINE, REFERENCE_MODEL),
        )
        self.assertEqual(len(settings._fields["mizan_copilot_engine"].selection), 5)
        self.assertEqual(self.calls, [])

    def test_save_without_a_change(self):
        """T10: neither the engine nor the model changed, no request, even out of reach."""
        type(self).reply = requests.exceptions.ConnectionError()
        self.save()
        self.save(service_url="https://copilote.test:8011", timeout=60)
        self.save(engine=DEFAULT_ENGINE, local_model=REFERENCE_MODEL)
        self.assertEqual(self.calls, [])

    def test_save_a_choice_accepted(self):
        """T10: the service is asked about the new choice, at the URL just written, then nothing more."""
        type(self).reply = (200, ENGINES)
        self.save(engine="copilote-local", local_model=" autre:7b ", service_url="http://copilote.test:9000/")
        self.assertEqual(self.saved(), ("copilote-local", "autre:7b"))
        (call,) = self.calls
        url = urlsplit(call.url)
        self.assertEqual((call.method, url.netloc, url.path), ("GET", "copilote.test:9000", "/v1/moteurs"))
        self.assertEqual(parse_qs(url.query), {"moteur": ["copilote-local"], "modele_local": ["autre:7b"]})
        self.assertEqual((call.headers["Authorization"], call.timeout), (f"Bearer {TOKEN}", 15))
        self.save()
        self.assertEqual(len(self.calls), 1)

    def test_save_a_choice_refused(self):
        """T10: the reason of the service blocks the saving, and nothing of the page is written."""
        type(self).reply = (200, ENGINES | {"refus": API_OFF})
        with self.assertRaisesRegex(ValidationError, API_OFF):
            self.save(engine="copilote-api", timeout=60)
        self.assertEqual(self.saved(), ("", ""))
        self.assertEqual(self.env["ir.config_parameter"].sudo().get_int("mizan_copilot.timeout"), 42)
        with self.assertRaisesRegex(ValidationError, API_OFF):
            self.save(local_model="autre:7b")
        self.assertEqual(self.saved(), ("", ""))

    def test_save_out_of_reach(self):
        """T10: a service that does not answer, or not as expected, blocks nothing."""
        for number, reply in enumerate(
            (
                requests.exceptions.ConnectionError(),
                requests.exceptions.ReadTimeout(),
                (401, {"detail": "jeton"}),
                (404, {"detail": "Not Found"}),  # a service of before
                (200, {"refus": API_OFF}),
                (200, ENGINES | {"raison": "Ollama est injoignable."}),
            )
        ):
            type(self).reply = reply
            with self.subTest(reply=reply):
                self.save(local_model=f"autre:{number}")
                self.assertEqual((self.saved()[1], len(self.calls)), (f"autre:{number}", number + 1))
        self.configure(url=None, token=None)
        self.save(local_model="autre:sans-service")
        self.assertEqual(self.saved()[1], "autre:sans-service")

    def test_back_to_the_default(self):
        """An empty model is the reference one."""
        type(self).reply = (200, ENGINES)
        self.save(local_model="autre:7b")
        self.save(local_model=False)
        self.assertEqual(self.client()._choice(), (DEFAULT_ENGINE, REFERENCE_MODEL))

    def models(self):
        found = self.env["res.config.settings"].mizan_copilot_models()
        return dict(found["models"]), found["notice"]

    def test_models(self):
        """T11: those of Ollama, the reference first and named so, the one saved though it is missing."""
        type(self).reply = (200, ENGINES)
        reference = f"{REFERENCE_MODEL} (évalué, recommandé)"
        self.assertEqual(self.models(), ({REFERENCE_MODEL: reference, "autre:7b": "autre:7b"}, ""))
        self.env["ir.config_parameter"].sudo().set_str("mizan_copilot.local_model", "retire:3b")
        type(self).reply = (200, ENGINES | {"modeles_installes": [{"nom": "autre:7b", "outils": None}]})
        self.assertEqual(
            self.models(),
            (
                {
                    REFERENCE_MODEL: f"{reference} (absent d'Ollama)",
                    "retire:3b": "retire:3b (absent d'Ollama)",
                    "autre:7b": "autre:7b",
                },
                "",
            ),
        )

    def test_models_out_of_reach(self):
        """T11: the reference and the one saved, never said to be missing, and the reason."""
        self.env["ir.config_parameter"].sudo().set_str("mizan_copilot.local_model", "autre:7b")
        expected = {REFERENCE_MODEL: f"{REFERENCE_MODEL} (évalué, recommandé)", "autre:7b": "autre:7b"}
        out = "Ollama est injoignable : ses modèles ne peuvent pas être listés."
        unreadable = "Modèles installés inconnus. Erreur du copilote (code 200)."
        for reply, notice in (
            (requests.exceptions.ConnectionError(), "Modèles installés inconnus. Copilote injoignable."),
            ((200, ENGINES | {"modeles_installes": [], "raison": out}), out),
            ((200, ENGINES | {"modeles_installes": None}), unreadable),
            ((200, ENGINES | {"modeles_installes": [{"nom": 3}]}), unreadable),
            ((200, ENGINES | {"refus": 3}), unreadable),
        ):
            type(self).reply = reply
            with self.subTest(reply=reply):
                self.assertEqual(self.models(), (expected, notice))

    def check(self, health=(200, HEALTH), engines=(200, ENGINES)):
        """The title, the kind and the text of « Vérifier le copilote »."""
        type(self).reply = lambda call: health if call.url.endswith("/health") else engines
        action = self.env["res.config.settings"].create({}).action_mizan_copilot_check()
        self.assertEqual((action["type"], action["tag"]), ("ir.actions.client", "display_notification"))
        self.assertNotIn(TOKEN, str(action))
        return tuple(action["params"][name] for name in ("title", "type", "message"))

    def test_check(self):
        """Decision 11: the state, the choice, whether the service accepts it, and the models installed."""
        title, kind, message = self.check()
        self.assertEqual((title, kind), ("Copilote prêt", "success"))
        self.assertEqual(
            message.split("\n"),
            [
                "Moteur : Local, recommandé : le modèle choisit une requête écrite à l'avance",
                f"Modèle : {REFERENCE_MODEL}",
                "Choix accepté par le service.",
                f"Modèles installés : autre:7b, {REFERENCE_MODEL}",
            ],
        )
        title, kind, message = self.check(engines=(200, ENGINES | {"refus": API_OFF}))
        self.assertEqual((title, kind), ("Copilote prêt", "warning"))
        self.assertIn(f"Choix refusé. {API_OFF}", message)
        title, kind, _message = self.check(health=(200, HEALTH | {"status": "degrade"}))
        self.assertEqual((title[:16], kind), ("Copilote dégradé", "warning"))
        out = {"modeles_installes": [], "raison": "Ollama est injoignable."}
        _title, kind, message = self.check(engines=(200, ENGINES | out))
        self.assertEqual(kind, "warning")
        self.assertIn("Choix non vérifié. Ollama est injoignable.\nModèles installés : inconnus", message)
        self.env["ir.config_parameter"].sudo().set_str("mizan_copilot.engine", "copilote-api")
        _title, kind, message = self.check(engines=(200, ENGINES | out))  # the API does not need Ollama
        self.assertEqual(kind, "success")
        self.assertIn("Modèle : openai/gpt-oss-120b\nChoix accepté par le service.", message)

    def test_check_out_of_reach(self):
        """Decision 11: one message, and one request."""
        found = self.check(health=requests.exceptions.ConnectionError())
        self.assertEqual(found, ("Copilote indisponible", "danger", "Copilote injoignable."))
        self.assertEqual([call.url for call in self.calls], [f"{URL}/health"])

    def test_administrators_only(self):
        """T9: a buyer neither writes the choice, nor lists the models, nor runs the check."""
        settings = self.env["res.config.settings"].with_user(self.buyer)
        for call in (
            lambda: settings.create({"mizan_copilot_engine": "copilote-api"}),
            settings.mizan_copilot_models,
            settings.action_mizan_copilot_check,
            lambda: (
                self.env["ir.config_parameter"]
                .with_user(self.buyer)
                .set_str("mizan_copilot.engine", "copilote-api")
            ),
        ):
            with self.assertRaises(AccessError):
                call()
        self.assertEqual((self.calls, self.saved()), ([], ("", "")))

    def test_page(self):
        """Decisions 2 and 3: the list of the page, and the warning in red for the engine by API only."""
        settings = self.env["res.config.settings"].with_user(self.env.ref("base.user_admin"))
        arch = " ".join(settings.get_view(view_type="form")["arch"].split())
        self.assertIn('name="mizan_copilot_local_model" widget="mizan_copilot_model"', arch)
        self.assertIn('name="action_mizan_copilot_check"', arch)
        warning = (
            "Les questions, la description des vues et les exemples sont envoyés à Groq. Pour rédiger la "
            "réponse, les 30 premières lignes du résultat le sont aussi ; pour expliquer un modèle, ses chiffres "
            "et ses prévisions."
        )
        before = arch[: arch.index(warning)]
        self.assertIn("alert-danger", before[-160:])
        self.assertIn("mizan_copilot_engine != 'copilote-api'", before[-160:])

    def test_page_width_of_the_local_model(self):
        """ODO-08, ERG-01: the list of the models has the whole width of its setting, for its longest name."""
        settings = self.env["res.config.settings"].with_user(self.env.ref("base.user_admin"))
        arch = etree.fromstring(settings.get_view(view_type="form")["arch"])
        (field,) = arch.xpath("//field[@name='mizan_copilot_local_model']")
        self.assertIn("w-100", field.get("class", "").split())
        self.assertEqual(field.xpath("ancestor::*[hasclass('row')]"), [])
        # the first child of its setting: only then does Odoo make the title the label of the field
        self.assertEqual(field.xpath("parent::setting/*[1]"), [field])
