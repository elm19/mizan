"""Journal by question, resumption and guard of the test, in ``jeu_text2sql.py evaluer`` (plan QR2, lot 2).

Decisions 8 and 9, and suite S2 of the review of lot 1. Without a base, in the CI: the fake sandbox, psql and
git of ``test_jeu_text2sql.py`` stand for mizan20_hist and the repository, and the journals go to a temporary
directory. Each question judged adds one line at once; a cut evaluation resumes after the last question
judged and never asks one again; the test refuses to run without the choice of lot 1, on a journal that
exists, for a system out of lot 3, or for C-brut and its witness out of the questions with a ``sql_brut``.
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from mizan_text2sql import evaluation, hybrid, llm, sandbox

EVAL = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "helpers_jeu_text2sql", EVAL / "tests" / "test_jeu_text2sql.py"
)
helpers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(helpers)
SET, LIVREES = helpers.SET, helpers.LIVREES


@pytest.fixture
def script():
    return helpers.load_script()


@pytest.fixture
def base(script, monkeypatch, tmp_path):
    fake = helpers.FakeBase(script, monkeypatch, tmp_path)
    script.main(["verifier", "--base", "mizan20_hist"])
    monkeypatch.setattr(script, "raw_systems", lambda: frozenset())
    return fake


def split():
    """The development and test questions of the fake set, as the verifier wrote them."""
    return evaluation.split(evaluation.Question.from_record(record) for record in SET)


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_bytes().decode("utf-8").splitlines()]


class Asked:
    """A system that answers each question by the reference, and keeps the questions it was asked.

    ``stop_at`` cuts the evaluation, as a closed lid or a Ctrl+C would, when that question is asked.
    """

    def __init__(self, stop_at: str | None = None) -> None:
        self.references = {record["question"]: record["sql"] for record in SET}
        self.asked: list[str] = []
        self.stop_at = stop_at

    def answer(self, question, companies):
        if question == self.stop_at:
            raise KeyboardInterrupt
        self.asked.append(question)
        return self.references[question]


def use(script, monkeypatch, system) -> None:
    monkeypatch.setattr(script, "build_system", lambda *args, **kwargs: system)


# --- Journal (decision 8) ---------------------------------------------------------------------------------


def test_each_question_judged_adds_a_line_and_the_report_is_computed_from_the_journal(
    script, base, monkeypatch, capsys
):
    use(script, monkeypatch, Asked())
    capsys.readouterr()
    script.main(["evaluer", "--systeme", "regex", "--jeu", "test"])
    report = capsys.readouterr().out
    path = base.journals / "qr2-test" / "regex.jsonl"
    head, *questions, end = lines(path)
    assert head["type"] == "entete" and end["type"] == "fin"
    assert {key: head[key] for key in ("systeme", "jeu", "sous_ensemble", "commit")} == {
        "systeme": "regex",
        "jeu": "test",
        "sous_ensemble": "toutes",
        "commit": "abc1234",
    }
    assert head["code"] == script.run_code() and head["modeles"] == {} and head["date"].endswith("Z")
    _, test = split()
    assert [line["id"] for line in questions] == [question.id for question in test]
    keys = {"type", "id", "verdict", "juste", "souple", "repondu", "confiance", "majorite_juste", "requete"}
    keys |= {"duree", "jetons", "erreur", "branche", "raisons"}
    assert all(set(line) == keys for line in questions)
    answered = next(line for line in questions if line["id"].startswith("n1"))
    assert (answered["verdict"], answered["juste"], answered["souple"], answered["repondu"]) == (
        "juste",
        True,
        True,
        True,
    )
    assert answered["requete"] and answered["duree"] >= 0 and answered["erreur"] is None
    outcomes = script.outcomes_from_journal(lines(path), {q.id: q for q in test})
    assert [o.verdict for o in outcomes] == [line["verdict"] for line in questions]
    assert script.journal_report(path, test) == report


def test_a_line_is_written_before_the_next_question_is_asked(script, base, monkeypatch):
    path = base.journals / "qr2-test" / "regex.jsonl"
    seen = []

    class Watching(Asked):
        def answer(self, question, companies):
            seen.append(len(lines(path)) if path.exists() else 0)
            return super().answer(question, companies)

    use(script, monkeypatch, Watching())
    script.main(["evaluer", "--systeme", "regex", "--jeu", "test"])
    assert seen == [1, 2, 3]  # the header, then one more line by question judged


def test_a_cut_evaluation_resumes_after_the_last_question_judged_and_asks_none_again(
    script, base, monkeypatch, capsys
):
    _, test = split()
    use(script, monkeypatch, Asked(stop_at=test[1].question))
    with pytest.raises(KeyboardInterrupt):
        script.main(["evaluer", "--systeme", "regex", "--jeu", "test"])
    path = base.journals / "qr2-test" / "regex.jsonl"
    assert [line.get("id") for line in lines(path)] == [None, test[0].id]
    assert script.journal_state(path) == "inachevé"
    again = Asked()
    use(script, monkeypatch, again)
    capsys.readouterr()
    script.main(["evaluer", "--systeme", "regex", "--jeu", "test", "--reprendre"])
    assert again.asked == [question.question for question in test[1:]]  # the first is never asked again
    written = lines(path)
    assert [line["type"] for line in written] == [
        "entete",
        "question",
        "reprise",
        "question",
        "question",
        "fin",
    ]
    assert [line["id"] for line in written if line["type"] == "question"] == [q.id for q in test]
    assert script.journal_state(path) == "achevé"
    assert helpers.accuracy_row("**Total**", 3, 3) in capsys.readouterr().out  # the three, from the journal


@pytest.mark.parametrize(
    ("changed", "message"),
    [
        ({"code": "autre"}, "code"),
        ({"systeme": "abstention"}, "système"),
        ({"jeu": "dev"}, "jeu"),
        ({"sous_ensemble": "sql-brut"}, "sous-ensemble"),
    ],
)
def test_a_resumption_is_refused_if_the_code_the_system_the_set_or_the_subset_differ(
    script, base, monkeypatch, changed, message
):
    _, test = split()
    use(script, monkeypatch, Asked(stop_at=test[1].question))
    with pytest.raises(KeyboardInterrupt):
        script.main(["evaluer", "--systeme", "regex", "--jeu", "test"])
    path = base.journals / "qr2-test" / "regex.jsonl"
    head, *rest = lines(path)
    path.write_bytes("".join(json.dumps(line) + "\n" for line in [{**head, **changed}, *rest]).encode())
    again = Asked()
    use(script, monkeypatch, again)
    with pytest.raises(SystemExit, match=message):
        script.main(["evaluer", "--systeme", "regex", "--jeu", "test", "--reprendre"])
    assert again.asked == []


MODEL = "qwen2.5-coder:7b-instruct-q4_K_M"


class AskedLocally(Asked):
    """``Asked``, with a local model, whose digest ``model_ids`` reads from Ollama's tags."""

    def __init__(self, stop_at: str | None = None) -> None:
        super().__init__(stop_at)
        self.pipeline = SimpleNamespace(client=Counting(), model=MODEL)


@pytest.mark.parametrize(("again", "refused"), [("dae161e27b0e", False), ("0a1b2c3d4e5f", True)])
def test_a_resumption_compares_the_digest_of_each_model_not_only_its_name(
    script, base, monkeypatch, again, refused
):
    """Suite S9 of QR2: the same name of model, pulled again with another digest, is another model."""
    _, test = split()
    digest = {"now": "dae161e27b0e" + "0" * 52}
    monkeypatch.setattr(script, "ollama_tags", lambda host: [{"name": MODEL, "digest": digest["now"]}])
    use(script, monkeypatch, AskedLocally(stop_at=test[1].question))
    with pytest.raises(KeyboardInterrupt):
        script.main(["evaluer", "--systeme", "regex", "--jeu", "test"])
    digest["now"] = again + "0" * 52
    resumed = AskedLocally()
    use(script, monkeypatch, resumed)
    if refused:
        with pytest.raises(SystemExit, match="modèles différents"):
            script.main(["evaluer", "--systeme", "regex", "--jeu", "test", "--reprendre"])
        assert resumed.asked == []
        return
    script.main(["evaluer", "--systeme", "regex", "--jeu", "test", "--reprendre"])
    assert resumed.asked == [question.question for question in test[1:]]


def test_a_resumption_needs_an_unfinished_journal(script, base, monkeypatch):
    use(script, monkeypatch, Asked())
    with pytest.raises(SystemExit, match="aucun journal"):
        script.main(["evaluer", "--systeme", "regex", "--jeu", "dev", "--reprendre"])
    script.main(["evaluer", "--systeme", "regex", "--jeu", "dev"])
    with pytest.raises(SystemExit, match="achevé"):
        script.main(["evaluer", "--systeme", "regex", "--jeu", "dev", "--reprendre"])


def test_on_the_development_set_a_new_evaluation_replaces_the_journal(script, base, monkeypatch):
    use(script, monkeypatch, Asked())
    script.main(["evaluer", "--systeme", "regex", "--jeu", "dev"])
    script.main(["evaluer", "--systeme", "regex", "--jeu", "dev"])
    dev, _ = split()
    written = lines(base.journals / "qr2-dev" / "regex.jsonl")
    assert [line["type"] for line in written] == ["entete", *["question"] * len(dev), "fin"]


def test_an_error_of_the_system_keeps_the_class_of_its_exception_never_its_message(script, base, monkeypatch):
    """Review of lot 1, suite S2."""

    class Failing:
        def answer(self, question, companies):
            raise llm.LlmTimeout("Ollama n'a pas répondu en 300 s, secret")

    use(script, monkeypatch, Failing())
    script.main(["evaluer", "--systeme", "regex", "--jeu", "test"])
    text = (base.journals / "qr2-test" / "regex.jsonl").read_bytes().decode("utf-8")
    questions = [json.loads(line) for line in text.splitlines()][1:-1]
    assert {(line["verdict"], line["erreur"]) for line in questions} == {("erreur du système", "LlmTimeout")}
    assert "secret" not in text and "300 s" not in text


# --- Outages of the infrastructure (decision of Marc, review before the PR of lot 2) ------------------------


class DownAt(Asked):
    """Answers as ``Asked``, but the infrastructure fails with ``outage`` when ``question`` is asked."""

    def __init__(self, question: str, outage: Exception) -> None:
        super().__init__()
        self.question, self.outage = question, outage

    def answer(self, question, companies):
        if question == self.question:
            raise self.outage
        return super().answer(question, companies)


@pytest.mark.parametrize(
    "outage",
    [
        llm.LlmUnavailable("Ollama est injoignable"),
        psycopg.OperationalError("server closed the connection unexpectedly"),
    ],
    ids=lambda outage: type(outage).__name__,
)
def test_an_outage_is_not_journaled_and_its_question_is_asked_once_on_resuming(
    script, base, monkeypatch, outage
):
    """Only an outage of the infrastructure rises: the journal stays unfinished, resumed at its question."""
    _, test = split()
    use(script, monkeypatch, DownAt(test[1].question, outage))
    with pytest.raises(SystemExit, match=f"{test[1].id} .*--reprendre"):
        script.main(["evaluer", "--systeme", "regex", "--jeu", "test"])
    path = base.journals / "qr2-test" / "regex.jsonl"
    assert [line.get("id") for line in lines(path)] == [None, test[0].id]  # no verdict for the question
    assert script.journal_state(path) == "inachevé"
    again = Asked()
    use(script, monkeypatch, again)
    script.main(["evaluer", "--systeme", "regex", "--jeu", "test", "--reprendre"])
    assert again.asked == [question.question for question in test[1:]]  # asked once, on resuming
    written = [line["id"] for line in lines(path) if line["type"] == "question"]
    assert written == [question.id for question in test] and script.journal_state(path) == "achevé"


@pytest.mark.parametrize(
    "error",
    [
        llm.LlmTimeout("délai dépassé"),
        llm.LlmHTTPError("statut 500"),
        llm.Truncated("invite tronquée"),
        llm.PromptTooLong("invite trop longue"),
        llm.ServerError("statut 503"),
        psycopg.errors.QueryCanceled("canceling statement due to statement timeout"),
        sandbox.Refused(sandbox.Rule.DATABASE, "column x does not exist"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_any_other_failure_stays_an_error_of_the_system(script, base, monkeypatch, error):
    """As on the development set: statement_timeout, a query, a model's timeout (suite S4) and the rest."""

    class Failing:
        def answer(self, question, companies):
            raise error

    use(script, monkeypatch, Failing())
    script.main(["evaluer", "--systeme", "regex", "--jeu", "test"])
    written = lines(base.journals / "qr2-test" / "regex.jsonl")
    verdicts = {(line["verdict"], line["erreur"]) for line in written if line["type"] == "question"}
    assert verdicts == {("erreur du système", type(error).__name__)} and written[-1]["type"] == "fin"


def test_the_confidence_the_majority_the_branch_and_the_reasons_of_b_are_kept(script, base, monkeypatch):
    class Hybrid(Asked):
        last_majority_sql = LIVREES

        def answer(self, question, companies):
            self.last_confidence = 0.4
            self.last_trace = hybrid.HybridTrace("C", 0.2, 0.4, ("1:non résolu", "3:illisible"))
            return super().answer(question, companies)

    use(script, monkeypatch, Hybrid())
    script.main(["evaluer", "--systeme", "regex", "--jeu", "test"])
    first = lines(base.journals / "qr2-test" / "regex.jsonl")[1]
    assert (first["confiance"], first["branche"], first["raisons"]) == (
        0.4,
        "C",
        ["1:non résolu", "3:illisible"],
    )
    assert first["majorite_juste"] is True  # the system answered right: its majority is its answer (point 1)

    class B(Asked):
        def __init__(self):
            super().__init__()
            trace = SimpleNamespace(seed=2, reason="non résolu")
            self.pipeline = SimpleNamespace(last_traces=[SimpleNamespace(seed=1, reason=None), trace])

    use(script, monkeypatch, B())
    script.main(["evaluer", "--systeme", "abstention", "--jeu", "test"])
    first = lines(base.journals / "qr2-test" / "abstention.jsonl")[1]
    assert (first["branche"], first["raisons"]) == (None, ["2:non résolu"])


class Counting(llm.Client):
    """An Ollama client that answers without a server, 1 200 tokens read and 30 generated by call."""

    def chat(self, model, messages, *, options, tools=None):
        return llm.Reply("```sql\nselect 1\n```", (), 1200, 30, 1.0, 0.0, 0.5, 0.5, model, "stop")


def test_the_tokens_of_every_call_of_a_question_are_counted_and_the_models_named(script, base, monkeypatch):
    class Local(Asked):
        def __init__(self):
            super().__init__()
            self.pipeline = SimpleNamespace(client=Counting(), model="qwen2.5-coder:7b-instruct-q4_K_M")

        def answer(self, question, companies):
            for seed in range(1, 4):
                self.pipeline.client.chat(self.pipeline.model, [], options=llm.Options(seed=seed))
            return super().answer(question, companies)

    monkeypatch.setattr(
        script,
        "ollama_tags",
        lambda host: [{"name": "qwen2.5-coder:7b-instruct-q4_K_M", "digest": "dae161e27b0e" + "0" * 52}],
    )
    use(script, monkeypatch, Local())
    script.main(["evaluer", "--systeme", "regex", "--jeu", "test"])
    head, first, *_ = lines(base.journals / "qr2-test" / "regex.jsonl")
    assert head["modeles"] == {"qwen2.5-coder:7b-instruct-q4_K_M": "dae161e27b0e" + "0" * 52}
    assert first["jetons"] == {"invite": 3600, "generes": 90}


def test_an_api_system_journals_its_sends_beside_its_journal_of_the_set(script, base, monkeypatch):
    """Decision 8: the journal of SEC-06 of C-API on the test has its own file."""
    client = llm.ApiClient(llm.GROQ, mode="api", keys=["cle-de-test"])
    system = Asked()
    system.pipeline = SimpleNamespace(client=client, model=llm.GROQ.model)
    use(script, monkeypatch, system)
    script.main(["evaluer", "--systeme", "copilote-groq", "--jeu", "test"])
    assert client.journal.path == base.journals / "qr2-test" / "sec06-copilote-groq.jsonl"
    head = lines(base.journals / "qr2-test" / "copilote-groq.jsonl")[0]
    assert head["modeles"] == {llm.GROQ.model: f"groq:{llm.GROQ.model}"}


def test_the_queries_of_a_raw_system_run_in_the_raw_sandbox(script, base, monkeypatch):
    ran = []
    monkeypatch.setattr(script, "raw_systems", lambda: frozenset({"copilote-qwen7b-brut"}))
    monkeypatch.setattr(script.sandbox, "raw_dsn", lambda: "dbname=mizan20_hist user=mizan_copilot_brut")

    def run_raw(sql, dsn):
        ran.append((sql, dsn))
        columns, rows = base.views[sql]
        return script.sandbox.Result(list(columns), list(rows), sql, 0.01, False)

    monkeypatch.setattr(script.sandbox, "run_raw", run_raw)
    runs = len(base.runs)
    use(script, monkeypatch, Asked())
    script.main(["evaluer", "--systeme", "copilote-qwen7b-brut", "--jeu", "test", "--questions", "sql-brut"])
    assert len(base.runs) == runs  # never the sandbox of the views
    assert ran and {dsn for _, dsn in ran} == {"dbname=mizan20_hist user=mizan_copilot_brut"}


def test_the_subset_sql_brut_asks_only_the_questions_with_a_sql_brut(script, base, monkeypatch):
    system = Asked()
    use(script, monkeypatch, system)
    script.main(["evaluer", "--systeme", "regex", "--jeu", "dev", "--questions", "sql-brut"])
    dev, _ = split()  # the made-up development set has one question with a sql_brut, the real one none
    assert system.asked == [q.question for q in dev if q.raw_sql is not None]
    head = lines(base.journals / "qr2-dev" / "regex.jsonl")[0]
    assert head["sous_ensemble"] == "sql-brut" and head["questions"] == len(system.asked)


def test_on_the_test_the_subset_sql_brut_is_for_c_brut_and_its_witness_only(script, base, monkeypatch):
    """Review of step 2.2: a run on 57 questions would use up the only evaluation of another system."""
    refused(
        script, monkeypatch, ["--systeme", "regex", "--jeu", "test", "--questions", "sql-brut"], "sql-brut"
    )
    assert not (base.journals / "qr2-test" / "regex.jsonl").exists()


# --- Review of step 2.2 -------------------------------------------------------------------------------------


def test_a_journal_whose_fingerprint_moved_is_invalid_and_never_resumed(script, base, monkeypatch):
    use(script, monkeypatch, Asked())
    base.fingerprints = [helpers.FINGERPRINT, {**helpers.FINGERPRINT, "v_stock_niveau": [11, "x", "y"]}]
    with pytest.raises(SystemExit, match="pendant"):
        script.main(["evaluer", "--systeme", "regex", "--jeu", "test"])
    path = base.journals / "qr2-test" / "regex.jsonl"
    assert lines(path)[-1]["type"] == "invalide" and script.journal_state(path) == "invalide"
    base.fingerprints = [helpers.FINGERPRINT]
    refused(script, monkeypatch, ["--systeme", "regex", "--jeu", "test", "--reprendre"], "invalide")
    refused(script, monkeypatch, ["--systeme", "regex", "--jeu", "test"], "existe")


def test_a_raw_system_needs_a_raw_dsn_on_mizan20_hist_and_expected_results_of_it(script, base, monkeypatch):
    monkeypatch.setattr(script, "raw_systems", lambda: frozenset({"copilote-qwen7b-brut"}))
    monkeypatch.setattr(script.sandbox, "raw_dsn", lambda: "dbname=mizan20 user=mizan_copilot_brut")
    argv = ["--systeme", "copilote-qwen7b-brut", "--jeu", "test", "--questions", "sql-brut"]
    refused(script, monkeypatch, argv, "mizan20_hist")
    assert not (base.journals / "qr2-test" / "copilote-qwen7b-brut.jsonl").exists()
    monkeypatch.setattr(script.sandbox, "raw_dsn", lambda: "dbname=mizan20_hist user=mizan_copilot_brut")
    base.expected.unlink()
    script.main(["verifier", "--base", "mizan20"])  # expected results of another base
    refused(script, monkeypatch, argv, "mizan20_hist")


def test_a_query_with_the_separators_of_unicode_reads_back_as_written(script, tmp_path):
    """Review before the PR of lot 2: a line ends at b"\\n" only, never at U+2028 nor U+2029."""
    path = tmp_path / "journal.jsonl"
    written = [
        {"type": "entete", "systeme": "copilote-qwen7b"},
        {"type": "question", "id": "n1-001", "requete": "select 1 from x where y = '\x85'"},
    ]
    for line in written:
        script._append(path, line)
    assert script.read_journal(path) == written and script.journal_state(path) == "inachevé"
    script._append(path, {"type": "fin"})
    assert script.journal_state(path) == "achevé"


@pytest.mark.parametrize("cut", [b"", b'{"type": "entete", "systeme": "re'], ids=["vide", "entete-coupee"])
def test_a_journal_without_a_complete_line_counts_as_absent_even_on_the_test(script, base, monkeypatch, cut):
    """Review before the PR of lot 2: no question was asked in it, so the evaluation starts it anew."""
    path = base.journals / "qr2-test" / "regex.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(cut)  # the power failed in the write of the header
    assert script.journal_state(path) == "absent"
    refused(script, monkeypatch, ["--systeme", "regex", "--jeu", "test", "--reprendre"], "aucun journal")
    use(script, monkeypatch, Asked())
    script.main(["evaluer", "--systeme", "regex", "--jeu", "test"])  # the guard of the test lets it start
    _, test = split()
    assert [line["type"] for line in lines(path)] == ["entete", *["question"] * len(test), "fin"]


def test_a_last_line_cut_by_a_crash_is_dropped_and_its_question_asked_again(script, base, monkeypatch):
    _, test = split()
    use(script, monkeypatch, Asked(stop_at=test[1].question))
    with pytest.raises(KeyboardInterrupt):
        script.main(["evaluer", "--systeme", "regex", "--jeu", "test"])
    path = base.journals / "qr2-test" / "regex.jsonl"
    path.write_bytes(path.read_bytes() + b'{"type": "question", "id": "n1-0')  # the power fails in a write
    assert script.journal_state(path) == "inachevé" and len(script.read_journal(path)) == 2
    again = Asked()
    use(script, monkeypatch, again)
    script.main(["evaluer", "--systeme", "regex", "--jeu", "test", "--reprendre"])
    assert again.asked == [q.question for q in test[1:]]
    written = lines(path)  # every line reads again: the cut one was taken away
    assert [line["type"] for line in written][-1] == "fin" and written[2]["ligne_coupee"] is True


# --- Guard of the test (decision 9) -------------------------------------------------------------------------


def refused(script, monkeypatch, argv, match):
    system = Asked()
    use(script, monkeypatch, system)
    with pytest.raises(SystemExit, match=match):
        script.main(["evaluer", *argv])
    assert system.asked == []  # refused before any question


def test_the_test_needs_the_choice_of_lot_1_committed_and_head_descending_from_it(script, base, monkeypatch):
    test = ["--systeme", "regex", "--jeu", "test"]
    base.choice = None
    refused(script, monkeypatch, test, "qr2-choix.md")
    base.choice, base.ancestor = "c0ffee1", False
    refused(script, monkeypatch, test, "c0ffee1")
    base.ancestor = True
    base.choice_file.unlink()
    refused(script, monkeypatch, test, "qr2-choix.md")
    base.choice_file.write_bytes(b"choix\n")
    base.status = " M docs/resultats/qr2-choix.md\n"
    refused(script, monkeypatch, test, "non commit")
    assert any(str(base.choice_file) in arguments for arguments in base.statuses)
    base.status = ""
    use(script, monkeypatch, Asked())
    script.main(["evaluer", *test])
    base.choice = None  # the development set needs no choice
    script.main(["evaluer", "--systeme", "regex", "--jeu", "dev"])


def test_the_test_refuses_a_journal_that_exists_unless_resuming_it(script, base, monkeypatch):
    _, test = split()
    use(script, monkeypatch, Asked(stop_at=test[1].question))
    with pytest.raises(KeyboardInterrupt):
        script.main(["evaluer", "--systeme", "regex", "--jeu", "test"])
    refused(script, monkeypatch, ["--systeme", "regex", "--jeu", "test"], "existe")
    use(script, monkeypatch, Asked())
    script.main(["evaluer", "--systeme", "regex", "--jeu", "test", "--reprendre"])
    refused(script, monkeypatch, ["--systeme", "regex", "--jeu", "test"], "existe")
    refused(script, monkeypatch, ["--systeme", "regex", "--jeu", "test", "--reprendre"], "achevé")


@pytest.mark.parametrize(
    "system",
    [
        "pipeline-qwen7b",
        "hybride-qwen7b",
        "squelette-qwen7b-sql",
        "fonctions-qwen7b-propositions",  # measured on the development set only (plan CP-01, decision 10)
        "inconnu",
    ],
)
def test_the_test_refuses_a_system_out_of_lot_3(script, base, monkeypatch, system):
    refused(script, monkeypatch, ["--systeme", system, "--jeu", "test"], "lot 3")


def test_the_systems_of_lot_3_are_those_of_its_decision_2(script):
    assert script.TEST_SYSTEMS == (
        "oracle",
        "abstention",
        "regex",
        "copilote-groq",
        "fonctions-qwen7b",
        "copilote-qwen7b",
        "copilote-qwen7b-sans-exemples",
        "copilote-qwen7b-brut",
        "pipeline-arctic",
    )


def test_the_catalogue_oracle_may_run_again_on_the_test_and_rewrites_its_journal(script, base, monkeypatch):
    for _ in range(2):
        use(script, monkeypatch, Asked())
        script.main(["evaluer", "--systeme", "catalogue-oracle", "--jeu", "test"])
    written = lines(base.journals / "qr2-test" / "catalogue-oracle.jsonl")
    assert [line["type"] for line in written].count("entete") == 1


@pytest.mark.parametrize("system", ["copilote-qwen7b-brut", "copilote-qwen7b-sans-exemples"])
def test_c_brut_and_its_witness_run_on_the_questions_with_a_sql_brut_only(script, base, monkeypatch, system):
    refused(script, monkeypatch, ["--systeme", system, "--jeu", "test"], "sql-brut")
    use(script, monkeypatch, Asked())
    script.main(["evaluer", "--systeme", system, "--jeu", "test", "--questions", "sql-brut"])
