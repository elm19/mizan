"""Measurement of the models on the reference machine (``mesure_text2sql.py``), without a base (lot 1).

Plan CP-02, step 1.1. The script reuses the checks of ``evaluer`` and judges by ``score``; here only its pure
parts are exercised: the aggregates, the resumable CSV and the function-calling catalogue (decision 14). It
reaches neither PostgreSQL nor Ollama.
"""

import csv
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from mizan_text2sql import confidence, evaluation, llm, sandbox
from mizan_text2sql.llm import ToolCall

EVAL = Path(__file__).resolve().parents[1]
SCRIPT = EVAL / "scripts" / "mesure_text2sql.py"


def load_script():
    """The module of ``scripts/mesure_text2sql.py``, loaded by path as ``jeu_text2sql`` is."""
    spec = importlib.util.spec_from_file_location("mesure_text2sql", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mesure = load_script()


def test_median() -> None:
    assert mesure.median([3, 1, 2, 4]) == 2.5
    assert mesure.median([5]) == 5


def test_percentile_linear() -> None:
    """The 95th centile by linear interpolation; the 50th is the median."""
    values = list(range(1, 11))
    assert mesure.percentile(values, 95) == pytest.approx(9.55)
    assert mesure.percentile(values, 50) == mesure.median(values)


def test_tokens_per_second() -> None:
    assert mesure.tokens_per_second(100, 2.0) == 50.0
    assert mesure.tokens_per_second(5, 0.0) is None


def test_the_csv_is_written_once_and_resumes(tmp_path) -> None:
    """A row already written is read back as done, so a second run skips it (step 1.2.3)."""
    path = tmp_path / "cp02-poste.csv"
    a = {
        "config": "squelette-qwen7b-sql",
        "mode": "n1",
        "question": "n1-007",
        "seed": "0",
        "verdict": "juste",
    }
    b = {"config": "squelette-qwen7b-sql", "mode": "n1", "question": "n1-013", "seed": "0", "verdict": "faux"}
    mesure.append_measurement(path, a)
    mesure.append_measurement(path, b)
    done = mesure.done_keys(path)
    assert mesure.measurement_key(a) in done
    assert mesure.measurement_key(b) in done
    assert mesure.measurement_key({**a, "question": "n1-016"}) not in done
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["question"] for row in rows] == ["n1-007", "n1-013"]
    assert rows[0]["verdict"] == "juste"


def test_done_keys_of_a_missing_file_is_empty(tmp_path) -> None:
    assert mesure.done_keys(tmp_path / "absent.csv") == set()


def test_the_catalogue_has_the_three_functions() -> None:
    """Decision 14: deliveries over a period, on-hand stock, in-progress lines."""
    assert set(mesure.CATALOG) == {
        "livraisons_article_periode",
        "stock_en_main_article_entrepot",
        "lignes_en_cours_type_partenaire",
    }
    assert len(mesure.tool_schemas()) == 3


def test_a_tool_schema_is_well_formed() -> None:
    """Each function is sent as an OpenAI/Ollama tool, with its typed parameters."""
    schema = mesure.CATALOG["livraisons_article_periode"].tool_schema()
    assert schema["type"] == "function"
    function = schema["function"]
    assert function["name"] == "livraisons_article_periode"
    properties = function["parameters"]["properties"]
    assert set(properties) == {"reference", "debut", "fin"}
    assert set(function["parameters"]["required"]) == {"reference", "debut", "fin"}


def test_an_unknown_function_is_a_named_failure() -> None:
    with pytest.raises(mesure.CallError, match="inconnue"):
        mesure.validate_and_render(ToolCall("inexistante", {}))


def test_a_missing_argument_is_a_named_failure() -> None:
    call = ToolCall("livraisons_article_periode", {"reference": "E-COM11", "debut": "2025-12-01"})
    with pytest.raises(mesure.CallError, match="manquant"):
        mesure.validate_and_render(call)


def test_an_extra_argument_is_a_named_failure() -> None:
    call = ToolCall(
        "stock_en_main_article_entrepot",
        {"reference": "E-COM11", "entrepot": "San Francisco", "zzz": 1},
    )
    with pytest.raises(mesure.CallError, match="en trop"):
        mesure.validate_and_render(call)


def test_a_wrong_type_is_a_named_failure() -> None:
    call = ToolCall(
        "livraisons_article_periode",
        {"reference": "E-COM11", "debut": "pas une date", "fin": "2026-01-01"},
    )
    with pytest.raises(mesure.CallError, match="type"):
        mesure.validate_and_render(call)


@pytest.mark.parametrize("reference", ["E-COM11", "O'Brien"])
def test_a_rendered_call_passes_the_sandbox(reference) -> None:
    """The query rendered from the arguments passes ``sandbox.analyse`` like any other (decision 14)."""
    call = ToolCall(
        "livraisons_article_periode",
        {"reference": reference, "debut": "2025-12-01", "fin": "2026-01-01"},
    )
    rendered = mesure.validate_and_render(call)
    sandbox.analyse(rendered)  # does not raise


def test_the_rendered_call_escapes_the_argument() -> None:
    call = ToolCall(
        "livraisons_article_periode",
        {"reference": "O'Brien", "debut": "2025-12-01", "fin": "2026-01-01"},
    )
    assert "'O''Brien'" in mesure.validate_and_render(call)


def _reply(text: str, tool_calls=()) -> llm.Reply:
    return llm.Reply(
        text=text,
        tool_calls=tuple(tool_calls),
        prompt_tokens=0,
        eval_tokens=0,
        total_duration=0.0,
        load_duration=0.0,
        prompt_eval_duration=0.0,
        eval_duration=0.0,
        model="m",
        done_reason="stop",
    )


def test_reply_tool_call_reads_a_structured_call() -> None:
    call = ToolCall("livraisons_article_periode", {"reference": "E-COM11"})
    assert mesure.reply_tool_call(_reply("", (call,))) == call


def test_reply_tool_call_reads_json_in_the_content() -> None:
    """Ollama returns a Qwen call as JSON in the content, not in tool_calls: it is read all the same."""
    text = '{"name": "livraisons_article_periode", "arguments": {"reference": "E-COM13"}}'
    assert mesure.reply_tool_call(_reply(text)) == ToolCall(
        "livraisons_article_periode", {"reference": "E-COM13"}
    )


def test_reply_tool_call_reads_json_wrapped_in_prose() -> None:
    text = 'Je vais appeler : {"name": "stock_en_main_article_entrepot", "arguments": {"reference": "X"}}'
    call = mesure.reply_tool_call(_reply(text))
    assert call is not None and call.name == "stock_en_main_article_entrepot"


def test_reply_tool_call_none_without_a_call() -> None:
    assert mesure.reply_tool_call(_reply("Je ne sais pas répondre.")) is None


def test_the_right_decision_to_call_or_not() -> None:
    """Calling the covering function is right; calling nothing when none covers is right too (decision 14)."""
    assert mesure.decision_correct("n1-007", "livraisons_article_periode") is True
    assert mesure.decision_correct("n1-007", None) is False
    assert mesure.decision_correct("n1-007", "stock_en_main_article_entrepot") is False
    # No function covers n1-016 (distinct references), so abstaining is the right decision.
    assert mesure.decision_correct("n1-016", None) is True
    assert mesure.decision_correct("n1-016", "livraisons_article_periode") is False


# --- Pipeline report helpers (lot 2, step 2.2) ------------------------------


def _dev_row(name, qid, right, duree, tries, *, niveau=1):
    return {
        "config": name,
        "mode": "dev",
        "question": qid,
        "seed": "0",
        "niveau": str(niveau),
        "verdict": "juste" if right else "faux",
        "right": str(right),
        "repondu": "True",
        "duree_s": str(duree),
        "tentatives": str(tries),
        "vues": "v_ventes_jour",
        "exemples": "3",
        "sql": "select 1",
    }


def test_pipeline_accuracy_line_counts_the_right_answers() -> None:
    """The accuracy line counts the ``right`` rows of one system, with a Wilson interval (step 2.2)."""
    rows = [
        _dev_row("pipeline-qwen7b", "n1-007", True, 5.0, 1),
        _dev_row("pipeline-qwen7b", "n1-013", False, 20.0, 3),
        _dev_row("pipeline-qwen7b-toutes-vues", "n1-007", False, 9.0, 1),  # another system, ignored
    ]
    assert mesure._accuracy_line("complet", rows, "pipeline-qwen7b").startswith("| `complet` | 2 | 1 |")


def test_pipeline_latency_line_gives_median_and_p95() -> None:
    """The latency line is the median and the 95th centile, end to end; ≤ 15 s said for the median."""
    rows = [
        _dev_row("pipeline-qwen7b", "n1-007", True, 5.0, 1),
        _dev_row("pipeline-qwen7b", "n1-013", True, 20.0, 1),
    ]
    line = mesure._latency_line("complet", rows, "pipeline-qwen7b")
    assert "12,50" in line  # median of 5 and 20
    assert "oui" in line  # 12.5 s ≤ 15 s


def test_pipeline_attempts_line_summarizes_the_tries() -> None:
    """The attempts line gives the mean, the maximum and the number of questions corrected at least once."""
    rows = [
        _dev_row("pipeline-qwen7b", "n1-007", True, 5.0, 1),
        _dev_row("pipeline-qwen7b", "n1-013", True, 9.0, 3),
    ]
    line = mesure._attempts_line("complet", rows, "pipeline-qwen7b")
    assert "2,00" in line  # mean of 1 and 3
    assert "| 3 |" in line  # maximum
    assert line.rstrip().endswith("| 1 |")  # one question at two attempts or more


def test_recall_by_k_rises_and_stays_a_proportion() -> None:
    """View recall at k=1,2,3 on the development set, never falling and always within [0, 1] (decision 7)."""
    questions = sorted(evaluation.load_questions(mesure.DEV), key=lambda q: q.id)
    recall = mesure._recall_by_k(questions)
    assert set(recall) == {1, 2, 3}
    assert recall[1] <= recall[2] <= recall[3]
    assert all(0.0 <= value <= 1.0 for value in recall.values())


# --- API campaign retry on 429 (lot 3, décision de Marc du 16 novembre 2026) -


def test_a_429_waits_the_indicated_delay_then_retries_the_same_provider() -> None:
    """Sur un 429, la campagne attend le délai indiqué (hors latences) et réessaie le même fournisseur."""
    attempts: list[int] = []
    sleeps: list[float] = []

    def call() -> llm.Reply:
        attempts.append(1)
        if len(attempts) < 3:
            raise llm.RateLimited(5.0)
        return _reply("```sql\nselect 1\n```")

    waits = mesure.ApiWaits()
    reply = mesure.call_with_retry(call, waits, sleep=sleeps.append)
    assert reply.text == "```sql\nselect 1\n```"
    assert sleeps == [5.0, 5.0]  # two waits before the third, successful call
    assert waits.seconds == pytest.approx(10.0)  # accumulated apart from the latencies of PERF-01
    assert waits.refusals == 0  # a success resets the consecutive count


def test_the_campaign_stops_after_ten_consecutive_refusals() -> None:
    """Après 10 refus 429 de suite, la campagne s'arrête ; elle reprend plus tard grâce au CSV."""
    sleeps: list[float] = []

    def call() -> llm.Reply:
        raise llm.RateLimited(1.0)

    waits = mesure.ApiWaits()
    with pytest.raises(mesure.CampaignStopped):
        mesure.call_with_retry(call, waits, sleep=sleeps.append)
    assert waits.refusals == 10  # exactly ten refusals counted
    assert len(sleeps) == 9  # no wait after the tenth refusal, which stops the campaign


# --- Corrections de la revue (lot 3) ----------------------------------------


def test_campaign_majority_right_respects_question_order() -> None:
    """``_majority_right`` juge la réponse majoritaire selon ``question.ordered`` (mutant 3k)."""
    table = evaluation.Table(["c"], [(1,), (2,)])
    result = sandbox.Result(["c"], [(2,), (1,)], "sql", 0.0, False)  # même multiensemble, autre ordre
    draw = confidence.Draw(seed=1, sql="s", result=result)
    majority = confidence.ConfidenceResult(sql="s", confidence=1.0, n=1, groups=((1,),), answer_seed=1)
    assert mesure._majority_right(majority, [draw], table, SimpleNamespace(ordered=True)) is False
    assert mesure._majority_right(majority, [draw], table, SimpleNamespace(ordered=False)) is True


def _cp04_row(config, fournisseur, modele, qid, n5c, n5j, n3c, n3j, duree, attente):
    return {
        "config": config,
        "mode": "serie",
        "fournisseur": fournisseur,
        "modele": modele,
        "question": qid,
        "niveau": "1",
        "a_reponse": "True",
        "seed": "",
        "n5_confiance": n5c,
        "n5_sql": "select 1",
        "n5_juste": n5j,
        "n3_confiance": n3c,
        "n3_juste": n3j,
        "duree_serie_s": duree,
        "duree_parallele_s": "",
        "attente_s": attente,
        "prompt_tokens": "100",
        "eval_tokens": "20",
        "n_tirages": "5",
        "n_succes": "5",
    }


def test_cp04_report_from_a_fabricated_csv(tmp_path) -> None:
    """Le rapport se regénère du CSV : τ, tableau par confiance, latence avec attentes (points 3l, 5)."""
    csv_path, md_path = tmp_path / "cp04.csv", tmp_path / "cp04.md"
    rows = [
        _cp04_row(
            "copilote-groq",
            "groq",
            "openai/gpt-oss-120b",
            "n1-001",
            "1.0",
            "True",
            "1.0",
            "True",
            "5.0",
            "10.0",
        ),
        _cp04_row(
            "copilote-groq",
            "groq",
            "openai/gpt-oss-120b",
            "n1-002",
            "0.8",
            "True",
            "0.667",
            "True",
            "6.0",
            "0.0",
        ),
        _cp04_row(
            "copilote-groq",
            "groq",
            "openai/gpt-oss-120b",
            "n1-003",
            "0.6",
            "False",
            "0.667",
            "False",
            "7.0",
            "20.0",
        ),
        _cp04_row(
            "copilote-qwen7b",
            "qwen7b",
            "qwen2.5-coder",
            "n1-004",
            "1.0",
            "True",
            "1.0",
            "True",
            "40.0",
            "0.0",
        ),
    ]
    for row in rows:
        mesure.append_measurement(csv_path, row, fieldnames=mesure.CP04_FIELDNAMES)
    mesure.run_cp04_report(csv_path, md_path)
    text = md_path.read_text("utf-8")
    # τ réglé depuis le CSV : coût minimal 0,5 à τ = 0,8 (3l).
    assert "| τ réglé (décision 8) | 0,80 |" in text
    # Exactitude de la réponse majoritaire, avant abstention (point 5, libellé).
    assert "Exactitude de la réponse majoritaire, N = 5 (avant abstention) | 2/3 = 66,7 %" in text
    # Latence avec les attentes 429 : médiane de (5+10, 6+0, 7+20) = (15, 6, 27) = 15 s (point 5).
    assert "| Latence avec les attentes 429, médiane | 15,00 s |" in text
    # Tableau « exactitude par valeur de confiance », N = 5 et N = 3 (point 5).
    assert "| 60,0 % | 0/1 (0,0 %) | – |" in text
    assert "| 66,7 % | – | 1/2 (50,0 %) |" in text
    assert "| 100,0 % | 1/1 (100,0 %) | 1/1 (100,0 %) |" in text
    # Fournisseur : local pour copilote-qwen7b (point 5 / 6).
    assert "Fournisseur : local ;" in text
    # Latence médiane avec attentes = 15 s ≤ 15 : PERF-01 reste tenu, pas de fausse affirmation (revue).
    assert "PERF-01 reste tenu" in text
    assert "n'est tenu par Groq qu'en dehors" not in text


def test_cp04_report_flags_perf01_only_when_waits_exceed_15s(tmp_path) -> None:
    """La phrase PERF-01 « non tenu » n'apparaît que si la médiane avec attentes dépasse 15 s (revue)."""
    csv_path, md_path = tmp_path / "cp04.csv", tmp_path / "cp04.md"
    rows = [
        _cp04_row("copilote-groq", "groq", "g", "n1-001", "1.0", "True", "1.0", "True", "5.0", "20.0"),
        _cp04_row("copilote-groq", "groq", "g", "n1-002", "1.0", "True", "1.0", "True", "6.0", "20.0"),
        _cp04_row("copilote-groq", "groq", "g", "n1-003", "1.0", "True", "1.0", "True", "7.0", "20.0"),
    ]
    for row in rows:
        mesure.append_measurement(csv_path, row, fieldnames=mesure.CP04_FIELDNAMES)
    mesure.run_cp04_report(csv_path, md_path)
    text = md_path.read_text("utf-8")
    # Médiane avec attentes = médiane(25, 26, 27) = 26 s > 15 → PERF-01 non tenu avec les attentes.
    assert "n'est tenu par Groq qu'en dehors de ses limites" in text
    assert "26,00 s (> 15 s)" in text


def test_cp04_question_reads_n3_on_the_first_three_draws() -> None:
    """Tour 2, test 7 : la campagne lit N = 3 sur les trois PREMIERS tirages (graines 1-2 → A, 3-5 → B)."""
    result_a = sandbox.Result(["c"], [(1,)], "sqlA", 0.0, False)
    result_b = sandbox.Result(["c"], [(2,)], "sqlB", 0.0, False)
    per_seed = {
        1: ("sqlA", result_a),
        2: ("sqlA", result_a),
        3: ("sqlB", result_b),
        4: ("sqlB", result_b),
        5: ("sqlB", result_b),
    }

    class Pipeline:
        model = "fake-model"

        def draw(self, question, companies, *, seed, temperature):
            sql, result = per_seed[seed]
            return SimpleNamespace(sql=sql, duration=0.1, attempts=[]), result

    copilot = SimpleNamespace(n=5, temperature=0.7, provider="test", pipeline=Pipeline())
    question = SimpleNamespace(
        id="n1-920", question="q", companies=[1], level=1, answerable=True, ordered=False
    )
    table = evaluation.Table(["c"], [(1,)])  # attendu = A
    row = mesure._measure_cp04_question("copilote-test", copilot, question, table, "dsn", mesure.ApiWaits())
    assert row["n5_confiance"] == "0.600" and row["n5_juste"] is False  # majorité B (3/5), fausse
    assert row["n3_confiance"] == "0.667" and row["n3_juste"] is True  # majorité A (2/3, 3 premiers), juste


# --- System B of plan CP-05, lot 5: the cp04 campaign with --md ---------------


def test_a_row_of_b_keeps_the_reason_of_each_null_draw() -> None:
    """Decision 6 of lot 5: B keeps why a draw is null; D will need it at lot 1 of QR2."""
    result = sandbox.Result(["c"], [(1,)], "sqlA", 0.0, False)
    reasons = {2: "illisible", 4: "aucune_fonction"}

    class Calling:
        model = "fake-model"

        def draw(self, question, companies, *, seed, temperature):
            if seed in reasons:
                return SimpleNamespace(sql=None, duration=0.1, attempts=[], reason=reasons[seed]), None
            return SimpleNamespace(sql="sqlA", duration=0.1, attempts=[], reason=None), result

    copilot = SimpleNamespace(n=5, temperature=0.7, provider="qwen7b", pipeline=Calling())
    question = SimpleNamespace(
        id="n1-921", question="q", companies=[1], level=1, answerable=True, ordered=False
    )
    table = evaluation.Table(["c"], [(1,)])
    row = mesure._measure_cp04_question(
        "fonctions-qwen7b", copilot, question, table, "dsn", mesure.ApiWaits()
    )
    assert row["raisons"] == "2:illisible;4:aucune_fonction"
    assert row["n5_confiance"] == "0.600" and row["n_succes"] == 3
    assert "raisons" in mesure.fieldnames_for("fonctions-qwen7b")
    assert mesure.fieldnames_for("copilote-qwen7b") == mesure.CP04_FIELDNAMES  # its CSV keeps its columns


def _function_row(qid, confidence_, right, answerable, reasons):
    row = _cp04_row(
        "fonctions-qwen7b", "qwen7b", "qwen", qid, confidence_, right, confidence_, right, "4.0", "0"
    )
    return {**row, "a_reponse": answerable, "raisons": reasons}


def test_the_report_of_b_goes_to_the_file_of_md_and_leaves_that_of_cp04(tmp_path) -> None:
    """Decision 7 of lot 5: cp05-fonctions-confiance.md by --md; the published report of CP-04 stays."""
    csv_path, md_path = tmp_path / "cp05.csv", tmp_path / "cp05.md"
    rows = [
        _function_row("n1-001", "1.0", "True", "True", ""),
        _function_row("n1-002", "0.6", "False", "True", "1:illisible;3:ancrage"),
        _function_row("sr-001", "0.0", "False", "False", "1:aucune_fonction;2:aucune_fonction;3:illisible"),
    ]
    for row in rows:
        mesure.append_measurement(csv_path, row, fieldnames=mesure.fieldnames_for("fonctions-qwen7b"))
    published = mesure.CP04_MD.read_bytes()
    mesure.main(["cp04-rapport", "--csv", str(csv_path), "--md", str(md_path)])
    assert mesure.CP04_MD.read_bytes() == published
    text = md_path.read_text("utf-8")
    assert "### `fonctions-qwen7b`" in text and "jeu de réglage" in text
    assert "copilote-groq" not in text and "copilote-qwen7b" not in text
    assert "| τ réglé (décision 8) | 0,80 |" in text  # cost 0.5 at 0.8 and at 1: the smaller wins
    assert "| illisible | 2 |" in text and "| aucune_fonction | 2 |" in text and "| ancrage | 1 |" in text
    assert "Tirages illisibles : 2 sur 15" in text


def test_a_campaign_of_b_on_its_own_csv_keeps_the_journal_of_sec06(tmp_path, monkeypatch) -> None:
    """A new campaign of CP-04 empties the SEC-06 journal, whatever its CSV; one of B alone never does."""
    journal = tmp_path / "sec06.jsonl"
    journal.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(mesure.systemes, "SEC06_JOURNAL", journal)
    mesure.reset_sec06_journal(tmp_path / "cp05.csv", ["fonctions-qwen7b"])
    assert journal.exists()
    existing = tmp_path / "reprise.csv"
    existing.write_text("config\n", encoding="utf-8")
    mesure.reset_sec06_journal(existing, ["copilote-groq"])  # a resume keeps the journal
    assert journal.exists()
    mesure.reset_sec06_journal(tmp_path / "autre.csv", ["copilote-groq"])
    assert not journal.exists()


def test_a_campaign_of_b_writes_its_own_files_and_never_those_of_cp04() -> None:
    """Review of step 5.2: without --csv and --md, B writes cp05-fonctions-confiance.{csv,md}."""
    assert mesure.campaign_paths("fonctions-qwen7b", None, None) == (
        mesure.FUNCTIONS_CSV,
        mesure.FUNCTIONS_MD,
    )
    assert mesure.campaign_paths("copilote-qwen7b", None, None) == (mesure.CP04_CSV, mesure.CP04_MD)
    assert mesure.campaign_paths(None, None, None) == (mesure.CP04_CSV, mesure.CP04_MD)
    for csv_path, md_path in ((mesure.CP04_CSV, None), (None, mesure.CP04_MD)):
        with pytest.raises(SystemExit, match="CP-04"):
            mesure.campaign_paths("fonctions-qwen7b", csv_path, md_path)


def test_a_csv_of_b_with_its_warm_up_only_gives_the_report_of_b(tmp_path) -> None:
    csv_path, md_path = tmp_path / "cp05.csv", tmp_path / "cp05.md"
    warm_up = {"config": "fonctions-qwen7b", "mode": "modele", "modele": "qwen"}
    mesure.append_measurement(csv_path, warm_up, fieldnames=mesure.fieldnames_for("fonctions-qwen7b"))
    mesure.run_cp04_report(csv_path, md_path)
    text = md_path.read_text("utf-8")
    assert "système B" in text and "SEC-06" not in text


# --- Campaign of QR2 on the development set grown to 88 questions (plan QR2, lot 1, decision 5) ---


def test_a_campaign_of_qr2_has_its_own_files_and_refuses_the_published_ones() -> None:
    assert mesure.qr2_paths(None, None) == (mesure.QR2_CSV, mesure.QR2_MD, mesure.QR2_SEC06)
    assert [path.name for path in (mesure.QR2_CSV, mesure.QR2_MD, mesure.QR2_SEC06)] == [
        "qr2-dev-confiance.csv",
        "qr2-dev-confiance.md",
        "qr2-sec06-journal.jsonl",
    ]
    assert mesure.QR2_SYSTEMS == ("copilote-qwen7b", "copilote-groq")
    published = (mesure.CP04_CSV, mesure.CP04_MD, mesure.FUNCTIONS_CSV, mesure.FUNCTIONS_MD)
    for path in published:
        for csv_path, md_path in ((path, None), (None, path)):
            with pytest.raises(SystemExit, match="publiés"):
                mesure.qr2_paths(csv_path, md_path)


def test_a_campaign_of_qr2_never_rewrites_the_files_of_cp04_and_journals_its_sends_apart(
    tmp_path, monkeypatch
) -> None:
    published = {}
    for name in ("CP04_CSV", "CP04_MD", "FUNCTIONS_CSV", "FUNCTIONS_MD"):
        path = tmp_path / f"{name}.publie"
        path.write_bytes(b"publie\n")
        monkeypatch.setattr(mesure, name, path)
        published[path] = path.read_bytes()
    cp04_journal = tmp_path / "cp04-sec06-journal.jsonl"
    cp04_journal.write_bytes(b"publie\n")
    monkeypatch.setattr(mesure.systemes, "SEC06_JOURNAL", cp04_journal)
    for name, file in (("QR2_CSV", "qr2.csv"), ("QR2_MD", "qr2.md"), ("QR2_SEC06", "qr2-sec06.jsonl")):
        monkeypatch.setattr(mesure, name, tmp_path / file)
    question = SimpleNamespace(
        id="n1-001", question="Combien ?", companies=[1], level=1, answerable=True, ordered=False
    )
    table = evaluation.Table(["c"], [(1,)])
    monkeypatch.setattr(mesure, "_preflight", lambda: ([question], {"n1-001": table}, "dsn", "base", {}))

    class Sending:
        """A pipeline whose draws go through its API client, which journals each send (SEC-06)."""

        model = llm.GROQ.model

        def __init__(self) -> None:  # built as copilote-groq is: the journal of CP-04
            self.client = llm.ApiClient(llm.GROQ, mode="api", journal=llm.Journal(cp04_journal))

        def draw(self, question, companies, *, seed, temperature):
            messages = [{"role": "user", "content": question}]
            self.client.journal.record(provider="groq", model=self.model, seed=seed, messages=messages)
            result = sandbox.Result(["c"], [(1,)], "select 1", 0.0, False)
            return SimpleNamespace(sql="select 1", duration=0.5, attempts=[]), result

    def build():
        return SimpleNamespace(n=5, temperature=0.7, provider="groq", pipeline=Sending())

    monkeypatch.setitem(mesure.systemes.SYSTEMS, "copilote-groq", build)
    mesure.main(["cp04", "--campagne", "qr2", "--systeme", "copilote-groq"])
    assert all(path.read_bytes() == content for path, content in published.items())
    assert cp04_journal.read_bytes() == b"publie\n"
    assert len(mesure.QR2_SEC06.read_text("utf-8").splitlines()) == 5  # five sends, journalled apart
    with mesure.QR2_CSV.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [(row["config"], row["question"], row["n5_confiance"]) for row in rows] == [
        ("copilote-groq", "n1-001", "1.000")
    ]
    text = mesure.QR2_MD.read_text("utf-8")
    assert "QR2" in text and "1 questions, dont 1 à réponse" in text
    assert "**groq** : 5 envois" in text
    assert "copilote-mistral" not in text  # only the systems of the campaign
    # A new campaign of QR2 starts its own journal empty, never that of CP-04.
    mesure.QR2_CSV.unlink()
    mesure.main(["cp04", "--campagne", "qr2", "--systeme", "copilote-groq"])
    assert len(mesure.QR2_SEC06.read_text("utf-8").splitlines()) == 5
    assert cp04_journal.read_bytes() == b"publie\n"


def test_the_preflight_refuses_another_version_of_the_server(monkeypatch) -> None:
    """The checks of evaluer, reused by the campaigns, include the version of the server (decision 2)."""
    jeu = mesure.jeu
    expected = {
        "base": "mizan20_hist",
        "commit": "abc1234",
        "code": "hash",
        "versions": {"sqlglot": "1", "psycopg": "2"},
        "server_version": "16.11 (Debian 16.11-1.pgdg13+1)",
        "empreinte": {},
        "resultats": {},
    }
    monkeypatch.setattr(jeu, "_refuse_uncommitted_code", lambda paths: None)
    monkeypatch.setattr(jeu, "load_expected", lambda path: expected)
    monkeypatch.setattr(jeu, "code_hash", lambda: "hash")
    monkeypatch.setattr(jeu, "installed_versions", lambda: dict(expected["versions"]))
    monkeypatch.setattr(jeu, "server_version", lambda base: "17.2 (Debian 17.2-1.pgdg13+1)")
    with pytest.raises(SystemExit, match=r"16\.11 \(Debian.*17\.2 \(Debian"):
        mesure._preflight()


# --- Test missing at the review of lot 5 of CP-05 (suite 5), taken up at lot 1 of QR2 ------


def test_tau_of_b_is_the_value_tune_tau_draws_from_the_published_csv() -> None:
    rows = [row for row in mesure._read_rows(mesure.FUNCTIONS_CSV) if row.get("mode") == "serie"]
    records = [
        confidence.TauRecord(
            float(row["n5_confiance"]), row["n5_juste"] == "True", row["a_reponse"] == "True"
        )
        for row in rows
    ]
    assert len(records) == 88 and {row["config"] for row in rows} == {"fonctions-qwen7b"}
    assert mesure.systemes.TAU["fonctions-qwen7b"] == confidence.tune_tau(records, 5) == 0.6


def _qr2_records(config: str) -> list[confidence.TauRecord]:
    """The records of ``config`` in the published campaign of QR2, one per development question."""
    rows = [
        row
        for row in mesure._read_rows(mesure.QR2_CSV)
        if row.get("mode") == "serie" and row["config"] == config
    ]
    assert len(rows) == 88 and len({row["question"] for row in rows}) == 88
    return [
        confidence.TauRecord(
            float(row["n5_confiance"]), row["n5_juste"] == "True", row["a_reponse"] == "True"
        )
        for row in rows
    ]


def test_tau_of_c_local_is_the_value_tune_tau_draws_from_the_campaign_of_qr2() -> None:
    """Decision 5 of lot 1 of QR2: τ of C-local, tuned on the 88 development questions."""
    records = _qr2_records("copilote-qwen7b")
    assert mesure.systemes.TAU["qwen7b"] == confidence.tune_tau(records, 5) == 1.0


def test_tau_of_c_api_is_the_value_tune_tau_draws_from_the_campaign_of_qr2() -> None:
    """Decision 5 of lot 1 of QR2: τ of C-API (copilote-groq), tuned on the 88 development questions."""
    records = _qr2_records("copilote-groq")
    assert mesure.systemes.TAU["groq"] == confidence.tune_tau(records, 5) == 0.8


def test_a_campaign_of_qr2_on_another_csv_keeps_its_journal_beside_it(tmp_path) -> None:
    """Review: a trial on another CSV never empties the journal of the real campaign of QR2."""
    trial = tmp_path / "essai.csv"
    csv_path, md_path, journal = mesure.qr2_paths(trial, None)
    assert (csv_path, md_path) == (trial, mesure.QR2_MD)
    assert journal == tmp_path / "essai-sec06-journal.jsonl" and journal != mesure.QR2_SEC06


# --- Second review before the PR of lot 2 of QR2, minor point: an outage stops the measure as elsewhere ---
# The greedy draw goes through ``jeu.score``, which lets an outage rise: nothing is journaled, the run stops.
# The draws of N = 5, the two measures of stability, the turn of function calling and the parallel draws do
# the same: an outage of the model or of the base is never an « erreur du modèle » nor a result.

QUESTION = SimpleNamespace(id="n1-001", question="Stock ?", companies=[1], ordered=False, level=1)
DOWN = llm.LlmUnavailable("Ollama est injoignable")
LOST = mesure.psycopg.OperationalError("server closed the connection unexpectedly")


class Drawing:
    """A fake skeleton: no SQL at the first draw, then ``failure`` at the second."""

    num_predict = llm.NUM_PREDICT_SQL

    def __init__(self, failure: Exception) -> None:
        self.failure, self.draws = failure, 0

    def generate(self, question, *, options):
        self.draws += 1
        if self.draws >= 2:
            raise self.failure
        return None, _reply("pas de requête")


def test_an_outage_in_the_draws_of_n5_stops_and_journals_neither_the_draw_nor_the_summary(tmp_path) -> None:
    path = tmp_path / "mesures.csv"
    with pytest.raises(llm.LlmUnavailable):
        mesure._measure_n5({"config": "qwen7b-sql"}, QUESTION, Drawing(DOWN), "dsn", path, set())
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert [(row["mode"], row["seed"], row["verdict"]) for row in rows] == [("n5", "1", "pas de SQL")]


def test_a_timeout_in_the_draws_of_n5_stays_an_error_of_the_model(tmp_path) -> None:
    path = tmp_path / "mesures.csv"
    mesure._measure_n5(
        {"config": "qwen7b-sql"}, QUESTION, Drawing(llm.LlmTimeout("300 s")), "dsn", path, set()
    )
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    assert [row["verdict"] for row in rows if row["seed"] in {"2", "3", "4", "5"}] == ["erreur du modèle"] * 4
    assert rows[-1]["seed"] == ""  # the summary of the five draws


def test_an_outage_in_a_draw_of_stability_stops_the_measure() -> None:
    with pytest.raises(llm.LlmUnavailable):
        mesure._measure_stability({"config": "qwen7b-sql"}, QUESTION, Drawing(DOWN), "dsn")
    row = mesure._measure_stability(
        {"config": "qwen7b-sql"}, QUESTION, Drawing(llm.LlmTimeout("300 s")), "dsn"
    )
    assert row["verdict"] == "erreur du modèle"


@pytest.mark.parametrize("failure", [DOWN, LOST], ids=["LlmUnavailable", "OperationalError"])
def test_an_outage_in_the_stability_of_the_pipeline_stops_the_measure(failure) -> None:
    def answer(question, companies):
        raise failure

    with pytest.raises(type(failure)):
        mesure._measure_pipeline_stability(SimpleNamespace(answer=answer), QUESTION, "dsn")


def test_an_outage_in_the_turn_of_function_calling_stops_the_measure() -> None:
    def chat(*args, **kwargs):
        raise DOWN

    client = SimpleNamespace(chat=chat)
    with pytest.raises(llm.LlmUnavailable):
        mesure._measure_outils({"config": "qwen7b-outils"}, QUESTION, None, client, "qwen2.5-coder:7b", "dsn")


def test_an_outage_in_a_parallel_draw_stops_the_measure() -> None:
    def draw(question, companies, *, seed, temperature):
        raise DOWN

    copilot = SimpleNamespace(
        n=2, temperature=0.7, pipeline=SimpleNamespace(draw=draw, model="qwen2.5-coder:7b")
    )
    with pytest.raises(llm.LlmUnavailable):
        mesure._measure_cp04_parallel("copilote-qwen7b", copilot, QUESTION)


# --- Suite S9 of QR2, plan HITL-02 and CP-06, lot 4 -------------------------------------------------------


def test_a_429_of_an_api_copilot_reaches_call_with_retry_and_its_wait_stays_out_of_the_latency(
    tmp_path, monkeypatch
) -> None:
    """Review of lot 3 of QR2: copilote-groq is built with WaitingApiClient, which waits inside the draw.

    call_with_retry then never saw the 429, and the latency of the campaign counted the wait. The construction
    of the systems does not change: the campaign calls the chat of llm.ApiClient on the same client.
    """
    clock = {"now": 0.0}

    def advance(seconds: float) -> None:  # every sleep advances the clock, none really sleeps
        clock["now"] += seconds

    sends = []

    def chat(self, model, messages, *, options, tools=None):  # the provider: a 429 at the first send
        sends.append(options.seed)
        if len(sends) == 1:
            raise llm.RateLimited(3.0)
        return _reply("```sql\nselect 1\n```")

    monkeypatch.setattr(llm.ApiClient, "chat", chat)
    real = mesure.systemes.SYSTEMS["copilote-groq"]()  # as the campaign builds it: a WaitingApiClient
    assert isinstance(real.pipeline.client, mesure.systemes.WaitingApiClient)
    mesure.without_waits(real)
    options = llm.Options(num_predict=10, temperature=0.7, seed=1)
    with pytest.raises(llm.RateLimited):  # the 429 rises, no longer waited by the client
        real.pipeline.client.chat(llm.GROQ.model, [], options=options)
    assert real.pipeline.client.waits == 0
    sends.clear()

    class Asking:
        """A pipeline whose draw sends through its client and takes 0.5 s of its own."""

        model = llm.GROQ.model

        def __init__(self) -> None:
            self.client = mesure.systemes.WaitingApiClient(llm.GROQ, mode="api", keys=("k",), sleep=advance)

        def draw(self, question, companies, *, seed, temperature):
            start = clock["now"]
            self.client.chat(self.model, [], options=llm.Options(temperature=temperature, seed=seed))
            clock["now"] += 0.5
            result = sandbox.Result(["c"], [(1,)], "select 1", 0.0, False)
            return SimpleNamespace(sql="select 1", duration=clock["now"] - start, attempts=[]), result

    def build():
        return SimpleNamespace(n=5, temperature=0.7, provider="groq", pipeline=Asking())

    for name, file in (("QR2_CSV", "qr2.csv"), ("QR2_MD", "qr2.md"), ("QR2_SEC06", "qr2-sec06.jsonl")):
        monkeypatch.setattr(mesure, name, tmp_path / file)
    question = SimpleNamespace(
        id="n1-001", question="Combien ?", companies=[1], level=1, answerable=True, ordered=False
    )
    table = evaluation.Table(["c"], [(1,)])
    monkeypatch.setattr(mesure, "_preflight", lambda: ([question], {"n1-001": table}, "dsn", "base", {}))
    monkeypatch.setitem(mesure.systemes.SYSTEMS, "copilote-groq", build)
    waited = mesure.call_with_retry
    monkeypatch.setattr(mesure, "call_with_retry", lambda call, waits: waited(call, waits, sleep=advance))
    mesure.main(["cp04", "--campagne", "qr2", "--systeme", "copilote-groq"])
    with mesure.QR2_CSV.open(encoding="utf-8", newline="") as handle:
        (row,) = list(csv.DictReader(handle))
    assert sends == [1, 1, 2, 3, 4, 5]  # the first draw sent again by call_with_retry, after its wait
    assert row["attente_s"] == "3.000"  # the wait, apart
    assert row["duree_serie_s"] == "2.500"  # five draws of 0.5 s, the wait out of them


def test_the_readme_says_what_a_measure_keeps_on_an_outage() -> None:
    """Review of lot 2 of QR2: the draws before an outage stay in the CSV (the test of the draws of n5 above).

    The README said that mesure_text2sql journals nothing on an outage.
    """
    text = " ".join((EVAL / "README.md").read_text("utf-8").split())
    assert "sans rien journaliser, dans tous ses tirages" not in text
    assert "les tirages d'avant la panne restent dans le CSV" in text
