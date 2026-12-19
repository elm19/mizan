"""One iteration of the loop of the copilot: reports, review, answers again (plan HITL-04, decisions 7 and 8).

``eval/text2sql/iteration.jsonl`` holds 20 questions and two twins of each, with their references, written by
the session and committed before any measure. The iteration takes the real path, on a registry and a service
of its own, never those of the station: the registry of ``eval/docker-compose.iteration.yml`` on port 15435,
its password drawn at random, the service on port 8011, reading ``mizan20_hist``.

- ``verifier`` runs each reference and its control query: the same result, no tie, at most 100 rows, neither
  empty nor null, and for a twin another result than its question.
- ``derouler`` asks the 20 questions to ``/v1/ask``, reports each wrong answer or abstention to
  ``/v1/feedback`` with its reference, reviews each report with ``relire_signalements.py`` (usage ``exemple``,
  reviewer ``demonstration``), starts the service again, asks the reported questions again, and adds the twins
  of these to ``corrections.jsonl`` (usage ``evaluation``). The registry is deleted with its volume, and the
  containers, networks and volumes must be those of before.
- ``mesurer`` asks these twins to C, the system ``copilote-qwen7b`` of QR2, without then with the corrections
  among its examples. ``--reprendre`` resumes a measure cut by an outage.
- ``rapport`` writes ``docs/resultats/hitl04-copilote.md`` from the journals.

A wrong answer is one ``jeu_text2sql.score`` judges so: the strict execution accuracy of QR2.

Usage:
    uv run python eval/scripts/iteration_corrections.py verifier
    uv run python eval/scripts/iteration_corrections.py derouler
    uv run python eval/scripts/iteration_corrections.py mesurer --corrections {sans,avec} [--reprendre]
    uv run python eval/scripts/iteration_corrections.py rapport
"""

import argparse
import ctypes
import importlib.util
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from statistics import median
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import psycopg
from mizan_text2sql import catalog, choice, corrections, evaluation, llm, sandbox, systems
from mizan_text2sql.evaluation import Question, Table
from mizan_text2sql.service import engines, registry

SCRIPTS = Path(__file__).resolve().parent


def _load(name: str):
    """Load a sibling script that is not a package, as ``campagne_test`` does."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


suites = _load("suites_text2sql")
campaign, jeu = suites.campaign, suites.jeu

SET = jeu.SET_DIR / "iteration.jsonl"
RESULTS = jeu.ROOT / "docs" / "resultats"
JOURNALS = {
    name: RESULTS / "hitl04-copilote" / f"{name}.jsonl"
    for name in ("iteration", "jumelles-sans", "jumelles-avec")
}
REPORT = RESULTS / "hitl04-copilote.md"
TOOL = jeu.ROOT / "copilot_service" / "scripts" / "relire_signalements.py"
COMPOSE = jeu.ROOT / "eval" / "docker-compose.iteration.yml"
PROJECT = "mizan-iteration"
REGISTRY_PORT, SERVICE_PORT = 15435, 8011  # neither 5434 nor 8010, those of the station
USER = REVIEWER = "demonstration"
COPILOT = "copilote-qwen7b"  # C, whose examples the corrections join
CODE = (*jeu.CODE[:3], "eval/docker-compose.iteration.yml")
KEYS = ("id", "jumelle_de", "question", "niveau", "societes", "sql", "ordre", "vues", "auteur", "note")
ASK_TIMEOUT, START_TIMEOUT = 600, 120  # seconds


@dataclass(frozen=True)
class Item:
    """A question of the iteration.

    Attributes:
        id: ``i-NN``, or ``i-NN-a`` and ``i-NN-b`` for its twins.
        parent: The question a twin goes with; None for one of the 20.
        question: The question and its reference, as in ``dev.jsonl``.
        control: A second query written otherwise, which must give the same result; None when the reference
            is too simple to have one.
    """

    id: str
    parent: str | None
    question: Question
    control: str | None


def load_set(path: Path = SET) -> list[Item]:
    """The questions and their twins, in the order of the file."""
    items = []
    for number, text in enumerate(path.read_bytes().decode("utf-8").splitlines(), start=1):
        record = json.loads(text)
        if set(record) != {*KEYS, "controle"}:
            raise ValueError(f"{path.name}, ligne {number} : clés attendues : {', '.join(KEYS)}, controle")
        question = Question(
            id=record["id"],
            question=record["question"],
            level=record["niveau"],
            companies=tuple(record["societes"]),
            sql=record["sql"],
            ordered=record["ordre"],
            views=tuple(record["vues"]),
            author=record["auteur"],
            note=record["note"],
        )
        items.append(Item(record["id"], record["jumelle_de"], question, record["controle"]))
    return items


def twins(items: Iterable[Item], flagged: Iterable[str]) -> list[Item]:
    """The twins of the questions ``flagged``."""
    names = set(flagged)
    return [item for item in items if item.parent in names]


def verify() -> list[str]:
    """The problems of the set on ``mizan20_hist``: none for a set that can be measured."""
    suites.check_base()
    dsn, problems = suites._dsn(), []
    found: dict[str | None, Table] = {}
    for item in load_set():
        try:
            table = found[item.id] = suites.expected_table(item.question, dsn)
            if item.control is not None:
                control = sandbox.run(item.control, list(item.question.companies), dsn=dsn)
                if not evaluation.same_result(table, control, ordered=False):
                    problems.append(f"{item.id} : la requête de contrôle donne un autre résultat")
        except (jeu.Problem, sandbox.Refused) as error:
            problems.append(f"{item.id} : {error}")
            continue
        if all(value is None for row in table.rows for value in row):
            problems.append(f"{item.id} : résultat vide ou nul")
        if item.parent in found and evaluation.same_result(found[item.parent], table, ordered=False):
            problems.append(f"{item.id} : même résultat que {item.parent}")
    return problems


# --- A registry and a service of its own ------------------------------------------------------------


def environment(token: str, password: str) -> dict[str, str]:
    """What the service, the review tool and the compose of the iteration read, in place of ``.env``."""
    return {
        "MIZAN_COPILOT_TOKEN": token,
        "MIZAN_COPILOT_ENGINE": engines.DEFAULT_ENGINE,
        "MIZAN_COPILOT_MODE": "local",
        "MIZAN_COPILOT_DB": jeu.BASE,
        "MIZAN_OLLAMA_HOST": llm.DEFAULT_HOST,
        "MIZAN_REGISTRY_HOST": "127.0.0.1",
        "MIZAN_REGISTRY_PORT": str(REGISTRY_PORT),
        "MIZAN_REGISTRY_DB": registry.DEFAULT_DATABASE,
        "MIZAN_REGISTRY_PASSWORD": password,
    }


def _run(command: Sequence[str], env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, encoding="utf-8", env=env, cwd=jeu.ROOT)


def _docker(*arguments: str, env: Mapping[str, str] | None = None) -> str:
    """The output of ``docker``; a failure stops the script, with its message."""
    done = _run(["docker", *arguments], env)
    if done.returncode:
        raise SystemExit(f"docker {arguments[0]} en échec : {done.stderr.strip()}")
    return done.stdout


def inventory() -> dict[str, list[str]]:
    """The names of the containers, networks and volumes of Docker, stopped containers included."""
    return {
        "conteneurs": sorted(_docker("ps", "-a", "--format", "{{.Names}}").split()),
        "réseaux": sorted(_docker("network", "ls", "--format", "{{.Name}}").split()),
        "volumes": sorted(_docker("volume", "ls", "--format", "{{.Name}}").split()),
    }


@contextmanager
def registry_container(env: Mapping[str, str]) -> Iterator[None]:
    """The registry of the iteration, deleted with its volume whatever happens."""
    compose = ("compose", "-f", str(COMPOSE))
    try:
        _docker(*compose, "up", "-d", "--wait", env=env)
        yield
    finally:
        _docker(*compose, "down", "-v", env=env)


def _caller(token: str) -> Callable[[str, dict | None], tuple[int, dict]]:
    """``call(path, body)`` on the service of the iteration: the status and the JSON of its answer."""

    def call(path: str, body: dict | None) -> tuple[int, dict]:
        request = Request(
            f"http://127.0.0.1:{SERVICE_PORT}{path}",
            data=None if body is None else json.dumps(body).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=ASK_TIMEOUT) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            return error.code, {}

    return call


def _healthy(call: Callable[[str, dict | None], tuple[int, dict]]) -> bool:
    try:
        status, health = call("/health", None)
    except OSError:  # not listening yet
        return False
    return status == 200 and health["status"] == "ok"


def _listening() -> bool:
    """Whether a program listens on ``SERVICE_PORT``."""
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", SERVICE_PORT)) == 0


@contextmanager
def service_process(env: Mapping[str, str]) -> Iterator["AskedService"]:
    """The service of this branch on ``SERVICE_PORT``, stopped at the end; its log is shown if it fails."""
    if _listening():
        raise SystemExit(f"port {SERVICE_PORT} déjà pris : le service de l'itération ne démarre pas")
    command = [sys.executable, "-m", "uvicorn", "mizan_text2sql.service.app:app", "--host", "127.0.0.1"]
    call = _caller(env["MIZAN_COPILOT_TOKEN"])
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen(
            [*command, "--port", str(SERVICE_PORT)], cwd=jeu.ROOT, env=env, stdout=log, stderr=log
        )
        try:
            limit = time.monotonic() + START_TIMEOUT
            while not _healthy(call):
                if process.poll() is not None or time.monotonic() > limit:
                    log.seek(0)
                    raise SystemExit(f"le service ne démarre pas :\n{log.read().decode('utf-8', 'replace')}")
                time.sleep(1)
            yield AskedService(call)
        finally:
            process.terminate()
            process.wait(timeout=30)
            limit = time.monotonic() + 30
            while _listening() and time.monotonic() < limit:  # on Windows, a child ends after it
                time.sleep(0.5)


class AskedService:
    """The service as a system of ``jeu_text2sql.score``: the query of its answer, None for an abstention.

    Attributes:
        last_answer: The last answer of ``/v1/ask``; None when the service gave none.
        last_confidence: Its confidence, which ``score`` reads.
    """

    def __init__(self, call: Callable[[str, dict | None], tuple[int, dict]]) -> None:
        self._call = call
        self.last_answer: dict | None = None
        self.last_confidence: float | None = None

    def answer(self, question: str, companies: Sequence[int]) -> str | None:
        """The query the service ran for ``question``.

        Raises:
            llm.LlmUnavailable: if the service is busy or out of its model: an outage, never a verdict.
            RuntimeError: for any other answer than a 200.
        """
        self.last_answer = self.last_confidence = None
        body = {"question": question, "user_login": USER, "company_ids": list(companies)}
        status, found = self._call("/v1/ask", body)
        if status == 503:
            raise llm.LlmUnavailable("le service répond 503")
        if status != 200:
            raise RuntimeError(f"le service répond {status}")
        self.last_answer, self.last_confidence = found, found["confidence"]
        return found["sql"]

    def report(self, sql: str) -> int:
        """Report the last answer as wrong, with ``sql`` as its right query; the number of the report."""
        if self.last_answer is None:
            raise SystemExit("le service n'a pas donné de réponse à signaler")
        body = {"answer_id": self.last_answer["answer_id"], "user_login": USER, "verdict": "erronee"}
        status, found = self._call("/v1/feedback", {**body, "corrected_sql": sql})
        if status != 201:
            raise SystemExit(f"signalement refusé par le service ({status})")
        return found["correction_id"]


# --- The iteration -----------------------------------------------------------------------------------


def _ask(kind: str, item: Item, expected: Table, service, run: Callable) -> dict:
    """The line of the journal of ``item`` asked to ``service`` and judged; its duration is the service's."""
    outcome = jeu.score(item.question, expected, service, "", run=run)
    answer = service.last_answer or {}
    return {
        "type": kind,
        "id": item.id,
        "verdict": outcome.verdict,
        "juste": outcome.right,
        "duree": answer.get("latency_s"),
        "confiance": outcome.confidence,
        "moteur": answer.get("engine"),
        "requete": outcome.sql,
    }


def iterate(
    items: Sequence[Item],
    expected: Mapping[str, Table],
    start: Callable,
    review: Callable[[int], str],
    write: Callable[[dict], object],
    *,
    run: Callable[[str, Sequence[int]], sandbox.Result],
) -> dict[str, int]:
    """Ask ``items``, report the wrong answers, review the reports, and ask these questions again.

    Args:
        items: The questions, without the twins.
        expected: The result of each reference, by id.
        start: A context that starts the service and gives it (``AskedService``): once for the questions,
            once for the questions asked again, since the corrections are read at the start.
        review: Accepts a report by its number and gives the id of its correction.
        write: Adds a line to the journal.
        run: The sandbox that judges the queries.

    Returns:
        The number of the report of each question reported.
    """
    flagged: dict[str, int] = {}
    with start() as service:
        for item in items:
            line = _ask("question", item, expected[item.id], service, run) | {"signalement": None}
            if not line["juste"]:
                line["signalement"] = flagged[item.id] = service.report(item.question.sql)
            write(line)
    for name, number in flagged.items():
        write({"type": "relecture", "id": name, "signalement": number, "correction": review(number)})
    if flagged:
        with start() as service:
            for item in items:
                if item.id in flagged:
                    write(_ask("repose", item, expected[item.id], service, run))
    return flagged


def accept_report(number: int, env: Mapping[str, str]) -> str:
    """Accept the report ``number`` with the review tool, as a reviewer would; the id of its correction.

    Raises:
        SystemExit: if the tool refuses it, with its reason.
    """
    command = [sys.executable, "-X", "utf8", str(TOOL), "accepter", str(number)]
    command += ["--usage", corrections.EXAMPLE, "--relecteur", REVIEWER, "--origine", corrections.ITERATION]
    done = _run(command, env)
    if done.returncode:
        raise SystemExit(f"signalement {number} : {done.stderr.strip()}")
    return corrections.load_corrections()[-1].question.id


def twins_as_corrections(
    items: Iterable[Item], flagged: Iterable[str], known: Sequence[corrections.Correction], day: date
) -> list[corrections.Correction]:
    """The twins of the questions ``flagged``, as corrections of usage ``evaluation``: no report."""
    found: list[corrections.Correction] = []
    for item in twins(items, flagged):
        question = corrections.new_question(
            item.question.question,
            item.question.sql,
            item.question.companies,
            author=corrections.AUTHORS[corrections.ITERATION],
            note=f"Jumelle de {item.parent} (iteration.jsonl).",
            known=[*known, *found],
        )
        found.append(
            corrections.Correction(question, corrections.EVALUATION, corrections.ITERATION, None, day)
        )
    return found


def _question_sets() -> dict[str, frozenset[str]]:
    """The keys of the questions of the two sets, to compare only."""
    return {
        name: frozenset(corrections.question_key(found.question) for found in evaluation.load_questions(path))
        for name, path in (("dev", jeu.DEV), ("test", jeu.TEST))
    }


def _head(system: str, **added) -> dict:
    """The first line of a journal: the commit, the base and the exact model of the measure."""
    return {
        "type": "entete",
        "systeme": system,
        "commit": jeu.git("rev-parse", "--short", "HEAD").strip(),
        "code": jeu.run_code(),
        "date": jeu._now(),
        "modeles": jeu.model_ids(jeu.build_system(system, [])),
        "base": jeu.BASE,
        "empreinte": suites.check_base(),
        **added,
    }


def _awake():
    return campaign.keep_awake(ctypes.windll.kernel32) if sys.platform == "win32" else nullcontext()


def run_iteration() -> None:
    """The command ``derouler``. It cannot be resumed: its registry is deleted whatever happens.

    Raises:
        SystemExit: before any question, if the code is not committed, a journal is there, or the base is not
            the one of the references; then at an outage, or at a report the tool refuses: the journal has no
            line ``fin``, and it goes away with the lines added to ``corrections.jsonl`` before another run.
    """
    jeu._refuse_uncommitted_code(CODE)
    path = JOURNALS["iteration"]
    if path.exists():
        raise SystemExit(f"{jeu._relative(path)} existe : l'itération est déjà déroulée")
    items = [item for item in load_set() if item.parent is None]
    dsn = suites._dsn()
    expected = {item.id: suites.expected_table(item.question, dsn) for item in items}
    head = _head(engines.DEFAULT_ENGINE, questions=len(items))
    env = {**os.environ, **environment(secrets.token_urlsafe(32), secrets.token_urlsafe(32))}
    before = inventory()

    def write(line: dict) -> None:
        jeu._append(path, line)
        print(f"{line['type']} {line['id']} : {line.get('verdict', line.get('correction'))}", flush=True)

    with _awake():
        campaign.warm_up(engines.DEFAULT_ENGINE)
        jeu._open_journal(path, head, False)
        try:
            with registry_container(env):
                flagged = iterate(
                    items,
                    expected,
                    lambda: service_process(env),
                    lambda number: accept_report(number, env),
                    write,
                    run=engines.Sandbox(dsn),
                )
        except (psycopg.OperationalError, llm.LlmUnavailable) as error:
            raise SystemExit(f"panne ({type(error).__name__}) : l'itération est à refaire") from None
    known = corrections.load_corrections()
    added = twins_as_corrections(load_set(), flagged, known, catalog.utc_today())
    corrections.check_corrections([*known, *added], **_question_sets())
    systems.CORRECTIONS.write_bytes(systems.CORRECTIONS.read_bytes() + corrections.lines(added))
    suites.check_base()
    after = inventory()
    jeu._append(path, {"type": "fin", "date": jeu._now(), "inventaire": after == before})
    if after != before:
        raise SystemExit(f"Docker n'est pas comme avant : {before}, puis {after}")
    print(f"{len(flagged)} questions signalées, {len(added)} jumelles ajoutées ; Docker comme avant")


# --- The twins ---------------------------------------------------------------------------------------


def copilot_with_corrections(dsn: str):
    """C as the service builds it: the settings of QR2, its examples joined by the corrections."""
    examples = corrections.with_examples(systems.dev_examples(), corrections.load_corrections())
    engine = engines.build_engine(
        "copilote-local", run=engines.Sandbox(dsn), local_client=llm.Client(), examples=examples
    )
    return engine.system


def measure(which: str, *, resume: bool) -> None:
    """The command ``mesurer``: the twins of the questions reported, asked to C, each journaled at once.

    Raises:
        SystemExit: before any question, if the code and the corrections are not committed or the base
            moved; at an outage, the question it stopped at not journaled.
    """
    jeu._refuse_uncommitted_code(CODE)
    path, dsn = JOURNALS[f"jumelles-{which}"], suites._dsn()
    if not resume and path.exists():
        raise SystemExit(f"{jeu._relative(path)} existe : --reprendre, ou le retirer pour mesurer de nouveau")
    reviewed = _lines(jeu.read_journal(JOURNALS["iteration"]), "relecture", "iteration")
    asked = twins(load_set(), reviewed)
    system = copilot_with_corrections(dsn) if which == "avec" else jeu.build_system(COPILOT, [])
    examples = len(system.pipeline.examples)
    head = _head(COPILOT, questions=len(asked), jeu="jumelles", sous_ensemble=which, exemples=examples)
    with _awake():
        campaign.warm_up(COPILOT)
        done = jeu._open_journal(path, head, resume)
        for item in asked:
            if item.id in done:
                continue
            try:
                outcome = jeu.score(item.question, suites.expected_table(item.question, dsn), system, dsn)
            except (psycopg.OperationalError, llm.LlmUnavailable) as error:
                raise SystemExit(f"{item.id} : panne ({type(error).__name__}) ; --reprendre") from None
            jeu._append(path, jeu.question_line(outcome, system, None))
            print(f"{item.id} : {outcome.verdict}", flush=True)
        suites.check_base()
        jeu._append(path, {"type": "fin", "date": jeu._now()})


# --- The report (decision 8) -------------------------------------------------------------------------


def _lines(journal: Sequence[dict], kind: str, name: str) -> dict[str, dict]:
    """The lines of type ``kind`` of a finished journal, by id."""
    if not any(line["type"] == "fin" for line in journal):
        raise SystemExit(f"journal {name} inachevé : aucun chiffre n'en est tiré")
    return {line["id"]: line for line in journal if line["type"] == kind}


def _seconds(lines: Iterable[dict]) -> str:
    values = [line["duree"] for line in lines if line["duree"] is not None]  # None: no answer
    if not values:
        return "—"
    middle = median(values)
    return f"{jeu._decimal(middle, 1 if middle >= 0.1 else 2)} s"


def _right(lines: Mapping[str, dict]) -> str:
    return f"{sum(line['juste'] for line in lines.values())} sur {len(lines)}"


def report(
    items: Sequence[Item], iteration: Sequence[dict], without: Sequence[dict], with_: Sequence[dict]
) -> str:
    """The report, in French, of the journals of the iteration and of the two measures of the twins."""
    asked, again = (_lines(iteration, kind, "iteration") for kind in ("question", "repose"))
    alone, helped = _lines(without, "question", "jumelles-sans"), _lines(with_, "question", "jumelles-avec")
    if alone.keys() != helped.keys():
        raise SystemExit("les deux mesures ne portent pas sur les mêmes jumelles")
    flagged = [line for line in asked.values() if line["signalement"] is not None]
    texts = {item.id: suites._cell(item.question.question) for item in items}
    won = sum(helped[name]["juste"] and not alone[name]["juste"] for name in alone)
    lost = sum(alone[name]["juste"] and not helped[name]["juste"] for name in alone)
    p = choice.mcnemar_exact(lost, won)
    first, sans, avec = iteration[0], without[0], with_[0]
    models = ", ".join(f"`{model}`" for model in first["modeles"])
    lines = [
        "# Copilote : une itération de la boucle de retours",
        "",
        "Produit par `eval/scripts/iteration_corrections.py rapport` (plan "
        "`docs/plans/HITL-04-boucle-de-retours.md`, lot 1, décisions 7 et 8). Les questions, leurs jumelles "
        "et leurs références sont écrites par le projet, pas par un acheteur : elles montrent que la boucle "
        "fonctionne, elles n'estiment pas le taux de réponses justes d'un acheteur. Le moteur servi ne "
        "progresse que sur les questions déjà relues, posées de nouveau ; le moteur par défaut ne change "
        "pas, quel que soit le résultat. Aucune mesure ne porte sur le jeu de test.",
        "",
        "| Paramètre | Valeur |",
        "|---|---|",
        f"| Moteur servi | `{first['systeme']}` |",
        f"| Système des jumelles | `{sans['systeme']}`, sans puis avec les corrections en exemples |",
        f"| Modèle | {models}, local |",
        f"| Base | `{jeu.BASE}`, en lecture seule |",
        f"| Commit du code | `{first['commit']}` (itération), `{sans['commit']}` puis `{avec['commit']}` "
        "(jumelles) |",
        f"| Dates | {first['date']} (itération), {sans['date']} puis {avec['date']} (jumelles) |",
        "| Registre et service jetables supprimés, Docker comme avant | "
        f"{'oui' if iteration[-1]['inventaire'] else 'non'} |",
        "",
        "## Signaler, relire, reposer",
        "",
        "Les 20 questions portent, comme le demande le plan, sur des sujets peu couverts par le jeu de "
        "développement. Le moteur servi choisit parmi des fonctions fixes, qui ne répondent pas à la plupart "
        "d'entre elles : leur taux de réponses justes n'est pas celui du copilote.",
        "",
        "Chaque question est posée au service. Une réponse fausse ou une abstention est signalée avec la "
        "requête de référence, puis relue par l'outil ; la question est reposée au service redémarré. Elle "
        "est alors juste par construction, sauf si sa requête relue échoue : elle est servie sans le modèle. "
        "Les durées sont celles que donne le service, sur les questions signalées.",
        "",
        "| Mesure | Valeur |",
        "|---|---|",
        f"| Questions posées | {len(asked)} |",
        f"| Réponses fausses ou abstentions, signalées | {len(flagged)} |",
        f"| Justes quand on les repose | {_right(again)} |",
        f"| Durée médiane avant la relecture | {_seconds(flagged)} |",
        f"| Durée médiane après la relecture | {_seconds(again.values())} |",
        "",
        "## Jumelles",
        "",
        "Deux jumelles par question signalée : même sujet, autre article, autre période, autre formulation. "
        "Leurs références ne sont ni servies ni données en exemple. C les reçoit deux fois, avec les mêmes "
        "réglages. Seuls changent ses exemples : les questions de développement, puis les mêmes et les "
        "corrections.",
        "",
        "| Mesure | Valeur |",
        "|---|---|",
        f"| Jumelles justes sans les corrections | {_right(alone)} |",
        f"| Jumelles justes avec les corrections | {_right(helped)} |",
        f"| Justes avec les corrections seulement | {won} |",
        f"| Justes sans les corrections seulement | {lost} |",
        f"| p de McNemar exact, apparié | {jeu._decimal(p, 3) if p >= 0.001 else '< 0,001'} |",
        "",
        f"Au seuil de 5 %, la différence {'est' if p < suites.ALPHA else 'n’est pas'} significative. Chaque "
        "jumelle ressemble à une correction, et elles vont par deux : elles ne sont pas indépendantes, et le "
        "résultat ne vaut que pour des questions proches de celles déjà relues.",
        "",
        "## Détail des questions",
        "",
        "| Question | Texte | Réponse | Confiance | Durée | Reposée |",
        "|---|---|---|---|---|---|",
    ]
    for name, line in asked.items():
        verdict = again[name]["verdict"] if name in again else "—"
        figures = f"{jeu._decimal(line['confiance'], 2)} | {jeu._decimal(line['duree'], 1)} s"
        lines.append(f"| `{name}` | {texts[name]} | {line['verdict']} | {figures} | {verdict} |")
    lines += [
        "",
        "## Détail des jumelles",
        "",
        "| Jumelle | Texte | Sans les corrections | Avec les corrections |",
        "|---|---|---|---|",
    ]
    for name, line in alone.items():
        lines.append(f"| `{name}` | {texts[name]} | {line['verdict']} | {helped[name]['verdict']} |")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> None:
    """Run the command asked."""
    parser = argparse.ArgumentParser(description="Une itération de la boucle de retours (plan HITL-04)")
    commands = parser.add_subparsers(dest="commande", required=True)
    commands.add_parser("verifier", help="vérifier les références et leurs contrôles sur mizan20_hist")
    commands.add_parser("derouler", help="signaler, relire et reposer, sur un registre jetable")
    measured = commands.add_parser("mesurer", help="poser les jumelles à C")
    measured.add_argument("--corrections", choices=("sans", "avec"), required=True)
    measured.add_argument("--reprendre", action="store_true", help="reprendre après la dernière question")
    commands.add_parser("rapport", help="écrire le rapport d'après les journaux")
    args = parser.parse_args(argv)
    if args.commande == "verifier":
        if problems := verify():
            raise SystemExit("\n".join(problems))
        print(f"{len(load_set())} références vérifiées sur {jeu.BASE}")
    elif args.commande == "derouler":
        run_iteration()
    elif args.commande == "mesurer":
        measure(args.corrections, resume=args.reprendre)
    else:
        journals = [jeu.read_journal(path) for path in JOURNALS.values()]
        REPORT.write_bytes(report(load_set(), *journals).encode("utf-8"))
        print(jeu._relative(REPORT))


if __name__ == "__main__":
    main()
