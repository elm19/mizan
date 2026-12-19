"""Questions pré-remplies of CP-06: five fixed queries, by article and supplier, without a model (decision 8).

Each query reads the views only, is written with the identifiers of the context, checked as positive
integers before they become integer literals, and runs in the sandbox under the companies of the user: it
answers in less than a second, always right, and shows its query (CP-03). Its confidence is 1.0 by
construction and its engine ``catalogue``.

1. the sales delivered of the article, week by week, over the last 8 weeks: from the Monday 7 weeks before
   that of today, to today (``v_ventes_jour``);
2. the reliability of the supplier over the last 12 months of order, this month included: its rate of
   delivery on time and its mean delay, weighted by the lines received (``v_fournisseurs_perf``);
3. the orders in progress of the article, purchases to receive and sales to deliver
   (``v_commandes_en_cours``);
4. the cover of the stock: the stock on hand of the article over its mean sales delivered per day of the last
   30 days, today included (``v_stock_niveau``, ``v_ventes_jour``); empty without sales;
5. the history of the decisions on the article: its last ten proposals, with their date, quantity, confidence,
   state, final quantity and reason (``v_propositions``, plan CP-01, decision 7).

Without a supplier, the second is not proposed; without an article, the four others. ``today`` replaces
``current_date`` in a test, so that it does not depend on the day it runs; the service never passes it.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from mizan_text2sql.prompts import sql_literal

ENGINE = "catalogue"  # the engine the registry names for a question pré-remplie (decision 8)
CONFIDENCE = 1.0
PRODUCT = "product_id"
SUPPLIER = "supplier_id"


class InvalidContext(ValueError):
    """A question pré-remplie unknown, or without the identifier it needs, or with one that is no id."""


def _sales(product: int, today: str) -> str:
    return f"""select cast(date_trunc('week', jour) as date) as semaine,
  sum(quantite_livree) as quantite_livree
from v_ventes_jour
where article_id = {product}
  and jour >= cast(date_trunc('week', {today}) as date) - 49 and jour <= {today}
group by 1
order by 1"""


def _reliability(supplier: int, today: str) -> str:
    return f"""select fournisseur, sum(lignes_recues) as lignes_recues,
  round(100.0 * sum(quantite_a_temps) / nullif(sum(quantite_commandee), 0), 1) as taux_ponctualite,
  round(sum(retard_moyen_jours * lignes_recues) / nullif(sum(lignes_recues), 0), 1) as retard_moyen_jours
from v_fournisseurs_perf
where fournisseur_id = {supplier}
  and mois >= cast(date_trunc('month', {today}) - interval '11 months' as date) and mois <= {today}
group by fournisseur
order by fournisseur"""


def _orders(product: int, today: str) -> str:
    return f"""select commande, type, partenaire, quantite_restante, date_prevue
from v_commandes_en_cours
where article_id = {product}
order by date_prevue, commande, type"""


def _cover(product: int, today: str) -> str:
    return f"""with stock as (
  select coalesce(sum(stock_en_main), 0) as stock_en_main
  from v_stock_niveau
  where article_id = {product}
), ventes as (
  select coalesce(sum(quantite_livree), 0) / 30.0 as ventes_par_jour
  from v_ventes_jour
  where article_id = {product} and jour > {today} - 30 and jour <= {today}
)
select stock.stock_en_main, round(ventes.ventes_par_jour, 2) as ventes_par_jour,
  round(stock.stock_en_main / nullif(ventes.ventes_par_jour, 0), 1) as couverture_jours
from stock cross join ventes"""


def _decisions(product: int, today: str) -> str:
    return f"""select date_proposition, quantite_proposee, confiance, etat, quantite_finale, motif
from v_propositions
where article_id = {product}
order by date_proposition desc, proposition_id desc
limit 10"""


@dataclass(frozen=True)
class Preset:
    """A question pré-remplie.

    Attributes:
        id: Its identifier, the ``preset_id`` of a request.
        question: Its text, in French, without any name: the identifiers parametrise the query only.
        needs: The identifier of the context it is written with, ``product_id`` or ``supplier_id``.
        views: The views its query reads.
        build: ``build(identifier, today)``, its query, ``today`` being a SQL date.
    """

    id: str
    question: str
    needs: str
    views: tuple[str, ...]
    build: Callable[[int, str], str]


PRESETS = (
    Preset(
        "ventes-8-semaines",
        "Ventes livrées de l'article, semaine par semaine, sur les 8 dernières semaines",
        PRODUCT,
        ("v_ventes_jour",),
        _sales,
    ),
    Preset(
        "fiabilite-fournisseur",
        "Fiabilité du fournisseur sur les 12 derniers mois : taux de livraison à l'heure et retard moyen",
        SUPPLIER,
        ("v_fournisseurs_perf",),
        _reliability,
    ),
    Preset(
        "commandes-en-cours",
        "Commandes en cours de l'article : achats à recevoir et ventes à livrer",
        PRODUCT,
        ("v_commandes_en_cours",),
        _orders,
    ),
    Preset(
        "couverture-stock",
        "Couverture du stock de l'article : stock en main sur les ventes moyennes par jour des 30 "
        "derniers jours",
        PRODUCT,
        ("v_stock_niveau", "v_ventes_jour"),
        _cover,
    ),
    Preset(
        "historique_decisions",
        "Historique des décisions sur l'article : ses dix dernières propositions, avec leur quantité, leur "
        "confiance, leur état et leur motif",
        PRODUCT,
        ("v_propositions",),
        _decisions,
    ),
)
_BY_ID = {preset.id: preset for preset in PRESETS}


def _identifier(name: str, value: object) -> int | None:
    """``value`` if it is None or a positive integer (never a bool, a float or a text).

    Raises:
        InvalidContext: otherwise.
    """
    if value is None:
        return None
    if type(value) is not int or value <= 0:
        raise InvalidContext(f"{name} doit être un entier positif")
    return value


def questions(product_id: int | None = None, supplier_id: int | None = None) -> list[Preset]:
    """The questions pré-remplies of a context: each one whose identifier is given, in the order of CP-06.

    Raises:
        InvalidContext: if an identifier is not a positive integer.
    """
    given = {PRODUCT: _identifier(PRODUCT, product_id), SUPPLIER: _identifier(SUPPLIER, supplier_id)}
    return [preset for preset in PRESETS if given[preset.needs] is not None]


def preset(preset_id: str) -> Preset:
    """The question pré-remplie ``preset_id``.

    Raises:
        InvalidContext: if it is unknown.
    """
    if preset_id not in _BY_ID:
        raise InvalidContext(f"question pré-remplie inconnue : {preset_id!r} ; connues : {', '.join(_BY_ID)}")
    return _BY_ID[preset_id]


def preset_sql(
    preset_id: str,
    *,
    product_id: int | None = None,
    supplier_id: int | None = None,
    today: date | None = None,
) -> str:
    """The query of the question pré-remplie ``preset_id`` for the identifiers of the context.

    Args:
        preset_id: The question.
        product_id, supplier_id: The identifiers of the context; the question reads the one it needs.
        today: The day of the question, ``current_date`` when None (always, in the service).

    Raises:
        InvalidContext: for an unknown question, a missing identifier, or one that is not a positive integer.
    """
    found = preset(preset_id)
    given = {PRODUCT: _identifier(PRODUCT, product_id), SUPPLIER: _identifier(SUPPLIER, supplier_id)}
    identifier = given[found.needs]
    if identifier is None:
        raise InvalidContext(f"la question {found.id} demande {found.needs} dans le contexte")
    return found.build(identifier, "current_date" if today is None else sql_literal(today))
