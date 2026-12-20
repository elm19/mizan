"""The engines of the copilot in the words of the Settings (plan CP-02/ODO-08, decisions 2 and 3).

The service decides what it serves: Odoo only names an engine and a local model, and the service refuses what
it does not allow. The names, the labels and the two models are those of the service: its tests load this file
by its path and compare them (``copilot_service/tests/test_service_offer.py``). No import of Odoo, therefore.
"""

ENGINES = [
    (
        "fonctions-qwen7b-propositions",
        "Local, recommandé : le modèle choisit une requête écrite à l'avance",
    ),
    ("fonctions-qwen7b", "Local : la même chose, sans les requêtes sur les propositions"),
    ("copilote-local", "Local : le modèle écrit lui-même la requête SQL"),
    ("hybride", "Local : requête écrite à l'avance d'abord, puis requête écrite par le modèle"),
    (
        "copilote-api",
        "Modèle externe par API (Groq) : les questions, la description des vues et les résultats quittent l'entreprise",
    ),
]
DEFAULT_ENGINE = "fonctions-qwen7b-propositions"
API_ENGINE = "copilote-api"  # the only one that sends out of the company
REFERENCE_MODEL = "qwen2.5-coder:7b-instruct-q4_K_M"  # the local model that the study QR2 evaluated
API_MODEL = "openai/gpt-oss-120b"  # the model of copilote-api, fixed by the service
