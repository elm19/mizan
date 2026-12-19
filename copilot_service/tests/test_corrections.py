"""The reviewed corrections of the copilot: the file, its rules, what is served (plan HITL-04, lot 1).

Without a base and without a model. The last test reads the real files: the test set is compared by the code
only, and no question of it is ever shown.
"""

import json
from datetime import date
from pathlib import Path

import pytest
from mizan_text2sql import corrections, evaluation, pipeline, systems

SQL = "select sum(quantite_livree) as quantite from v_ventes_jour where reference = 'E-COM08'"
TEST = systems.DEV.with_name("test.jsonl")


def line(**changes) -> dict:
    record = {
        "id": "n1-501",
        "question": "Combien de boîtes de rangement (E-COM08) avons-nous livrées ?",
        "niveau": 1,
        "societes": [1],
        "sql": SQL,
        "ordre": False,
        "vues": ["v_ventes_jour"],
        "auteur": "utilisateur",
        "note": "",
        "usage": "exemple",
        "origine": "registre",
        "signalement": 3,
        "relu_le": "2026-12-16",
    }
    return {**record, **changes}


def write(path: Path, *records: dict) -> Path:
    path.write_bytes("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records).encode())
    return path


def loaded(tmp_path: Path, *records: dict) -> list[corrections.Correction]:
    return corrections.load_corrections(write(tmp_path / "corrections.jsonl", *records))


# --- The file (decisions 3 and 4) ---------------------------------------------------------


def test_a_line_gives_its_question_and_what_the_review_adds(tmp_path):
    [found] = loaded(tmp_path, line())
    assert (found.question.id, found.question.sql, found.question.views) == (
        "n1-501",
        SQL,
        ("v_ventes_jour",),
    )
    assert (found.usage, found.origin, found.report, found.reviewed_on.isoformat()) == (
        "exemple",
        "registre",
        3,
        "2026-12-16",
    )
    assert corrections.record(found) == line()  # written as it is read
    assert loaded(tmp_path) == []  # an empty file: nothing reviewed yet


@pytest.mark.parametrize(
    "change",
    [
        {"usage": "les deux"},
        {"origine": "ailleurs"},
        {"auteur": "acheteur@exemple.test"},  # never the name of a user
        {"auteur": "executant"},  # a question of the registry, written by a user
        {"signalement": 0},
        {"signalement": True},
        {"signalement": None},  # a question of the registry comes from a report
        {"relu_le": "16/12/2026"},
        {"relu_le": None},
        {"sql": None},
        {"niveau": "sans-reponse"},
        {"societes": []},
        {"relecteur": "marc"},
    ],
)
def test_a_malformed_line_is_refused_and_named(tmp_path, change):
    with pytest.raises(corrections.InvalidCorrection, match="ligne 2"):
        loaded(tmp_path, line(), line(id="n1-502", question="Une autre ?", **change))


def test_a_file_that_is_no_json_or_is_missing_is_refused(tmp_path):
    path = tmp_path / "corrections.jsonl"
    path.write_bytes(b"{\n")
    with pytest.raises(corrections.InvalidCorrection, match="ligne 1"):
        corrections.load_corrections(path)
    with pytest.raises(corrections.InvalidCorrection, match="absent"):
        corrections.load_corrections(tmp_path / "rien.jsonl")


@pytest.mark.parametrize("usage", ["exemple", "evaluation"])
def test_a_question_is_written_once_an_example_or_an_evaluation_never_both(tmp_path, usage):
    same = line(
        id="n1-502", usage=usage, question="combien de BOITES de  rangement (E-COM08) avons-nous livrées"
    )
    with pytest.raises(corrections.InvalidCorrection, match="déjà"):
        loaded(tmp_path, line(), same)
    with pytest.raises(corrections.InvalidCorrection, match="n1-501"):
        loaded(tmp_path, line(), line(question="Une autre question ?"))  # the same id


# --- What is served, and the examples (decisions 5 and 6) -------------------------------------


def test_the_examples_only_are_served_found_by_their_text_however_it_is_typed(tmp_path):
    found = loaded(
        tmp_path,
        line(question="Combien d'armoires (E-COM11) avons-nous livrées en mars 2026 ?"),
        line(id="n1-502", question="Combien de tiroirs en stock ?", usage="evaluation"),
    )
    served = corrections.served(found)
    assert len(served) == 1
    for typed in (
        "combien d’ARMOIRE (e-com11) avons-nous  livrees en mars 2026",
        " Combien d'armoires (E-COM11) avons-nous livrées en mars 2026 ?? ",
    ):
        assert served[corrections.question_key(typed)].question.id == "n1-501"
    for other in (
        "Combien d'armoires (E-COM11) avons-nous livrées en avril 2026 ?",
        "Combien d'armoires (E-COM12) avons-nous livrées en mars 2026 ?",
        "Combien d'armoires avons-nous livrées en mars 2026 ?",
        "Combien de tiroirs en stock ?",  # an evaluation is never served
    ):
        assert corrections.question_key(other) not in served


def test_the_examples_join_those_of_the_development_set_once(tmp_path):
    dev = [pipeline.Example("Quel est le stock de tiroirs ?", "select 1", ("v_stock_niveau",))]
    found = loaded(
        tmp_path,
        line(),
        line(id="n1-502", question="quel est le stock de TIROIRS"),  # already a development question
        line(id="n1-503", question="Et ça ?", usage="evaluation"),
        line(
            id="n1-504",
            question="Combien de propositions ?",
            sql="select count(*) as n from v_propositions",
            vues=["v_propositions"],  # a view the prompt of C does not list
        ),
    )
    joined = corrections.with_examples(dev, found)
    assert joined == [*dev, pipeline.Example(line()["question"], SQL, ("v_ventes_jour",))]
    assert len(dev) == 1  # the list given is left as it is


# --- A relative period (decision 2) -------------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "Combien de tiroirs avons-nous livrés le mois dernier ?",
        "Combien de tiroirs avons-nous livrés ce mois-ci ?",
        "Nos achats de l'année dernière ?",
        "Nos achats de l'an passé ?",
        "Ventes du trimestre en cours ?",
        "Ventes des trois derniers mois ?",
        "Ventes des 30 derniers jours ?",
        "Que doit-on recevoir la semaine prochaine ?",
        "Que doit-on recevoir dans les 7 prochains jours ?",
        "Combien de livraisons hier ?",
        "Combien de livraisons aujourd’hui ?",
        "Qu'avons-nous acheté il y a 2 mois ?",
        "Qu'avons-nous vendu depuis deux semaines ?",
        "Qu'avons-nous vendu récemment ?",
        "Qu'avons-nous livré cette année ?",
        "Quelles ventes ces derniers jours ?",
        "Que doit-on recevoir les prochains jours ?",
        "Combien avons-nous vendu depuis le début du mois ?",
        "Combien avons-nous vendu depuis le début de l'année ?",
        "Combien avons-nous vendu depuis un mois ?",
        "Combien avons-nous vendu le mois courant ?",
        "Qu'avons-nous commandé depuis trois mois mais pas encore reçu ?",
        "Combien de livraisons lundi dernier ?",
        "Combien avons-nous vendu en mars dernier ?",
    ],
)
def test_a_relative_period_is_seen(question):
    assert corrections.relative_phrase(question)


@pytest.mark.parametrize(
    "question",
    [
        "Combien de tiroirs avons-nous livrés en mars 2026 ?",
        "Quelles quantités mois par mois en 2025 ?",
        "Combien de tiroirs livrés les 5 derniers jours de mars 2026 ?",
        "Quel est le dernier jour où un tiroir est parti ?",
        "Quand avons-nous livré un tiroir pour la dernière fois ?",
        "Quels mois de 2026 ont dépassé le même mois de 2025 ?",
        "Quelles commandes sont en cours ?",
        "Quel est le stock actuel de tiroirs ?",
        "Quelle quantité chaque semaine du 1er au 28 juin 2026 ?",
        "Quelles commandes d'achat sont toujours en cours à ce jour ?",
        "Combien avons-nous vendu depuis le début de l'année 2026 ?",
        "Combien de tiroirs livrés les derniers jours de mars 2026 ?",
        "Combien avons-nous vendu en mars 2026 et le mois précédent ?",
        "Combien de tiroirs livrés au début du mois de mars 2026 ?",
        "Quelle commande a été passée en mars 2026 chez Wood Corner ?",
        "Quelles commandes de mars passées chez Wood Corner sont arrivées en retard ?",
        "Quel jour avons-nous livré le plus de tiroirs en mars 2026, et combien ce jour-là ?",
    ],
)
def test_a_period_written_in_full_is_not_relative(question):
    assert corrections.relative_phrase(question) is None


def checked(tmp_path, *, dev=(), test=(), **changes):
    """``check_corrections`` on one line, then the keys of the two sets of the evaluation."""
    keys = [frozenset(map(corrections.question_key, texts)) for texts in (dev, test)]
    corrections.check_corrections(loaded(tmp_path, line(**changes)), dev=keys[0], test=keys[1])


@pytest.mark.parametrize(
    "question",
    [
        "Combien avons-nous vendu le mois précédent ?",
        "Combien avons-nous vendu le mois précédent par rapport à 2025 ?",
        "Combien avons-nous vendu les 30 jours écoulés ?",
        "Que doit-on recevoir dans 3 jours ?",
        "Que doit-on recevoir d'ici deux semaines ?",
        "Que doit-on recevoir d'ici la fin du mois ?",
        "Combien de livraisons lundi passé ?",
        "Combien avons-nous vendu cet été ?",
        "Pour chaque mois, quelle hausse par rapport au mois précédent ?",  # of the row before
        "Combien de commandes de 2026 ont été livrées dans les 7 jours ?",  # a delay
        "Combien avons-nous vendu en mars ?",
    ],
)
def test_a_phrase_that_may_be_relative_is_a_caution_never_a_refusal(question):
    """Only the reviewer can tell « dans les 7 jours » after the order from the 7 days to come."""
    assert corrections.relative_phrase(question) is None
    [caution] = corrections.cautions(question, SQL)
    assert "current_date" in caution
    assert corrections.cautions(question, f"{SQL} and jour < current_date") == []


def test_a_query_that_only_joins_the_companies_does_not_filter_them():
    question = "Combien de boîtes livrées à Chicago en mars 2026 ?"
    joined = (
        "select sum(v.quantite_livree) as q from v_ventes_jour v "
        "join v_stock_niveau s on s.article_id = v.article_id and s.societe_id = v.societe_id"
    )
    assert "societe_id" in corrections.cautions(question, joined)[0]
    by_company = "select societe_id, sum(quantite_livree) as q from v_ventes_jour group by societe_id"
    for kept in (f"{joined} where v.societe_id = 3", by_company):  # the companies are told apart
        assert corrections.cautions(question, kept) == []


LAST_MONTH = {"question": "Combien de tiroirs livrés le mois dernier ?"}


def test_a_relative_period_needs_the_day_of_the_query(tmp_path):
    written = f"{SQL} and jour >= date '2026-11-01' and jour < date '2026-12-01'"
    with pytest.raises(corrections.InvalidCorrection, match="current_date"):
        checked(tmp_path, **LAST_MONTH, sql=written)
    with pytest.raises(corrections.InvalidCorrection, match="current_date"):
        checked(tmp_path, **LAST_MONTH)  # every month: wrong too
    day = "date_trunc('month', current_date)"
    checked(tmp_path, **LAST_MONTH, sql=f"{SQL} and jour >= {day} - interval '1 month' and jour < {day}")


@pytest.mark.parametrize("day", ["date '2026-12-16'", "'2026-12-16'", "cast('2026-12-16' as date)"])
def test_the_stock_of_today_needs_no_date(tmp_path, day):
    """The views of the present state hold no date: nothing is written in hard in the query."""
    today = {"question": "Combien de tiroirs en stock aujourd'hui ?", "vues": ["v_stock_niveau"]}
    checked(tmp_path, **today, sql="select sum(stock_en_main) as stock from v_stock_niveau")
    due = {"question": "Que doit-on recevoir aujourd'hui ?", "vues": ["v_commandes_en_cours"]}
    sql = f"select commande from v_commandes_en_cours where type = 'achat' and date_prevue = {day}"
    with pytest.raises(corrections.InvalidCorrection, match="current_date"):
        checked(tmp_path, **due, sql=sql)


# --- The other rules (decisions 2 and 4) -----------------------------------------------------------


@pytest.mark.parametrize("companies", [(4,), (1, 4), (1, 1)])
def test_a_correction_the_file_would_refuse_is_refused_before_it_is_written(companies):
    """Written, it would stop the service at its next start: the file holds the companies 1 to 3 only."""
    question = corrections.new_question(
        "Une question ?", SQL, companies, author="utilisateur", note="", known=[]
    )
    added = corrections.Correction(question, "exemple", "registre", 3, date(2026, 12, 16))
    with pytest.raises(corrections.InvalidCorrection, match="sociétés"):
        corrections.check_addition(added, [], dev=frozenset(), test=frozenset())


@pytest.mark.parametrize("question", ["Et en novembre 2026 ?", "Et, en novembre 2026 ?"])
def test_a_follow_up_left_incomplete_is_refused(tmp_path, question):
    """Its rewriting failed: served, its query would answer « Et en novembre ? » whatever came before."""
    with pytest.raises(corrections.InvalidCorrection, match="question de suite"):
        checked(tmp_path, question=question)


def test_a_question_of_the_test_set_is_refused_without_quoting_it(tmp_path):
    question = line()["question"]
    with pytest.raises(corrections.InvalidCorrection, match="présente dans le jeu de test") as error:
        checked(tmp_path, test=[f"  {question.upper()}"])
    assert question not in str(error.value)


def test_a_development_question_is_served_but_never_evaluates(tmp_path):
    """The examples of C are the development questions: an evaluation on one would give it its answer."""
    checked(tmp_path, dev=[line()["question"]])
    with pytest.raises(corrections.InvalidCorrection, match="développement"):
        checked(tmp_path, dev=[line()["question"]], usage="evaluation")


@pytest.mark.parametrize(
    ("sql", "views"),
    [
        ("delete from v_ventes_jour", ["v_ventes_jour"]),
        ("select name from res_partner", ["v_ventes_jour"]),
        (SQL, ["v_stock_niveau"]),
        ("select 1 as un", []),
    ],
)
def test_a_query_the_sandbox_refuses_or_other_views_are_refused(tmp_path, sql, views):
    with pytest.raises(corrections.InvalidCorrection):
        checked(tmp_path, sql=sql, vues=views)


def test_the_real_file_keeps_every_rule():
    """No question of the test set, none twice, none both example and evaluation, every query analysed."""
    found = corrections.load_corrections()
    sets = [
        frozenset(corrections.question_key(question.question) for question in evaluation.load_questions(path))
        for path in (systems.DEV, TEST)
    ]
    corrections.check_corrections(found, dev=sets[0], test=sets[1])
    raw = systems.CORRECTIONS.read_bytes()
    assert b"\r" not in raw and (not raw or raw.endswith(b"\n"))
    ids = {question.id for path in (systems.DEV, TEST) for question in evaluation.load_questions(path)}
    shared = len(ids & {correction.question.id for correction in found})
    assert shared == 0, "un identifiant est aussi celui d'une question du jeu"


@pytest.mark.parametrize(
    ("sql", "warned"),
    [
        (
            "select article, sum(quantite_livree) as q from v_ventes_jour group by article order by q desc",
            True,
        ),
        ("select v.article, sum(v.quantite_livree) as q from v_ventes_jour v group by v.article", True),
        (
            "select article, reference, sum(quantite_livree) as q from v_ventes_jour "
            "group by article, reference",
            False,
        ),
        (
            "select article_id, article, sum(quantite_livree) as q from v_ventes_jour group by 2, article_id",
            False,
        ),
        ("select sum(quantite_livree) as q from v_ventes_jour where article = 'Chaise de conférence'", False),
        ("select fournisseur, count(*) as n from v_achats_lignes group by fournisseur", False),
        # Review of the PR: each select apart, and an alias of the select list as the column it names.
        (
            "with t as (select article_id, article, sum(quantite_livree) as q from v_ventes_jour "
            "group by article_id, article) select article, sum(q) as q from t group by article",
            True,
        ),
        ("select article as nom, sum(quantite_livree) as q from v_ventes_jour group by nom", True),
        (
            "select article_id as id, article as nom, sum(quantite_livree) as q from v_ventes_jour "
            "group by 1, nom",
            False,
        ),
    ],
)
def test_a_query_grouped_by_the_name_of_an_article_alone_is_warned_about(sql, warned):
    """Suite of the review of HITL-04: E-COM12 and E-COM13 bear the same name, and would be added together."""
    question = "Quels sont les 3 articles les plus livrés en 2025 ?"
    found = [caution for caution in corrections.cautions(question, sql) if "article_id" in caution]
    assert len(found) == warned, found
