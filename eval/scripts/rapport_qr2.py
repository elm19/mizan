"""Report of QR2, and system D composed from B and C-local (plan QR2, lot 2, decisions 11 and 12).

``composer`` writes the journal of D, ``hybride-qwen7b``, question by question from the journals of B and of
C-local, without asking anything again: the thresholds of D are those of B and of C-local (τ_B^D = τ_B = 0.6,
τ_C^D = τ_C = 1.0), so D gives the answer of B when B answers, else that of C-local when C-local answers, else
it abstains. Its duration is that of B, plus that of C-local when B does not answer; its confidence and its
majority are those of the branch that answers, or those of C when D abstains (decision 6 of lot 1). The
composition refuses two journals that do not hold the same questions, or whose code differs.

``rapport`` reads the journals of a set and refuses journals whose code differs or that are not finished. It
writes ``docs/resultats/qr2-test.md`` and ``qr2-test-verdicts.csv`` (identifier, system, verdict, confidence,
duration): the strict accuracy with its Wilson interval, the coverage, the precision and the lenient accuracy;
the cuts of § 3; the calibration; the latencies against PERF-01 (for an API system, its 429 waits included
and PERF-01 not concluded: decision of Marc, lot 3), the tokens, the cost at the paid tariff and what leaves
the station; the errors of the system by type (suite S2 of the review of lot 1); the exact McNemar
tests of the six pairs of A, B, C-local and D with the correction of Holm; CP-09, C-brut against its witness;
CP-07; the three analyses of sensitivity of § 3; and the choice of lot 1, which does not change. On the
development set, the report is a trial and is not committed.

Usage:
    uv run python eval/scripts/rapport_qr2.py composer [--jeu test]
    uv run python eval/scripts/rapport_qr2.py rapport [--jeu test] [--sortie <md>] [--csv <csv>]
"""

import argparse
import csv
import importlib.util
import io
import json
import math
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from statistics import median

from mizan_text2sql import choice, confidence, evaluation
from mizan_text2sql.evaluation import Question

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[1]


def _load(name: str):
    """Load a sibling script that is not a package, as ``mesure_text2sql`` loads its siblings."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


jeu = _load("jeu_text2sql")

B, C_LOCAL, D = "fonctions-qwen7b", "copilote-qwen7b", "hybride-qwen7b"
C_BRUT, WITNESS = "copilote-qwen7b-brut", "copilote-qwen7b-sans-exemples"
ROLES = {  # the systems of § 2, in the order of the report
    "regex": "A",
    B: "B",
    C_LOCAL: "C-local",
    D: "D",
    "pipeline-arctic": "C-local-2",
    "copilote-groq": "C-API",
    C_BRUT: "C-brut",
    WITNESS: "témoin de CP-09",
    "catalogue-oracle": "plafond du catalogue",
    "oracle": "contrôle",
    "abstention": "contrôle",
}
PAIRED = ("regex", B, C_LOCAL, D)  # § 4, point 4: the six pairs, by McNemar with Holm
CALIBRATED = (B, C_LOCAL, "copilote-groq", D, C_BRUT)  # decision 12
CP07 = (C_LOCAL, "pipeline-arctic", "copilote-groq")
PERF01_SECONDS = choice.PERF01_SECONDS
# § 3: the four test questions with a twin in development, and the six exposed to the session of A and B.
TWINS = ("n1-052", "n1-083", "n2-047", "n3-004")
EXPOSED = ("n1-004", "n1-012", "n1-015", "n1-032", "n1-040", "n1-050")
# The API systems, their tariff in dollars by million tokens (protocol CP-04), and what leaves the station.
API = {"copilote-groq": {"input": 0.15, "output": 0.60, "fournisseur": "Groq"}}
NO_MODEL = ("regex", "catalogue-oracle", "oracle", "abstention")  # A, its ceiling and the controls call none
# Decision of Marc (24 November 2026, lot 3): the duration of a question of an API system includes the waits
# of its client on a 429 of every key; its latency says so and does not conclude on PERF-01.
WAITS = "attentes 429 comprises"
NONE = "aucun modèle appelé, rien ne quitte le poste"
LOCAL = "modèle local (Ollama), rien ne quitte le poste"
SENT = (
    "l'invite vers {fournisseur} : la question, les vues décrites et les exemples ; jamais une ligne de "
    "résultat (SEC-06, journal des envois)"
)


@dataclass(frozen=True)
class Journal:
    """A journal of ``jeu_text2sql.py evaluer``: its header, its questions in order, the marked ones."""

    path: Path
    header: dict
    questions: dict[str, dict]
    marked: frozenset[str]
    finished: bool

    @property
    def system(self) -> str:
        return self.header["systeme"]


def load_journal(path: Path) -> Journal:
    """Read a journal: the questions judged, and those a reading marked (decision 10)."""
    lines = jeu.read_journal(Path(path))
    marked = {
        qid for line in lines if line.get("type") == "releve" for qid in line.get("questions_faussees", [])
    }
    return Journal(
        Path(path),
        lines[0],
        {line["id"]: line for line in lines if line.get("type") == "question"},
        frozenset(marked),
        any(line.get("type") == "fin" for line in lines),
    )


def _check(journals: Sequence[Journal]) -> None:
    """Refuse journals not finished, or whose code differs (decision 12).

    Raises:
        SystemExit: naming the journals at fault.
    """
    cut = [journal.path.name for journal in journals if not journal.finished]
    if cut:
        raise SystemExit(f"journaux inachevés : {', '.join(cut)} ; les reprendre avant le rapport")
    codes = {journal.header["code"] for journal in journals}
    if len(codes) > 1:
        names = ", ".join(f"{journal.path.name} ({journal.header['code'][:12]})" for journal in journals)
        raise SystemExit(f"code différent d'un journal à l'autre : {names}")


# --- D composed (decision 11) -------------------------------------------------------------------------------


def _sum(first: dict | None, second: dict | None) -> dict | None:
    """The tokens of two lines, or those of the one that has them."""
    if first is None or second is None:
        return first or second
    return {key: first[key] + second[key] for key in ("invite", "generes")}


def compose(b: Journal, c: Journal) -> list[dict]:
    """The journal of D, line by line, from the journals of B and of C-local (decision 11).

    Raises:
        SystemExit: for a journal not finished, two journals of other questions, sets or code.
    """
    _check([b, c])
    if set(b.questions) != set(c.questions):
        apart = sorted(set(b.questions) ^ set(c.questions))
        raise SystemExit(f"B et C-local n'ont pas les mêmes questions : {', '.join(apart)}")
    for key in ("jeu", "sous_ensemble"):
        if b.header[key] != c.header[key]:
            raise SystemExit(f"B et C-local n'ont pas le même {key} : {b.header[key]}, {c.header[key]}")
    head = {
        **b.header,
        "systeme": D,
        "date": jeu._now(),
        "modeles": {**b.header["modeles"], **c.header["modeles"]},
        "compose": {"B": b.path.name, "C": c.path.name},
    }
    lines, marked = [head], []
    for qid, first in b.questions.items():
        second = c.questions[qid]
        if first["erreur"] is not None or first["repondu"]:  # B failed, or B answers: C is never asked
            line = {**first, "branche": None if first["erreur"] else "B"}
            marked += [qid] if qid in b.marked else []
        else:
            marked += [qid] if qid in b.marked or qid in c.marked else []
            branch = None if second["erreur"] else ("C" if second["repondu"] else "abstention")
            line = {
                **second,
                "branche": branch,
                "raisons": first["raisons"],
                "duree": round(first["duree"] + second["duree"], 3),
                "jetons": _sum(first["jetons"], second["jetons"]),
            }
        lines.append(line)
    if marked:  # a duration biased in B, or in C where D asks it, is biased in D (decision 10)
        lines.append({"type": "releve", "compose": True, "questions_faussees": marked})
    lines.append({"type": "fin", "date": jeu._now()})
    return lines


# --- Statistics -------------------------------------------------------------------------------------------


def holm(pvalues: Mapping) -> dict:
    """The p-values corrected by Holm: the k-th smallest times m − k + 1, never below the last, at most 1."""
    corrected, running = {}, 0.0
    ordered = sorted(pvalues.items(), key=lambda item: item[1])
    for rank, (key, value) in enumerate(ordered):
        running = max(running, min(1.0, (len(ordered) - rank) * value))
        corrected[key] = running
    return corrected


def nearest_rank(values: Sequence[float], q: float) -> float:
    """The quantile ``q`` by the nearest rank, as the journal of lot 1 gives the 95th percentile."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(round(q * len(ordered), 9)) - 1)]


def non_discriminating(expected: Mapping[str, Mapping]) -> set[str]:
    """The questions whose expected result is empty, or made only of 0 and null (§ 3)."""

    def blank(value: object) -> bool:
        return value is None or (
            isinstance(value, int | float) and not isinstance(value, bool) and value == 0
        )

    return {qid for qid, result in expected.items() if all(blank(v) for row in result["lignes"] for v in row)}


def _number(value: float, digits: int) -> str:
    return f"{value:.{digits}f}".replace(".", ",")


def _percent(value: float) -> str:
    return f"{_number(100 * value, 1)} %"


def _wilson(right: int, n: int) -> str:
    low, high = evaluation.wilson(right, n)
    return f"{_percent(low)} – {_percent(high)}"


def _cell(lines: Sequence[dict]) -> str:
    """``right/n (accuracy)`` of ``lines``, or ``-`` without any."""
    if not lines:
        return "-"
    right = sum(line["juste"] for line in lines)
    return f"{right}/{len(lines)} ({_percent(right / len(lines))})"


def _accuracy_row(name: str, lines: Sequence[dict]) -> str:
    right, n = sum(line["juste"] for line in lines), len(lines)
    if not n:
        return f"| `{name}` | 0 | - | - | - |"
    return f"| `{name}` | {n} | {right} | {_percent(right / n)} | {_wilson(right, n)} |"


# --- The report (decision 12) -------------------------------------------------------------------------------


def _ordered(journals: Mapping[str, Journal]) -> list[str]:
    return [name for name in ROLES if name in journals] + sorted(set(journals) - set(ROLES))


def _pairs_table(journals: Mapping[str, Journal], keep: set[str] | None = None) -> list[str]:
    """The exact McNemar tests of the pairs of A, B, C-local and D present, with Holm, on ``keep``."""
    present = [name for name in PAIRED if name in journals]
    tests = {}
    for first, second in combinations(present, 2):
        ids = [qid for qid in journals[first].questions if qid in journals[second].questions]
        ids = [qid for qid in ids if keep is None or qid in keep]
        one = sum(
            journals[first].questions[q]["juste"] and not journals[second].questions[q]["juste"] for q in ids
        )
        two = sum(
            journals[second].questions[q]["juste"] and not journals[first].questions[q]["juste"] for q in ids
        )
        tests[(first, second)] = (one, two, choice.mcnemar_exact(one, two))
    if not tests:
        return ["Paires non mesurées : il faut au moins deux de A, B, C-local et D."]
    corrected = holm({pair: value for pair, (_, _, value) in tests.items()})
    return [
        "| Paire | Justes pour le premier seul | Justes pour le second seul | p (McNemar exact) | "
        "p corrigé (Holm) |",
        "|---|---|---|---|---|",
        *(
            f"| `{first}` – `{second}` | {one} | {two} | {_number(value, 3)} | "
            f"{_number(corrected[(first, second)], 3)} |"
            for (first, second), (one, two, value) in tests.items()
        ),
    ]


def build(
    *,
    journals: Mapping[str, Journal],
    questions: Sequence[Question],
    expected: Mapping[str, Mapping],
    coverage: set[str] | None,
    choice: str,
    jeu: str,
) -> str:
    """The Markdown report of QR2 on the journals of ``jeu`` (decision 12).

    Raises:
        SystemExit: for a journal not finished, or whose code differs from that of another.
    """
    _check(list(journals.values()))
    by_id = {question.id: question for question in questions}
    names = _ordered(journals)

    def lines_of(name: str, keep=None) -> list[dict]:
        return [line for qid, line in journals[name].questions.items() if keep is None or keep(by_id[qid])]

    title = "jeu de test" if jeu == "test" else "jeu de développement, essai non commité"
    code = next(iter(journals.values())).header["code"] if journals else "-"
    out = [
        f"# QR2 : étude comparée des approches du copilote, {title}",
        "",
        "Produit par `eval/scripts/rapport_qr2.py` (plan `docs/plans/QR2-comparaison-copilote.md`, § 7 bis, "
        "décision 12) depuis les journaux de `jeu_text2sql.py evaluer` : aucun chiffre n'est écrit à la "
        "main. "
        "Exactitude d'exécution stricte (décision 10 de CP-05), intervalles de Wilson à 95 %.",
        "",
        f"Code des journaux : `{code}`.",
        "",
        f"Choix du lot 1 (`qr2-choix.md`), qui ne change pas : {choice}",
        "",
        "| Système | Rôle | Commit | Date | Questions |",
        "|---|---|---|---|---|",
        *(
            f"| `{n}` | {ROLES.get(n, '-')} | `{journals[n].header['commit']}` | "
            f"{journals[n].header['date']} | "
            f"{len(journals[n].questions)} |"
            for n in names
        ),
        "",
        "## Exactitude stricte",
        "",
        "| Système | Rôle | Questions | Justes | Exactitude | Wilson à 95 % | Couverture | "
        "Précision sur les réponses données | Souple, questions à réponse |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name in names:
        lines = lines_of(name)
        right, n = sum(line["juste"] for line in lines), len(lines)
        answered = [line for line in lines if line["repondu"]]
        answerable = [line for line in lines if by_id[line["id"]].answerable]
        precision = _percent(sum(line["juste"] for line in answered) / len(answered)) if answered else "-"
        lenient = (
            _percent(sum(bool(line["souple"]) for line in answerable) / len(answerable))
            if answerable
            else "-"
        )
        out.append(
            f"| `{name}` | {ROLES.get(name, '-')} | {n} | {right} | {_percent(right / n)} | "
            f"{_wilson(right, n)} | "
            f"{_percent(len(answered) / n)} | {precision} | {lenient} |"
        )
    levels = ["Niveau 1", "Niveau 2", "Niveau 3", "Sans réponse"]
    out += ["", "## Par niveau", "", "| Système | " + " | ".join(levels) + " |", "|---" * 5 + "|"]
    for name in names:
        cells = [
            _cell(lines_of(name, lambda q, level=level: q.level == level)) for level in evaluation.LEVELS
        ]
        out.append(f"| `{name}` | " + " | ".join(cells) + " |")
    models = sorted({q.author for q in questions if q.group == "modele"})
    groups = ["equipe", "tiers", "modele", *models]
    out += ["", "## Par groupe d'auteurs et par modèle", "", "| Système | " + " | ".join(groups) + " |"]
    out.append("|---" * (len(groups) + 1) + "|")
    for name in names:
        cells = [_cell(lines_of(name, lambda q, g=g: q.group == g)) for g in groups[:3]]
        cells += [_cell(lines_of(name, lambda q, m=m: q.author == m)) for m in models]
        out.append(f"| `{name}` | " + " | ".join(cells) + " |")
    out += [
        "",
        "## Questions sans réponse, par catégorie",
        "",
        "| Système | hors-domaine | hors-vues |",
        "|---|---|---|",
    ]
    for name in names:
        cells = [_cell(lines_of(name, lambda q, c=c: q.category == c)) for c in evaluation.CATEGORIES]
        out.append(f"| `{name}` | " + " | ".join(cells) + " |")
    out += ["", "## Couverture du catalogue", ""]
    if coverage is None:
        out.append("Fichier de couverture absent : découpage non disponible.")
    else:
        out += ["Questions à réponse, couvertes ou non par un appel du catalogue (§ 3).", ""]
        out += ["| Système | Couvertes | Non couvertes |", "|---|---|---|"]
        for name in names:
            covered = _cell(lines_of(name, lambda q: q.answerable and q.id in coverage))
            other = _cell(lines_of(name, lambda q: q.answerable and q.id not in coverage))
            out.append(f"| `{name}` | {covered} | {other} |")
    out += _calibration([name for name in CALIBRATED if name in journals], journals, by_id)
    out += ["", "## Latence (PERF-01)", ""]
    out += [
        "Durées par question ; les durées faussées par un calcul étranger (décision 10) sont exclues.",
        "",
    ]
    out += [
        "| Système | Médiane | 95e centile | Durées faussées exclues | PERF-01 (≤ 15 s) |",
        "|---|---|---|---|---|",
    ]
    for name in names:
        kept = [
            line["duree"]
            for qid, line in journals[name].questions.items()
            if qid not in journals[name].marked
        ]
        marked = len(journals[name].questions) - len(kept)
        if not kept:
            out.append(f"| `{name}` | - | - | {marked} | - |")
            continue
        middle = median(kept)
        held = "oui" if middle <= PERF01_SECONDS else "non"
        waits = f", {WAITS}" if name in API else ""
        out.append(
            f"| `{name}` | {_number(middle, 2)} s{waits} | {_number(nearest_rank(kept, 0.95), 2)} s{waits} | "
            f"{marked} | {'non conclu' if name in API else held} |"
        )
    out += ["", "## Jetons, coût et ce qui quitte le poste", ""]
    out += [
        "| Système | Jetons lus | Jetons générés | Coût au tarif payant | Ce qui quitte le poste |",
        "|---|---|---|---|---|",
    ]
    for name in names:
        counted = [line["jetons"] for line in journals[name].questions.values() if line["jetons"]]
        read, generated = sum(t["invite"] for t in counted), sum(t["generes"] for t in counted)
        tariff = API.get(name)
        cost = (
            _number((read * tariff["input"] + generated * tariff["output"]) / 1e6, 2) + " $"
            if tariff
            else "0 $"
        )
        leaves = SENT.format(**tariff) if tariff else NONE if name in NO_MODEL else LOCAL
        tokens = (str(read), str(generated)) if counted else ("-", "-")
        out.append(f"| `{name}` | {tokens[0]} | {tokens[1]} | {cost} | {leaves} |")
    out += ["", "## Erreurs du système, par type", ""]
    errors = []
    for name in names:
        types = Counter(line["erreur"] for line in journals[name].questions.values() if line["erreur"])
        errors += [f"| `{name}` | {kind} | {count} |" for kind, count in sorted(types.items())]
    table = ["| Système | Type | Nombre |", "|---|---|---|", *errors]
    out += table if errors else ["Aucune erreur du système."]  # a sentence, not a header alone
    out += ["", "## Tests appariés : A, B, C-local et D", ""]
    out += [
        "McNemar exact bilatéral sur les questions appariées, correction de Holm sur les six paires (§ 4).",
        "",
    ]
    out += _pairs_table(journals)
    out += _cp09(journals)
    out += ["", "## CP-07 : modèles locaux et par API", ""]
    out += ["| Système | Exactitude | Latence médiane | Coût | Confidentialité |", "|---|---|---|---|---|"]
    for name in (n for n in CP07 if n in journals):
        lines = lines_of(name)
        right = sum(line["juste"] for line in lines)
        kept = [line["duree"] for line in lines if line["id"] not in journals[name].marked]
        middle = _number(median(kept), 2) + " s" + (f", {WAITS}" if name in API else "") if kept else "-"
        tariff = API.get(name)
        cost = "payant, voir plus haut" if tariff else "aucun"
        out.append(
            f"| `{name}` | {_percent(right / len(lines))} | {middle} | {cost} | "
            f"{SENT.format(**tariff) if tariff else LOCAL} |"
        )
    drop = non_discriminating({qid: r for qid, r in expected.items() if qid in by_id})
    analyses = [
        (f"Sans les réponses qui ne départagent pas ({len(drop)} questions)", drop),
        ("Sans les quatre jumelles", set(TWINS)),
        ("Sans les six questions exposées", set(EXPOSED)),
    ]
    out += [
        "",
        "## Analyses de sensibilité",
        "",
        "Rapportées à côté du résultat principal, sans le remplacer (§ 3).",
    ]
    for heading, removed in analyses:
        keep = {qid for qid in by_id if qid not in removed}
        out += ["", f"### {heading}", "", "| Système | Questions | Justes | Exactitude | Wilson à 95 % |"]
        out.append("|---|---|---|---|---|")
        out += [_accuracy_row(name, lines_of(name, lambda q, keep=keep: q.id in keep)) for name in names]
        out += ["", *_pairs_table(journals, keep)]
    return "\n".join(out) + "\n"


def _calibration(
    names: Sequence[str], journals: Mapping[str, Journal], by_id: Mapping[str, Question]
) -> list[str]:
    """Accuracy by confidence, ECE, Brier, AURC and risk–coverage curve of the systems with a confidence."""
    out = ["", "## Calibration", ""]
    out += [
        "Sur les questions à réponse, la justesse de la réponse majoritaire, jugée même sous une abstention.",
        "",
    ]
    out += ["| Système | Questions | ECE | Brier | AURC |", "|---|---|---|---|---|"]
    curves = []
    for name in names:
        pairs = [
            (line["confiance"], bool(line["majorite_juste"]))
            for qid, line in journals[name].questions.items()
            if by_id[qid].answerable and line["confiance"] is not None and line["majorite_juste"] is not None
        ]
        if not pairs:
            continue
        ece, brier, aurc = (_number(f(pairs), 3) for f in (confidence.ece, confidence.brier, confidence.aurc))
        out.append(f"| `{name}` | {len(pairs)} | {ece} | {brier} | {aurc} |")
        rows = [
            f"| {_percent(value)} | {total} | {right} | {_percent(right / total)} |"
            for value, (right, total) in confidence.accuracy_by_confidence(pairs).items()
        ]
        points = " ; ".join(f"({_percent(c)}, {_percent(r)})" for c, r in confidence.risk_coverage(pairs))
        curves += [
            "",
            f"### `{name}`",
            "",
            "| Confiance | Questions | Justes | Exactitude |",
            "|---|---|---|---|",
            *rows,
        ]
        curves += ["", f"Courbe risque–couverture (couverture, risque) : {points}."]
    return out + curves


def _cp09(journals: Mapping[str, Journal]) -> list[str]:
    """C-brut against its witness on their questions, by one exact McNemar test; C-local beside."""
    out = ["", "## CP-09 : vues et schéma brut", ""]
    if C_BRUT not in journals or WITNESS not in journals:
        return [*out, "C-brut et son témoin ne sont pas tous deux mesurés."]
    raw, witness = journals[C_BRUT].questions, journals[WITNESS].questions
    ids = [qid for qid in raw if qid in witness]
    one = sum(raw[q]["juste"] and not witness[q]["juste"] for q in ids)
    two = sum(witness[q]["juste"] and not raw[q]["juste"] for q in ids)
    out += [
        f"Sur les {len(ids)} questions à `sql_brut`, mêmes questions pour les deux : leur écart ne vient que "
        "du schéma. Le schéma brut est restreint aux colonnes utiles, ce qui favorise C-brut, et il n'isole "
        "pas les sociétés : "
        "SEC-02 ne vaut que pour les vues.",
        "",
        "| Paire | Justes pour C-brut seul | Justes pour le témoin seul | p (McNemar exact) |",
        "|---|---|---|---|",
        f"| `{C_BRUT}` – `{WITNESS}` | {one} | {two} | {_number(choice.mcnemar_exact(one, two), 3)} |",
        "",
        "| Système | Questions | Justes | Exactitude | Wilson à 95 % |",
        "|---|---|---|---|---|",
    ]
    for name in (C_BRUT, WITNESS, C_LOCAL):
        if name in journals:
            out.append(
                _accuracy_row(
                    name, [journals[name].questions[q] for q in ids if q in journals[name].questions]
                )
            )
    return out


def verdicts_csv(journals: Mapping[str, Journal]) -> str:
    """The verdict of each question by system: identifier, system, verdict, confidence, duration."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["identifiant", "systeme", "verdict", "confiance", "duree"])
    for name, journal in journals.items():
        for qid, line in journal.questions.items():
            writer.writerow(
                [
                    qid,
                    name,
                    line["verdict"],
                    "" if line["confiance"] is None else line["confiance"],
                    line["duree"],
                ]
            )
    return buffer.getvalue()


def _choice_line() -> str:
    """The line of ``qr2-choix.md`` that names the system chosen."""
    if not jeu.CHOICE.exists():
        return "`qr2-choix.md` absent."
    lines = jeu.CHOICE.read_bytes().decode("utf-8").splitlines()
    return next(
        (line for line in lines if line.startswith("**Système retenu")), "ligne du choix introuvable."
    )


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    commands = parser.add_subparsers(dest="commande", required=True)
    composing = commands.add_parser("composer", help="compose le journal de D depuis ceux de B et de C-local")
    composing.add_argument("--jeu", choices=("dev", "test"), default="test")
    reporting = commands.add_parser("rapport", help="écrit le rapport de QR2 depuis les journaux d'un jeu")
    reporting.add_argument("--jeu", choices=("dev", "test"), default="test")
    reporting.add_argument("--sortie", type=Path, help="défaut sur le test : docs/resultats/qr2-test.md")
    reporting.add_argument(
        "--csv", type=Path, help="défaut sur le test : docs/resultats/qr2-test-verdicts.csv"
    )
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    if args.commande == "composer":
        target = jeu.journal_path(D, args.jeu)
        if args.jeu == "test" and target.exists():
            raise SystemExit(f"{target.name} existe déjà : D se compose une seule fois sur le test")
        lines = compose(
            load_journal(jeu.journal_path(B, args.jeu)), load_journal(jeu.journal_path(C_LOCAL, args.jeu))
        )
        target.write_bytes(
            "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines).encode("utf-8")
        )
        print(f"{target.name} : {len(lines) - 2} questions composées")
        return
    folder = jeu.journal_path(D, args.jeu).parent
    paths = sorted(path for path in folder.glob("*.jsonl") if not path.name.startswith("sec06-"))
    journals = {journal.system: journal for journal in map(load_journal, paths)}
    dev, test = jeu.load_set()
    expected = jeu.load_expected()["resultats"]
    coverage_file = ROOT / "eval" / "catalogue" / f"couverture-{args.jeu}.json"
    coverage = set(json.loads(coverage_file.read_bytes())) if coverage_file.exists() else None
    text = build(
        journals=journals,
        questions=dev if args.jeu == "dev" else test,
        expected=expected,
        coverage=coverage,
        choice=_choice_line(),
        jeu=args.jeu,
    )
    results = jeu.JOURNALS
    output = args.sortie or (results / "qr2-test.md" if args.jeu == "test" else None)
    table = args.csv or (results / "qr2-test-verdicts.csv" if args.jeu == "test" else None)
    print(text, end="")
    if output is not None:
        output.write_bytes(text.encode("utf-8"))
    if table is not None:
        table.write_bytes(verdicts_csv(journals).encode("utf-8"))


if __name__ == "__main__":
    main()
