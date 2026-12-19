"""The headers of an answer of the copilot, in French (plan ERG-01, decision 2).

The service gives the columns as the query wrote them: ``quantite_livree``. The panel shows « Quantité
livrée », and keeps the name of the column in the help of the header, to find it in the query. The names stay
those of the query everywhere else: the alignment, the numbers that are no quantities, the chart.

No import of Odoo: the tests of the services load this file by its path, against the columns of the views.
"""

# The words of the columns of the views that French writes otherwise; any other word is written as it is.
WRITTEN = {
    "a": "à",
    "b0": "règle d'Odoo",
    "b1": "règle optimisée",
    "commandee": "commandée",
    "decision": "décision",
    "delai": "délai",
    "entrees": "entrées",
    "entrepot": "entrepôt",
    "etat": "état",
    "ht": "HT",
    "journaliere": "journalière",
    "livree": "livrée",
    "modele": "modèle",
    "ponctualite": "ponctualité",
    "previsionnel": "prévisionnel",
    "prevue": "prévue",
    "prevues": "prévues",
    "proposee": "proposée",
    "quantite": "quantité",
    "reception": "réception",
    "recue": "reçue",
    "recues": "reçues",
    "reference": "référence",
    "reserve": "réservé",
    "retournee": "retournée",
    "societe": "société",
}
IDENTIFIER = "id"


def label(column):
    """The header of ``column``: its words written in French, a final ``id`` as « (identifiant) ».

    ``quantite_livree`` gives « Quantité livrée », ``article_id`` « Article (identifiant) »; a word that is
    not known stays as it is. A name without any word, as ``_``, is given back unchanged.
    """
    words = [word for word in column.split("_") if word]
    if not words:
        return column
    if [word.lower() for word in words] == [IDENTIFIER]:
        return "Identifiant"
    identifier = words[-1].lower() == IDENTIFIER
    if identifier:
        words = words[:-1]
    written = " ".join(WRITTEN.get(word.lower(), word) for word in words)
    if identifier:
        written += " (identifiant)"
    return written[:1].upper() + written[1:]
