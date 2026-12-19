"""Report of QR2 and system D composed, ``eval/scripts/rapport_qr2.py`` (QR2, lot 2, decisions 11 and 12).

On journals made up here, without a base: D is composed question by question from the journals of B and of
C-local; the report gives each section of decision 12, the exact McNemar tests with the correction of Holm on
a case computed by hand, the Wilson intervals and the three analyses of sensitivity, and refuses journals of
another code. The real run, on the journals of the test, is that of lot 3.
"""

import importlib.util
import json
from pathlib import Path

import pytest
from mizan_text2sql import choice, confidence, evaluation

EVAL = Path(__file__).resolve().parents[1]
SCRIPT = EVAL / "scripts" / "rapport_qr2.py"


def load_script():
    spec = importlib.util.spec_from_file_location("rapport_qr2", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return load_script()


def question(id, level=1, author="executant", category=None, raw=False):
    record = {
        "id": id,
        "question": f"Question {id} ?",
        "niveau": level,
        "societes": [1],
        "sql": None if level == "sans-reponse" else "select count(*) from v_stock_niveau",
        "ordre": False,
        "vues": [] if level == "sans-reponse" else ["v_stock_niveau"],
        "auteur": author,
        "note": "aucune" if level == "sans-reponse" else "",
    }
    if level == "sans-reponse":
        record["categorie"] = category or "hors-vues"
    if raw:
        record["sql_brut"] = "select count(*) from stock_quant"
    return evaluation.Question.from_record(record)


# Ten questions of the test: the six exposed and the four twins of § 3 are among them.
QUESTIONS = [
    question("n1-004", raw=True),
    question("n1-012", author="tiers-01", raw=True),
    question("n1-015", author="modele-01"),
    question("n1-052", raw=True),
    question("n2-047", level=2),
    question("n3-004", level=3, raw=True),
    question("n1-032"),
    question("n1-040", author="tiers-01"),
    question("sr-001", level="sans-reponse", category="hors-domaine"),
    question("sr-002", level="sans-reponse", author="tiers-01"),
]
IDS = [q.id for q in QUESTIONS]
ANSWERABLE = {q.id for q in QUESTIONS if q.answerable}


def line(
    id,
    verdict,
    *,
    confidence=None,
    majority=None,
    duration=1.0,
    tokens=None,
    error=None,
    sql=None,
    reasons=None,
):
    right = verdict in ("juste", "abstention juste")
    answered = verdict not in ("abstention", "abstention juste", "erreur du système")
    return {
        "type": "question",
        "id": id,
        "verdict": verdict,
        "juste": right,
        "souple": (right if id in ANSWERABLE else None),
        "repondu": answered,
        "confiance": confidence,
        "majorite_juste": majority,
        "requete": sql or ("select 1" if answered else None),
        "duree": duration,
        "jetons": tokens,
        "erreur": error,
        "branche": None,
        "raisons": reasons,
    }


def journal(path: Path, system: str, lines, *, code="code-1", subset="toutes", readings=(), finished=True):
    head = {"type": "entete", "systeme": system, "jeu": "test", "sous_ensemble": subset, "commit": "abc1234"}
    head |= {"code": code, "date": "2026-11-25T22:00:00Z", "modeles": {}, "questions": len(lines)}
    head |= {"base": "mizan20_hist", "empreinte": {}}
    rows = [head, *lines, *readings] + ([{"type": "fin", "date": "2026-11-26T06:00:00Z"}] if finished else [])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8"))
    return path


def verdicts(rights: str, ids=IDS, *, confident=True):
    """Lines from a string of ``1`` (right) and ``0``: the right verdict, or a wrong one, by question.

    A system ``confident`` reports a confidence and its majority, as B, C and D; A does not.
    """
    found = []
    for id, right in zip(ids, rights, strict=True):
        if id in ANSWERABLE:
            value, majority = (1.0, right == "1") if confident else (None, None)
            found.append(line(id, "juste" if right == "1" else "faux", confidence=value, majority=majority))
        else:
            value = 0.6 if confident else None
            found.append(line(id, "abstention juste" if right == "1" else "réponse donnée", confidence=value))
    return found


# --- D composed (decision 11) ---------------------------------------------------------------------------


def test_d_gives_the_answer_of_b_when_b_answers_else_that_of_c_local_else_an_abstention(script, tmp_path):
    b = journal(
        tmp_path / "b.jsonl",
        "fonctions-qwen7b",
        [
            line(
                "n1-004",
                "juste",
                confidence=0.8,
                majority=True,
                duration=10,
                tokens={"invite": 100, "generes": 5},
            ),
            line(
                "n1-012", "abstention", confidence=0.4, majority=False, duration=11, reasons=["1:non résolu"]
            ),
            line("n1-015", "abstention", confidence=0.0, duration=12, tokens={"invite": 100, "generes": 5}),
            line("sr-001", "abstention juste", confidence=0.2, duration=13),
            line("n1-052", "erreur du système", duration=14, error="PromptTooLong"),
            line("n2-047", "abstention", confidence=0.2, duration=15),
        ],
    )
    c = journal(
        tmp_path / "c.jsonl",
        "copilote-qwen7b",
        [
            line("n1-004", "faux", confidence=1.0, majority=False, duration=50),
            line("n1-012", "juste", confidence=1.0, majority=True, duration=51),
            line(
                "n1-015",
                "abstention",
                confidence=0.6,
                majority=True,
                duration=52,
                tokens={"invite": 900, "generes": 70},
            ),
            line("sr-001", "réponse donnée", confidence=1.0, duration=53),
            line("n1-052", "juste", confidence=1.0, majority=True, duration=54),
            line("n2-047", "erreur du système", duration=55, error="LlmTimeout"),
        ],
    )
    head, *lines, end = script.compose(script.load_journal(b), script.load_journal(c))
    assert head["systeme"] == "hybride-qwen7b" and head["code"] == "code-1" and end["type"] == "fin"
    by = {row["id"]: row for row in lines}
    assert [row["id"] for row in lines] == ["n1-004", "n1-012", "n1-015", "sr-001", "n1-052", "n2-047"]
    assert (by["n1-004"]["verdict"], by["n1-004"]["branche"], by["n1-004"]["duree"]) == ("juste", "B", 10)
    assert (by["n1-004"]["confiance"], by["n1-004"]["majorite_juste"]) == (0.8, True)
    assert by["n1-004"]["jetons"] == {"invite": 100, "generes": 5}
    assert (by["n1-012"]["verdict"], by["n1-012"]["branche"], by["n1-012"]["duree"]) == ("juste", "C", 62)
    assert (by["n1-012"]["confiance"], by["n1-012"]["raisons"]) == (1.0, ["1:non résolu"])
    assert (by["n1-015"]["verdict"], by["n1-015"]["branche"], by["n1-015"]["duree"]) == (
        "abstention",
        "abstention",
        64,
    )
    assert (by["n1-015"]["confiance"], by["n1-015"]["majorite_juste"]) == (0.6, True)  # those of C
    assert by["n1-015"]["jetons"] == {"invite": 1000, "generes": 75}
    assert (by["sr-001"]["verdict"], by["sr-001"]["juste"]) == ("réponse donnée", False)  # C answers
    assert (by["n1-052"]["verdict"], by["n1-052"]["erreur"]) == (
        "erreur du système",
        "PromptTooLong",
    )  # B failed
    assert (by["n2-047"]["verdict"], by["n2-047"]["erreur"]) == ("erreur du système", "LlmTimeout")


def test_the_composition_refuses_journals_of_other_questions_or_of_another_code(script, tmp_path):
    b = journal(tmp_path / "b.jsonl", "fonctions-qwen7b", verdicts("1111111111"))
    c = journal(tmp_path / "c.jsonl", "copilote-qwen7b", verdicts("111111111", IDS[:-1]))
    with pytest.raises(SystemExit, match="sr-002"):
        script.compose(script.load_journal(b), script.load_journal(c))
    c = journal(tmp_path / "c.jsonl", "copilote-qwen7b", verdicts("1111111111"), code="code-2")
    with pytest.raises(SystemExit, match="code"):
        script.compose(script.load_journal(b), script.load_journal(c))
    c = journal(tmp_path / "c.jsonl", "copilote-qwen7b", verdicts("1111111111"), finished=False)
    with pytest.raises(SystemExit, match="inachevé"):
        script.compose(script.load_journal(b), script.load_journal(c))


# --- Statistics --------------------------------------------------------------------------------------------


def test_holm_on_a_case_computed_by_hand(script):
    adjusted = script.holm({"a": 0.01, "b": 0.04, "c": 0.03, "d": 0.005})
    assert adjusted == pytest.approx({"d": 0.02, "a": 0.03, "c": 0.06, "b": 0.06})
    assert script.holm({"a": 0.4, "b": 0.6}) == pytest.approx({"a": 0.8, "b": 0.8})
    assert script.holm({"a": 0.9, "b": 0.7}) == pytest.approx({"a": 1.0, "b": 1.0})  # never above 1


def test_the_95th_percentile_is_the_nearest_rank(script):
    assert script.nearest_rank([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.95) == 10
    assert script.nearest_rank([5, 1, 3], 0.5) == 3
    assert script.nearest_rank(list(range(1, 101)), 0.95) == 95


def test_the_answers_that_do_not_discriminate_are_empty_or_only_zeros_and_nulls(script):
    expected = {
        "n1-001": {"colonnes": ["n"], "lignes": []},
        "n1-002": {"colonnes": ["n", "m"], "lignes": [[0, None], [0.0, 0]]},
        "n1-003": {"colonnes": ["n"], "lignes": [[0], [1]]},
        "n1-004": {"colonnes": ["a"], "lignes": [["0"]]},  # a text, which discriminates
    }
    assert script.non_discriminating(expected) == {"n1-001", "n1-002"}
    assert script.TWINS == ("n1-052", "n1-083", "n2-047", "n3-004")
    assert script.EXPOSED == ("n1-004", "n1-012", "n1-015", "n1-032", "n1-040", "n1-050")


# --- The report (decision 12) ------------------------------------------------------------------------------

RIGHTS = {  # by question, in the order of IDS
    "regex": "1100110011",
    "fonctions-qwen7b": "1111100111",
    "copilote-qwen7b": "1010101010",
    "hybride-qwen7b": "1111111011",
    "copilote-groq": "1111111111",
    "pipeline-arctic": "0000000000",
}


@pytest.fixture
def journals(script, tmp_path):
    made = {
        name: script.load_journal(
            journal(tmp_path / f"{name}.jsonl", name, verdicts(rights, confident=name != "regex"))
        )
        for name, rights in RIGHTS.items()
    }
    raw = [q.id for q in QUESTIONS if q.raw_sql is not None]
    for name, rights in (("copilote-qwen7b-brut", "1000"), ("copilote-qwen7b-sans-exemples", "1111")):
        path = journal(tmp_path / f"{name}.jsonl", name, verdicts(rights, raw), subset="sql-brut")
        made[name] = script.load_journal(path)
    return made


EXPECTED = {id: {"colonnes": ["n"], "lignes": [[3]]} for id in ANSWERABLE} | {
    "n1-032": {"colonnes": ["n"], "lignes": []},
    "n1-040": {"colonnes": ["n"], "lignes": [[0]]},
}


def build(script, journals, **changes):
    arguments = {
        "journals": journals,
        "questions": QUESTIONS,
        "expected": EXPECTED,
        "coverage": {"n1-004", "n1-012", "n2-047"},
        "choice": "**Système retenu : `fonctions-qwen7b` (B)**, règle : écart non significatif.",
        "jeu": "test",
    }
    return script.build(**{**arguments, **changes})


def percent(value):
    return f"{100 * value:.1f} %".replace(".", ",")


def wilson(right, n):
    low, high = evaluation.wilson(right, n)
    return f"{percent(low)} – {percent(high)}"


def test_the_report_gives_the_strict_accuracy_with_wilson_coverage_precision_and_lenient(script, journals):
    text = build(script, journals)
    assert f"| `regex` | A | 10 | 6 | 60,0 % | {wilson(6, 10)} |" in text
    assert f"| `copilote-qwen7b-brut` | C-brut | 4 | 1 | 25,0 % | {wilson(1, 4)} |" in text
    assert "**Système retenu : `fonctions-qwen7b` (B)**" in text  # the choice of lot 1, unchanged


def test_the_report_cuts_by_level_group_model_category_and_coverage(script, journals):
    text = build(script, journals)
    section = text[text.index("## Par niveau") :]
    assert "| `regex` | 2/6 (33,3 %) | 1/1 (100,0 %) | 1/1 (100,0 %) | 2/2 (100,0 %) |" in section
    section = text[text.index("## Par groupe d'auteurs") :]
    assert (
        "| `regex` | 4/6 (66,7 %) | 2/3 (66,7 %) | 0/1 (0,0 %) | 0/1 (0,0 %) |" in section
    )  # then modele-01
    section = text[text.index("## Questions sans réponse, par catégorie") :]
    assert "| `regex` | 1/1 (100,0 %) | 1/1 (100,0 %) |" in section
    section = text[text.index("## Couverture du catalogue") :]
    assert "| `regex` | 3/3 (100,0 %) | 1/5 (20,0 %) |" in section  # the questions with an answer


def test_the_report_gives_the_calibration_of_the_systems_with_a_confidence(script, journals):
    text = build(script, journals)
    section = text[text.index("## Calibration") : text.index("## Latence")]
    pairs = [
        (1.0, rights == "1")
        for id, rights in zip(IDS, RIGHTS["fonctions-qwen7b"], strict=True)
        if id in ANSWERABLE
    ]
    ece = f"{confidence.ece(pairs):.3f}".replace(".", ",")
    assert f"| `fonctions-qwen7b` | 8 | {ece} |" in section
    assert "`regex`" not in section and "`copilote-qwen7b-brut`" in section


def test_the_report_gives_the_latencies_against_perf01_without_the_durations_marked(script, tmp_path):
    readings = [
        {"type": "releve", "apres": 2, "arret": "nouveau processus", "questions_faussees": ["n1-012"]}
    ]
    lines = [line(id, "juste", duration=d) for id, d in zip(IDS[:4], (10, 400, 12, 14), strict=True)]
    marked = script.load_journal(journal(tmp_path / "b.jsonl", "fonctions-qwen7b", lines, readings=readings))
    text = build(script, {"fonctions-qwen7b": marked}, questions=QUESTIONS[:4])
    assert "| `fonctions-qwen7b` | 12,00 s | 14,00 s | 1 | oui |" in text


def test_the_latency_of_an_api_system_includes_its_429_waits_and_does_not_conclude_on_perf01(
    script, tmp_path
):
    """Decision of Marc (24 November 2026, lot 3): the waits of a 429 are in the durations of C-API."""
    lines = [line(id, "juste", duration=d) for id, d in zip(IDS[:3], (10, 12, 14), strict=True)]
    api = script.load_journal(journal(tmp_path / "g.jsonl", "copilote-groq", lines))
    text = build(script, {"copilote-groq": api}, questions=QUESTIONS[:3])
    section = text[text.index("## Latence (PERF-01)") : text.index("## Jetons, coût")]
    waits = "attentes 429 comprises"
    assert f"| `copilote-groq` | 12,00 s, {waits} | 14,00 s, {waits} | 0 | non conclu |" in section
    section = text[text.index("## CP-07") :]
    assert "| `copilote-groq` | 100,0 % | 12,00 s, attentes 429 comprises |" in section


def test_the_report_gives_the_tokens_the_cost_and_what_leaves_the_station(script, tmp_path):
    tokens = {"invite": 1_000_000, "generes": 100_000}
    api = script.load_journal(
        journal(tmp_path / "g.jsonl", "copilote-groq", [line("n1-004", "juste", tokens=tokens)])
    )
    text = build(script, {"copilote-groq": api}, questions=QUESTIONS[:1])
    assert "| `copilote-groq` | 1000000 | 100000 | 0,21 $ |" in text  # 0,15 $ and 0,60 $ by million
    assert "Groq" in text[text.index("| `copilote-groq` | 1000000") :].splitlines()[0]


def test_what_leaves_the_station_says_no_model_is_called_for_a_the_controls_and_its_ceiling(script, tmp_path):
    """Decision of Marc (step 2.3): only a system that calls Ollama is said to have a local model."""
    names = ("regex", "catalogue-oracle", "oracle", "abstention", "pipeline-arctic")
    made = {
        name: script.load_journal(journal(tmp_path / f"{name}.jsonl", name, [line("n1-004", "juste")]))
        for name in names
    }
    text = build(script, made, questions=QUESTIONS[:1])
    section = text[text.index("## Jetons, coût") : text.index("## Erreurs du système")].splitlines()
    rows = {name: next(row for row in section if row.startswith(f"| `{name}` |")) for name in names}
    for name in names[:4]:
        assert rows[name].endswith("| aucun modèle appelé, rien ne quitte le poste |"), name
    assert rows["pipeline-arctic"].endswith("| modèle local (Ollama), rien ne quitte le poste |")


def test_the_report_counts_the_errors_of_the_system_by_type(script, tmp_path):
    lines = [
        line("n1-004", "erreur du système", error="LlmTimeout"),
        line("n1-012", "erreur du système", error="LlmTimeout"),
    ]
    lines.append(line("n1-015", "erreur du système", error="PromptTooLong"))
    made = script.load_journal(journal(tmp_path / "a.jsonl", "pipeline-arctic", lines))
    text = build(script, {"pipeline-arctic": made}, questions=QUESTIONS[:3])
    assert (
        "| `pipeline-arctic` | LlmTimeout | 2 |" in text
        and "| `pipeline-arctic` | PromptTooLong | 1 |" in text
    )


def test_the_report_says_so_when_no_system_has_an_error_instead_of_an_empty_table(script, journals):
    """Decision of Marc (step 2.3): a sentence, not a table with its header only."""
    text = build(script, journals)
    section = text[text.index("## Erreurs du système, par type") : text.index("## Tests appariés")]
    assert "Aucune erreur du système." in section
    assert "| Système | Type | Nombre |" not in section


def test_the_report_tests_the_six_pairs_by_mcnemar_with_holm(script, journals):
    text = build(script, journals)
    section = text[text.index("## Tests appariés") :]
    pairs = [("regex", "fonctions-qwen7b"), ("regex", "copilote-qwen7b"), ("regex", "hybride-qwen7b")]
    pairs += [("fonctions-qwen7b", "copilote-qwen7b"), ("fonctions-qwen7b", "hybride-qwen7b")]
    pairs += [("copilote-qwen7b", "hybride-qwen7b")]
    p = {}
    for first, second in pairs:
        b = sum(x == "1" and y == "0" for x, y in zip(RIGHTS[first], RIGHTS[second], strict=True))
        c = sum(x == "0" and y == "1" for x, y in zip(RIGHTS[first], RIGHTS[second], strict=True))
        p[(first, second)] = (b, c, choice.mcnemar_exact(b, c))
    adjusted = script.holm({pair: value for pair, (_, _, value) in p.items()})
    for (first, second), (b, c, value) in p.items():
        row = f"| `{first}` – `{second}` | {b} | {c} | {value:.3f} | {adjusted[(first, second)]:.3f} |"
        assert row.replace(".", ",") in section, row


def test_the_report_compares_c_brut_to_its_witness_with_c_local_beside(script, journals):
    text = build(script, journals)
    section = text[text.index("## CP-09") :]
    # On the four questions with a sql_brut: the witness right on 4, C-brut on 1; C-local on 1 of them.
    p = f"{choice.mcnemar_exact(0, 3):.3f}".replace(".", ",")
    assert f"| `copilote-qwen7b-brut` – `copilote-qwen7b-sans-exemples` | 0 | 3 | {p} |" in section
    assert "| `copilote-qwen7b` | 4 | 1 | 25,0 % |" in section


def test_the_report_sets_the_models_of_cp07_side_by_side(script, journals):
    text = build(script, journals)
    section = text[text.index("## CP-07") :]
    for name in ("copilote-qwen7b", "pipeline-arctic", "copilote-groq"):
        assert f"| `{name}` |" in section


def test_the_three_analyses_of_sensitivity_leave_out_their_questions(script, journals):
    text = build(script, journals)
    empty = text[text.index("### Sans les réponses qui ne départagent pas") :]
    # n1-032 (empty) and n1-040 (only 0) do not discriminate; regex is wrong on both.
    assert f"| `regex` | 8 | 6 | 75,0 % | {wilson(6, 8)} |" in empty
    twins = text[text.index("### Sans les quatre jumelles") :]
    assert f"| `regex` | 7 | 4 | 57,1 % | {wilson(4, 7)} |" in twins  # without n1-052, n2-047, n3-004
    exposed = text[text.index("### Sans les six questions exposées") :]
    assert f"| `regex` | 5 | 4 | 80,0 % | {wilson(4, 5)} |" in exposed  # without n1-004, 012, 015, 032, 040
    assert exposed.count("`regex` – `fonctions-qwen7b`") == 1  # the pairs, too


def test_the_report_refuses_journals_of_another_code_or_unfinished(script, journals, tmp_path):
    other = script.load_journal(
        journal(tmp_path / "x.jsonl", "regex", verdicts(RIGHTS["regex"]), code="code-2")
    )
    with pytest.raises(SystemExit, match="code"):
        build(script, {**journals, "regex": other})
    cut = script.load_journal(
        journal(tmp_path / "y.jsonl", "regex", verdicts(RIGHTS["regex"]), finished=False)
    )
    with pytest.raises(SystemExit, match="inachevé"):
        build(script, {**journals, "regex": cut})


def test_the_verdicts_go_to_a_csv_by_question_and_system(script, journals):
    text = script.verdicts_csv({"regex": journals["regex"], "fonctions-qwen7b": journals["fonctions-qwen7b"]})
    rows = text.splitlines()
    assert rows[0] == "identifiant,systeme,verdict,confiance,duree" and len(rows) == 21
    assert rows[1] == "n1-004,regex,juste,,1.0" and rows[11] == "n1-004,fonctions-qwen7b,juste,1.0,1.0"


def test_d_keeps_the_durations_marked_in_b_and_those_of_c_where_b_did_not_answer(script, tmp_path):
    """Review of step 2.2: a duration biased in B, or in C-local where D asks it, is biased in D."""

    def marks(*ids):
        return [{"type": "releve", "apres": 2, "arret": "x", "questions_faussees": list(ids)}]

    b_lines = [line("n1-004", "juste"), line("n1-012", "abstention"), line("n1-015", "juste")]
    c_lines = [line("n1-004", "faux"), line("n1-012", "juste"), line("n1-015", "faux")]
    b = journal(tmp_path / "b.jsonl", "fonctions-qwen7b", b_lines, readings=marks("n1-015"))
    c = journal(tmp_path / "c.jsonl", "copilote-qwen7b", c_lines, readings=marks("n1-004", "n1-012"))
    composed = tmp_path / "d.jsonl"
    rows = script.compose(script.load_journal(b), script.load_journal(c))
    composed.write_bytes("".join(json.dumps(row) + "\n" for row in rows).encode())
    assert script.load_journal(composed).marked == {"n1-015", "n1-012"}  # n1-004: B answered, C not asked
