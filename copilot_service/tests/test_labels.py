"""The headers shown by the panel of the copilot (plan ERG-01, decision 2).

``labels.py`` of the add-on imports nothing of Odoo: it is loaded here by its path. Each word of the columns
of the views is either written by its dictionary or in ``PLAIN``, the words that French writes without an
accent: a column added to a view fails here until its words are classed.
"""

import importlib.util
from pathlib import Path

import pytest
from mizan_text2sql import sandbox

LABELS = Path(__file__).resolve().parents[2] / "addons" / "mizan_copilot" / "models" / "labels.py"
SPEC = importlib.util.spec_from_file_location("labels", LABELS)
labels = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(labels)

PLAIN = frozenset(
    {
        "article",
        "commande",
        "confiance",
        "date",
        "de",
        "demande",
        "en",
        "finale",
        "fournisseur",
        "jour",
        "jours",
        "ligne",
        "lignes",
        "main",
        "max",
        "min",
        "mois",
        "montant",
        "motif",
        "moyen",
        "nette",
        "partenaire",
        "prix",
        "promise",
        "proposition",
        "restante",
        "retard",
        "sorties",
        "stock",
        "taux",
        "temps",
        "type",
        "unitaire",
        "version",
    }
)


@pytest.mark.parametrize(
    ("column", "label"),
    [
        # the examples of decision 2
        ("quantite_livree", "Quantité livrée"),
        ("stock_previsionnel", "Stock prévisionnel"),
        ("article_id", "Article (identifiant)"),
        ("a_temps", "À temps"),
        ("total_commande", "Total commande"),
        # the words of decision 2, and those of the views
        ("societe_id", "Société (identifiant)"),
        ("entrepot", "Entrepôt"),
        ("quantite_recue", "Quantité reçue"),
        ("montant_ht", "Montant HT"),
        ("quantite_b0", "Quantité règle d'Odoo"),
        ("quantite_b1", "Quantité règle optimisée"),
        ("delai_moyen_jours", "Délai moyen jours"),
        # a column of the model, as it wrote it
        ("nombre", "Nombre"),
        ("Quantite_Livree", "Quantité livrée"),
        ("nb_lignes_", "Nb lignes"),
        ("id", "Identifiant"),
        ("_", "_"),
        ("", ""),
    ],
)
def test_a_column_is_written_in_french(column, label):
    assert labels.label(column) == label


def test_each_word_of_the_columns_of_the_views_is_classed():
    """A word of a view is written by the dictionary, or written as it is; ``id`` ends a column."""
    words = {
        word
        for columns in sandbox.VIEW_COLUMNS.values()
        for column in columns.split()
        for word in column.split("_")
    }
    assert sorted(words - set(labels.WRITTEN) - PLAIN - {"id"}) == []
    assert set(labels.WRITTEN).isdisjoint(PLAIN) and "id" not in labels.WRITTEN
    assert all(
        column.endswith("_id")
        for c in sandbox.VIEW_COLUMNS.values()
        for column in c.split()
        if "id" in column.split("_")
    )
    assert all(word.isascii() for word in PLAIN), "a word with an accent is no plain word"


def test_the_written_forms_are_french_words_not_the_names_of_columns():
    for word, written in labels.WRITTEN.items():
        assert written != word and word == word.lower() and word.isascii(), word
