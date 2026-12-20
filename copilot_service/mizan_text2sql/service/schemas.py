"""The schemas of the API of the copilot service (plan HITL-02-CP-06, decisions 7 and 12, DOC-02).

Field names and docstrings are in English, as the code; the descriptions of the models
(``json_schema_extra``) and of their fields, shown by ``/docs``, are in French, as the interface. The
identifiers are strict positive integers of PostgreSQL: a text such as ``"12"``, a decimal, a boolean or a
number beyond 2 147 483 647 is refused (422), never converted.
"""

import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, model_validator

from mizan_text2sql.service import records

MAX_ID = 2_147_483_647  # an integer of PostgreSQL: the ids of Odoo, and mizan.company_ids read as int[]
PositiveId = Annotated[StrictInt, Field(gt=0, le=MAX_ID)]
Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Login = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
MAX_SQL = 10_000  # the longest query the sandbox analyses (sandbox.MAX_LENGTH)
MAX_COMMENT = 2000
RecordType = Literal["commande_achat", "commande_client", "transfert", "article", "fournisseur"]


class AskContext(BaseModel):
    """The context of a question asked from a form of Odoo."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"description": "Le contexte d'une question, posée depuis une fiche d'Odoo."},
    )

    proposal_id: PositiveId | None = Field(None, description="Identifiant de la proposition d'achat affichée")
    product_id: PositiveId | None = Field(None, description="Identifiant de l'article (variante)")
    supplier_id: PositiveId | None = Field(None, description="Identifiant du fournisseur")
    question_precedente: Question | None = Field(
        None,
        description="La dernière question comprise (question_comprise), pour une question de suite : son "
        "texte seul, de 1 à 1 000 caractères, jamais sa réponse ; pas avec une question pré-remplie",
    )


class AskRequest(BaseModel):
    """A question in natural language, or a question pré-remplie named by its identifier."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Une question en langage naturel, ou une question pré-remplie désignée par son "
            "identifiant."
        },
    )

    question: Question | None = Field(None, description="La question, de 1 à 1 000 caractères")
    preset_id: str | None = Field(
        None, max_length=64, description="Identifiant d'une question pré-remplie (voir /v1/context-questions)"
    )
    user_login: Login = Field(description="Identifiant de connexion de l'utilisateur d'Odoo")
    company_ids: list[PositiveId] = Field(
        min_length=1, max_length=100, description="Sociétés que l'utilisateur peut voir (SEC-02)"
    )
    context: AskContext = Field(default_factory=AskContext, description="Contexte facultatif")
    moteur: str | None = Field(
        None,
        description="Le moteur qui répond, un nom de /v1/moteurs ; par défaut, MIZAN_COPILOT_ENGINE. Sans "
        "effet sur la requête d'une question pré-remplie, d'une requête relue ou d'une fiche, qui ne passent par "
        "aucun moteur ; il rédige la réponse des deux premières",
    )
    modele_local: str | None = Field(
        None,
        description="Le modèle d'Ollama des moteurs locaux et de la réécriture d'une question de suite ; par "
        "défaut, le modèle de référence. Sans effet sur un moteur par API",
    )

    @model_validator(mode="after")
    def _one_question(self) -> "AskRequest":
        if (self.question is None) == (self.preset_id is None):
            raise ValueError("donner soit question, soit preset_id")
        if self.preset_id is not None and self.context.question_precedente is not None:
            raise ValueError("question_precedente ne va pas avec preset_id")
        return self


class ChartSuggestion(BaseModel):
    """The chart suggested for the result (CP-03), drawn by the add-on."""

    model_config = ConfigDict(
        json_schema_extra={
            "description": "Le graphique suggéré pour le résultat (CP-03), tracé par l'add-on."
        }
    )

    type: Literal["line", "bar"] = Field(description="Courbe (line) ou barres (bar)")
    x: str = Field(description="Colonne de l'axe des abscisses, ou des étiquettes des barres")
    y: list[str] = Field(description="Colonnes numériques, une série chacune")


class RequestedRecord(BaseModel):
    """A record of Odoo recognised in the question, to ask by ``/v1/records`` (plan CP-08)."""

    model_config = ConfigDict(
        json_schema_extra={"description": "Une fiche d'Odoo reconnue dans la question (CP-08)."}
    )

    type: RecordType = Field(description="Le type de fiche")
    reference: str = Field(description="Sa référence, telle qu'écrite dans la question")


class AskResponse(BaseModel):
    """The answer of the copilot: the query executed, its rows, the confidence and the chart suggested."""

    model_config = ConfigDict(
        json_schema_extra={
            "description": "La réponse du copilote : la requête exécutée, ses lignes, la confiance et le "
            "graphique suggéré."
        }
    )

    answer_id: str = Field(
        description="Identifiant de la réponse, à rappeler pour la signaler ; avec fiche_demandee, la "
        "réponse à signaler est celle de /v1/records"
    )
    sql: str | None = Field(
        description="La requête exécutée, régénérée par sqlglot ; vide sur une abstention"
    )
    columns: list[str] = Field(description="Les colonnes du résultat")
    rows: list[list[Any]] = Field(
        description="Les lignes du résultat (1 000 au plus) : nombres, dates ISO 8601 ou textes"
    )
    truncated: bool = Field(description="Vrai si le résultat avait plus de 1 000 lignes")
    chart: ChartSuggestion | None = Field(description="Le graphique suggéré, ou aucun")
    confidence: float = Field(
        description="La confiance (CP-04), de 0 à 1 ; 1 pour une question pré-remplie ou une requête relue"
    )
    essais: int | None = Field(
        description="Le nombre d'essais du modèle derrière la confiance : celle-ci est la part des essais "
        "qui donnent la réponse majoritaire ; rien pour une question pré-remplie, une requête relue ou une "
        "fiche"
    )
    abstained: bool = Field(description="Vrai si le copilote s'abstient : ni requête ni lignes")
    message: str | None = Field(description="Le message d'abstention, ou rien")
    latency_s: float = Field(description="Durée de la réponse en secondes, attente du tour comprise")
    engine: str = Field(
        description="Le moteur qui a répondu, « catalogue » pour une question pré-remplie, ou "
        "« requete-relue » pour une question dont un relecteur a validé la requête (HITL-04), ou "
        "« json-2 » pour une fiche d'Odoo à demander à /v1/records (CP-08)"
    )
    model: str | None = Field(
        description="Le modèle interrogé ; aucun pour une question pré-remplie ou une requête relue"
    )
    modele_evalue: bool | None = Field(
        description="Vrai si l'étude QR2 a évalué ce modèle : le modèle de référence, ou celui de l'API ; "
        "faux pour tout autre modèle local et pour un modèle de secours de l'API ; rien sans modèle"
    )
    question_comprise: str | None = Field(
        description="La question à laquelle le moteur a répondu : la question posée, ou sa réécriture "
        "d'après question_precedente ; rien pour une question pré-remplie"
    )
    reponse: str | None = Field(
        None,
        description="La réponse en langage naturel, écrite par le modèle d'après les lignes du résultat, dans la "
        "langue de la question ; rien sur une abstention, ou si le modèle n'a pas pu l'écrire : le tableau reste "
        "la réponse",
    )
    avertissement: str | None = Field(
        description="Dit que la question précédente n'a pas pu être reprise, et pourquoi ; sinon rien"
    )
    fiche_demandee: RequestedRecord | None = Field(
        description="La fiche d'Odoo que la question demande, à lire par /v1/records avec une clé de "
        "l'utilisateur (CP-08) : la réponse est alors une abstention, sans ligne au registre ; sinon rien"
    )


class ExplainRequest(BaseModel):
    """A question on a forecasting model or a replenishment agent, with the facts that Odoo stored about it."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Une question sur un modèle de prévision ou un agent d'approvisionnement, et les faits "
            "qu'Odoo a enregistrés à son sujet, lus avec les droits de l'utilisateur."
        },
    )

    question: Question = Field(description="La question, de 1 à 1 000 caractères")
    sujet: str = Field(min_length=1, max_length=300, description="Le nom du modèle ou de l'agent")
    faits: str = Field(min_length=1, max_length=16_000, description="Les faits, en texte")
    user_login: Login = Field(description="Identifiant de connexion de l'utilisateur d'Odoo")
    company_ids: list[PositiveId] = Field(
        min_length=1, max_length=100, description="Sociétés que l'utilisateur peut voir (SEC-02)"
    )
    moteur: str | None = Field(None, description="Le moteur, comme pour /v1/ask")
    modele_local: str | None = Field(None, description="Le modèle d'Ollama, comme pour /v1/ask")


class ExplainResponse(BaseModel):
    """The explanation, in natural language."""

    model_config = ConfigDict(json_schema_extra={"description": "L'explication, en langage naturel."})

    answer_id: str = Field(description="Identifiant de la réponse, à rappeler pour la signaler")
    reponse: str = Field(description="L'explication, dans la langue de la question")
    engine: str = Field(description="« explication »")
    model: str = Field(description="Le modèle qui l'a écrite")
    latency_s: float = Field(description="Durée de la réponse en secondes, attente du tour comprise")


class RecordsRequest(BaseModel):
    """A record of Odoo to read in the name of a user, whose key comes in a header (plan CP-08)."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Une fiche d'Odoo à lire au nom d'un utilisateur ; sa clé de lecture vient dans "
            "l'en-tête X-Mizan-Odoo-Key, jamais ici."
        },
    )

    type: RecordType = Field(description="Le type de fiche, donné par /v1/ask")
    reference: str = Field(description="Sa référence, donnée par /v1/ask")
    question: Question = Field(description="La question telle qu'écrite, pour le registre")
    user_login: Login = Field(description="Identifiant de connexion de l'utilisateur d'Odoo")
    company_ids: list[PositiveId] = Field(
        min_length=1, max_length=100, description="Ses sociétés actives, la société courante en premier"
    )
    lang: str = Field(
        pattern=r"^[a-z]{2,3}(_[A-Z0-9]{2,3})?(@[A-Za-z]{2,10})?$",
        description="Sa langue dans Odoo, comme fr_FR : celle des libellés",
    )
    proposal_id: PositiveId | None = Field(None, description="Identifiant de la proposition d'achat affichée")

    @model_validator(mode="after")
    def _reference_of_the_type(self) -> "RecordsRequest":
        if not records.valid(self.type, self.reference):  # checked again: nothing says it comes from /v1/ask
            raise ValueError("référence invalide pour ce type de fiche")
        return self


class RecordCell(BaseModel):
    """A field of a record or of one of its lines."""

    model_config = ConfigDict(json_schema_extra={"description": "Un champ d'une fiche ou d'une ligne."})

    nom: str = Field(description="Son nom dans Odoo")
    libelle: str = Field(description="Son libellé, dans la langue de l'utilisateur")
    type: str = Field(description="Son type dans Odoo : char, many2one, selection, datetime, monetary…")
    valeur: Any = Field(description="Sa valeur : nombre, texte, date d'Odoo en UTC, ou rien")
    devise: int | None = Field(description="Pour un montant ou un prix, l'identifiant de sa devise")


class RecordCard(BaseModel):
    """A record of Odoo, as its user may read it."""

    model_config = ConfigDict(
        json_schema_extra={"description": "Une fiche d'Odoo, telle que l'utilisateur a le droit de la lire."}
    )

    modele: str = Field(description="Son modèle dans Odoo")
    id: int = Field(description="Son identifiant, pour l'ouvrir dans Odoo")
    titre: str = Field(description="Son titre : le type de fiche et la référence")
    champs: list[RecordCell] = Field(description="Ses champs non vides, dans l'ordre à afficher")
    lignes: list[list[RecordCell]] = Field(description="Ses lignes, 50 au plus, avec les mêmes colonnes")
    lignes_tronquees: bool = Field(description="Vrai si la fiche a plus de 50 lignes")


class RecordsResponse(BaseModel):
    """The records read, at most five, or what Odoo refused."""

    model_config = ConfigDict(
        json_schema_extra={"description": "Les fiches lues, cinq au plus, ou le refus d'Odoo en clair."}
    )

    answer_id: str = Field(description="Identifiant de la réponse, à rappeler pour la signaler")
    fiches: list[RecordCard] = Field(description="Les fiches lues ; aucune sur un refus")
    message: str | None = Field(description="Le refus d'Odoo, ou ce qui n'est pas montré ; sinon rien")
    appel: str = Field(description="L'appel JSON-2 qui a cherché la fiche, sans la clé")
    latency_s: float = Field(description="Durée de la réponse en secondes")
    engine: str = Field(description="json-2")


class OfferedEngine(BaseModel):
    """An engine that a question may name."""

    model_config = ConfigDict(json_schema_extra={"description": "Un moteur du copilote."})

    nom: str = Field(description="Son nom, à passer à /v1/ask (moteur)")
    libelle: str = Field(description="Ce qu'il fait, en mots simples")
    api: bool = Field(description="Vrai s'il envoie à une API hors de l'entreprise")
    disponible: bool = Field(description="Vrai si le serveur le permet")
    raison: str | None = Field(description="Pourquoi il n'est pas disponible ; sinon rien")


class InstalledModel(BaseModel):
    """A model installed in Ollama."""

    model_config = ConfigDict(json_schema_extra={"description": "Un modèle installé dans Ollama."})

    nom: str = Field(description="Son nom, à passer à /v1/ask (modele_local)")
    outils: bool | None = Field(
        description="Vrai s'il sait appeler une fonction, ce que demandent les moteurs fonctions-* et "
        "hybride ; rien si Ollama ne le dit pas"
    )


class EnginesResponse(BaseModel):
    """What the administrator of Odoo may choose (plan CP-02/ODO-08, decision 6)."""

    model_config = ConfigDict(
        json_schema_extra={
            "description": "Les moteurs et les modèles locaux au choix, sans appel à un modèle."
        }
    )

    moteurs: list[OfferedEngine] = Field(description="Les cinq moteurs")
    mode: Literal["local", "api"] = Field(description="Le mode du serveur : api permet un moteur par API")
    moteur_par_defaut: str = Field(description="Le moteur des questions qui n'en nomment pas")
    modele_de_reference: str = Field(
        description="Le modèle local évalué, celui des questions sans modele_local"
    )
    modeles_installes: list[InstalledModel] = Field(description="Les modèles installés dans Ollama")
    raison: str | None = Field(description="Pourquoi les modèles installés ne sont pas lus ; sinon rien")
    refus: str | None = Field(
        description="Ce que /v1/ask répondrait au choix passé en paramètres ; rien s'il serait accepté"
    )


class ContextQuestion(BaseModel):
    """A question pré-remplie (CP-06), written with the identifiers of the context."""

    model_config = ConfigDict(
        json_schema_extra={
            "description": "Une question pré-remplie (CP-06), paramétrée par les identifiants du contexte."
        }
    )

    preset_id: str = Field(description="Son identifiant, à passer à /v1/ask")
    question: str = Field(description="Son texte, à afficher")


class ViewColumn(BaseModel):
    """A column of a view."""

    model_config = ConfigDict(json_schema_extra={"description": "Une colonne d'une vue."})

    name: str
    description: str


class ViewSchema(BaseModel):
    """A view of mizan_analytics, its columns and their description."""

    model_config = ConfigDict(
        json_schema_extra={"description": "Une vue de mizan_analytics, ses colonnes et leur description."}
    )

    name: str
    description: str
    columns: list[ViewColumn]


class Health(BaseModel):
    """The state of the service; no data of the ERP."""

    model_config = ConfigDict(
        json_schema_extra={"description": "L'état du service ; aucune donnée de l'ERP."}
    )

    status: Literal["ok", "degrade"] = Field(description="ok, ou degrade si la base est injoignable")
    engine: str = Field(description="Le moteur des questions qui n'en nomment pas")
    model: str = Field(description="Le modèle de ce moteur")
    mode: Literal["local", "api"] = Field(description="local, ou api si un modèle par API est permis")
    database: str = Field(description="La base d'Odoo lue")
    code_commit: str = Field(description="La version du code (commit)")
    version: str = Field(description="La version du paquet mizan-text2sql")
    database_reachable: bool = Field(description="Vrai si la base répond sous le rôle mizan_copilot")
    registry_reachable: bool = Field(description="Vrai si le registre des réponses répond (HITL-02)")


class FeedbackRequest(BaseModel):
    """A report of an answer (HITL-02): its verdict, and maybe the query the user deems correct."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "description": "Le signalement d'une réponse (HITL-02) : son verdict, et la requête correcte si "
            "l'utilisateur la donne."
        },
    )

    answer_id: uuid.UUID = Field(
        description="L'identifiant de la réponse signalée, rendu par /v1/ask ou /v1/records"
    )
    user_login: Login = Field(description="Identifiant de connexion de l'utilisateur d'Odoo qui signale")
    verdict: Literal["erronee", "correcte"] = Field(description="erronee, ou correcte")
    corrected_sql: str | None = Field(
        None,
        min_length=1,
        max_length=MAX_SQL,
        description="La requête correcte, sur les vues de mizan_analytics ; analysée par le bac à sable, "
        "jamais exécutée ; avec le verdict erronee seulement",
    )
    comment: str | None = Field(None, max_length=MAX_COMMENT, description="Un commentaire libre")

    @model_validator(mode="after")
    def _corrected_when_wrong(self) -> "FeedbackRequest":
        if self.corrected_sql is not None and self.verdict != "erronee":
            raise ValueError("une requête corrigée ne va qu'avec le verdict erronee")
        return self


class FeedbackResponse(BaseModel):
    """The correction written in the registry, to review."""

    model_config = ConfigDict(
        json_schema_extra={"description": "Le signalement écrit au registre, à relire."}
    )

    correction_id: int = Field(description="L'identifiant du signalement au registre")
    review_status: Literal["a_relire", "acceptee", "rejetee"] = Field(description="Son statut de relecture")
