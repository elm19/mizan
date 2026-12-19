"""Coverage of the development set by the shared catalogue (plan CP-05, lot 5, decision 3).

``eval/catalogue/couverture-dev.json`` gives, for each development question the catalogue covers, the call
that answers it. Without a base, in the CI: each id is an id of ``dev.jsonl`` and each call names an entry.
Marked odoo, read only on ``mizan20_hist``: each call, rendered with the lexicon read by the sandbox and
anchored in its question, gives the expected result of its question again by the official comparison. Only
the expected results of the development ids are read.
"""

import importlib.util
import json
import os
from pathlib import Path

import pytest
from mizan_text2sql import catalog, evaluation, sandbox
from mizan_text2sql.evaluation import Table
from psycopg.conninfo import make_conninfo

EVAL = Path(__file__).resolve().parents[1]
COVERAGE = EVAL / "catalogue" / "couverture-dev.json"
DEV = EVAL / "text2sql" / "dev.jsonl"


def coverage() -> dict:
    return json.loads(COVERAGE.read_bytes().decode("utf-8"))


def test_each_id_of_the_coverage_is_a_development_id_with_a_call_of_the_catalogue():
    calls = coverage()
    dev = {question.id: question for question in evaluation.load_questions(DEV)}
    assert calls and set(calls) <= set(dev)
    for qid, call in calls.items():
        assert set(call) == {"fonction", "arguments"}, qid
        assert call["fonction"] in catalog.CATALOG, qid
        assert dev[qid].answerable, qid  # a question without answer is right only by an abstention


def test_the_coverage_is_utf8_with_lf_one_line_per_question_sorted_by_id():
    raw = COVERAGE.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n")
    calls = coverage()
    assert list(calls) == sorted(calls)
    assert raw.decode("utf-8").count("\n") == len(calls) + 2  # the braces, then a line per question


def _jeu():
    spec = importlib.util.spec_from_file_location("jeu_text2sql", EVAL / "scripts" / "jeu_text2sql.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.odoo
@pytest.mark.skipif(
    os.environ.get("MIZAN_ODOO_TESTS") != "1",
    reason="needs the local Odoo 20 instance and MIZAN_COPILOT_DSN: MIZAN_ODOO_TESTS=1",
)
def test_each_call_of_the_coverage_gives_the_expected_result_again_on_mizan20_hist():
    """Read only: the lexicon and the calls through the sandbox, as the copilot's role."""
    jeu = _jeu()
    dev = {question.id: question for question in evaluation.load_questions(DEV)}
    expected = jeu.load_expected(jeu.EXPECTED)
    base, fingerprint = expected["base"], expected["empreinte"]
    results = {qid: expected["resultats"][qid] for qid in dev if qid in expected["resultats"]}
    del expected  # the expected results of the test are never kept
    assert not evaluation.fingerprint_differences(fingerprint, jeu.fingerprint(base))
    dsn = make_conninfo(sandbox.copilot_dsn(), dbname=base)  # never printed: it holds the password

    def run(sql, companies):
        return sandbox.run(sql, list(companies), dsn=dsn)

    lexicon = catalog.Lexicon.read(run)
    wrong = []
    for qid, call in coverage().items():
        question = dev[qid]
        found = results[qid]
        table = Table(found["colonnes"], [tuple(row) for row in found["lignes"]])
        sql = catalog.render(
            catalog.Call(call["fonction"], call["arguments"]), lexicon, question=question.question
        )
        result = run(sql, question.companies)
        if not evaluation.same_result(table, result, ordered=question.ordered):
            wrong.append(qid)
    assert wrong == []
