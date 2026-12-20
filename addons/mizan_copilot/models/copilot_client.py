"""The client of the copilot service, on the server of Odoo (plan ODO-05, decisions 4, 6 and 7).

The browser never speaks to the service: the panel calls the routes of ``controllers/main.py``, which call
this model. The token is read here and leaves only in the header of a request to the service; the login and
the companies of the user are read here too, never given by the browser (SEC-02).

A record of Odoo (plan CP-08): when the service recognises « commande P00012 », it answers ``fiche_demandee``.
This model then makes a key of the user, able to read only (``res_users_apikeys.py``), gives it to the service
for this one record and deletes it. The browser never knows of it.

The engine and the local model are those of the settings (plan CP-02/ODO-08): they leave with each free
question, and the service, which alone knows what it allows, refuses them or not.
"""

import contextlib
import logging
import uuid
from datetime import timedelta

import requests
from odoo import api, models
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Datetime

from .engines import API_ENGINE, API_MODEL, DEFAULT_ENGINE, ENGINES, REFERENCE_MODEL
from .labels import label
from .res_users_apikeys import READING_SCOPE

_logger = logging.getLogger(__name__)

BUYER_GROUP = "mizan_copilot.group_mizan_buyer"
MAX_ID = 2_147_483_647  # an integer of PostgreSQL, as in the API of the service
MAX_PRESET_ID = 64
DEFAULT_TIMEOUT = 180  # seconds: the wait for the turn (120 s), then an answer of the model
HEALTH_TIMEOUT = 5
ENGINES_TIMEOUT = 15  # seconds: the service asks Ollama twice, 5 s at most each
RECORDS_TIMEOUT = 60  # seconds: the service gives itself 45 s, and the key lives 120 s
KEY_LIFE = timedelta(minutes=2)
KEY_HEADER = "X-Mizan-Odoo-Key"

NOT_CONFIGURED = "Copilote non configuré : renseigner l'URL et le jeton dans Paramètres > Mizan."
UNREACHABLE = "Copilote injoignable."
TIMED_OUT = "Le copilote n'a pas répondu en %s s."
REFUSED_TOKEN = "Jeton refusé par le copilote : vérifier les réglages."
BUSY = "Copilote occupé : réessayer dans %s s."
LIMITED = "Limite d'utilisation des modèles atteinte : réessayer dans %s min environ."
LONG_DELAY = 120  # seconds: beyond, it is the limit per day of the API, not another question being answered
UNAVAILABLE = "Copilote indisponible pour le moment."
OTHER = "Erreur du copilote (code %s)."

HEALTH_KEYS = {"status", "engine", "model", "mode"}
ENGINES_KEYS = {"modeles_installes", "raison", "refus"}
QUESTION_KEYS = {"preset_id", "question"}
FEEDBACK_KEYS = {"correction_id"}
ANSWER_KEYS = {
    "answer_id",
    "sql",
    "columns",
    "rows",
    "truncated",
    "chart",
    "confidence",
    "abstained",
    "message",
    "latency_s",
    "engine",
    "model",
}
RECORDS_KEYS = {"answer_id", "fiches", "message", "appel", "latency_s", "engine"}
EXPLAIN_KEYS = {"answer_id", "reponse", "engine", "model", "latency_s"}
RECORD_KEYS = {"modele", "id", "titre", "champs", "lignes", "lignes_tronquees"}


def _identifiers(**values):
    """The identifiers given, each a strict integer of PostgreSQL; ``None`` is left out.

    Raises:
        ValidationError: for any other value: a text, a boolean, a decimal, a number out of range.
    """
    given = {name: value for name, value in values.items() if value is not None}
    for name, value in given.items():
        if type(value) is not int or not 1 <= value <= MAX_ID:
            raise ValidationError(f"Identifiant invalide : {name}.")
    return given


def _has(keys):
    """A check of an answer: whether it is an object with ``keys``."""
    return lambda answer: isinstance(answer, dict) and keys <= answer.keys()


def _is_answer(answer):
    """Whether ``answer`` can be shown: each key, names of columns, and rows of as many values."""
    if not _has(ANSWER_KEYS)(answer):
        return False
    columns, rows = answer["columns"], answer["rows"]
    if not isinstance(columns, list) or not all(isinstance(name, str) for name in columns):
        return False
    return isinstance(rows, list) and all(isinstance(row, list) and len(row) == len(columns) for row in rows)


def _is_records(answer):
    """Whether ``answer`` is one of ``/v1/records``: each key, and records with theirs."""
    if not _has(RECORDS_KEYS)(answer) or not isinstance(answer["fiches"], list):
        return False
    return all(
        _has(RECORD_KEYS)(record)
        and isinstance(record["champs"], list)
        and isinstance(record["lignes"], list)
        for record in answer["fiches"]
    )


def _is_engines(answer):
    """Whether ``answer`` is one of ``/v1/moteurs``: the names of the models, and texts for the reasons."""
    if not _has(ENGINES_KEYS)(answer) or not isinstance(answer["modeles_installes"], list):
        return False
    if not all(
        _has({"nom"})(model) and isinstance(model["nom"], str) for model in answer["modeles_installes"]
    ):
        return False
    return all(answer[name] is None or isinstance(answer[name], str) for name in ("raison", "refus"))


def _requested(answer):
    """The record that the service recognised in the question, ``{type, reference}``, else ``None``.

    An older service has no such field: its answer is shown as before.
    """
    found = answer.get("fiche_demandee")
    if not _has({"type", "reference"})(found):
        return None
    return {"type": found["type"], "reference": found["reference"]}


def _chart(answer):
    """The chart suggested by the service, in data for Chart.js, or ``None`` (decision 7, CP-03).

    The rule stays the one of the service: here the column ``x`` becomes the labels and each column of ``y`` a
    dataset of numbers, ``None`` where the value is no number, named by the header of its column (plan ERG-01,
    decision 2). A column that is missing, or whose name is written twice in the result, gives no chart.
    """
    suggestion, columns, rows = answer["chart"], answer["columns"], answer["rows"]
    if not isinstance(suggestion, dict):
        return None
    x, series = suggestion.get("x"), suggestion.get("y")
    if suggestion.get("type") not in ("line", "bar") or not isinstance(series, list) or not series:
        return None
    if any(columns.count(name) != 1 for name in (x, *series)):
        return None

    def number(value):
        return value if isinstance(value, int | float) and not isinstance(value, bool) else None

    def values(name):
        index = columns.index(name)
        return [row[index] for row in rows]

    datasets = [{"label": label(name), "data": [number(value) for value in values(name)]} for name in series]
    return {"type": suggestion["type"], "data": {"labels": values(x), "datasets": datasets}}


def _detail(response):
    """The detail of a 404, 422 or 502: the text of the service, or the messages of its fields, or ``None``.

    Only the messages are kept, never the values they come with.
    """
    body = response.json()
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, list):
        detail = " ; ".join(
            str(error["msg"]) for error in detail if isinstance(error, dict) and "msg" in error
        )
    return detail if isinstance(detail, str) and detail else None


def _failure(response):
    """The message of a response that is not a success (decision 6); it never quotes another body."""
    status = response.status_code
    if status == 401:
        return REFUSED_TOKEN
    if status == 503:
        delay = response.headers.get("Retry-After", "")
        if not delay.isdecimal():
            return UNAVAILABLE
        return BUSY % delay if int(delay) <= LONG_DELAY else LIMITED % -(-int(delay) // 60)
    if status in (404, 422, 502):  # 502: why Odoo gave no record, in the words of the service
        try:
            return _detail(response) or OTHER % status
        except ValueError:  # its body is not JSON
            pass
    return OTHER % status


class MizanCopilotClient(models.AbstractModel):
    """The calls of the panel to the service, each reserved to the buyers (ODO-07).

    Each method gives ``{"data": ...}``, what the service answered, or ``{"error": message}``, a short message
    to show (PERF-03). What a user cannot ask raises instead, before any request: ``AccessError`` without the
    group or for a company that is not theirs, ``ValidationError`` for an identifier of another type.
    """

    _name = "mizan.copilot.client"
    _description = "Client du service du copilote Mizan"

    @api.model
    def health(self):
        """The state of the service: engine, model and mode; without the token, 5 seconds at most.

        ``choice`` is what answers a question of Odoo, in the words of the settings (plan CP-02/ODO-08,
        decision 9): ``engine`` and ``model`` are those of the requests that name none.
        """
        self._check_group()
        answer = self._health()
        if "data" in answer:
            answer["data"]["choice"] = self._chosen()
        return answer

    @api.model
    def context_questions(self, product_id=None, supplier_id=None):
        """The questions pré-remplies of a product and of a vendor (CP-06)."""
        self._check_group()
        params = _identifiers(product_id=product_id, supplier_id=supplier_id)
        return self._call("GET", "/v1/context-questions", _has(QUESTION_KEYS), many=True, params=params)

    @api.model
    def ask(
        self,
        question=None,
        preset_id=None,
        product_id=None,
        supplier_id=None,
        proposal_id=None,
        question_precedente=None,
    ):
        """The answer to a question, or to a question pré-remplie; ``chart`` in data for Chart.js (CP-03), and
        ``labels``, the headers of its columns in French (plan ERG-01, decision 2).

        The text of the question leaves as it is: the service validates it. So does the one of the previous
        question of the panel, with a free question only: the service answers the follow-up in full (plan
        CP-01, decision 12). A service of before this plan refuses it, but the panel then has none to send.

        The engine and the local model of the settings leave with every question: those of a question pré-remplie
        write its answer in natural language, its query being written beforehand.
        """
        self._check_group()
        body = {
            "user_login": self.env.user.login,
            "company_ids": sorted(self.env.companies.ids),  # AccessError for a company that is not theirs
            "context": _identifiers(product_id=product_id, supplier_id=supplier_id, proposal_id=proposal_id),
        }
        if question is not None:
            body["question"] = question
            if question_precedente is not None:
                body["context"]["question_precedente"] = question_precedente
        if preset_id is not None:
            if not isinstance(preset_id, str) or not 1 <= len(preset_id) <= MAX_PRESET_ID:
                raise ValidationError("Question pré-remplie invalide.")
            body["preset_id"] = preset_id
        body["moteur"], body["modele_local"] = self._choice()
        answer = self._call("POST", "/v1/ask", _is_answer, json=body)
        if preset_id is None and "data" in answer and (requested := _requested(answer["data"])):
            return self._records(requested, question, proposal_id)
        if "data" in answer:
            answer["data"]["chart"] = _chart(answer["data"])
            answer["data"]["labels"] = [label(column) for column in answer["data"]["columns"]]
        return answer

    @api.model
    def explain_choices(self):
        """The forecasting models and the agents that can be explained, read in Odoo without the service."""
        self._check_group()
        return {"data": self.env["mizan.copilot.explainer"]._choices()}

    @api.model
    def explain(self, question, kind, key):
        """The explanation of a model in natural language, written by the service from what Odoo stored of it.

        The facts are read with the rights of the user; with the engine by API, they leave the company, as the
        settings say.
        """
        self._check_group()
        found = self.env["mizan.copilot.explainer"]._facts(kind, key)
        engine, local_model = self._choice()
        body = {
            "question": question,
            "sujet": found["subject"],
            "faits": found["facts"],
            "user_login": self.env.user.login,
            "company_ids": sorted(self.env.companies.ids),
            "moteur": engine,
            "modele_local": local_model,
        }
        answer = self._call("POST", "/v1/explain", _has(EXPLAIN_KEYS), json=body)
        if "data" in answer:
            answer["data"] |= {"sujet": found["subject"], "chart": found["chart"]}
        return answer

    @api.model
    def feedback(self, answer_id, verdict, corrected_sql=None, comment=None):
        """Report an answer (HITL-02); the service analyses the corrected query and writes the report."""
        self._check_group()
        body = {
            "answer_id": answer_id,
            "user_login": self.env.user.login,
            "verdict": verdict,
            "corrected_sql": corrected_sql or None,
            "comment": comment or None,
        }
        return self._call("POST", "/v1/feedback", _has(FEEDBACK_KEYS), json=body)

    def _health(self):
        """``/health`` of the service, as it gives it."""
        return self._call("GET", "/health", _has(HEALTH_KEYS), with_token=False, timeout=HEALTH_TIMEOUT)

    def _choice(self):
        """The engine and the local model of the settings (plan CP-02/ODO-08, decisions 2 and 3)."""
        parameters = self.env["ir.config_parameter"].sudo()
        return (
            parameters.get_str("mizan_copilot.engine") or DEFAULT_ENGINE,
            parameters.get_str("mizan_copilot.local_model") or REFERENCE_MODEL,
        )

    def _chosen(self):
        """``_choice`` in the words of the settings: the label of the engine, the model that answers, and
        whether the question leaves the company."""
        engine, model = self._choice()
        api_engine = engine == API_ENGINE
        return {
            "label": dict(ENGINES).get(engine, engine),
            "model": API_MODEL if api_engine else model,
            "api": api_engine,
        }

    def _engines(self):
        """What the service can serve, and ``refus``, why it would refuse the choice of the settings, or
        ``None`` (plan CP-02/ODO-08, decisions 6 and 10); for the settings only, which check the group."""
        engine, model = self._choice()
        params = {"moteur": engine, "modele_local": model}
        return self._call("GET", "/v1/moteurs", _is_engines, timeout=ENGINES_TIMEOUT, params=params)

    def _records(self, requested, question, proposal_id):
        """The record ``requested``, read by the service in the name of the user (plan CP-08, decision 5).

        The current company comes first, as in Odoo: the cost of an item is the one of this company.
        """
        body = requested | {
            "question": question,
            "user_login": self.env.user.login,
            "company_ids": self.env.companies.ids,  # checked, as in ``ask``
            "lang": self.env.user.lang or "en_US",
            "proposal_id": proposal_id,
        }
        with self._reading_key() as key:
            return self._call("POST", "/v1/records", _is_records, key=key, timeout=RECORDS_TIMEOUT, json=body)

    @contextlib.contextmanager
    def _reading_key(self):
        """A key of the user for one record, deleted at the end whatever happens (plan CP-08, decision 3).

        JSON-2 comes by another connection: the key is written by a cursor of its own, committed at once. So
        is its deletion, which an error of the caller cannot undo. Odoo keeps the hash of a key only, so its
        name, unique, finds it again. A deletion that fails leaves a key able to read the models of the
        records for two minutes at most; the log says so, and the answer is given all the same.

        Yields:
            The key, for the header of one request.
        """
        name = f"Mizan, consultation {uuid.uuid4().hex}"
        with self.env.registry.cursor() as cursor:
            keys = self.with_env(self.env(cr=cursor)).env["res.users.apikeys"]
            key = keys._generate(READING_SCOPE, name, Datetime.now() + KEY_LIFE)
        try:
            yield key
        finally:
            try:
                with self.env.registry.cursor() as cursor:
                    keys = self.with_env(self.env(cr=cursor)).env["res.users.apikeys"]
                    keys.search([("name", "=", name)])._remove()
            except Exception as error:  # never instead of the answer, nor of the error of the caller
                _logger.warning(
                    "copilote : clé de lecture non supprimée (%s), elle expire en %s s",
                    type(error).__name__,
                    int(KEY_LIFE.total_seconds()),
                )

    def _check_group(self):
        """Refuse a user without « Acheteur Mizan » (decision 8)."""
        if not self.env.user.has_group(BUYER_GROUP):
            raise AccessError("Le copilote demande le groupe « Acheteur Mizan ».")

    def _settings(self):
        """The URL, the token and the timeout of the settings (decision 5)."""
        parameters = self.env["ir.config_parameter"].sudo()
        url = parameters.get_str("mizan_copilot.service_url").strip().rstrip("/")
        token = parameters.get_str("mizan_copilot.token").strip()
        timeout = parameters.get_int("mizan_copilot.timeout", DEFAULT_TIMEOUT)
        return url, token, timeout if timeout >= 1 else DEFAULT_TIMEOUT

    def _call(
        self, method, route, readable, *, many=False, with_token=True, key=None, timeout=None, **options
    ):
        """Send one request and read its answer.

        Args:
            method: The HTTP method.
            route: The route of the service, the only part of the URL that is logged.
            readable: Whether an answer, or an item of it, can be read.
            many: Whether the answer is a list.
            with_token: Whether the token is sent.
            key: The reading key of a record, sent in its header.
            timeout: The timeout in seconds; the one of the settings by default.
            **options: ``json`` or ``params``, as ``requests`` takes them.

        Returns:
            ``{"data": answer}`` or ``{"error": message}``. Neither the message nor the log holds the token,
            the key, the body of the answer, or the text of an exception, which may quote any of them.
        """
        url, token, default_timeout = self._settings()
        if not url or not token:
            return {"error": NOT_CONFIGURED}
        timeout = timeout or default_timeout
        headers = {"Authorization": f"Bearer {token}"} if with_token else {}
        if key is not None:
            headers[KEY_HEADER] = key
        try:
            response = requests.request(
                method, url + route, headers=headers, timeout=timeout, allow_redirects=False, **options
            )
        except requests.Timeout:
            _logger.warning("copilote : %s %s, aucune réponse en %s s", method, route, timeout)
            return {"error": TIMED_OUT % timeout}
        except (requests.RequestException, ValueError) as error:  # ValueError: an unwritable header
            _logger.warning("copilote : %s %s, injoignable (%s)", method, route, type(error).__name__)
            return {"error": UNREACHABLE}
        status = response.status_code
        if status not in (200, 201):
            _logger.warning("copilote : %s %s, statut %s", method, route, status)
            return {"error": _failure(response)}
        try:
            data = response.json()
        except ValueError:
            data = None
        items = data if many else [data]
        if not isinstance(items, list) or not all(map(readable, items)):
            _logger.warning("copilote : %s %s, statut %s, corps illisible", method, route, status)
            return {"error": OTHER % status}
        _logger.info("copilote : %s %s, statut %s", method, route, status)
        return {"data": data}
