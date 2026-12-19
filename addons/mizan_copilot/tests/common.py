"""A fake copilot service for the tests of the add-on (plan ODO-05, decision 10): no request leaves Odoo."""

import json
from dataclasses import dataclass
from urllib.parse import urlsplit

import requests
from odoo.tests import TransactionCase, new_test_user

URL = "http://copilote.test:8010"
TOKEN = "jeton-de-test-5f0c1d"
TIMEOUT = 42
BUYER = "mizan_copilot.group_mizan_buyer"
ANSWER_ID = "0b0f1f2e-6b0a-4a55-9a3e-6a1f4f3f2d11"
ANSWER = {
    "answer_id": ANSWER_ID,
    "sql": "SELECT mois, quantite FROM ventes",
    "columns": ["mois", "quantite", "montant"],
    "rows": [["2026-01", 3, 10.5], ["2026-02", None, 4]],
    "truncated": False,
    "chart": {"type": "line", "x": "mois", "y": ["quantite", "montant"]},
    "confidence": 0.8,
    "abstained": False,
    "message": None,
    "latency_s": 41.2,
    "engine": "fonctions-qwen7b",
    "model": "qwen2.5-coder:7b",
}
HEALTH = {"status": "ok", "engine": "fonctions-qwen7b", "model": "qwen2.5-coder:7b", "mode": "local"}
DEFAULT_ENGINE = "fonctions-qwen7b-propositions"
REFERENCE_MODEL = "qwen2.5-coder:7b-instruct-q4_K_M"
CHOICE = {  # what the panel writes without a choice in the settings
    "label": "Local, recommandé : le modèle choisit une requête écrite à l'avance",
    "model": REFERENCE_MODEL,
    "api": False,
}
ENGINES = {  # what the add-on reads of /v1/moteurs
    "modeles_installes": [{"nom": "autre:7b", "outils": True}, {"nom": REFERENCE_MODEL, "outils": True}],
    "raison": None,
    "refus": None,
}


@dataclass
class Call:
    """A request the fake service received."""

    method: str
    url: str
    headers: dict
    json: object
    timeout: object
    send_options: dict  # the arguments of ``Session.send``, as ``allow_redirects``


class FakeService:
    """The service at ``URL``: it notes each request and gives ``reply``, or raises it.

    ``reply`` is an exception, or ``(status, body)`` or ``(status, body, headers)``; a body that is not a text
    is written in JSON. It may be a function, called with the request noted, that gives one of them.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.buyer = new_test_user(
            cls.env, login="acheteuse@mizan.test", password="acheteuse-test", groups=BUYER
        )
        cls.other = new_test_user(cls.env, login="autre@mizan.test", password="autre-test")

    def setUp(self):
        super().setUp()
        type(self).calls = []
        type(self).reply = (200, ANSWER)
        self.configure()

    def configure(self, url=URL, token=TOKEN, timeout=TIMEOUT):
        """Write the three parameters of the service."""
        parameters = self.env["ir.config_parameter"].sudo()
        parameters.set_str("mizan_copilot.service_url", url)
        parameters.set_str("mizan_copilot.token", token)
        parameters.set_int("mizan_copilot.timeout", timeout)

    def client(self, user=None, **context):
        """The client model, as ``user`` (the buyer by default)."""
        return self.env["mizan.copilot.client"].with_user(user or self.buyer).with_context(**context)

    @classmethod
    def _request_handler(cls, s, r, /, **kw):
        if urlsplit(r.url).hostname != urlsplit(URL).hostname:
            return super()._request_handler(s, r, **kw)
        body = json.loads(r.body) if r.body else None
        cls.calls.append(Call(r.method, r.url, dict(r.headers), body, kw.get("timeout"), kw))
        reply = cls.reply(cls.calls[-1]) if callable(cls.reply) else cls.reply
        if isinstance(reply, Exception):
            raise reply
        status, body, headers = (*reply, {})[:3]
        response = requests.Response()
        response.status_code = status
        response.url = r.url
        response.request = r
        response.headers.update(headers)
        response._content = (body if isinstance(body, str) else json.dumps(body)).encode()
        return response


class CopilotCase(FakeService, TransactionCase):
    """A test of the client model."""
