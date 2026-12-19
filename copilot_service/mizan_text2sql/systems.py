"""The settings of the evaluated Text-to-SQL systems, one source for the evaluation and the service.

Decision 3 of plan HITL-02-CP-06. ``eval/scripts/systemes_text2sql.py`` builds the systems QR2 evaluated;
the service builds the engines it serves. Both read here the reference model, N, the thresholds τ and the
examples, so that they build the same systems; a test of ``eval/tests`` checks it, engine by engine. The
values are those of QR2: none changed when they moved here.
"""

from pathlib import Path

from mizan_text2sql import confidence, evaluation, pipeline

# Decision 6 of plan CP-02: the local reference model, "SQL only", for C-local, B and D.
REFERENCE_MODEL = "qwen2.5-coder:7b-instruct-q4_K_M"
N_DRAWS = confidence.DEFAULT_N  # 5 (cahier)
# τ of qwen7b and groq: tuned on the 88 development questions at lot 1 of QR2 (decision 5), by tune_tau with
# the costs of CP-04, from the campaign qr2-dev-confiance.csv (see the journal of QR2); the values of CP-04,
# tuned on 17 questions, stay in its report and journal. mistral was not measured (its free offer returned a
# persistent 429), so its τ stays 0 until a campaign can run. τ_B of fonctions-qwen7b is tuned on the
# development set at step 5.5 of lot 5 of plan CP-05, by tune_tau with the costs of CP-04, from
# cp05-fonctions-confiance.csv.
TAU = {"qwen7b": 1.0, "mistral": 0.0, "groq": 0.8, "fonctions-qwen7b": 0.6}
# The pair (τ_B^D, τ_C^D) of D, tuned on the grid k/5 × k/5 from cp05-fonctions-confiance.csv (B) and
# qr2-dev-confiance.csv (C-local) by ``choix_text2sql.py reglage-hybride`` (step 1.3.3 of QR2, see its
# journal): cost 33.0, 60 answers on the 88 development questions.
HYBRID_TAU = {"b": 0.6, "c": 1.0}

ROOT = Path(__file__).resolve().parents[2]  # Mizan/
DEV = ROOT / "eval" / "text2sql" / "dev.jsonl"  # the examples: the development set, never the test
CORRECTIONS = ROOT / "eval" / "text2sql" / "corrections.jsonl"  # reviewed, for the service only (HITL-04)
_examples: list[pipeline.Example] | None = None


def dev_examples() -> list[pipeline.Example]:
    """The examples of the pipeline: the answerable development questions, read once (decision 7 of CP-02)."""
    global _examples
    if _examples is None:
        _examples = [
            pipeline.Example(question.question, question.sql, question.views)
            for question in evaluation.load_questions(DEV)
            if question.sql is not None
        ]
    return _examples
