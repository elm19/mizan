"""Follow-up questions of the copilot: their set and its measures (plan CP-01, lot 2, decisions 15 and 16).

Without a base and without a model in the CI: a fake rewriting, a fake engine and a fake sandbox. The test
marked odoo runs each reference on ``mizan20_hist``, read only.
"""

import importlib.util
import json
import os
from collections import Counter
from pathlib import Path

import pytest
from mizan_text2sql import evaluation, llm, rewriting, sandbox
from mizan_text2sql.evaluation import Table

EVAL = Path(__file__).resolve().parents[1]
SCRIPT = EVAL / "scripts" / "suites_text2sql.py"


def load_script():
    spec = importlib.util.spec_from_file_location("suites_text2sql", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


suites = load_script()
DEV = suites.dev_questions()


# --- The set (decision 15) -------------------------------------------------------------


def test_the_set_holds_30_follow_ups_and_10_complete_questions():
    pairs = suites.load_pairs()
    kinds = Counter(pair.kind for pair in pairs)
    assert kinds.pop(suites.COMPLETE) == 10
    assert kinds.total() == 30 and set(kinds) == set(suites.KINDS) and min(kinds.values()) >= 2
    assert all(pair.previous in DEV for pair in pairs)
    assert len({pair.question.question for pair in pairs if pair.kind == suites.COMPLETE}) == 10
    raw = suites.PAIRS.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n") and raw.decode("utf-8").count("\n") == 40


def test_no_question_of_the_set_is_one_of_the_development_set():
    """The engine was tuned on them, and its answers of lot 1 are known."""
    asked = {evaluation.normalize(question.question) for question in DEV.values()}
    assert not [pair.id for pair in suites.load_pairs() if pair.complete in asked]


def line(**changes) -> dict:
    record = {
        "id": "s-01",
        "type": "periode",
        "precedente": "n1-007",
        "question": "Et en janvier 2026 ?",
        "complete": "Quel stock en janvier 2026 ?",
        "societes": [1, 3],
        "sql": "select sum(quantite_livree) as q from v_ventes_jour",
        "ordre": False,
        "vues": ["v_ventes_jour"],
        "note": "",
    }
    return {**record, **changes}


def write(path: Path, *records: dict) -> Path:
    path.write_bytes("".join(json.dumps(record) + "\n" for record in records).encode())
    return path


def test_a_line_of_the_set_gives_its_pair(tmp_path):
    (pair,) = suites.load_pairs(write(tmp_path / "s.jsonl", line()))
    assert (pair.id, pair.kind, pair.previous) == ("s-01", "periode", "n1-007")
    assert pair.complete == "Quel stock en janvier 2026 ?"
    assert pair.question.question == "Et en janvier 2026 ?" and pair.question.companies == (1, 3)


@pytest.mark.parametrize(
    "records",
    [
        [line(precedente="n1-999")],  # not a question of the development set
        [line(type="saison")],
        [line(id="x-01")],
        [line(id="c-01")],  # a follow-up named as a complete question
        [line(id="c-01", type="complete")],  # complete, but not left as it is
        [line(), line()],
        [line(question="")],
        [line(societes=[])],
        [line(inconnu=1)],
        [{key: value for key, value in line().items() if key != "note"}],
        [line(sql="select name from res_partner", vues=[])],
        [line(sql="select sum(quantite_livree) as q from v_ventes_jour where jour < current_date")],
        [line(vues=["v_stock_niveau"])],
    ],
)
def test_a_wrong_line_is_refused(tmp_path, records):
    with pytest.raises(suites.InvalidPair):
        suites.load_pairs(write(tmp_path / "s.jsonl", *records))


# --- The questions of the non-regression (decision 16, b) --------------------------------


def test_each_development_question_follows_another_one_drawn_once_for_all():
    drawn = suites.previous_questions(list(DEV.values()))
    assert drawn == suites.previous_questions(list(DEV.values()))
    assert list(drawn) == list(DEV) and len(drawn) == 88
    assert all(previous in DEV and previous != asked for asked, previous in drawn.items())
    assert len(set(drawn.values())) > 40  # drawn over the whole set


# --- A question measured ---------------------------------------------------------------


class Rewriter:
    def __init__(self, understood):
        self.understood = understood
        self.calls = []

    def rewrite(self, question, previous, *, today):
        self.calls.append((question, previous, today))
        return self.understood


class System:
    last_confidence = 0.8
    last_majority_sql = "select 1"

    def __init__(self, sql):
        self.sql = sql
        self.asked = []

    def answer(self, question, companies):
        self.asked.append(question)
        return self.sql


PAIR = suites.Pair(
    "s-01",
    "periode",
    "n1-007",
    evaluation.Question("s-01", "Et hier ?", 1, (1,), "select 1", False, ("v",), "executant", ""),
    "Quel stock hier ?",
)
TABLE = Table(["q"], [(1,)])


def ask(understood, sql="select 1", rows=((1,),)):
    rewriter, system = Rewriter(understood), System(sql)

    def run(query, companies):
        return sandbox.Result(["q"], list(rows), query, 0.0, False)

    judged = suites.ask(PAIR.question, "Quel stock ?", TABLE, rewriter, system, "dsn", run=run)
    return judged, rewriter, system


def test_the_engine_is_asked_the_question_understood_and_judged_on_the_reference():
    judged, rewriter, system = ask(rewriting.Understood("Quel stock hier ?"))
    assert rewriter.calls == [("Et hier ?", "Quel stock ?", suites.DAY)]
    assert system.asked == ["Quel stock hier ?"]
    assert (judged["id"], judged["juste"], judged["verdict"]) == ("s-01", True, "juste")
    assert (judged["ecrite"], judged["precedente"], judged["comprise"], judged["echec"]) == (
        "Et hier ?",
        "Quel stock ?",
        "Quel stock hier ?",
        None,
    )
    assert judged["duree_reecriture"] >= 0 and judged["duree"] >= 0
    wrong, *_ = ask(rewriting.Understood("Quel stock hier ?"), rows=[(2,)])
    assert wrong["juste"] is False


def test_a_model_out_of_reach_is_an_outage_and_any_other_failure_a_verdict():
    with pytest.raises(llm.LlmUnavailable):
        ask(rewriting.Understood("Et hier ?", rewriting.UNREACHABLE))
    for reason in (rewriting.EMPTY, rewriting.TOO_SLOW):  # the service answers the question as typed
        judged, _, system = ask(rewriting.Understood("Et hier ?", reason))
        assert judged["echec"] == reason and system.asked == ["Et hier ?"]


def test_a_rewriting_is_exact_up_to_its_case_accents_spaces_and_final_mark():
    assert suites.exact("quel stock hier", "Quel  stock hier ?")
    assert suites.exact("Quel est l’état du stock ?", "Quel est l'état du stock ?")
    assert not suites.exact("Quel stock avant-hier ?", "Quel stock hier ?")


# --- The report and the rule fixed in advance (decision 16) ------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "lost", "won", "automatic"),
    [
        (40, 40, 0, 0, True),
        (40, 36, 4, 0, True),  # fewer, but p = 0.125
        (40, 34, 6, 0, False),  # fewer, p = 0.031
        (40, 34, 10, 4, True),  # fewer, p = 0.18
        (40, 50, 0, 10, True),  # more
    ],
)
def test_the_rewriting_is_automatic_unless_it_loses_answers_significantly(
    before, after, lost, won, automatic
):
    ids = [f"q{n}" for n in range(60)]
    one = {qid: n < before for n, qid in enumerate(ids)}
    two = dict(one)
    for qid in ids[:lost]:
        two[qid] = False
    for qid in ids[before : before + won]:
        two[qid] = True
    found = suites.non_regression(one, two)
    assert (found.before, found.after, found.lost, found.won) == (before, after, lost, won)
    assert found.automatic is automatic


def test_the_non_regression_compares_the_same_questions():
    with pytest.raises(ValueError):
        suites.non_regression({"a": True, "b": True}, {"a": True})


def journal(*questions: dict, finished=True) -> list[dict]:
    head = {"type": "entete", "commit": "abc1234", "date": "2026-12-16T10:00:00Z", "modeles": {"m": "d"}}
    lines = [{**head, "systeme": suites.SYSTEM}, *({"type": "question", **asked} for asked in questions)]
    return [*lines, {"type": "fin", "date": "2026-12-16T11:00:00Z"}] if finished else lines


def judged(qid: str, right: bool, understood: str, **changes) -> dict:
    found = {
        "id": qid,
        "juste": right,
        "verdict": "juste" if right else "faux",
        "confiance": 0.8,
        "duree": 40.0,
        "ecrite": "Et hier ?",
        "precedente": "Quel stock ?",
        "comprise": understood,
        "echec": None,
        "duree_reecriture": 2.0,
        "fonctions": 17,
    }
    return {**found, **changes}


def test_the_report_gives_each_measure_of_decision_16_and_the_rule():
    pairs = [PAIR, suites.replace(PAIR, id="s-02"), suites.replace(PAIR, id="s-03")]
    typed = suites.replace(PAIR.question, question="Quel stock hier ?")
    pairs.append(suites.Pair("c-01", suites.COMPLETE, "n1-007", typed, "Quel stock hier ?"))
    followed = journal(
        judged("s-01", True, "Quel stock avant ?"),  # equivalent: the result of its reference
        judged("s-02", False, "Quel stock hier ?"),  # exact, the engine is wrong
        judged("s-03", False, "Quel fournisseur ?" + "x" * 220, fonctions=15, duree_reecriture=9.0),
        {
            "id": "c-01",
            "ecrite": "Quel stock hier ?",
            "precedente": "Quel stock ?",
            "comprise": "Quel stock hier ?",
            "echec": None,
            "duree_reecriture": 1.0,
        },
    )
    before = journal(judged("n1-001", True, ""), judged("n1-002", True, ""))
    after = journal(
        judged("n1-001", True, "Et hier ?"), judged("n1-002", False, "Autre ?", ecrite="Et toi ?")
    )
    text = suites.report(pairs, followed, after, before)
    for expected in (
        "| Suites justes | 1 sur 3 |",
        "| Réécritures exactes | 1 sur 3 |",
        "| Réécritures exactes ou équivalentes | 2 sur 3 |",
        "| Questions complètes laissées intactes | 1 sur 1 |",
        "| Réécritures de plus de 212 caractères | 1 sur 3 |",
        "| Justes au lot 1, sans question précédente | 2 sur 2 |",
        "| Justes avec une question précédente | 1 sur 2 |",
        "| p de McNemar exact, apparié | 1,000 |",
        "**La réécriture est automatique.**",
        "| `s-03` |",
    ):
        assert expected in text, expected


@pytest.mark.parametrize("part", ["suites", "non-regression"])
def test_the_report_refuses_an_unfinished_measure(part):
    whole = journal(judged("n1-001", True, "x"))
    journals = {"suites": whole, "non-regression": whole}
    journals[part] = journal(judged("n1-001", True, "x"), finished=False)
    with pytest.raises(SystemExit, match="inachev"):
        suites.report([], journals["suites"], journals["non-regression"], whole)


def test_neither_the_script_nor_its_tests_read_the_test_set():
    for path in (SCRIPT, Path(__file__)):
        text = path.read_text(encoding="utf-8")
        for name in ("att" + "endus.json", "test" + ".jsonl", "jeu.TE" + "ST", "load_" + "set("):
            assert name not in text, (path.name, name)


# --- On the base ------------------------------------------------------------------------------


@pytest.mark.odoo
@pytest.mark.skipif(
    os.environ.get("MIZAN_ODOO_TESTS") != "1",
    reason="needs the local Odoo 20 instance and MIZAN_COPILOT_DSN: MIZAN_ODOO_TESTS=1",
)
def test_each_reference_runs_and_differs_from_the_answer_of_the_previous_question():
    """A rewriting that kept the previous question would otherwise pass for a right one."""
    assert suites.verify() == []
