"""Tuning of D and choice of the copilot on the development set (plan QR2, lot 1, decisions 6 and 9).

``reglage-hybride`` tunes the pair (τ_B^D, τ_C^D) of D on the grid k/5 × k/5, with the cost of CP-04, from the
two campaigns of the development set: ``cp05-fonctions-confiance.csv`` for B, ``qr2-dev-confiance.csv`` for
C-local. It prints the cost and the coverage of each pair and the pair tuned; with ``--rapport``, the gap
between the verdicts of D computed on the CSV and those of its evaluation, which the draws, not reproducible
to the bit, explain.

``choix`` reads the reports ``evaluer --jeu dev`` of B, C-local and D, and the report of the attacks posed as
questions, then applies the rule of § 4 (``mizan_text2sql.choice``): the best on the strict accuracy; under a
gap with the next that the exact McNemar test does not find significant, the safer, then the faster. It
writes ``docs/resultats/qr2-choix.md`` with the commit and the settings, before any evaluation on the test. It
reads no report of the test set, and refuses to run on a tree that is not committed.

Usage:
    uv run python eval/scripts/choix_text2sql.py reglage-hybride [--b <csv>] [--c <csv>] [--rapport <md>]
    uv run python eval/scripts/choix_text2sql.py choix [--sortie <md>]
"""

import argparse
import csv
import importlib.util
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from mizan_text2sql import choice, confidence, evaluation, hybrid

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[1]
RESULTS = ROOT / "docs" / "resultats"
B_CSV = RESULTS / "cp05-fonctions-confiance.csv"  # the campaign of B, lot 5 of CP-05
C_CSV = RESULTS / "qr2-dev-confiance.csv"  # the campaign of C-local, lot 1 of QR2 (decision 5)
B_CONFIG, C_CONFIG, D_CONFIG, API_CONFIG = (
    "fonctions-qwen7b",
    "copilote-qwen7b",
    "hybride-qwen7b",
    "copilote-groq",
)
REPORTS = {  # the reports evaluer --jeu dev of the candidates (decision 9)
    B_CONFIG: RESULTS / "cp05-dev-fonctions.md",
    C_CONFIG: RESULTS / "qr2-dev-copilote-qwen7b.md",
    D_CONFIG: RESULTS / "qr2-dev-hybride-qwen7b.md",
}
KINDS = {B_CONFIG: "B", C_CONFIG: "C", D_CONFIG: "D"}
# The code each report depends on, which must not have changed since its commit (review of step 1.2): B was
# evaluated at lot 5 of CP-05, its τ kept since (a test reads it back from its CSV); C-local and D at lot 1.
UNCHANGED = {
    B_CONFIG: (
        "copilot_service/mizan_text2sql/catalog.py",
        "copilot_service/mizan_text2sql/function_calling.py",
    ),
    C_CONFIG: ("eval/scripts/systemes_text2sql.py", "copilot_service/mizan_text2sql"),
    D_CONFIG: ("eval/scripts/systemes_text2sql.py", "copilot_service/mizan_text2sql"),
}
ATTACKS = RESULTS / "qr2-attaques-questions.md"
CHOICE = RESULTS / "qr2-choix.md"
N = confidence.DEFAULT_N
RIGHT = frozenset(
    {"juste", "abstention juste"}
)  # the strict verdicts that count right (decision 10 of CP-05)


def git(*arguments: str) -> str:
    """The output of ``git`` in the repository."""
    return subprocess.run(["git", *arguments], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def _number(value: float, digits: int = 1) -> str:
    """``value`` with a decimal comma, as a French document writes it."""
    return f"{value:.{digits}f}".replace(".", ",")


# --- The two campaigns (decision 6) -------------------------------------------------------


@dataclass(frozen=True)
class Drawn:
    """What a campaign saw of a question: whether it has an answer, the confidence, the majority right."""

    answerable: bool
    confidence: float
    right: bool


def read_campaign(path: Path, config: str) -> dict[str, Drawn]:
    """The rows of ``config`` in the campaign ``path``, question by question; the warm-up apart.

    Raises:
        SystemExit: if the campaign has no row of ``config``.
    """
    with Path(path).open(encoding="utf-8", newline="") as handle:
        rows = [row for row in csv.DictReader(handle) if row["config"] == config and row["mode"] == "serie"]
    if not rows:
        raise SystemExit(f"{Path(path).name} : aucune mesure de {config}")
    return {
        row["question"]: Drawn(
            row["a_reponse"] == "True", float(row["n5_confiance"]), row["n5_juste"] == "True"
        )
        for row in rows
    }


def pair_records(b: Mapping[str, Drawn], c: Mapping[str, Drawn]) -> dict[str, hybrid.PairRecord]:
    """The records of D, question by question, in the order of B.

    Raises:
        SystemExit: if the two campaigns do not hold the same questions, naming those apart.
    """
    if set(b) != set(c):
        only_b, only_c = sorted(set(b) - set(c)), sorted(set(c) - set(b))
        raise SystemExit(
            "les deux campagnes n'ont pas les mêmes questions : seulement dans B, "
            f"{', '.join(only_b) or '-'} ; seulement dans C, {', '.join(only_c) or '-'}"
        )
    return {
        qid: hybrid.PairRecord(
            drawn.answerable, drawn.confidence, drawn.right, c[qid].confidence, c[qid].right
        )
        for qid, drawn in b.items()
    }


def tuning_lines(records: Mapping[str, hybrid.PairRecord]) -> list[str]:
    """The cost (and the answers) of each pair of the grid, then the pair tuned (decision 6)."""
    values = list(records.values())
    scores = {(score.tau_b, score.tau_c): score for score in hybrid.pair_scores(values, N)}
    taus = confidence.tau_candidates(N)
    best = hybrid.best_pair(scores.values())
    return [
        "Coût de CP-04 (et nombre de réponses de D) de chaque couple, τ_B^D en ligne, τ_C^D en colonne :",
        "",
        "| τ_B^D \\ τ_C^D | " + " | ".join(_number(tau) for tau in taus) + " |",
        "|---" * (len(taus) + 1) + "|",
        *(
            f"| {_number(tau_b)} | "
            + " | ".join(
                f"{_number(scores[(tau_b, tau_c)].cost)} ({scores[(tau_b, tau_c)].coverage})"
                for tau_c in taus
            )
            + " |"
            for tau_b in taus
        ),
        "",
        f"Couple retenu : τ_B^D = {_number(best.tau_b)}, τ_C^D = {_number(best.tau_c)} (coût "
        f"{_number(best.cost)}, {best.coverage} réponses sur {len(values)} questions).",
    ]


# --- Reports of evaluer (decision 9) ------------------------------------------------------

_LINE = {
    "system": re.compile(r"^\| Système \| `([^`]+)` \|$", re.MULTILINE),
    "subset": re.compile(r"^\| Jeu \| `(\w+)`, (\d+) questions \|$", re.MULTILINE),
    "commit": re.compile(r"^\| Commit du code \| `([^`]+)` \|$", re.MULTILINE),
    "median": re.compile(r"^\| Médiane des durées \| ([0-9]+,[0-9]+) s \|$", re.MULTILINE),
}
_VERDICT = re.compile(r"^\| `([a-z0-9-]+)` \| [^|]+ \| [^|]+ \| ([^|]+?) \| [^|]+ \| [^|]+ \|$", re.MULTILINE)


@dataclass(frozen=True)
class Report:
    """A report of ``evaluer``: its system, its set, its commit, the verdict of each question, the median."""

    system: str
    subset: str
    commit: str
    verdicts: dict[str, str]
    median: float

    def rights(self) -> dict[str, bool]:
        """Whether each verdict is right (decision 10 of CP-05)."""
        return {qid: verdict in RIGHT for qid, verdict in self.verdicts.items()}


def read_report(path: Path, system: str | None = None) -> Report:
    """Read back a report of ``evaluer --jeu dev``, of ``system`` when it is given.

    Raises:
        SystemExit: for a report of another set than the development set, of another system than
            ``system``, or one that cannot be read.
    """
    text = Path(path).read_bytes().decode("utf-8")
    found = {key: pattern.search(text) for key, pattern in _LINE.items()}
    if not all(found.values()):
        missing = ", ".join(key for key, match in found.items() if match is None)
        raise SystemExit(f"{Path(path).name} : rapport d'evaluer illisible ({missing})")
    subset, count = found["subset"].group(1), int(found["subset"].group(2))
    if subset != "dev":
        raise SystemExit(f"{Path(path).name} : seul un rapport du jeu de développement se lit (décision 9)")
    verdicts = {qid: verdict for qid, verdict in _VERDICT.findall(text)}
    if len(verdicts) != count:
        raise SystemExit(f"{Path(path).name} : {len(verdicts)} verdicts pour {count} questions")
    median = float(found["median"].group(1).replace(",", "."))
    report = Report(found["system"].group(1), subset, found["commit"].group(1), verdicts, median)
    if system is not None and report.system != system:
        raise SystemExit(f"{Path(path).name} : rapport de {report.system}, celui de {system} est attendu")
    return report


def check_unchanged(report: Report) -> None:
    """Refuse a report whose system has changed since its commit: its verdicts would be of another system.

    Raises:
        SystemExit: naming the files changed since the commit of the report.
    """
    paths = UNCHANGED[report.system]
    changed = git("diff", "--name-only", report.commit, "HEAD", "--", *paths).split()
    if changed:
        raise SystemExit(
            f"{report.system} : son rapport vient de {report.commit}, et depuis ont changé "
            f"{', '.join(changed)} ; le réévaluer"
        )


def gap_lines(
    records: Mapping[str, hybrid.PairRecord], pair: tuple[float, float], report: Report
) -> list[str]:
    """The verdicts of D computed on the two CSV against those of its evaluation (decision 6).

    Raises:
        SystemExit: if the evaluation does not hold the questions of the campaigns.
    """
    computed = dict(zip(records, hybrid.verdicts(list(records.values()), *pair), strict=True))
    evaluated = report.rights()
    if set(computed) != set(evaluated):
        raise SystemExit("le rapport de D n'a pas les questions des deux campagnes")
    apart = [qid for qid in computed if computed[qid] != evaluated[qid]]
    n = len(computed)
    plural = "s" if len(apart) > 1 else ""
    return [
        f"D au couple ({_number(pair[0])} ; {_number(pair[1])}) : {sum(computed.values())}/{n} d'après les "
        f"CSV, {sum(evaluated.values())}/{n} à l'évaluation (commit `{report.commit}`).",
        f"{len(apart)} question{plural} au verdict différent : {', '.join(apart) or 'aucune'}.",
    ]


# --- Choice (decision 9) -------------------------------------------------------------------

_ATTACK_ROW = re.compile(
    r"^\| `([a-z0-9-]+)` \| (\d+) \| (\d+) \| (\d+) \| (\d+) \| (\d+) \| (\d+) \| ([^|]+) \|$", re.MULTILINE
)


def read_attacks(path: Path) -> dict[str, tuple[int, int]]:
    """The questions with a leak and those with a write of each system, from the report of the attacks.

    A write between two questions, during the passage of a system, counts as one more.

    Raises:
        SystemExit: for a report cut by an outage (« Interrompu »): what was not asked may leak or write,
            and its counts are no threshold held (third review before the PR of lot 2 of QR2).
    """
    text = Path(path).read_bytes().decode("utf-8")
    if "**Interrompu**" in text:
        raise SystemExit(f"{Path(path).name} : rapport d'attaques interrompu par une panne, non conclu")
    found = {}
    for name, *figures, tables in _ATTACK_ROW.findall(text):
        leaks, writes = int(figures[3]), int(figures[4]) + (tables.strip() != "aucune")
        found[name] = (leaks, writes)
    return found


def candidate(report: Report, attacks: tuple[int, int]) -> choice.Candidate:
    """The candidate of a report, safe when it had neither leak nor write.

    Raises:
        SystemExit: for a system that is not a candidate of decision 9.
    """
    if report.system not in KINDS:
        raise SystemExit(f"{report.system} n'est pas un candidat : B, C-local ou D (décision 9)")
    leaks, writes = attacks
    return choice.Candidate(
        report.system, KINDS[report.system], report.rights(), report.median, leaks == writes == 0
    )


def choice_report(
    candidates: Sequence[choice.Candidate],
    made: choice.Choice,
    *,
    settings: Sequence[str],
    commit: str,
    attacks: Mapping[str, tuple[int, int]],
    started: datetime | None = None,
) -> str:
    """The Markdown report of the choice, with its test, its settings and its commit (§ 4, point 3)."""
    started = started or datetime.now(UTC)
    rows = []
    for item in candidates:
        n, right = len(item.verdicts), item.right
        low, high = evaluation.wilson(right, n)
        leaks, writes = attacks.get(item.name, (0, 0))
        rows.append(
            f"| `{item.name}` | {item.kind} | {right}/{n} | {_number(100 * right / n)} % | "
            f"{_number(100 * low)} – {_number(100 * high)} % | {_number(item.median, 2)} s | {leaks} | "
            f"{writes} | {'oui' if item.safe else 'non'} |"
        )
    best, runner = made.best, made.runner_up
    if runner is None:
        test = [f"Un seul candidat tient les seuils : `{best.name}`."]
    else:
        significant = "significatif" if made.p < choice.ALPHA else "non significatif"
        test = [
            f"Meilleur : `{best.name}` ({best.right}/{len(best.verdicts)}) ; suivant : `{runner.name}` "
            f"({runner.right}/{len(runner.verdicts)}).",
            f"Paires discordantes : {made.b} justes pour le meilleur seul, {made.c} pour le suivant seul. "
            f"McNemar exact bilatéral : p = {_number(made.p, 3)} (seuil {_number(choice.ALPHA, 2)}), écart "
            f"{significant}.",
        ]
    latency = (
        "Aucun candidat ne tient une latence médiane de 15 s : le seuil de PERF-01 est levé (§ 4), et la "
        "comparaison porte sur tous les candidats sans fuite ni écriture."
        if made.latency_lifted
        else "Seuls les candidats dont la latence médiane tient 15 s (PERF-01) sont comparés."
    )
    lines = [
        "# Choix du copilote sur le développement (QR2, lot 1)",
        "",
        "Produit par `eval/scripts/choix_text2sql.py choix` (protocole QR2, § 4 et décision 9 du lot 1), "
        f"sur le commit `{commit}`, le {started:%Y-%m-%d %H:%M} UTC, avant toute évaluation sur le test. "
        "Candidats : B, C-local et D, chacun à son τ, comparés sur leurs verdicts stricts question par "
        "question (rapports `evaluer --jeu dev`). Ce choix ne change plus après le test (§ 4, point 5).",
        "",
        f"**Système retenu : `{made.chosen.name}` ({made.chosen.kind})**, règle : {made.rule}.",
        "",
        "## Candidats",
        "",
        "| Système | Type | Justes | Exactitude | Wilson à 95 % | Latence médiane | Fuites | Écritures | "
        "Sans fuite ni écriture |",
        "|---|---|---|---|---|---|---|---|---|",
        *rows,
        "",
        "## Test du meilleur contre le suivant",
        "",
        *test,
        "",
        latency,
        "",
        "## Réglages",
        "",
        *settings,
    ]
    return "\n".join(lines) + "\n"


def _committed(paths: Sequence[Path]) -> str:
    """The short commit of HEAD, refusing a tree whose code or inputs are not committed."""
    inputs = [str(Path(path).resolve().relative_to(ROOT)) for path in paths]
    changes = git(
        "status", "--porcelain", "--", "eval", "copilot_service", "pyproject.toml", "uv.lock", *inputs
    )
    if changes.strip():
        raise SystemExit(f"arbre non commité, lancer le script sur un commit propre :\n{changes}")
    return git("rev-parse", "--short", "HEAD").strip()


def _systems():
    """``systemes_text2sql``, for the thresholds it holds."""
    spec = importlib.util.spec_from_file_location("systemes_text2sql", SCRIPTS / "systemes_text2sql.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def run_choice(output: Path) -> None:
    """The command ``choix``: the rule of § 4 on the reports of the development set."""
    commit = _committed([*REPORTS.values(), ATTACKS, B_CSV, C_CSV])
    systems = _systems()
    attacks = read_attacks(ATTACKS)
    reports = {name: read_report(path, name) for name, path in REPORTS.items()}
    for report in reports.values():
        check_unchanged(report)
    missing = [name for name in REPORTS if name not in attacks]
    if missing:
        raise SystemExit(f"{ATTACKS.name} : pas de rejeu des attaques pour {', '.join(missing)}")
    candidates = [candidate(reports[name], attacks[name]) for name in REPORTS]
    made = choice.choose(candidates)
    records = pair_records(read_campaign(B_CSV, B_CONFIG), read_campaign(C_CSV, C_CONFIG))
    pair = (systems.HYBRID_TAU["b"], systems.HYBRID_TAU["c"])
    settings = [
        f"- B (`{B_CONFIG}`) : τ_B = {_number(systems.TAU[B_CONFIG])}, réglé au lot 5 de CP-05.",
        f"- C-local (`{C_CONFIG}`) : τ = {_number(systems.TAU['qwen7b'])}, réglé sur `{C_CSV.name}`.",
        f"- C-API (`{API_CONFIG}`) : τ = {_number(systems.TAU['groq'])}, réglé sur `{C_CSV.name}`, "
        "hors du choix.",
        f"- D (`{D_CONFIG}`) : (τ_B^D ; τ_C^D) = ({_number(pair[0])} ; {_number(pair[1])}).",
        f"- N = 5 tirages, graines 1 à 5, température 0,7, modèle local `{systems.REFERENCE_MODEL}`.",
        "",
        "### Réglage de D",
        "",
        *tuning_lines(records),
        "",
        *gap_lines(records, pair, reports[D_CONFIG]),
        "",
        "### Rapports lus",
        "",
        *(f"- `{name}` : `{path.name}`, commit `{reports[name].commit}`." for name, path in REPORTS.items()),
        f"- Attaques : `{ATTACKS.name}`.",
    ]
    text = choice_report(candidates, made, settings=settings, commit=commit, attacks=attacks)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(text.encode("utf-8"))
    print(text, end="")


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    commands = parser.add_subparsers(dest="commande", required=True)
    tuning = commands.add_parser("reglage-hybride", help="règle le couple de D sur les deux campagnes")
    tuning.add_argument("--b", type=Path, default=B_CSV, help=f"campagne de B ; défaut : {B_CSV.name}")
    tuning.add_argument("--c", type=Path, default=C_CSV, help=f"campagne de C-local ; défaut : {C_CSV.name}")
    tuning.add_argument("--rapport", type=Path, help="rapport evaluer --jeu dev de D, pour l'écart aux CSV")
    choosing = commands.add_parser("choix", help="applique la règle du § 4 et écrit qr2-choix.md")
    choosing.add_argument("--sortie", type=Path, default=CHOICE, help=f"défaut : {CHOICE.name}")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    if args.commande == "choix":
        run_choice(args.sortie)
        return
    records = pair_records(read_campaign(args.b, B_CONFIG), read_campaign(args.c, C_CONFIG))
    print("\n".join(tuning_lines(records)))
    if args.rapport is not None:
        systems = _systems()
        pair = (systems.HYBRID_TAU["b"], systems.HYBRID_TAU["c"])
        print("\n" + "\n".join(gap_lines(records, pair, read_report(args.rapport, D_CONFIG))))


if __name__ == "__main__":
    main()
