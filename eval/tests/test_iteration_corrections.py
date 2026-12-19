"""One iteration of the loop of the copilot (plan HITL-04, lot 1, decisions 7 and 8).

Without a base, a container nor a model in the CI: a fake service and a fake sandbox. The test set is compared
by the code only. The test marked odoo runs each reference on ``mizan20_hist``, read only.
"""

import importlib.util
import os
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import pytest
import yaml
from mizan_text2sql import corrections, evaluation, llm, sandbox, systems
from mizan_text2sql.evaluation import Table
from mizan_text2sql.service import registry

EVAL = Path(__file__).resolve().parents[1]
DAY = date(2026, 12, 17)


def load_script():
    path = EVAL / "scripts" / "iteration_corrections.py"
    spec = importlib.util.spec_from_file_location("iteration_corrections", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = load_script()
ITEMS = script.load_set()


# --- The set, committed before any measure (decision 7) -----------------------------------------


def test_the_set_holds_20_questions_and_two_twins_of_each():
    asked = [item.id for item in ITEMS if item.parent is None]
    assert len(asked) == 20 and len(ITEMS) == 60
    assert all(
        [item.id for item in ITEMS if item.parent == name] == [f"{name}-a", f"{name}-b"] for name in asked
    )
    raw = script.SET.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n")
    for item in ITEMS:
        evaluation._check_references(item.question)  # the rules of the references of the development set
        assert item.question.author == "executant"  # written by the session, never by a buyer
        assert corrections.relative_phrase(item.question.question) is None  # its dates in full


def test_no_question_of_the_set_is_one_of_the_development_nor_of_the_test():
    keys = [corrections.question_key(item.question.question) for item in ITEMS]
    assert len(set(keys)) == len(keys)
    for path in (systems.DEV, systems.DEV.with_name("test.jsonl")):
        known = {corrections.question_key(question.question) for question in evaluation.load_questions(path)}
        assert len(known & set(keys)) == 0, path.name


# --- A registry and a service of its own (decision 7) --------------------------------------------


def test_the_iteration_never_reaches_the_registry_of_the_station():
    found = script.environment("jeton", "mot-de-passe")
    assert (found["MIZAN_REGISTRY_HOST"], found["MIZAN_REGISTRY_PASSWORD"]) == ("127.0.0.1", "mot-de-passe")
    assert found["MIZAN_REGISTRY_PORT"] not in (str(registry.DEFAULT_PORT), "5433")
    assert found["MIZAN_COPILOT_TOKEN"] == "jeton" and found["MIZAN_COPILOT_DB"] == "mizan20_hist"
    assert (found["MIZAN_COPILOT_MODE"], found["MIZAN_OLLAMA_HOST"]) == ("local", "http://127.0.0.1:11435")
    assert found["MIZAN_COPILOT_ENGINE"] == "fonctions-qwen7b-propositions"  # the engine served
    assert script.SERVICE_PORT != 8010
    compose = yaml.safe_load(script.COMPOSE.read_bytes())
    assert compose["name"] == script.PROJECT != "mizan-copilote"
    [service] = compose["services"].values()
    assert service["image"] == "postgres:16.15" and "container_name" not in service
    assert service["ports"] == [f"127.0.0.1:{found['MIZAN_REGISTRY_PORT']}:5432"]
    assert service["environment"]["POSTGRES_PASSWORD"].startswith("${MIZAN_REGISTRY_PASSWORD:?")


def test_an_outage_of_the_service_is_no_verdict_and_an_abstention_is_no_query():
    replies = [(503, {"detail": "occupé"}), (200, {"abstained": True, "sql": None, "confidence": 0.2})]
    sent = []

    def call(path, body):
        sent.append((path, body))
        return replies[len(sent) - 1]

    service = script.AskedService(call)
    with pytest.raises(llm.LlmUnavailable):
        service.answer("Une question ?", [1])
    assert service.answer("Une question ?", [1, 3]) is None and service.last_confidence == 0.2
    assert sent[1] == (
        "/v1/ask",
        {"question": "Une question ?", "user_login": "demonstration", "company_ids": [1, 3]},
    )


# --- Report, review, ask again (decision 7) --------------------------------------------------------


class Service:
    """A fake service: the query of each question, from the engine, then from the reviewed corrections."""

    def __init__(self, answers: dict, reviewed: dict) -> None:
        self.answers, self.reviewed, self.reports = answers, reviewed, []

    def answer(self, question, companies):
        sql = self.reviewed.get(question, self.answers[question])
        engine = "requete-relue" if question in self.reviewed else "moteur"
        self.last_answer = {"answer_id": f"r-{question}", "engine": engine, "latency_s": 0.5}
        self.last_confidence = 0.6
        return sql

    def report(self, sql):
        self.reports.append((self.last_answer["answer_id"], sql))
        return len(self.reports)


def test_each_wrong_answer_or_abstention_is_reported_reviewed_then_asked_again():
    items = [item for item in ITEMS if item.id in ("i-01", "i-02", "i-03")]
    right, wrong, silent = (item.question for item in items)
    expected = {item.id: Table(["n"], [(item.id,)]) for item in items}
    results = {item.question.sql: expected[item.id] for item in items} | {"faux": Table(["n"], [("x",)])}
    reviewed, lines = {}, []
    answers = {right.question: right.sql, wrong.question: "faux", silent.question: None}
    service = Service(answers, reviewed)

    @contextmanager
    def start():
        lines.append("service")
        yield service

    def review(number):
        answer_id, sql = service.reports[number - 1]
        reviewed[answer_id.removeprefix("r-")] = sql
        return f"n1-50{number}"

    def run(sql, companies):
        found = results[sql]
        return sandbox.Result(found.columns, found.rows, sql, 0.0, False)

    flagged = script.iterate(items, expected, start, review, lines.append, run=run)
    assert flagged == {"i-02": 1, "i-03": 2}  # the right answer is not reported
    assert [sql for _, sql in service.reports] == [wrong.sql, silent.sql]  # with the reference query
    kinds = [
        line if isinstance(line, str) else (line["type"], line["id"], line.get("verdict")) for line in lines
    ]
    assert kinds == [
        "service",
        ("question", "i-01", "juste"),
        ("question", "i-02", "faux"),
        ("question", "i-03", "abstention"),
        ("relecture", "i-02", None),
        ("relecture", "i-03", None),
        "service",  # started again: it reads the corrections at its start
        ("repose", "i-02", "juste"),
        ("repose", "i-03", "juste"),
    ]
    assert lines[2]["signalement"] == 1 and lines[1]["signalement"] is None
    assert lines[-1]["moteur"] == "requete-relue" and lines[1]["duree"] == 0.5


def test_the_twins_of_the_reported_questions_join_the_corrections_as_evaluations_only():
    found = script.twins_as_corrections(ITEMS, ["i-02"], [], DAY)
    assert [correction.question.question for correction in found] == [
        item.question.question for item in ITEMS if item.parent == "i-02"
    ]
    assert {(correction.usage, correction.origin, correction.report) for correction in found} == {
        ("evaluation", "iteration", None)
    }
    assert [correction.question.id for correction in found] == ["n1-501", "n1-502"]
    more = script.twins_as_corrections(ITEMS, ["i-01"], found, DAY)
    assert [correction.question.id for correction in more] == ["n1-503", "n1-504"]
    assert all("i-02" in correction.question.note for correction in found)


# --- The report (decision 8) -------------------------------------------------------------------------


def journals(verdicts: dict[str, tuple[bool, bool]]) -> tuple[list, list, list]:
    """The journal of an iteration with two questions reported, and those of C without and with them."""
    head = {"type": "entete", "commit": "abc1234", "date": "2026-12-17T10:00:00Z", "modeles": {"m": "d"}}
    head |= {"systeme": "s", "questions": 20}
    end = {"type": "fin", "date": "2026-12-17T11:00:00Z", "inventaire": True}
    iteration = [head]
    for item in ITEMS:
        if item.parent is None:
            wrong = item.id in ("i-01", "i-02")
            iteration.append(
                {
                    "type": "question",
                    "id": item.id,
                    "verdict": "faux" if wrong else "juste",
                    "juste": not wrong,
                    "duree": 20.0,
                    "confiance": 0.8,
                    "signalement": int(item.id[-1]) if wrong else None,
                }
            )
    for item_id in ("i-01", "i-02"):
        iteration.append(
            {
                "type": "repose",
                "id": item_id,
                "verdict": "juste",
                "juste": True,
                "duree": 0.2,
                "moteur": "requete-relue",
            }
        )
    measured = [
        [head]
        + [
            {
                "type": "question",
                "id": name,
                "juste": pair[rank],
                "verdict": "juste" if pair[rank] else "faux",
                "duree": 9.0,
            }
            for name, pair in verdicts.items()
        ]
        + [end]
        for rank in (0, 1)
    ]
    return [*iteration, end], *measured


def test_the_report_gives_every_figure_of_decision_8():
    verdicts = {
        "i-01-a": (False, True),
        "i-01-b": (False, True),
        "i-02-a": (True, True),
        "i-02-b": (True, False),
    }
    text = script.report(ITEMS, *journals(verdicts))
    for row in (
        "| Questions posées | 20 |",
        "| Réponses fausses ou abstentions, signalées | 2 |",
        "| Justes quand on les repose | 2 sur 2 |",
        "| Durée médiane avant la relecture | 20,0 s |",
        "| Durée médiane après la relecture | 0,2 s |",
        "| Jumelles justes sans les corrections | 2 sur 4 |",
        "| Jumelles justes avec les corrections | 3 sur 4 |",
        "| Justes avec les corrections seulement | 2 |",
        "| Justes sans les corrections seulement | 1 |",
        "| p de McNemar exact, apparié | 1,000 |",
    ):
        assert row in text, row
    introduction = text.partition("\n## ")[0]
    assert "écrites par le projet" in introduction and "pas par un acheteur" in introduction
    assert "déjà relues" in introduction and "ne change pas" in introduction


def test_a_small_figure_is_never_written_as_zero():
    """16 twins won and 1 lost: p is 0,0003, not 0,000; a reviewed query answers in 0,03 s, not in 0,0 s."""
    won = {f"i-{number:02}-{letter}": (False, True) for number in range(1, 9) for letter in "ab"}
    iteration, *measured = journals({**won, "i-09-a": (True, False)})
    iteration = [line | {"duree": 0.028} if line["type"] == "repose" else line for line in iteration]
    text = script.report(ITEMS, iteration, *measured)
    assert "| p de McNemar exact, apparié | < 0,001 |" in text
    assert "| Durée médiane après la relecture | 0,03 s |" in text


def test_a_question_asked_again_without_an_answer_is_reported_as_wrong():
    """An error of the service when it is asked again: no duration, and still a report."""
    iteration, *measured = journals({"i-01-a": (True, True)})
    lost = {"verdict": "erreur du système", "juste": False, "duree": None, "moteur": None}
    iteration = [line | lost if line["type"] == "repose" else line for line in iteration]
    text = script.report(ITEMS, iteration, *measured)
    assert "| Justes quand on les repose | 0 sur 2 |" in text
    assert "| Durée médiane après la relecture | — |" in text


def test_an_unfinished_iteration_gives_no_report():
    iteration, without, with_ = journals({"i-01-a": (True, True)})
    with pytest.raises(SystemExit, match="inachev"):
        script.report(ITEMS, iteration[:-1], without, with_)


# --- The references, on the base ---------------------------------------------------------------------


@pytest.mark.odoo
@pytest.mark.skipif(os.environ.get("MIZAN_ODOO_TESTS") != "1", reason="MIZAN_ODOO_TESTS=1")
def test_each_reference_is_read_by_a_second_query_on_the_base():
    assert script.verify() == []
