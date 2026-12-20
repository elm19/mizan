"""What a question may name: the engines and the models of Ollama (plan CP-02/ODO-08, decisions 5 and 6).

The administrator of Odoo chooses an engine and a local model in the Settings; Odoo sends both with each
question. ``Offer.refusal`` says why the service would refuse such a choice, before the turn and without a
call to a model: ``POST /v1/ask`` answers 422 with it, and ``GET /v1/moteurs`` gives it to the Settings, so
that both say the same. An engine by API needs the mode ``api`` of the server: Odoo chooses among what the
server allows and never widens it (SEC-06).

A local model stays local: Ollama also serves models of its own cloud, which would take the questions out of
the company without the mode ``api``. Their names are refused, and they are not listed (SEC-06).

Ollama is asked two things only, what is installed (``/api/tags``) and what a model can do (``/api/show``),
five seconds at most each. Out of reach, it refuses nothing: a question then fails in its engine, as before
this plan, with its 503 and its line in the registry.
"""

import logging
import re
from collections.abc import Collection
from dataclasses import dataclass

from mizan_text2sql import llm, systems
from mizan_text2sql.service import engines

logger = logging.getLogger(__name__)

OLLAMA_TIMEOUT = 5.0  # seconds
MODEL_NAME = re.compile(r"[A-Za-z0-9._:/-]{1,100}")
CLOUD_NAME = re.compile(r":([^/:]*-)?cloud$", re.IGNORECASE)  # Ollama runs it in its cloud

# The engines in plain words, as the Settings of Odoo write them: a test compares these to
# ``addons/mizan_copilot/models/engines.py``.
LABELS = {
    "fonctions-qwen7b-propositions": (
        "Local, recommandé : le modèle choisit une requête écrite à l'avance"  # B and the proposals
    ),
    "fonctions-qwen7b": "Local : la même chose, sans les requêtes sur les propositions",  # B
    "copilote-local": "Local : le modèle écrit lui-même la requête SQL",  # C-local
    "copilote-api": (
        "Modèle externe par API (Groq) : les questions, la description des vues et les résultats quittent l'entreprise"
    ),
    "hybride": "Local : requête écrite à l'avance d'abord, puis requête écrite par le modèle",  # D
}

# The refusals, which the panel of Odoo shows as they are.
UNKNOWN_ENGINE = f"Moteur inconnu ; connus : {', '.join(engines.ENGINES)}."
API_OFF = "Le moteur par API n'est pas activé sur le serveur du copilote."
MALFORMED = "Nom de modèle local mal formé."
IN_THE_CLOUD = "Ce modèle s'exécute chez Ollama, hors de l'entreprise : choisir un modèle installé ici."
ABSENT = "Modèle local absent d'Ollama : {}."
NO_CHAT = "Ce modèle ne sait pas répondre à une question : en choisir un autre."
NO_FUNCTION_CALL = f"Ce modèle ne sait pas appeler de fonction : choisir « {LABELS['copilote-local']} »."
OLLAMA_OUT = "Ollama est injoignable : ses modèles ne peuvent pas être listés."

_UNREADABLE = (llm.LlmError, ValueError, KeyError, TypeError, AttributeError)  # out of reach, or not Ollama


class InvalidChoice(ValueError):
    """An engine or a local model that the service refuses; its message is for the user."""


@dataclass(frozen=True)
class Installed:
    """The models installed in Ollama, when it can be read.

    Attributes:
        models: Their names, each with what it can do (``completion``, ``tools``…); None when Ollama does
            not tell.
        reachable: False if Ollama could not be read: what it holds is then unknown.
    """

    models: dict[str, frozenset[str] | None]
    reachable: bool = True


class Offer:
    """The engines and the local models a question may name.

    Args:
        mode: The mode of the server: only ``api`` allows an engine by API.
        ollama: A client of Ollama of ``OLLAMA_TIMEOUT`` seconds.
    """

    def __init__(self, mode: str, ollama: llm.Client) -> None:
        self.mode = mode
        self.ollama = ollama

    def unavailable(self, engine: str) -> str | None:
        """Why the server does not allow ``engine``, whatever the local model; else None."""
        return API_OFF if engine in engines.API_ENGINES and self.mode != "api" else None

    def installed(self, describe: Collection[str] | None = None) -> Installed:
        """The models of Ollama.

        Args:
            describe: The only models whose abilities are asked; all of them by default. The first outage or
                timeout leaves those that remain unknown: Odoo does not wait five seconds for each. A model
                that Ollama cannot describe leaves only its own unknown.
        """
        try:
            names = self.ollama.installed()
        except _UNREADABLE as error:
            logger.warning("modèles d'Ollama non lus : %s", type(error).__name__)
            return Installed({}, reachable=False)
        found: dict[str, frozenset[str] | None] = dict.fromkeys(names)
        for name in names:
            if describe is not None and name not in describe:
                continue
            try:
                found[name] = self.ollama.capabilities(name)
            except _UNREADABLE as error:
                logger.warning("capacités d'un modèle d'Ollama non lues : %s", type(error).__name__)
                if isinstance(error, llm.LlmUnavailable | llm.LlmTimeout):
                    break
        return Installed(found)

    def refusal(self, engine: str, model: str, installed: Installed | None = None) -> str | None:
        """Why the service refuses ``engine`` with the local ``model``; None if it serves them.

        The local model is without effect on an engine by API, but on the rewriting of a follow-up question:
        only its name is checked then. A name that is malformed, or of the cloud of Ollama, never reaches it.

        Args:
            engine: The engine asked.
            model: The local model asked.
            installed: What :meth:`installed` gave; by default, Ollama is asked about ``model`` only.
        """
        if engine not in engines.ENGINES:
            return UNKNOWN_ENGINE
        if MODEL_NAME.fullmatch(model) is None:
            return MALFORMED
        if CLOUD_NAME.search(model):
            return IN_THE_CLOUD
        if engine in engines.API_ENGINES:
            return self.unavailable(engine)
        if installed is None:
            installed = self.installed([model])
        if not installed.reachable:
            return None
        if model not in installed.models:
            return ABSENT.format(model)
        abilities = installed.models[model]
        if abilities is None:  # Ollama does not tell: nothing is required
            return None
        if "completion" not in abilities:
            return NO_CHAT
        return NO_FUNCTION_CALL if engine in engines.FUNCTION_ENGINES and "tools" not in abilities else None

    def check(self, engine: str | None, model: str | None, default: str) -> tuple[str, str]:
        """The engine and the local model of a question; by default, ``default`` and the reference model.

        Raises:
            InvalidChoice: if the service refuses them, with the reason.
        """
        engine = default if engine is None else engine
        model = systems.REFERENCE_MODEL if model is None else model
        refused = self.refusal(engine, model)
        if refused is not None:
            raise InvalidChoice(refused)
        return engine, model
