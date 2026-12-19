"""The client of JSON-2, the external API of Odoo 20, in the name of a user (plan CP-08, decision 10).

``POST /json/2/<model>/<method>`` with the key of the user, made by Odoo for one record and able to read only
(``addons/mizan_copilot/models/res_users_apikeys.py``): Odoo applies the rights of this user. The model of
this client is ``rl_service/mizan_rl/service/odoo.py``; each service has its own image and its own package.

A refusal of Odoo, ``OdooForbidden`` or ``OdooUnknownModel``, is an answer for the buyer. Any other error is a
failure, whose class the registry keeps. No message quotes the key, the address nor a body of Odoo. A
redirection is never followed, and no proxy is used: the key would go with them. Standard library only.
"""

import http.client
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

TIMEOUT = 10.0  # seconds per call
TOTAL = 45.0  # seconds for all the calls of a record: the add-on waits 60 s, then deletes the key
JSON_TYPE = "application/json"

Transport = Callable[[str, dict[str, str], bytes, float], tuple[int, str, bytes]]


class OdooError(Exception):
    """Odoo gave no answer that can be read; the message, in French, is for the buyer."""


class OdooForbidden(OdooError):
    """The user has no right to read this model, one of these fields, or these companies (403)."""


class OdooUnknownModel(OdooError):
    """The base has no such model: its module is not installed (404, in JSON)."""


class OdooKeyRefused(OdooError):
    """The key is unknown, expired or not of this base (401)."""


class OdooUnknownDatabase(OdooError):
    """No base of this name, or no Odoo with JSON-2, at this address (404, in HTML)."""


class OdooTimeout(OdooError):
    """No answer within the time given."""


class OdooUnreachable(OdooError):
    """No connection: Odoo is stopped, or its address is wrong."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Follow no redirection: urllib would send the headers, the key among them, to the new address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # the 3xx then comes back as an HTTPError


# An empty ``ProxyHandler``: by default urllib follows ``HTTP_PROXY``, which would see the key in clear.
_OPENER = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))


def urllib_transport(
    url: str, headers: dict[str, str], body: bytes, timeout: float
) -> tuple[int, str, bytes]:
    """POST ``body`` to ``url``: the status, the type of content and the body of the answer.

    The body of an error is not read, and a redirection is not followed: its status is returned.
    """
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return response.status, response.headers.get("Content-Type", ""), response.read()
    except urllib.error.HTTPError as error:
        error.close()
        return error.code, error.headers.get("Content-Type", ""), b""


class OdooClient:
    """The calls of one request, with one key, one context and one time limit, ``TOTAL``.

    Args:
        url: The address of Odoo, ``http://127.0.0.1:8069`` on the station.
        database: The base, sent in ``X-Odoo-Database``: a key of another base is refused.
        key: The key of the user; never shown by ``repr`` nor in an error.
        context: The context of every call: ``allowed_company_ids`` and ``lang``.
        transport: ``transport(url, headers, body, timeout) -> (status, type, body)``; ``urllib`` by default.
    """

    def __init__(
        self,
        url: str,
        database: str,
        key: str,
        *,
        context: dict[str, Any],
        transport: Transport = urllib_transport,
    ) -> None:
        self.url, self.database, self.context = url.rstrip("/"), database, context
        self._key, self._transport = key, transport
        self._end = time.monotonic() + TOTAL

    def __repr__(self) -> str:
        return f"OdooClient({self.url!r}, {self.database!r})"

    def call(self, model: str, method: str, **params: Any) -> Any:
        """``POST /json/2/<model>/<method>`` with the named parameters; the decoded answer.

        Raises:
            OdooForbidden: if the rights of the user refuse it.
            OdooUnknownModel: if the base has no such model.
            OdooError: for any failure, by one of its other classes when its cause is known.
        """
        headers = {
            "Authorization": f"bearer {self._key}",
            "X-Odoo-Database": self.database,
            "Content-Type": f"{JSON_TYPE}; charset=utf-8",
            "User-Agent": "mizan-copilot-service",
        }
        body = json.dumps({**params, "context": self.context}).encode("utf-8")
        timeout = min(TIMEOUT, self._end - time.monotonic())
        if timeout <= 0:
            raise OdooTimeout(f"Odoo est trop lent : la fiche n'a pas été lue en {TOTAL:g} s.")
        try:
            status, kind, answer = self._transport(
                f"{self.url}/json/2/{model}/{method}", headers, body, timeout
            )
        except (OSError, ValueError, http.client.HTTPException) as error:
            # urllib wraps the timeout of a connection, not that of an answer
            if isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError):
                raise OdooTimeout(f"Odoo n'a pas répondu en {timeout:.0f} s.") from None
            raise OdooUnreachable("Odoo injoignable depuis le copilote.") from None
        if status == 200:
            try:
                return json.loads(answer)
            except ValueError:
                raise OdooError("Réponse d'Odoo illisible.") from None
        raise _error(status, kind)


def _error(status: int, kind: str) -> OdooError:
    """The error of a ``status`` other than 200; ``kind``, the type of content, tells two 404 apart."""
    if status == 401:
        return OdooKeyRefused("Clé de lecture refusée par Odoo : le copilote lit-il la même base ?")
    if status == 403:
        return OdooForbidden("Lecture refusée par les droits d'Odoo.")
    if status == 404 and kind.startswith(JSON_TYPE):
        return OdooUnknownModel("Modèle absent de cette base d'Odoo.")
    if status == 404:
        return OdooUnknownDatabase("Base d'Odoo introuvable à l'adresse réglée pour le copilote.")
    return OdooError(f"Odoo a répondu une erreur (code {status}).")
