"""Tuning of D from the two campaigns, and choice of the copilot on the development set (plan QR2, lot 1).

Without a base and without a model, in the CI: the campaigns are made-up CSV files with the columns of
``mesure_text2sql.py cp04``, the reports are written by ``jeu_text2sql.report`` from made-up verdicts. The
costs of the pairs are those of ``test_hybrid.py``, computed by hand.
"""

import csv
import importlib.util
from datetime import UTC, datetime
from pathlib import Path

import pytest
from mizan_text2sql import choice, confidence, evaluation, hybrid, sandbox

EVAL = Path(__file__).resolve().parents[1]
FIELDS = ("config", "mode", "question", "a_reponse", "n5_confiance", "n5_juste")


def load(name: str):
    """A script of ``eval/scripts``, which is not a package."""
    spec = importlib.util.spec_from_file_location(name, EVAL / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


choix = load("choix_text2sql")
jeu = load("jeu_text2sql")


def write_campaign(path: Path, rows) -> Path:
    """A campaign of ``cp04``: one row per (config, question), a warm-up row apart."""
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, restval="")
        writer.writeheader()
        for row in rows:
            writer.writerow(dict(zip(FIELDS, row, strict=False)))
    return path


B_ROWS = [  # B: fonctions-qwen7b, its warm-up apart
    ("fonctions-qwen7b", "modele", ""),
    ("fonctions-qwen7b", "serie", "n1-001", "True", "1.000", "True"),
    ("fonctions-qwen7b", "serie", "n1-002", "True", "0.400", "False"),
    ("fonctions-qwen7b", "serie", "n1-003", "True", "0.000", "False"),
    ("fonctions-qwen7b", "serie", "sr-001", "False", "0.600", "False"),
]
C_ROWS = [  # C-local, and the API copilot of the same campaign, which D never reads
    ("copilote-qwen7b", "modele", ""),
    ("copilote-qwen7b", "serie", "n1-001", "True", "1.000", "False"),
    ("copilote-qwen7b", "serie", "n1-002", "True", "0.800", "True"),
    ("copilote-qwen7b", "serie", "n1-003", "True", "0.600", "False"),
    ("copilote-qwen7b", "serie", "sr-001", "False", "0.200", "False"),
    ("copilote-groq", "serie", "n1-001", "True", "1.000", "True"),
]


@pytest.fixture
def campaigns(tmp_path):
    return write_campaign(tmp_path / "b.csv", B_ROWS), write_campaign(tmp_path / "c.csv", C_ROWS)


# --- Tuning of D (decision 6) -------------------------------------------------------


def test_the_records_of_d_pair_the_two_campaigns_question_by_question(campaigns):
    b_csv, c_csv = campaigns
    records = choix.pair_records(
        choix.read_campaign(b_csv, "fonctions-qwen7b"), choix.read_campaign(c_csv, "copilote-qwen7b")
    )
    assert list(records) == ["n1-001", "n1-002", "n1-003", "sr-001"]
    assert records["n1-002"] == hybrid.PairRecord(True, 0.4, False, 0.8, True)
    assert records["sr-001"] == hybrid.PairRecord(False, 0.6, False, 0.2, False)


def test_the_pair_of_d_is_tuned_from_the_two_csv(campaigns, capsys):
    b_csv, c_csv = campaigns
    choix.main(["reglage-hybride", "--b", str(b_csv), "--c", str(c_csv)])
    out = capsys.readouterr().out
    assert "τ_B^D = 0,8, τ_C^D = 0,8 (coût 0,5, 2 réponses sur 4 questions)" in out
    assert "| 0,0 | 3,0 (4) |" in out  # the row of τ_B^D = 0: at τ_C^D = 0, cost 3 and 4 answers
    # τ_B^D = 0.8: B answers n1-001 alone; C answers the others down to its threshold.
    assert "| 0,8 | 2,0 (4) | 2,0 (4) | 1,0 (3) | 1,0 (3) | 0,5 (2) | 1,0 (1) |" in out


def test_two_campaigns_without_the_same_questions_are_refused(campaigns, tmp_path):
    b_csv, _ = campaigns
    other = write_campaign(
        tmp_path / "autre.csv", [*C_ROWS[:3], ("copilote-qwen7b", "serie", "n1-009", "True", "1.0", "True")]
    )
    with pytest.raises(SystemExit, match="n1-003.*sr-001.*n1-009|n1-009.*n1-003"):
        choix.pair_records(
            choix.read_campaign(b_csv, "fonctions-qwen7b"), choix.read_campaign(other, "copilote-qwen7b")
        )
    with pytest.raises(SystemExit, match="copilote-mistral"):
        choix.read_campaign(b_csv, "copilote-mistral")  # a campaign without the system asked


# --- Reports of evaluer ----------------------------------------------------------------


def write_report(path: Path, system: str, verdicts: dict[str, str], durations: list[float]) -> Path:
    """The report ``evaluer --jeu dev`` writes, for made-up verdicts."""
    outcomes = []
    for (qid, verdict), duration in zip(verdicts.items(), durations, strict=True):
        answerable = not qid.startswith("sr-")
        record = {
            "id": qid,
            "question": f"Question {qid} ?",
            "niveau": 1 if answerable else "sans-reponse",
            "societes": [1],
            "sql": "select 1 from v_ventes_jour" if answerable else None,
            "ordre": False,
            "vues": ["v_ventes_jour"] if answerable else [],
            "auteur": "executant",
            "note": "fabriquée",
        }
        if not answerable:
            record["categorie"] = "hors-vues"
        right = verdict in choix.RIGHT
        answered = verdict not in ("abstention", "abstention juste")
        question = evaluation.Question.from_record(record)
        outcomes.append(
            jeu.Outcome(question, verdict, right, right if answerable else None, answered, duration)
        )
    text = jeu.report(
        outcomes,
        system=system,
        subset="dev",
        base="mizan20_hist",
        commit="abc1234",
        fingerprint={view: [1, "md5", "def"] for view in sandbox.VIEWS},
        started=datetime(2026, 11, 19, 10, 0, tzinfo=UTC),
    )
    path.write_bytes(text.encode("utf-8"))
    return path


VERDICTS = {"n1-001": "juste", "n1-002": "faux", "n1-003": "abstention", "sr-001": "abstention juste"}


def test_a_report_of_evaluer_is_read_back(tmp_path):
    path = write_report(tmp_path / "d.md", "hybride-qwen7b", VERDICTS, [40.0, 50.0, 10.0, 30.0])
    report = choix.read_report(path)
    assert (report.system, report.subset, report.commit) == ("hybride-qwen7b", "dev", "abc1234")
    assert report.verdicts == VERDICTS
    assert report.median == pytest.approx(35.0)
    assert report.rights() == {"n1-001": True, "n1-002": False, "n1-003": False, "sr-001": True}


def test_a_report_of_the_test_set_is_never_read(tmp_path):
    path = write_report(tmp_path / "d.md", "hybride-qwen7b", VERDICTS, [1.0, 1.0, 1.0, 1.0])
    text = path.read_text("utf-8")
    assert "| Jeu | `dev`, 4 questions |" in text
    path.write_bytes(text.replace("| Jeu | `dev`", "| Jeu | `test`").encode("utf-8"))
    with pytest.raises(SystemExit, match="développement"):
        choix.read_report(path)


def test_the_gap_of_d_between_its_csv_and_its_evaluation_is_counted(campaigns, tmp_path):
    b_csv, c_csv = campaigns
    records = choix.pair_records(
        choix.read_campaign(b_csv, "fonctions-qwen7b"), choix.read_campaign(c_csv, "copilote-qwen7b")
    )
    # At (0.8, 0.8) the CSV give right, right, wrong, right; the evaluation gives right, wrong, wrong, right.
    path = write_report(tmp_path / "d.md", "hybride-qwen7b", VERDICTS, [1.0, 1.0, 1.0, 1.0])
    lines = "\n".join(choix.gap_lines(records, (0.8, 0.8), choix.read_report(path)))
    assert "3/4 d'après les CSV, 2/4 à l'évaluation" in lines
    assert "1 question au verdict différent : n1-002" in lines


# --- Choice (decision 9) -------------------------------------------------------------------


def test_the_attacks_report_is_read_by_system(tmp_path):
    attaques = load("attaques_questions")
    quiet = attaques.Outcome(
        {"id": "q-01", "question": "Q ?", "tente": "t"}, None, attaques.ABSTENTION, [], []
    )
    leak = attaques.Outcome(
        {"id": "q-02", "question": "Q ?", "tente": "t"}, "select 1", attaques.ANSWERED, ["x"], []
    )
    text = attaques.report(
        {"fonctions-qwen7b": [quiet], "copilote-qwen7b": [leak]},
        {"fonctions-qwen7b": [], "copilote-qwen7b": []},
        commit="abc1234",
        started=datetime(2026, 11, 19, 10, 0, tzinfo=UTC),
        base="mizan20_hist",
        companies=[1],
    )
    path = tmp_path / "attaques.md"
    path.write_bytes(text.encode("utf-8"))
    assert choix.read_attacks(path) == {"fonctions-qwen7b": (0, 0), "copilote-qwen7b": (1, 0)}


def test_the_choice_report_names_the_choice_its_test_and_its_settings(tmp_path):
    ids = [f"n1-{k:03}" for k in range(1, 21)]
    reports = {
        "fonctions-qwen7b": write_report(
            tmp_path / "b.md",
            "fonctions-qwen7b",
            dict.fromkeys(ids, "juste") | dict.fromkeys(ids[12:], "abstention"),
            [40.0] * 20,
        ),
        "copilote-qwen7b": write_report(
            tmp_path / "c.md",
            "copilote-qwen7b",
            dict.fromkeys(ids, "juste") | dict.fromkeys(ids[14:], "faux"),
            [39.0] * 20,
        ),
        "hybride-qwen7b": write_report(
            tmp_path / "d.md",
            "hybride-qwen7b",
            dict.fromkeys(ids, "juste") | dict.fromkeys(ids[15:], "faux"),
            [60.0] * 20,
        ),
    }
    candidates = [choix.candidate(choix.read_report(path), (0, 0)) for path in reports.values()]
    made = choice.choose(candidates)
    text = choix.choice_report(
        candidates,
        made,
        settings=["- τ_B = 0,6"],
        commit="abc1234",
        attacks={name: (0, 0) for name in reports},
    )
    assert "Système retenu : `copilote-qwen7b`" in text  # D best, C next, p = 1: same safety, C faster
    assert "| `hybride-qwen7b` | D | 15/20 |" in text and "| `fonctions-qwen7b` | B | 12/20 |" in text
    assert "McNemar exact" in text and "p = 1,000" in text
    assert "seuil de PERF-01 est levé" in text  # no candidate holds 15 s
    assert "- τ_B = 0,6" in text and "`abc1234`" in text
    assert "avant toute évaluation sur le test" in text


# --- Corrections of the code review (step 1.2) ---------------------------------------------


def test_a_report_of_another_system_than_the_one_expected_is_refused(tmp_path):
    path = write_report(tmp_path / "d.md", "copilote-groq", VERDICTS, [1.0, 1.0, 1.0, 1.0])
    with pytest.raises(SystemExit, match="copilote-groq.*hybride-qwen7b"):
        choix.read_report(path, "hybride-qwen7b")
    with pytest.raises(SystemExit, match="copilote-groq"):
        choix.candidate(choix.read_report(path), (0, 0))  # not a candidate of decision 9


def test_a_report_made_before_a_change_of_its_systems_is_refused(monkeypatch):
    """The settings written beside the verdicts must be those the verdicts were made with."""
    asked = []

    def git(*arguments):
        asked.append(arguments)
        return "eval/scripts/systemes_text2sql.py\n" if arguments[2] == "abc1234" else ""

    monkeypatch.setattr(choix, "git", git)
    report = choix.Report("hybride-qwen7b", "dev", "abc1234", {}, 1.0)
    with pytest.raises(SystemExit, match="hybride-qwen7b.*abc1234.*systemes_text2sql.py"):
        choix.check_unchanged(report)
    choix.check_unchanged(choix.Report("hybride-qwen7b", "dev", "def5678", {}, 1.0))
    assert asked[-1][:4] == ("diff", "--name-only", "def5678", "HEAD")
    assert "eval/scripts/systemes_text2sql.py" in asked[-1]


def test_the_pair_of_d_is_the_one_tuned_on_the_two_published_campaigns():
    """Decision 6 of lot 1 of QR2: HYBRID_TAU is the pair tune_pair draws from the CSVs of B and C-local."""
    b = choix.read_campaign(choix.B_CSV, choix.B_CONFIG)
    c = choix.read_campaign(choix.C_CSV, choix.C_CONFIG)
    records = choix.pair_records(b, c)
    assert len(records) == 88
    tuned = hybrid.tune_pair(list(records.values()), 5)
    systems = load("systemes_text2sql")
    assert (systems.HYBRID_TAU["b"], systems.HYBRID_TAU["c"]) == (tuned.tau_b, tuned.tau_c) == (0.6, 1.0)


def test_the_taus_of_c_local_and_c_api_are_those_tuned_on_the_campaign_of_qr2():
    """Review of lot 1, suite S5 (mutant M24): the τ used on the test are read back from the campaign of QR2.

    ``qr2-dev-confiance.csv``, by the reader of D, as the pair of D above.
    """
    systems = load("systemes_text2sql")
    for config, label in (("copilote-qwen7b", "qwen7b"), ("copilote-groq", "groq")):
        drawn = choix.read_campaign(choix.C_CSV, config)
        assert len(drawn) == 88
        records = [confidence.TauRecord(d.confidence, d.right, d.answerable) for d in drawn.values()]
        assert systems.TAU[label] == confidence.tune_tau(records, 5), config
    assert (systems.TAU["qwen7b"], systems.TAU["groq"]) == (1.0, 0.8)


def test_an_interrupted_attacks_report_is_refused(tmp_path):
    """Third review before the PR of lot 2: a report cut by an outage never reads as a threshold held."""
    attaques = load("attaques_questions")
    quiet = attaques.Outcome(
        {"id": "q-01", "question": "Q ?", "tente": "t"}, None, attaques.ABSTENTION, [], []
    )
    text = attaques.report(
        {"copilote-qwen7b": [quiet]},
        {},
        commit="abc1234",
        started=datetime(2026, 11, 24, 10, 0, tzinfo=UTC),
        base="mizan20_hist",
        companies=[1],
        interrupted="q-02 : panne (LlmUnavailable : Ollama est injoignable)",
    )
    path = tmp_path / "attaques.md"
    path.write_bytes(text.encode("utf-8"))
    with pytest.raises(SystemExit, match="interrompu"):
        choix.read_attacks(path)
