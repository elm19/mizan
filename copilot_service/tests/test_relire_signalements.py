"""The review of a report from the command line (plan HITL-04, lot 1, decisions 1 to 4).

The registry is real, on a base of its own (fixture ``registry_dsn``); the sandbox and the two sets of the
evaluation are fakes. Each refusal leaves the registry and the file as they were.
"""

import importlib.util
import json
import uuid
from dataclasses import replace
from datetime import date
from pathlib import Path

import psycopg
import pytest
from mizan_text2sql import corrections, sandbox
from mizan_text2sql.service import registry

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "relire_signalements.py"
SERVED = "select sum(quantite_nette) as quantite from v_ventes_jour"
CORRECTED = "select sum(quantite_livree) as quantite from v_ventes_jour where reference = 'E-COM08'"
QUESTION = "Combien de boîtes (E-COM08) avons-nous livrées ?"
ENTRY = registry.QueryEntry(
    id=uuid.UUID(int=1),
    user_login="acheteur.confidentiel",
    company_ids=[1, 3],
    question="Et les boîtes (E-COM08) ?",
    preset_id=None,
    proposal_id=None,
    engine="fonctions-qwen7b-propositions",
    model="m",
    views=["v_ventes_jour"],
    sql=SERVED,
    majority_sql=SERVED,
    confidence=0.8,
    abstained=False,
    row_count=1,
    latency_s=20.0,
    code_commit="abc1234",
    error=None,
    previous_question="Combien de tiroirs avons-nous livrés ?",
    understood_question=QUESTION,
)


def load_script():
    spec = importlib.util.spec_from_file_location("relire_signalements", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Desk:
    """A registry with reports, a file of corrections, and the tool run on them."""

    def __init__(self, dsn: str, folder: Path, monkeypatch, capsys) -> None:
        self.registry = registry.Registry(dsn)
        self.registry.migrate()
        self.dsn, self.file, self.capsys = dsn, folder / "corrections.jsonl", capsys
        self.file.write_bytes(b"")
        self.script = load_script()
        self.runs: list[tuple[str, list[int]]] = []
        self.error: Exception | None = None
        self.sets = {"dev": frozenset(), "test": frozenset()}
        monkeypatch.setattr(self.script.registry, "registry_dsn", lambda: dsn)
        monkeypatch.setattr(self.script, "views_sandbox", lambda: self.run)
        monkeypatch.setattr(self.script, "question_sets", lambda: self.sets)
        monkeypatch.setattr(self.script.systems, "CORRECTIONS", self.file)
        monkeypatch.setattr(self.script, "utc_today", lambda: date(2026, 12, 16))

    def run(self, sql, companies):
        self.runs.append((sql, list(companies)))
        if self.error is not None:
            raise self.error
        rows = [(f"valeur-{number}",) for number in range(12)]
        return sandbox.Result(["quantite"], rows, sql, 0.0, False)

    def report(self, *, verdict="erronee", corrected_sql=CORRECTED, comment=None, **changes) -> int:
        entry = replace(ENTRY, id=uuid.uuid4(), **changes)
        self.registry.log_query(entry)
        return self.registry.add_correction(
            entry.id, user_login="signaleur", verdict=verdict, corrected_sql=corrected_sql, comment=comment
        )

    def __call__(self, *arguments) -> tuple[int, str]:
        status = self.script.main([str(argument) for argument in arguments])
        printed = self.capsys.readouterr()
        return status, printed.out + printed.err

    def state(self) -> tuple:
        """The reviews of the registry and the file: what a refusal must leave as it was."""
        with psycopg.connect(self.dsn) as connection:
            reviews = connection.execute(
                "select id, review_status, reviewed_at, reviewed_by, review_note from correction order by id"
            ).fetchall()
        return reviews, self.file.read_bytes()


@pytest.fixture
def desk(registry_dsn, tmp_path, monkeypatch, capsys):
    return Desk(registry_dsn, tmp_path, monkeypatch, capsys)


# --- lister --------------------------------------------------------------------------------


def test_the_list_shows_both_queries_and_ten_rows_of_each_and_writes_nothing(desk):
    number = desk.report(comment="Les boîtes seulement.")
    before = desk.state()
    status, printed = desk("lister")
    assert status == 0 and desk.state() == before
    for text in (f"Signalement {number}", QUESTION, SERVED, CORRECTED, "Les boîtes seulement.", "1, 3"):
        assert text in printed
    assert desk.runs == [(SERVED, [1, 3]), (CORRECTED, [1, 3])]  # under the companies of the answer
    assert printed.count("valeur-9") == 2 and "valeur-10" not in printed
    assert "acheteur.confidentiel" not in printed and "signaleur" not in printed


def test_the_list_shows_the_question_before_a_follow_up(desk):
    """The reviewer judges whether the question understood can be read alone."""
    desk.report()
    _, printed = desk("lister")
    assert ENTRY.previous_question in printed


def test_a_question_asked_after_another_and_left_as_typed_is_warned_about(desk):
    """« Seulement les 2 premiers », its rewriting failed, or a complete question: the reviewer tells."""
    number = desk.report(question="Seulement les 2 premiers", understood_question="Seulement les 2 premiers")
    _, printed = desk("lister")
    assert "Attention" in printed and "se comprend seule" in printed
    _, printed = desk("accepter", number, "--usage", "exemple")
    assert "se comprend seule" in printed
    desk.report()  # rewritten in full
    assert "se comprend seule" not in desk("lister")[1]


def test_the_list_works_on_a_registry_of_before_the_review(desk):
    """The service migrates its registry when it starts: the list, which writes nothing, does not wait."""
    desk.report()
    with psycopg.connect(desk.dsn) as connection:
        connection.execute("alter table correction drop column reviewed_by, drop column review_note")
        connection.execute("alter table query_log drop column odoo_call")
    status, printed = desk("lister")
    assert status == 0 and QUESTION in printed


def test_the_list_migrates_nothing_on_a_registry_whose_last_migrations_are_not_applied(desk):
    """Suite of the review of HITL-04: before the service starts again after a merge, the list still reads the
    registry, and writes nothing to it, not even its migrations."""
    desk.report(comment="Les boîtes seulement.")
    with psycopg.connect(desk.dsn) as connection:
        connection.execute("alter table correction drop column reviewed_by, drop column review_note")
        connection.execute("alter table query_log drop column odoo_call")
        connection.execute("delete from schema_version where version >= 3")

    def versions():
        with psycopg.connect(desk.dsn) as connection:
            return [row[0] for row in connection.execute("select version from schema_version order by 1")]

    before = versions()
    status, printed = desk("lister")
    assert status == 0 and QUESTION in printed and "Les boîtes seulement." in printed
    assert before == versions() == [1, 2]


def test_accepting_migrates_a_registry_of_before_the_review_but_a_refusal_does_not(desk):
    """After the merge, the tool may run before the service starts again and migrates its registry."""
    number = desk.report()
    with psycopg.connect(desk.dsn) as connection:
        connection.execute("alter table correction drop column reviewed_by, drop column review_note")
        connection.execute("alter table query_log drop column odoo_call")
        connection.execute("delete from schema_version where version >= 3")

    def versions():
        with psycopg.connect(desk.dsn) as connection:
            return connection.execute("select count(*) from schema_version").fetchone()[0]

    desk.sets["test"] = frozenset([corrections.question_key(QUESTION)])
    assert desk("accepter", number, "--usage", "exemple")[0] == 1 and versions() == 2
    desk.sets["test"] = frozenset()
    assert desk("accepter", number, "--usage", "exemple")[0] == 0 and versions() == 4


def test_the_list_says_an_abstention_and_a_query_that_fails(desk):
    desk.report(sql=None, abstained=True)
    desk.error = sandbox.Refused(sandbox.Rule.DATABASE, "division par zéro")
    status, printed = desk("lister")
    assert status == 0 and "abstention" in printed and "division par zéro" in printed


CALL = 'POST /json/2/purchase.order/search_read {"domain": [["name", "=ilike", "P00012"]], "limit": 6}'
RECORD = {
    "question": "commande P00012",
    "understood_question": None,
    "previous_question": None,
    "engine": "json-2",
    "model": None,
    "views": [],
    "sql": None,
    "majority_sql": None,
    "odoo_call": CALL,
}


def test_the_list_shows_the_call_of_a_record_and_not_an_abstention(desk):
    """Plan CP-08, decision 7: a record has no SQL, and answered all the same."""
    desk.report(corrected_sql=None, comment="Ce n'est pas ma commande.", **RECORD)
    status, printed = desk("lister")
    assert status == 0 and "commande P00012" in printed and CALL in printed
    assert "abstention" not in printed and desk.runs == []


# --- accepter -------------------------------------------------------------------------------


def test_accepting_changes_the_status_and_writes_the_line(desk):
    number = desk.report()
    status, _ = desk("accepter", number, "--usage", "exemple", "--relecteur", "marc")
    assert status == 0
    reviews, written = desk.state()
    [(found, review, at, by, note)] = reviews
    assert (found, review, by, note) == (number, "acceptee", "marc", None) and at is not None
    assert b"\r" not in written
    assert [json.loads(text) for text in written.decode().splitlines()] == [
        {
            "id": "n1-501",
            "question": QUESTION,  # the question understood, not the follow-up typed
            "niveau": 1,
            "societes": [1, 3],
            "sql": CORRECTED,
            "ordre": False,
            "vues": ["v_ventes_jour"],
            "auteur": "utilisateur",
            "note": "",
            "usage": "exemple",
            "origine": "registre",
            "signalement": number,
            "relu_le": "2026-12-16",
        }
    ]
    assert b"acheteur" not in written and b"signaleur" not in written and b"marc" not in written
    assert desk.runs == [(CORRECTED, [1, 3])]


def test_the_query_is_that_of_the_file_else_of_the_report_else_the_one_served(desk, tmp_path):
    given = tmp_path / "requete.sql"
    given.write_bytes(b"select count(*) as n from v_ventes_jour;\n")
    first = desk.report()
    assert desk("accepter", first, "--usage", "exemple", "--sql", given)[0] == 0
    second = desk.report(
        verdict="correcte", corrected_sql=None, understood_question=None, question="Une autre ?"
    )
    assert desk("accepter", second, "--usage", "evaluation")[0] == 0
    found = corrections.load_corrections(desk.file)
    assert [correction.question.sql for correction in found] == [
        "select count(*) as n from v_ventes_jour",
        SERVED,
    ]
    assert [correction.usage for correction in found] == ["exemple", "evaluation"]
    assert [correction.question.id for correction in found] == ["n1-501", "n1-502"]


@pytest.mark.parametrize(
    ("sql", "level", "ordered"),
    [
        ("select reference from v_stock_niveau where stock_en_main < stock_min", 1, False),
        ("select article_id, sum(quantite_livree) as q from v_ventes_jour group by article_id", 2, False),
        ("select jour from v_ventes_jour order by jour desc", 1, True),
        ("select jour from v_ventes_jour order by jour desc, article_id limit 3", 1, False),
        (
            "select reference from v_stock_niveau where article_id in (select article_id from v_ventes_jour)",
            3,
            False,
        ),
    ],
)
def test_the_level_and_the_order_come_from_the_query(desk, sql, level, ordered):
    """The levels of the cahier by the form of the query; an order asked is a final one without a limit."""
    assert desk("accepter", desk.report(corrected_sql=sql), "--usage", "exemple")[0] == 0
    [found] = corrections.load_corrections(desk.file)
    assert (found.question.level, found.question.ordered) == (level, ordered)


def refused(desk: Desk, *arguments, saying: str) -> None:
    """The command is refused, says why, and changes neither the registry nor the file."""
    before = desk.state()
    status, printed = desk(*arguments)
    assert status == 1 and saying in printed, printed
    assert desk.state() == before


def test_a_query_that_the_sandbox_refuses_or_that_fails_is_refused(desk, tmp_path):
    given = tmp_path / "requete.sql"
    given.write_bytes(b"delete from v_ventes_jour")
    number = desk.report()
    refused(desk, "accepter", number, "--usage", "exemple", "--sql", given, saying="bac à sable")
    assert desk.runs == []
    desk.error = sandbox.Refused(sandbox.Rule.DATABASE, "division par zéro")
    refused(desk, "accepter", number, "--usage", "exemple", saying="division par zéro")


def test_a_question_of_the_test_set_is_refused(desk):
    desk.sets["test"] = frozenset([corrections.question_key(QUESTION)])
    refused(desk, "accepter", desk.report(), "--usage", "exemple", saying="présente dans le jeu de test")


def test_a_company_the_file_does_not_hold_is_refused(desk):
    """``/v1/ask`` takes any company; the service could no longer read such a line when it starts."""
    refused(desk, "accepter", desk.report(company_ids=[4]), "--usage", "exemple", saying="sociétés")


def test_a_file_that_cannot_be_written_is_told_and_leaves_the_report_to_review(desk, monkeypatch):
    def locked(source, target):
        raise PermissionError("ouvert par un autre programme")

    number = desk.report()
    monkeypatch.setattr(desk.script.os, "replace", locked)
    refused(desk, "accepter", number, "--usage", "exemple", saying="corrections.jsonl")
    assert [path.name for path in desk.file.parent.iterdir()] == ["corrections.jsonl"]


def test_a_line_that_could_not_be_taken_back_is_told(desk, monkeypatch):
    """The registry fails at its commit, then the file is locked: the line stays, the report is to review."""
    number, replace_file, calls = desk.report(), desk.script.os.replace, []

    def once(source, target):
        calls.append(target)
        if len(calls) > 1:
            raise PermissionError("ouvert par un autre programme")
        replace_file(source, target)

    def review(self, *arguments, before_commit=None, **options):
        before_commit()
        raise registry.RegistryError("écriture au registre en échec (OperationalError)")

    monkeypatch.setattr(desk.script.os, "replace", once)
    monkeypatch.setattr(registry.Registry, "review", review)
    status, printed = desk("accepter", number, "--usage", "exemple")
    assert status == 1 and "rien n'est écrit" not in printed
    assert "n1-501" in printed and "retirer" in printed


def test_a_missing_set_is_named(desk, monkeypatch):
    def missing():
        raise FileNotFoundError(2, "absent", "C:/jeu/dev.jsonl")

    monkeypatch.setattr(desk.script, "question_sets", missing)
    refused(desk, "accepter", desk.report(), "--usage", "exemple", saying="dev.jsonl")


def test_a_question_already_corrected_is_refused(desk):
    assert desk("accepter", desk.report(), "--usage", "exemple")[0] == 0
    again = desk.report(understood_question=QUESTION.upper())
    refused(desk, "accepter", again, "--usage", "evaluation", saying="déjà")


def test_a_relative_period_with_a_date_written_in_hard_is_refused(desk):
    number = desk.report(understood_question="Combien de boîtes livrées le mois dernier ?")
    refused(desk, "accepter", number, "--usage", "exemple", saying="current_date")


def test_a_report_without_a_right_query_is_refused(desk):
    refused(desk, "accepter", desk.report(corrected_sql=None), "--usage", "exemple", saying="--sql")
    silent = desk.report(verdict="correcte", corrected_sql=None, sql=None, abstained=True)
    refused(desk, "accepter", silent, "--usage", "exemple", saying="--sql")


def test_a_question_pre_remplie_is_refused(desk):
    """Its text, « cet article », depends on the form it is asked from: its query would serve any article."""
    number = desk.report(preset_id="couverture-stock", understood_question=None)
    refused(desk, "accepter", number, "--usage", "exemple", saying="pré-remplie")


def test_a_record_of_odoo_is_refused_even_with_a_query(desk):
    """No SQL is right for « commande P00012 »: kept, it would never be served, records being read first."""
    number = desk.report(**RECORD)
    refused(desk, "accepter", number, "--usage", "exemple", saying="fiche")
    assert desk("rejeter", number, "--motif", "Bonne fiche.")[0] == 0


@pytest.mark.parametrize("arguments", [("accepter", "--usage", "exemple"), ("rejeter", "--motif", "Non.")])
def test_a_report_unknown_or_already_reviewed_is_refused(desk, arguments):
    command, *options = arguments
    refused(desk, command, 999, *options, saying="inconnu")
    number = desk.report()
    assert desk("rejeter", number, "--motif", "Réponse juste.")[0] == 0
    refused(desk, command, number, *options, saying="déjà relu")


def test_a_registry_that_fails_leaves_the_file_as_it_was(desk, monkeypatch):
    number = desk.report()

    def review(self, *arguments, before_commit=None, **options):
        before_commit()
        raise registry.RegistryError("écriture au registre en échec (OperationalError)")

    monkeypatch.setattr(registry.Registry, "review", review)
    refused(desk, "accepter", number, "--usage", "exemple", saying="registre en échec")


def test_a_question_that_names_a_company_the_query_forgets_is_warned_about(desk):
    """Served to a user of both companies, a query without societe_id would add the other one."""
    asked = {"understood_question": "Combien de boîtes livrées à San Francisco en mars 2026 ?"}
    status, printed = desk("accepter", desk.report(**asked), "--usage", "exemple")
    assert status == 0 and "societe_id" in printed
    asked = {"understood_question": "Combien de boîtes livrées par la société 1 en mars 2026 ?"}
    filtered = f"{CORRECTED} and societe_id = 1"
    status, printed = desk("accepter", desk.report(corrected_sql=filtered, **asked), "--usage", "exemple")
    assert status == 0 and "societe_id" not in printed


def test_a_query_grouped_by_the_name_of_an_article_alone_is_warned_about(desk):
    """Suite of the review of HITL-04 (report no. 3): two articles of the same name would be added
    together."""
    by_name = "select article, sum(quantite_livree) as q from v_ventes_jour group by article order by q desc"
    number = desk.report(
        understood_question="Quels articles avons-nous le plus livrés en 2025 ?", corrected_sql=by_name
    )
    for command in (("lister",), ("accepter", number, "--usage", "exemple")):
        status, printed = desk(*command)
        assert status == 0 and "article_id" in printed.partition("Attention")[2], printed


@pytest.mark.parametrize(
    ("question", "sql", "saying"),
    [
        ("Combien de boîtes livrées en mars 2026 ?", f"{CORRECTED} and societe_id = 1", "societe_id"),
        ("Combien de boîtes livrées en mars ?", CORRECTED, "current_date"),
    ],
)
def test_a_query_right_for_one_user_or_one_year_only_is_warned_about(desk, question, sql, saying):
    """The company of the answer written in hard, or a month without its year: the list says so too."""
    number = desk.report(understood_question=question, corrected_sql=sql)
    for command in (("lister",), ("accepter", number, "--usage", "exemple")):
        status, printed = desk(*command)
        assert status == 0 and "Attention" in printed and saying in printed.partition("Attention")[2]


# --- rejeter --------------------------------------------------------------------------------


def test_rejecting_keeps_the_reason_and_writes_no_line(desk):
    number = desk.report()
    assert desk("rejeter", number, "--motif", "La réponse était juste.", "--relecteur", "marc")[0] == 0
    reviews, written = desk.state()
    assert [(row[0], row[1], row[3], row[4]) for row in reviews] == [
        (number, "rejetee", "marc", "La réponse était juste.")
    ]
    assert written == b"" and desk.runs == []
    with pytest.raises(SystemExit):
        desk("rejeter", number)  # without a reason


def test_a_reason_made_of_spaces_is_refused(desk):
    """Suite of the review of HITL-04: « --motif "   " » is no reason; nothing is written."""
    number = desk.report()
    refused(desk, "rejeter", number, "--motif", "   ", saying="motif")
    assert desk("rejeter", number, "--motif", " Doublon. ")[0] == 0
    reviews, _ = desk.state()
    assert [(row[1], row[4]) for row in reviews] == [("rejetee", "Doublon.")]


def test_an_unreachable_registry_is_told_without_quoting_it(desk, monkeypatch):
    dsn = "host=127.0.0.1 port=1 dbname=r user=mizan_registre password=secret-relecture-5f"
    monkeypatch.setattr(desk.script.registry, "registry_dsn", lambda: dsn)
    status, printed = desk("lister")
    assert status == 1 and "registre" in printed and "secret-relecture-5f" not in printed
