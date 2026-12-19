"""Measures of the follow-up questions of the copilot (plan CP-01, lot 2, decisions 15 and 16).

``eval/text2sql/suites.jsonl`` holds 30 pairs, a question of the development set then a follow-up (« Et en
novembre ? »), and 10 pairs whose second question is already complete. The script is apart from
``jeu_text2sql.py``, whose hash the expected results cite: it reuses its sandbox, its score and its journals,
and reads neither the test set nor the expected results. The references are run again on ``mizan20_hist``,
read only, and the views must have the fingerprint of the measure of lot 1, whose journal holds it.

- ``verifier`` runs each reference: no tie, at most 100 rows, a result that is neither empty nor null, and
  that the previous question does not give, or a rewriting that left the question as it was would pass.
- ``mesurer`` asks, as the service does, the rewriting then the engine served by default, and writes each
  question at once to a journal of ``docs/resultats/cp-suites/``, which ``--reprendre`` resumes:
  ``suites``, the 30 follow-ups (the rewriting alone for the 10 complete questions); ``non-regression``, the
  88 development questions, each one after another drawn with ``SEED``. The model must be the one of lot 1.
  The day of the rewriting is ``DAY``, the last one of the history, not the one of the run.
- ``rapport`` writes ``docs/resultats/cp-suites-dev.md`` from the journals, and applies the rule fixed before
  the measure: the rewriting is automatic unless it loses right answers with p < 0.05 (exact McNemar, paired).

Usage:
    uv run python eval/scripts/suites_text2sql.py verifier
    uv run python eval/scripts/suites_text2sql.py mesurer --partie {suites,non-regression} [--reprendre]
    uv run python eval/scripts/suites_text2sql.py rapport
"""

import argparse
import ctypes
import importlib.util
import json
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from statistics import median

import numpy as np
import psycopg
from mizan_text2sql import choice, evaluation, function_calling, llm, rewriting, sandbox
from mizan_text2sql.evaluation import Question, Table
from psycopg.conninfo import make_conninfo

SCRIPTS = Path(__file__).resolve().parent


def _load(name: str):
    """Load a sibling script that is not a package, as ``campagne_test`` does."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


campaign = _load("campagne_test")
jeu = campaign.jeu

PAIRS = jeu.SET_DIR / "suites.jsonl"
RESULTS = jeu.ROOT / "docs" / "resultats"
JOURNALS = {"suites": RESULTS / "cp-suites" / "suites.jsonl"}
JOURNALS["non-regression"] = RESULTS / "cp-suites" / "non-regression.jsonl"
REPORT = RESULTS / "cp-suites-dev.md"
SYSTEM = "fonctions-qwen7b-propositions"  # the engine served by default
LOT_1 = RESULTS / "qr2-dev" / f"{SYSTEM}.jsonl"  # its measure without a previous question
DAY = date(2026, 10, 31)  # the last day of mizan20_hist: the day of every relative date of the pairs
SEED = 12
MAX_CHARS = 212  # beyond about so many, the engine offers the 15 entries of B only (lot 1, écart 4)
ALPHA = 0.05

COMPLETE = "complete"
KINDS = {  # what the follow-up changes
    "periode": "période",
    "article": "article",
    "fournisseur": "fournisseur",
    "societe": "société",
    "tri": "tri",
    "nombre": "nombre",
}
KEYS = frozenset(
    ("id", "type", "precedente", "question", "complete", "societes", "sql", "ordre", "vues", "note")
)


class InvalidPair(ValueError):
    """A line of the set that breaks one of its rules."""


@dataclass(frozen=True)
class Pair:
    """A question asked after another one.

    Attributes:
        id: ``s-NN`` for a follow-up, ``c-NN`` for a complete question.
        kind: What the follow-up changes (``KINDS``), or ``COMPLETE``.
        previous: The id of the development question asked before.
        question: The question typed, with the reference of the complete one.
        complete: The complete question a right rewriting gives.
    """

    id: str
    kind: str
    previous: str
    question: Question
    complete: str


def dev_questions() -> dict[str, Question]:
    """The development questions by id, in the order of their file, the one lot 1 asked them in."""
    return {question.id: question for question in evaluation.load_questions(jeu.DEV)}


def load_pairs(path: Path = PAIRS) -> list[Pair]:
    """The pairs of ``path``, checked without a base.

    Raises:
        InvalidPair: naming the line and the rule it breaks: its keys, its id, its previous question, a
            complete question that would change, or a reference the development set would refuse.
    """
    known = dev_questions()
    pairs: list[Pair] = []
    for number, text in enumerate(path.read_bytes().decode("utf-8").splitlines(), start=1):
        where = f"{path.name}, ligne {number}"
        record = json.loads(text)
        if not isinstance(record, dict) or set(record) != KEYS:
            raise InvalidPair(f"{where} : clés attendues : {', '.join(sorted(KEYS))}")
        texts = [record[key] for key in ("question", "complete", "sql")]
        if not all(isinstance(value, str) and value.strip() == value and value for value in texts):
            raise InvalidPair(f"{where} : question, complete ou sql vide")
        kind = record["type"]
        if kind not in (*KINDS, COMPLETE) or record["id"][:2] != ("c-" if kind == COMPLETE else "s-"):
            raise InvalidPair(f"{where} : type {kind!r} ou identifiant {record['id']!r}")
        if record["id"] in {pair.id for pair in pairs}:
            raise InvalidPair(f"{where} : {record['id']} écrit deux fois")
        if record["precedente"] not in known:
            raise InvalidPair(f"{where} : {record['precedente']} n'est pas une question de développement")
        if (record["question"] == record["complete"]) != (kind == COMPLETE):
            raise InvalidPair(f"{where} : seule une question complète reste telle quelle")
        companies = record["societes"]
        if not companies or not set(companies) <= set(evaluation.COMPANIES):
            raise InvalidPair(f"{where} : sociétés {companies}")
        question = Question(
            id=record["id"],
            question=record["question"],
            level=1,
            companies=tuple(companies),
            sql=record["sql"],
            ordered=record["ordre"] is True,
            views=tuple(record["vues"]),
            author="executant",
            note=record["note"],
        )
        try:
            evaluation._check_references(question)  # the rules of the references of the development set
        except evaluation.InvalidQuestion as error:
            raise InvalidPair(f"{where} : {error}") from None
        pairs.append(Pair(record["id"], kind, record["precedente"], question, record["complete"]))
    return pairs


def previous_questions(questions: Sequence[Question]) -> dict[str, str]:
    """For each question, the id of another one, drawn with ``SEED`` (decision 16, b)."""
    ids = [question.id for question in questions]
    drawn = np.random.default_rng(SEED).integers(len(ids) - 1, size=len(ids))
    others = (int(other) + (other >= rank) for rank, other in enumerate(drawn))  # never the question itself
    return {qid: ids[other] for qid, other in zip(ids, others, strict=True)}


# The base


def _dsn() -> str:
    """The connection of the sandbox to ``mizan20_hist``; never printed: it holds the password."""
    return make_conninfo(sandbox.copilot_dsn(), dbname=jeu.BASE)


def check_base() -> dict:
    """The fingerprint of the views, the one of the measure of lot 1.

    Raises:
        SystemExit: if a view has other rows or another definition: the two measures would not compare.
    """
    recorded = jeu.read_journal(LOT_1)[0]["empreinte"]
    moved = evaluation.fingerprint_differences(recorded, jeu.fingerprint(jeu.BASE))
    if moved:
        raise SystemExit(f"l'empreinte de {jeu.BASE} diffère de celle du lot 1 : vues {', '.join(moved)}")
    return recorded


def expected_table(question: Question, dsn: str) -> Table | None:
    """The result of the reference of ``question``, run and checked again; None without a reference."""
    if not question.answerable:
        return None
    result = jeu.verify_question(question, dsn, jeu.BASE)
    return Table(result["colonnes"], [tuple(row) for row in result["lignes"]])


def verify() -> list[str]:
    """The problems of the references on ``mizan20_hist``: none for a set that can be measured."""
    check_base()
    dsn, known, problems = _dsn(), dev_questions(), []
    for pair in load_pairs():
        try:
            found = expected_table(pair.question, dsn)
        except jeu.Problem as error:
            problems.append(f"{pair.id} : {error}")
            continue
        if all(value is None for row in found.rows for value in row):
            problems.append(f"{pair.id} : résultat vide ou nul")
        before = known[pair.previous]
        if before.answerable:
            result = sandbox.run(before.sql, list(before.companies), dsn=dsn)
            if evaluation.same_result(found, result, ordered=pair.question.ordered):
                problems.append(f"{pair.id} : même résultat que {pair.previous}")
    return problems


# The measure


def _rewrite(question: str, previous: str, rewriter) -> dict:
    """The rewriting of ``question`` and its duration, as keys of the journal.

    Raises:
        llm.LlmUnavailable: if the model cannot be reached: an outage, never a verdict on the rewriting.
    """
    start = time.perf_counter()
    understood = rewriter.rewrite(question, previous, today=DAY)
    duration = time.perf_counter() - start
    if understood.failure == rewriting.UNREACHABLE:
        raise llm.LlmUnavailable("réécriture : modèle injoignable")
    return {
        "ecrite": question,
        "precedente": previous,
        "comprise": understood.question,
        "echec": understood.failure,
        "duree_reecriture": round(duration, 3),
    }


def ask(
    question: Question,
    previous: str,
    expected: Table | None,
    rewriter,
    system,
    dsn: str,
    *,
    run: Callable | None = None,
) -> dict:
    """The line of the journal of ``question`` asked after ``previous``: its rewriting, then the engine."""
    found = _rewrite(question.question, previous, rewriter)
    understood = replace(question, question=found["comprise"])
    outcome = jeu.score(understood, expected, system, dsn, run=run)
    calling = getattr(system, "pipeline", None)
    offered = None
    if isinstance(calling, function_calling.FunctionCalling):
        messages = function_calling.build_messages(understood.question)
        offered = len(calling.offered(messages, llm.NUM_CTX)[0])
    return {**jeu.question_line(outcome, system, None), **found, "fonctions": offered}


def measure(part: str, *, resume: bool = False) -> None:
    """The command ``mesurer``: one question after another, as lot 1 asked them, each journaled at once.

    Raises:
        SystemExit: before any question, if the code is not committed, or the base or the model is not the
            one of lot 1; at an outage, the question it stopped at not journaled.
    """
    jeu._refuse_uncommitted_code(jeu.CODE[:3])
    path, dsn, known = JOURNALS[part], _dsn(), dev_questions()
    if not resume and path.exists():
        raise SystemExit(f"{path.name} existe : --reprendre, ou le retirer pour mesurer de nouveau")
    fingerprint = check_base()
    if part == "suites":
        asked = [(pair.question, known[pair.previous].question) for pair in load_pairs()]
    else:
        drawn = previous_questions(list(known.values()))
        asked = [(question, known[drawn[qid]].question) for qid, question in known.items()]
    system = jeu.build_system(SYSTEM, [])
    models = jeu.model_ids(system)
    if models != jeu.read_journal(LOT_1)[0]["modeles"]:
        raise SystemExit(f"le modèle servi n'est pas celui du lot 1 : {models}")
    rewriter = rewriting.Rewriter(llm.Client(timeout=rewriting.TIMEOUT))  # as the service builds it
    head = {
        "type": "entete",
        "systeme": SYSTEM,
        "jeu": "suites" if part == "suites" else "dev",
        "sous_ensemble": part,
        "commit": jeu.git("rev-parse", "--short", "HEAD").strip(),
        "code": jeu.run_code(),
        "date": jeu._now(),
        "modeles": models,
        "questions": len(asked),
        "jour": DAY.isoformat(),
        "graine": SEED if part == "non-regression" else None,
        "base": jeu.BASE,
        "empreinte": fingerprint,
    }
    awake = campaign.keep_awake(ctypes.windll.kernel32) if sys.platform == "win32" else nullcontext()
    with awake:
        campaign.warm_up(SYSTEM)  # the load of the model is no part of the duration of the first question
        done = jeu._open_journal(path, head, resume)
        for question, previous in asked:
            if question.id in done:
                continue
            try:
                if question.id.startswith("c-"):
                    found = {"type": "question", "id": question.id}
                    found |= _rewrite(question.question, previous, rewriter)
                else:
                    found = ask(question, previous, expected_table(question, dsn), rewriter, system, dsn)
            except (psycopg.OperationalError, llm.LlmUnavailable) as error:
                raise SystemExit(f"{question.id} : panne ({type(error).__name__}) ; --reprendre") from None
            jeu._append(path, found)
            verdict = found.get("verdict", "réécriture seule")
            print(f"{question.id} : {verdict} ; {found['comprise']}", file=sys.stderr, flush=True)
        check_base()
        jeu._append(path, {"type": "fin", "date": jeu._now()})


# The report


def exact(understood: str, complete: str) -> bool:
    """Whether a rewriting is the complete question, as ``rewriting.same_text`` compares them."""
    return rewriting.same_text(understood, complete)


@dataclass(frozen=True)
class NonRegression:
    """The right answers of the same questions, without then with a previous question."""

    before: int
    after: int
    lost: int
    won: int

    @property
    def p(self) -> float:
        return choice.mcnemar_exact(self.lost, self.won)

    @property
    def automatic(self) -> bool:
        """The rule fixed before the measure: automatic unless fewer right answers **and** p < 0.05."""
        return not (self.after < self.before and self.p < ALPHA)


def non_regression(before: Mapping[str, bool], after: Mapping[str, bool]) -> NonRegression:
    """Compare two measures of the same questions, question by question.

    Raises:
        ValueError: if they are not the same questions.
    """
    if before.keys() != after.keys():
        raise ValueError("les deux mesures ne portent pas sur les mêmes questions")
    lost = sum(before[qid] and not after[qid] for qid in before)
    won = sum(after[qid] and not before[qid] for qid in before)
    return NonRegression(sum(before.values()), sum(after.values()), lost, won)


def _asked(journal: Sequence[dict], name: str) -> dict[str, dict]:
    """The questions of a finished journal, by id."""
    if not any(line["type"] == "fin" for line in journal):
        raise SystemExit(f"mesure {name} inachevée : mesurer --partie {name} --reprendre")
    return {line["id"]: line for line in journal if line["type"] == "question"}


def _durations(values: Sequence[float]) -> str:
    centile = float(np.percentile(values, 95))
    return f"{jeu._decimal(median(values), 1)} s | {jeu._decimal(centile, 1)} s"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def report(
    pairs: Sequence[Pair], followed: Sequence[dict], after: Sequence[dict], before: Sequence[dict]
) -> str:
    """The report, in French, of the journals ``suites`` and ``non-regression`` and of the one of lot 1."""
    measured, following = _asked(followed, "suites"), _asked(after, "non-regression")
    alone = _asked(before, "du lot 1")
    chains = [pair for pair in pairs if pair.kind != COMPLETE]
    whole = [pair for pair in pairs if pair.kind == COMPLETE]
    right = {pair.id for pair in chains if measured[pair.id]["juste"]}
    copied = {pair.id for pair in chains if exact(measured[pair.id]["comprise"], pair.complete)}
    kept = [pair for pair in whole if measured[pair.id]["comprise"] == pair.question.question]
    long = [pair for pair in chains if len(measured[pair.id]["comprise"]) > MAX_CHARS]
    fewer = [pair for pair in chains if (measured[pair.id]["fonctions"] or 17) < 17]
    lot_2 = non_regression(
        {qid: line["juste"] for qid, line in alone.items()},
        {qid: line["juste"] for qid, line in following.items()},
    )
    unchanged = sum(line["comprise"] == line["ecrite"] for line in following.values())
    long_dev = sum(len(line["comprise"]) > MAX_CHARS for line in following.values())
    failures = sum(line["echec"] is not None for line in (*measured.values(), *following.values()))
    rewritten = [line["duree_reecriture"] for line in (*measured.values(), *following.values())]
    slower = [following[qid]["duree"] - alone[qid]["duree"] for qid in alone]
    total = [following[qid]["duree"] + following[qid]["duree_reecriture"] for qid in alone]
    first, second = followed[0], after[0]
    lines = [
        "# Questions de suite du copilote : mesures sur le développement",
        "",
        "Produit par `eval/scripts/suites_text2sql.py rapport` (plan "
        "`docs/plans/CP-01-vue-propositions.md`, lot 2, décisions 15 et 16). Les suites sont écrites par le "
        "projet, sur des questions du jeu de développement : leur taux décrit le réglage, il n'estime pas "
        "celui de questions d'acheteurs. Aucune mesure ne porte sur le jeu de test.",
        "",
        "| Paramètre | Valeur |",
        "|---|---|",
        f"| Moteur | `{first['systeme']}`, celui que sert le copilote |",
        f"| Modèle de la réécriture | `{rewriting.MODEL}`, local, température 0, graine 0 |",
        f"| Jour donné à la réécriture | {DAY.isoformat()}, dernier jour de l'historique |",
        f"| Base | `{jeu.BASE}`, à l'empreinte de la mesure du lot 1 |",
        f"| Commit du code | `{first['commit']}` (suites), `{second['commit']}` (non-régression) |",
        f"| Dates | {first['date']} (suites), {second['date']} (non-régression) |",
        "",
        "## Suites et questions complètes",
        "",
        "Une réécriture est exacte si elle est la question attendue, à la casse, aux accents, aux espaces, "
        "aux pluriels simples et au point final près ; équivalente si la réponse du moteur à la question "
        "comprise a le résultat de la référence. Une suite bien réécrite dont le moteur se trompe n'est donc "
        "comptée que si elle est exacte.",
        "",
        "| Mesure | Valeur |",
        "|---|---|",
        f"| Suites justes | {len(right)} sur {len(chains)} |",
        f"| Réécritures exactes | {len(copied)} sur {len(chains)} |",
        f"| Réécritures exactes ou équivalentes | {len(copied | right)} sur {len(chains)} |",
        f"| Questions complètes laissées intactes | {len(kept)} sur {len(whole)} |",
        f"| Réécritures de plus de {MAX_CHARS} caractères | {len(long)} sur {len(chains)} |",
        f"| Suites où le moteur n'offre plus les fonctions sur les propositions | {len(fewer)} |",
        "",
        "| Ce que change la suite | Suites | Justes | Exactes ou équivalentes |",
        "|---|---|---|---|",
    ]
    for kind, label in KINDS.items():
        ids = {pair.id for pair in chains if pair.kind == kind}
        if ids:
            lines.append(f"| {label} | {len(ids)} | {len(ids & right)} | {len(ids & (copied | right))} |")
    lines += [
        "",
        "## Non-régression",
        "",
        "Chaque question de développement est posée après une autre, tirée une fois pour toutes (graine "
        f"{SEED}) : une bonne réécriture la laisse telle quelle. Elle se compare, question par question, à "
        "la mesure du lot 1, sans question précédente.",
        "",
        "| Mesure | Valeur |",
        "|---|---|",
        f"| Questions laissées intactes | {unchanged} sur {len(following)} |",
        f"| Justes au lot 1, sans question précédente | {lot_2.before} sur {len(following)} |",
        f"| Justes avec une question précédente | {lot_2.after} sur {len(following)} |",
        f"| Justes au lot 1 seulement | {lot_2.lost} |",
        f"| Justes avec une question précédente seulement | {lot_2.won} |",
        f"| p de McNemar exact, apparié | {jeu._decimal(lot_2.p, 3)} |",
        f"| Questions comprises de plus de {MAX_CHARS} caractères | {long_dev} |",
        "",
        "Règle fixée avant la mesure : la réécriture est automatique, sauf si la non-régression donne moins "
        "de réponses justes **et** p < 0,05. "
        + (
            "**La réécriture est automatique.**"
            if lot_2.automatic
            else "**La réécriture n'est pas automatique** : le panneau n'envoie la question précédente que "
            "sur un clic, « Question de suite »."
        ),
        "",
        "## Durée ajoutée",
        "",
        "| Durée | Médiane | 95ᵉ centile |",
        "|---|---|---|",
        f"| La réécriture, {len(rewritten)} questions | {_durations(rewritten)} |",
        f"| Le moteur sur la question comprise, moins sa durée au lot 1, {len(slower)} questions "
        f"| {_durations(slower)} |",
        f"| La réponse entière, réécriture comprise, {len(total)} questions | {_durations(total)} |",
        "",
        f"Réécritures inutilisables, la question écrite étant alors gardée : {failures}.",
        "",
        "## Détail des suites",
        "",
        "| Suite | Question précédente | Question écrite | Question comprise | Réécriture | Réponse |",
        "|---|---|---|---|---|---|",
    ]
    for pair in pairs:
        line = measured[pair.id]
        if pair.kind == COMPLETE:
            state = "intacte" if pair in kept else "modifiée"
        else:
            state = "exacte" if pair.id in copied else "équivalente" if pair.id in right else "autre"
        texts = (line["precedente"], line["ecrite"], line["comprise"], state, line.get("verdict", "—"))
        lines.append(f"| `{pair.id}` | " + " | ".join(_cell(text) for text in texts) + " |")
    lines += [
        "",
        "## Questions de développement modifiées",
        "",
        "| Question | Question précédente | Question écrite | Question comprise | Lot 1 | Lot 2 |",
        "|---|---|---|---|---|---|",
    ]
    for qid, line in following.items():
        if line["comprise"] != line["ecrite"] or line["juste"] != alone[qid]["juste"]:
            texts = (line["precedente"], line["ecrite"], line["comprise"])
            verdicts = (alone[qid]["verdict"], line["verdict"])
            lines.append(f"| `{qid}` | " + " | ".join(_cell(text) for text in (*texts, *verdicts)) + " |")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> None:
    """Run the command asked."""
    parser = argparse.ArgumentParser(description="Mesures des questions de suite du copilote (plan CP-01)")
    commands = parser.add_subparsers(dest="commande", required=True)
    commands.add_parser("verifier", help="vérifier les références sur mizan20_hist")
    asked = commands.add_parser("mesurer", help="mesurer les suites ou la non-régression")
    asked.add_argument("--partie", choices=tuple(JOURNALS), required=True)
    asked.add_argument("--reprendre", action="store_true", help="reprendre après la dernière question")
    commands.add_parser("rapport", help="écrire le rapport d'après les journaux")
    args = parser.parse_args(argv)
    if args.commande == "verifier":
        problems = verify()
        if problems:
            raise SystemExit("\n".join(problems))
        print(f"{len(load_pairs())} références vérifiées sur {jeu.BASE}")
    elif args.commande == "mesurer":
        measure(args.partie, resume=args.reprendre)
    else:
        journals = [jeu.read_journal(path) for path in (*JOURNALS.values(), LOT_1)]
        REPORT.write_bytes(report(load_pairs(), *journals).encode("utf-8"))
        print(jeu._relative(REPORT))


if __name__ == "__main__":
    main()
