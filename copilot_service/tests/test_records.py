"""The requests of a record, recognised by a fixed rule without a model (plan CP-08, decision 2)."""

import json
import time
from pathlib import Path

import pytest
from mizan_text2sql.service import records

QUESTIONS = Path(__file__).resolve().parents[2] / "eval" / "text2sql"

RECOGNISED = [
    ("P00012", "commande_achat", "P00012"),
    ("commande P00012", "commande_achat", "P00012"),
    ("Montre-moi la commande d'achat P00012", "commande_achat", "P00012"),
    ("  MONTREZ MOI   la fiche de la demande de prix n° p00012 ?! ", "commande_achat", "p00012"),
    ("S00045", "commande_client", "S00045"),
    ("commande client S00045", "commande_client", "S00045"),
    ("réception WH/IN/00012", "transfert", "WH/IN/00012"),
    ("RECEPTION wh/in/00012.", "transfert", "wh/in/00012"),
    ("My Co/IN/00038", "transfert", "My Co/IN/00038"),
    ("Le bon de livraison My  Co/OUT/00038", "transfert", "My Co/OUT/00038"),
    ("article E-COM11", "article", "E-COM11"),
    ("fiche de l'article FURN_0001", "article", "FURN_0001"),
    ("Fiche de l’article FURN_0001, s'il vous plaît.", "article", "FURN_0001"),
    ("fiche produit E-COM11", "article", "E-COM11"),
    ("fiche du fournisseur Wood Corner", "fournisseur", "Wood Corner"),
    ("Quelles sont les coordonnées du fournisseur Société Générale ?", "fournisseur", "Société Générale"),
    ("fiche fournisseur Dupont et Fils", "fournisseur", "Dupont et Fils"),
    ("fiche du fournisseur Bois de France 2000", "fournisseur", "Bois de France 2000"),
]
LEFT_TO_THE_ENGINE = [
    "Quel est le montant de la commande P00012 ?",
    "commande P00012 et P00013",
    "commande 12",
    "commande P12",
    "commande client P00012",  # the word and the reference disagree
    "Et P00013 ?",
    "et WH/IN/00012 ?",
    "Quel est le statut de My Co/IN/00038 ?",
    "ventes 2026",
    "article 2026",
    "E-COM11",
    "article le plus vendu",
    "article E-COM11 et FURN_0001",
    "stock de l'article E-COM11",
    "fournisseur le moins cher",
    "fournisseur Wood Corner",
    "fiche du fournisseur le moins cher",
    "fiche du fournisseur qui livre le plus vite",
    "fiche du fournisseur de l'article E-COM11",
    "fiche du fournisseur Wood Corner et ses commandes en cours",
    "fiche du fournisseur Wood Corner, commandes en retard",
    "fiche du fournisseur Wood Corner : commandes en retard",
    "fiche du fournisseur Wood Corner en 2026",
    "fiche du fournisseur Wood Corner pour E-COM11",
    "coordonnées du fournisseur principal de E-COM11",
    "coordonnées du fournisseur habituel",
    "coordonnées du fournisseur ayant le plus de retards",
    "fiche du fournisseur Wood Corner cette année",
    "fiche",
    "?",
]


@pytest.mark.parametrize(("question", "kind", "reference"), RECOGNISED)
def test_a_request_of_a_record_is_recognised(question, kind, reference):
    assert records.recognise(question) == records.Requested(kind, reference)
    assert records.valid(kind, reference)


@pytest.mark.parametrize("question", LEFT_TO_THE_ENGINE)
def test_any_other_question_is_left_to_the_engine(question):
    assert records.recognise(question) is None


@pytest.mark.parametrize("name", ["dev", "corrections", "iteration"])
def test_no_question_of_the_sets_is_recognised(name):
    lines = (QUESTIONS / f"{name}.jsonl").read_text("utf-8").splitlines()
    questions = [json.loads(line)["question"] for line in lines if line.strip()]
    assert len(questions) >= 60
    assert [question for question in questions if records.recognise(question)] == []


@pytest.mark.parametrize(
    "question",
    [
        "fiche " * 166,
        "fiche du fournisseur " + "a " * 489,
        "article " + "a1" * 495 + " ",
        "article " + "." * 990,
        "a/" * 500,
        "commande P" + "0" * 990,
        " " * 999 + "?",
        "?" * 1000,
    ],
)
def test_a_text_of_a_thousand_characters_is_answered_at_once(question):
    start = time.perf_counter()
    assert records.recognise(question) is None
    assert time.perf_counter() - start < 0.1


@pytest.mark.parametrize(
    ("kind", "reference"),
    [
        ("commande_achat", "S00012"),
        ("commande_achat", "P00012' or 1=1"),
        ("article", "2026"),
        ("article", "E COM11"),
        ("transfert", "WH/IN"),
        ("fournisseur", "x" * 101),
        ("fournisseur", "Wood\x00Corner"),
        ("fournisseur", ""),
        ("facture", "P00012"),
    ],
)
def test_a_reference_of_another_shape_is_not_valid(kind, reference):
    assert not records.valid(kind, reference)
