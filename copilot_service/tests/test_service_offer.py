"""The engine and the local model chosen by Odoo, question by question (plan CP-02/ODO-08, T1 to T7).

Without a base and without a model: the service is built by ``build_service``, as at its start, on a fake
Ollama that notes every call, a fake sandbox and a fake registry. The engines are the real ones: what the
tests read on them (model, N, τ, temperature, examples) is what a question gets.
"""

import dataclasses
import importlib.util
import json
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mizan_text2sql import catalog, hybrid, llm, rewriting, sandbox, systems
from mizan_text2sql.service import app as service_app
from mizan_text2sql.service import engines, offer
from mizan_text2sql.service.settings import Settings

TOKEN = "jeton-de-test-5d1e8b20aa"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
DSN = "host=127.0.0.1 port=5433 dbname=mizan20 user=mizan_copilot password=pw-de-test"
QUESTION = "Quel est le stock en main de la chaise de bureau FURN_7777 ?"
ASK = {"question": QUESTION, "user_login": "acheteur", "company_ids": [1]}
REFERENCE = systems.REFERENCE_MODEL
OTHER = "autre-modele:7b"  # installed, calls functions, not evaluated
PLAIN = "sans-outils:3b"  # installed, calls no function
UNKNOWN = "muet:1b"  # installed, Ollama does not tell what it can do
EMBEDDING = "plongements:latest"  # installed, cannot chat
INSTALLED = {
    REFERENCE: ["completion", "tools"],
    OTHER: ["completion", "tools"],
    PLAIN: ["completion"],
    UNKNOWN: None,
    EMBEDDING: ["embedding"],
}
SQL = "select stock_en_main from v_stock_niveau"


class Ollama(llm.Client):
    """A fake Ollama: ``models`` installed with their capabilities, or ``error``; it notes every call."""

    models = INSTALLED
    error: Exception | None = None
    calls: list[tuple[str, str | None]] = []

    def _get(self, path):
        self.calls.append((path, None))
        assert path == "/api/tags" and self.timeout <= 5
        if self.error is not None:
            raise self.error
        return {"models": [{"name": name} for name in self.models]}

    def _post(self, path, payload):
        self.calls.append((path, payload["model"]))
        if self.error is not None:
            raise self.error
        if path == "/api/show":
            capabilities = self.models[payload["model"]]
            return {} if capabilities is None else {"capabilities": capabilities}
        assert path == "/api/chat"
        if "tools" in payload:
            message = {"tool_calls": [{"function": {"name": catalog.NO_FUNCTION, "arguments": {}}}]}
        elif payload["messages"][0]["content"].startswith("Tu réécris"):
            message = {"content": "Quel est le stock en main de la lampe FURN_8888 ?"}
        else:
            message = {"content": f"```sql\n{SQL}\n```"}
        return {"message": message, "model": payload["model"], "prompt_eval_count": 900, "eval_count": 9}


class Registry:
    """A fake registry: it keeps each line."""

    def __init__(self) -> None:
        self.entries: list = []

    def migrate(self) -> list:
        return []

    def log_query(self, entry) -> None:
        self.entries.append(entry)


def run(sql, companies):
    """A fake sandbox: an empty lexicon, one row for any other query."""
    if sql in catalog.LEXICON_QUERIES.values():
        return sandbox.Result(["article_id", "reference", "article"], [], sql, 0.0, False)
    return sandbox.Result(["valeur"], [(1,)], sql, 0.0, False)


@pytest.fixture
def ollama(monkeypatch):
    """The service talks to a fake Ollama and to a fake registry, without the reviewed corrections of the
    repository; the fake Ollama, to read its calls.
    """
    fake = type("Fake", (Ollama,), {"calls": []})
    monkeypatch.setattr(llm, "Client", fake)
    monkeypatch.setattr(service_app.registry, "Registry", lambda dsn: Registry())
    monkeypatch.setattr(service_app.engines, "Sandbox", lambda dsn: run)
    monkeypatch.setattr(service_app.corrections, "load_corrections", lambda: [])
    return fake


def build(**settings) -> service_app.Service:
    return service_app.build_service(Settings(token=TOKEN, dsn=DSN, registry_dsn="dbname=r", **settings))


def client(built: service_app.Service) -> TestClient:
    return TestClient(service_app.create_app(lambda: built))


def ask(built: service_app.Service, **change):
    with client(built) as api:
        return api.post("/v1/ask", json=ASK | change, headers=AUTH)


def chats(ollama) -> list[str]:
    """The models asked to write something."""
    return [model for path, model in ollama.calls if path == "/api/chat"]


def copilots(engine: engines.Engine) -> list:
    """The copilots of ``engine``: one, or B and C for D."""
    if isinstance(engine.system, hybrid.Hybrid):
        return [engine.system.first, engine.system.second]
    return [engine.system]


def measured(engine: engines.Engine) -> list[dict]:
    """What QR2 set on each copilot of ``engine``: all but the local model, which a question may name."""
    return [
        {
            "kind": type(copilot.pipeline),
            "n": copilot.n,
            "temperature": copilot.temperature,
            "tau": copilot.tau,
            "provider": copilot.provider,
            "num_predict": copilot.pipeline.num_predict,
            "tools": getattr(copilot.pipeline, "tools", None),
            "examples": getattr(copilot.pipeline, "examples", None),
            "template": getattr(copilot.pipeline, "template", None),
        }
        for copilot in copilots(engine)
    ]


# --- T1: a request of before ---------------------------------------------------------------


def test_a_question_that_names_nothing_is_served_as_before(ollama):
    """The same engine, model and settings, and not a call more to Ollama than its five draws."""
    built = build()
    body = ask(built).json()
    assert (body["engine"], body["model"]) == (engines.DEFAULT_ENGINE, REFERENCE)
    assert ollama.calls == [("/api/chat", REFERENCE)] * 5
    before = engines.build_engine(engines.DEFAULT_ENGINE, run=run, local_client=llm.Client())
    assert measured(built.engine) == measured(before)
    assert built.engine.model == before.model == before.system.pipeline.model == REFERENCE
    assert [built.engine.system.n, built.engine.system.tau, built.engine.system.temperature] == [5, 0.6, 0.7]


def test_a_question_that_names_the_default_gets_the_same_engine(ollama):
    built = build()
    assert built.choose(None, None)[0] is built.engine
    assert built.choose(engines.DEFAULT_ENGINE, REFERENCE)[0] is built.engine
    assert built.choose(None, REFERENCE)[0] is built.choose(engines.DEFAULT_ENGINE, None)[0] is built.engine


def test_a_server_set_on_another_engine_serves_it_to_the_questions_that_name_none(ollama):
    """Decision 12: MIZAN_COPILOT_ENGINE is the engine of the requests that name none."""
    built = build(engine="copilote-local")
    assert ask(built).json()["engine"] == "copilote-local"
    assert ask(built, moteur=engines.DEFAULT_ENGINE).json()["engine"] == engines.DEFAULT_ENGINE


# --- T2: the five engines --------------------------------------------------------------------


@pytest.mark.parametrize("name", engines.ENGINES)
def test_each_engine_is_asked_by_its_name_and_built_with_the_settings_of_qr2(ollama, name):
    built = build(mode="api")
    api = llm.ApiClient(llm.GROQ, mode="api")
    expected = engines.build_engine(name, run=run, local_client=llm.Client(), api_client=api)
    for model in (REFERENCE, OTHER):  # another local model keeps the settings of the reference
        chosen = built.choose(name, model)[0]
        assert (chosen.name, measured(chosen)) == (name, measured(expected))
        asked = llm.GROQ.model if name == "copilote-api" else model
        assert chosen.model == asked
        assert {copilot.pipeline.model for copilot in copilots(chosen)} == {asked}


def test_the_reviewed_corrections_join_the_examples_of_an_engine_asked_by_name(ollama, monkeypatch):
    """Plan HITL-04, decision 6: as for the engine of the start."""
    given = [*systems.dev_examples(), systems.dev_examples()[0]]
    monkeypatch.setattr(service_app.corrections, "with_examples", lambda examples, reviewed: given)
    assert build().choose("copilote-local", OTHER)[0].system.pipeline.examples == given


# --- T3: the refusals ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "told", "paths"),
    [
        ({"moteur": "copilote-qwen7b"}, "Moteur inconnu", []),
        ({"moteur": ""}, "Moteur inconnu", []),
        ({"moteur": "copilote-api"}, offer.API_OFF, []),
        ({"moteur": "copilote-api", "modele_local": REFERENCE}, offer.API_OFF, []),
        *[
            ({"modele_local": name}, offer.MALFORMED, [])
            for name in ("", " ", "un modele", "a" * 101, "modele\n", "modèle:7b", "m;rm", "$(m)")
        ],
        *[
            ({"moteur": "copilote-local", "modele_local": name}, offer.IN_THE_CLOUD, [])
            for name in ("gemma4:cloud", "gpt-oss:120b-cloud", "hf.co/a/b:Q4-CLOUD")
        ],
        ({"modele_local": "absent:7b"}, "Modèle local absent d'Ollama : absent:7b.", ["/api/tags"]),
        *[
            ({"moteur": name, "modele_local": EMBEDDING}, offer.NO_CHAT, ["/api/tags", "/api/show"])
            for name in ("fonctions-qwen7b-propositions", "copilote-local", "hybride")
        ],
        *[
            ({"moteur": name, "modele_local": PLAIN}, offer.NO_FUNCTION_CALL, ["/api/tags", "/api/show"])
            for name in ("fonctions-qwen7b-propositions", "fonctions-qwen7b", "hybride")
        ],
    ],
)
def test_a_choice_that_cannot_be_served_is_refused_without_the_model(ollama, change, told, paths):
    built = build()
    response = ask(built, **change)
    assert response.status_code == 422
    assert response.json()["detail"].startswith(told)
    assert [path for path, _ in ollama.calls] == paths
    assert built.registry.entries == []  # a request that is not valid: no line, as for the others


def test_the_messages_are_those_of_the_plan():
    """The panel shows them as they are."""
    assert offer.API_OFF == "Le moteur par API n'est pas activé sur le serveur du copilote."
    assert offer.NO_FUNCTION_CALL == (
        "Ce modèle ne sait pas appeler de fonction : choisir « Local : le modèle écrit lui-même la requête "
        "SQL »."
    )


def test_a_model_of_the_cloud_of_ollama_is_never_a_local_one(ollama, monkeypatch):
    """SEC-06: it would take the questions out of the company, the rewriting of copilote-api included."""
    built = build(mode="api")
    assert (
        ask(built, moteur="copilote-api", modele_local="gemma4:cloud").json()["detail"] == offer.IN_THE_CLOUD
    )
    remote = {"name": "copie:7b", "remote_model": "gemma4", "remote_host": "https://ollama.com:443"}
    listed = {"models": [{"name": OTHER}, remote]}  # copied under a plain name, Ollama still tells its server
    monkeypatch.setattr(ollama, "_get", lambda self, path: listed)
    assert [model["nom"] for model in moteurs(built).json()["modeles_installes"]] == [OTHER]
    refused = ask(built, moteur="copilote-local", modele_local="copie:7b")
    assert refused.json()["detail"] == offer.ABSENT.format("copie:7b")
    assert chats(ollama) == []
    assert (
        ask(built, moteur="copilote-local", modele_local=OTHER).status_code == 200
    )  # « cloud » ends no name


def test_no_client_of_an_api_exists_in_local_mode(ollama, monkeypatch):
    made = []

    class ApiClient(llm.ApiClient):
        def __init__(self, *args, **kwargs):
            made.append(args)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(llm, "ApiClient", ApiClient)
    assert ask(build(), moteur="copilote-api").status_code == 422
    assert made == []
    build(mode="api")
    # for the life of the service: one for the SQL, one for each model that writes the sentences
    assert len(made) == 1 + len(service_app.narration.API_WRITERS)


def test_a_refusal_does_not_wait_for_the_turn(ollama):
    built = build(queue_timeout=0.05)
    with built.turn.hold():
        assert ask(built, modele_local="absent:7b").status_code == 422


def test_the_copilot_that_writes_its_query_needs_no_function_call(ollama):
    body = ask(build(), moteur="copilote-local", modele_local=PLAIN).json()
    assert (body["engine"], body["model"], body["abstained"]) == ("copilote-local", PLAIN, False)


def test_a_model_whose_abilities_are_unknown_is_accepted(ollama):
    assert ask(build(), modele_local=UNKNOWN).status_code == 200


def test_ollama_out_of_reach_gives_the_503_of_before_and_its_line(ollama):
    """Nothing can be checked: the engine fails as it did, and the registry keeps the question."""
    built = build()
    ollama.error = llm.LlmUnavailable("Ollama est injoignable")
    response = ask(built, moteur=engines.DEFAULT_ENGINE, modele_local=REFERENCE)
    assert response.status_code == 503 and "Ollama" not in response.text
    assert [entry.error for entry in built.registry.entries] == ["LlmUnavailable"]


def test_the_engine_by_api_does_not_need_ollama(ollama, monkeypatch):
    """Decision 3: the local model is without effect on it."""
    built = build(mode="api")
    ollama.error = llm.LlmUnavailable("Ollama est injoignable")
    assert built.choose("copilote-api", "absent:7b")[0].model == llm.GROQ.model
    assert ollama.calls == []


# --- What passes through no engine (decision 5) ----------------------------------------------------


def test_neither_a_question_pre_remplie_nor_a_reviewed_query_nor_a_record_reads_the_choice(ollama):
    built = build()
    wrong = {"moteur": "copilote-api", "modele_local": "absent:7b"}
    preset = {"question": None, "preset_id": "couverture-stock", "context": {"product_id": 12}}
    assert ask(built, **preset, **wrong).json()["engine"] == "catalogue"
    assert ask(built, question="commande P00012", **wrong).json()["fiche_demandee"]["reference"] == "P00012"
    line = types.SimpleNamespace(question=types.SimpleNamespace(id="n1-501", sql=SQL))
    built.reviewed = {service_app.corrections.question_key(QUESTION): line}
    body = ask(built, **wrong).json()
    assert (body["engine"], body["model"], body["modele_evalue"]) == ("requete-relue", None, None)
    assert ollama.calls == []


# --- T4: nothing else comes from a request ---------------------------------------------------------


@pytest.mark.parametrize("name", ["tau", "n", "temperature", "exemples", "engine", "model", "local_model"])
def test_a_setting_of_an_engine_never_comes_from_a_request(ollama, name):
    assert ask(build(), **{name: 0.5}).status_code == 422
    assert ollama.calls == []


# --- T5: a local model that was not evaluated --------------------------------------------------------


def test_a_model_not_evaluated_is_told_kept_in_the_registry_and_rewrites_the_question(ollama):
    built = build()
    follow_up = {"question": "Et pour la lampe FURN_8888 ?", "context": {"question_precedente": QUESTION}}
    body = ask(built, moteur="copilote-local", modele_local=OTHER, **follow_up).json()
    assert (body["model"], body["modele_evalue"]) == (OTHER, False)
    assert body["question_comprise"] == "Quel est le stock en main de la lampe FURN_8888 ?"
    assert chats(ollama) == [OTHER] * 7  # its rewriting, its five draws, then the sentence
    (line,) = built.registry.entries
    assert (line.engine, line.model) == ("copilote-local", OTHER)


def test_the_reference_model_and_the_one_of_the_api_are_evaluated(ollama):
    assert ask(build(), modele_local=REFERENCE).json()["modele_evalue"] is True
    assert ask(build()).json()["modele_evalue"] is True
    assert engines.evaluated("copilote-api", llm.GROQ.model) is True
    assert engines.evaluated("copilote-local", llm.GROQ.model) is False  # a name of Ollama, not the API
    assert engines.evaluated("catalogue", None) is None


def test_the_rewriting_stays_local_with_the_engine_by_api(ollama):
    built = build(mode="api")
    rewriter = built.choose("copilote-api", OTHER)[1]
    assert isinstance(rewriter, rewriting.Rewriter) and isinstance(rewriter.client, Ollama)
    assert rewriter.model == OTHER and rewriter.client.timeout == rewriting.TIMEOUT
    assert built.rewriter.model == REFERENCE


# --- T6: the engines kept --------------------------------------------------------------------------


def test_the_same_couple_gives_the_same_engine_and_eight_are_kept():
    made = []

    def make(name, model):
        made.append((name, model))
        return object()

    kept = engines.Kept(make)
    first = kept.get("hybride", "m0")
    assert kept.get("hybride", "m0") is first and made == [("hybride", "m0")]
    others = [kept.get("hybride", f"m{index}") for index in range(1, 8)]
    assert kept.get("hybride", "m0") is first and len(kept) == 8 == engines.MAX_KEPT
    kept.get("copilote-local", "m0")  # a ninth couple: the oldest leaves
    assert len(kept) == 8 and kept.get("hybride", "m7") is others[-1]
    assert kept.get("hybride", "m0") is not first and len(made) == 10


# --- T7: GET /v1/moteurs ---------------------------------------------------------------------------


def moteurs(built: service_app.Service, query: str = "", headers=AUTH):
    with client(built) as api:
        return api.get(f"/v1/moteurs{query}", headers=headers)


def test_the_engines_and_the_models_are_listed_without_asking_a_model(ollama):
    body = moteurs(build()).json()
    assert [engine["nom"] for engine in body["moteurs"]] == list(engines.ENGINES)
    assert all(engine["libelle"] for engine in body["moteurs"])
    by_name = {engine.pop("nom"): engine for engine in body["moteurs"]}
    api = by_name.pop("copilote-api")
    assert (api["api"], api["disponible"], api["raison"]) == (True, False, offer.API_OFF)
    assert all(
        (engine["api"], engine["disponible"], engine["raison"]) == (False, True, None)
        for engine in by_name.values()
    )
    assert (body["mode"], body["moteur_par_defaut"], body["modele_de_reference"]) == (
        "local",
        engines.DEFAULT_ENGINE,
        REFERENCE,
    )
    assert body["modeles_installes"] == [
        {"nom": REFERENCE, "outils": True},
        {"nom": OTHER, "outils": True},
        {"nom": PLAIN, "outils": False},
        {"nom": UNKNOWN, "outils": None},
        {"nom": EMBEDDING, "outils": False},
    ]
    assert (body["raison"], body["refus"]) == (None, None)
    assert chats(ollama) == []


def test_the_engine_by_api_is_available_in_api_mode(ollama):
    body = moteurs(build(mode="api", engine="hybride")).json()
    found = next(engine for engine in body["moteurs"] if engine["nom"] == "copilote-api")
    assert (found["disponible"], found["raison"]) == (True, None)
    assert (body["mode"], body["moteur_par_defaut"]) == ("api", "hybride")


@pytest.mark.parametrize("error", [llm.LlmUnavailable("x"), llm.LlmTimeout("x"), ValueError("pas du JSON")])
def test_ollama_out_of_reach_gives_an_empty_list_and_the_reason(ollama, error):
    built = build()
    ollama.error = error
    response = moteurs(built, f"?moteur=copilote-local&modele_local={OTHER}")
    assert response.status_code == 200
    body = response.json()
    assert (body["modeles_installes"], body["raison"], body["refus"]) == ([], offer.OLLAMA_OUT, None)
    assert len(body["moteurs"]) == 5
    assert ollama.calls == [("/api/tags", None)]  # asked once: Odoo does not wait twice


def test_a_model_that_ollama_does_not_describe_in_time_has_unknown_abilities(ollama, monkeypatch):
    """The first timeout ends the questions: five seconds are not spent on each model."""
    shown = []

    def slow(self, model):
        shown.append(model)
        raise llm.LlmTimeout("5 s")

    monkeypatch.setattr(ollama, "capabilities", slow)
    body = moteurs(build()).json()
    assert [model["outils"] for model in body["modeles_installes"]] == [None] * len(INSTALLED)
    assert shown == [REFERENCE]


@pytest.mark.parametrize("error", [llm.LlmHTTPError("500"), ValueError("pas du JSON")])
def test_a_model_that_ollama_cannot_describe_leaves_only_its_own_abilities_unknown(
    ollama, monkeypatch, error
):
    """Else the settings would save a model that each question then refuses."""
    read = llm.Client.capabilities

    def damaged(self, model):
        if model == REFERENCE:  # the first of the list
            raise error
        return read(self, model)

    monkeypatch.setattr(ollama, "capabilities", damaged)
    body = moteurs(build(), f"?moteur=hybride&modele_local={PLAIN}").json()
    assert [model["outils"] for model in body["modeles_installes"]] == [None, True, False, None, False]
    assert body["refus"] == offer.NO_FUNCTION_CALL


def test_the_route_needs_the_token(ollama):
    built = build()
    for headers in ({}, {"Authorization": "Bearer un-autre-jeton"}):
        assert moteurs(built, headers=headers).status_code == 401
    assert ollama.calls == []


@pytest.mark.parametrize(
    ("engine", "model", "refused"),
    [
        (engines.DEFAULT_ENGINE, REFERENCE, None),
        ("copilote-local", PLAIN, None),
        ("hybride", PLAIN, offer.NO_FUNCTION_CALL),
        ("copilote-local", EMBEDDING, offer.NO_CHAT),
        ("copilote-local", "gemma4:cloud", offer.IN_THE_CLOUD),
        ("hybride", "absent:7b", offer.ABSENT.format("absent:7b")),
        ("hybride", "un modèle", offer.MALFORMED),
        ("copilote-api", REFERENCE, offer.API_OFF),
    ],
)
def test_the_route_says_what_a_question_would_be_answered(ollama, engine, model, refused):
    """Decision 10: the settings of Odoo block a choice with the reason of the service, the same one."""
    built = build()
    with client(built) as api:
        params = {"moteur": engine, "modele_local": model}
        assert api.get("/v1/moteurs", params=params, headers=AUTH).json()["refus"] == refused
        response = api.post("/v1/ask", json=ASK | params, headers=AUTH)
    assert response.json().get("detail") == refused


# --- The client of Ollama ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "names"),
    [
        ({"models": [{"name": "a:1"}, {"name": "b:2"}]}, ["a:1", "b:2"]),
        ({"models": [{"name": "a:1", "remote_host": "https://ollama.com:443"}, {"name": "b:2"}]}, ["b:2"]),
        ({"models": None}, []),
        ({}, []),
    ],
)
def test_the_models_installed_are_read_on_api_tags(monkeypatch, answer, names):
    asked = []
    monkeypatch.setattr(llm.Client, "_get", lambda self, path: asked.append(path) or answer)
    assert llm.Client().installed() == names and asked == ["/api/tags"]


@pytest.mark.parametrize(
    ("answer", "abilities"),
    [
        ({"capabilities": ["completion", "tools"]}, {"completion", "tools"}),
        ({"capabilities": []}, set()),
        ({"capabilities": None}, None),
        ({}, None),
    ],
)
def test_the_abilities_are_read_on_api_show(monkeypatch, answer, abilities):
    asked = []
    monkeypatch.setattr(llm.Client, "_post", lambda self, *sent: asked.append(sent) or answer)
    assert llm.Client().capabilities("m:7b") == abilities
    assert asked == [("/api/show", {"model": "m:7b"})]


# --- What Odoo writes of the engines -----------------------------------------------------------------

ADDON = Path(__file__).resolve().parents[2] / "addons" / "mizan_copilot" / "models" / "engines.py"


def test_odoo_names_the_engines_and_the_models_as_the_service_does():
    """``engines.py`` of the add-on imports nothing of Odoo: it is loaded here by its path."""
    spec = importlib.util.spec_from_file_location("addon_engines", ADDON)
    addon = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(addon)
    assert dict(addon.ENGINES) == offer.LABELS and list(offer.LABELS) == list(engines.ENGINES)
    assert (addon.DEFAULT_ENGINE, addon.REFERENCE_MODEL) == (engines.DEFAULT_ENGINE, REFERENCE)
    assert ({addon.API_ENGINE}, addon.API_MODEL) == (engines.API_ENGINES, llm.GROQ.model)


def test_the_settings_of_the_service_stay_out_of_the_route(ollama):
    """Neither the token, nor a connection, nor an address."""
    text = json.dumps(moteurs(build()).json())
    settings = dataclasses.asdict(build().settings)
    for name in ("token", "dsn", "registry_dsn", "ollama_host", "odoo_url"):
        assert settings[name] not in text, name
