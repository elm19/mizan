"""Review of the reports of wrong answers (plan HITL-04, lot 1, decisions 1 to 4).

From ``Mizan/``, the registry of the service started (``copilot_service/docker-compose.yml``)::

    uv run python copilot_service/scripts/relire_signalements.py lister
    uv run python copilot_service/scripts/relire_signalements.py accepter 3 --usage exemple
    uv run python copilot_service/scripts/relire_signalements.py accepter 4 --usage evaluation --sql juste.sql
    uv run python copilot_service/scripts/relire_signalements.py rejeter 5 --motif "La réponse était juste."

``lister`` shows each report still to review: the question understood, the companies of the answer, the query
served, the corrected one, the comment, and the first rows of both queries; for a record of Odoo, its call of
JSON-2 (plan CP-08). It writes nothing. ``accepter`` checks the query (sandbox, then one run) and the question
(``corrections.check_corrections``), and only then writes one line at the end of
``eval/text2sql/corrections.jsonl`` and the review in the registry, both or neither. A refusal writes nothing.
The service serves the corrections of usage ``exemple`` once rebuilt.

The queries run as ``mizan_copilot``, read only, under the companies of the answer, on the base of
``MIZAN_COPILOT_DB``. The name of the reviewer stays in the registry; no name of a user is ever shown or
written. The test set is only compared: the tool says « présente dans le jeu de test », never more.
"""

import argparse
import getpass
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import psycopg
from mizan_text2sql import config, corrections, evaluation, sandbox, systems
from mizan_text2sql.catalog import utc_today
from mizan_text2sql.service import registry, settings

ROWS_SHOWN = 10  # decision 1
Run = Callable[[str, Sequence[int]], sandbox.Result]


class ReviewRefused(Exception):
    """A review that a rule refuses: nothing is written. Its message is French, for the reviewer."""


class HalfWritten(Exception):
    """A line written whose review is not, and which could not be taken back: the reviewer does it."""


def views_sandbox() -> Run:
    """The sandbox on the base of the service, as the service reaches it from the station."""
    dsn = settings.views_dsn(
        config.setting("MIZAN_COPILOT_DB", settings.DEFAULT_DATABASE),
        host=config.setting("MIZAN_COPILOT_DB_HOST"),
        port=config.setting("MIZAN_COPILOT_DB_PORT"),
    )
    return lambda sql, companies: sandbox.run(sql, companies, dsn=dsn)


def question_sets() -> dict[str, frozenset[str]]:
    """The questions of the two sets of the evaluation, as keys to compare: none is ever shown."""
    return {
        name: frozenset(
            corrections.question_key(question.question)
            for question in evaluation.load_questions(systems.DEV.with_name(f"{name}.jsonl"))
        )
        for name in ("dev", "test")
    }


# --- lister ------------------------------------------------------------------------------------


def show(report: registry.Report, run: Run) -> None:
    """Print ``report``: its question, both queries and their first rows."""
    print(f"Signalement {report.id}, du {report.created_at:%Y-%m-%d}, réponse jugée {report.verdict}")
    print(f"  Question : {report.question}")
    if report.previous_question is not None:
        print(f"  Posée après : {report.previous_question}")
    if report.preset_id is not None:
        print(f"  Question pré-remplie : {report.preset_id} (elle ne peut pas être acceptée)")
    print(f"  Sociétés : {', '.join(map(str, report.company_ids))}")
    if report.comment:
        print(f"  Commentaire : {report.comment}")
    if report.odoo_call is not None:
        print(f"  Fiche d'Odoo (elle ne peut pas être acceptée) : {report.odoo_call}")
    elif report.sql is None:
        print(f"  Requête servie : aucune ({f'erreur {report.error}' if report.error else 'abstention'})")
    else:
        _show_query("Requête servie", report.sql, report.company_ids, run)
    if report.corrected_sql is None:
        print("  Requête corrigée : aucune")
    else:
        _show_query("Requête corrigée", report.corrected_sql, report.company_ids, run)
    if kept := report.corrected_sql or report.sql:
        _warn(report, kept)
    print()


def _warn(report: registry.Report, sql: str) -> None:
    """Print what the reviewer must check before ``sql`` answers ``report``; nothing for a query refused."""
    try:
        found = corrections.cautions(report.question, sql)
    except corrections.InvalidCorrection:
        return
    if report.previous_question is not None and report.question == report.typed_question:
        found.append(
            "posée après une autre et gardée telle quelle : vérifier que la question se comprend seule"
        )
    for caution in found:
        print(f"  Attention : {caution}.")


def _show_query(title: str, sql: str, companies: Sequence[int], run: Run) -> None:
    print(f"  {title} : {sql}")
    try:
        result = run(sql, companies)
    except (sandbox.Refused, psycopg.Error) as error:
        print(f"    Échec : {_reason(error)}")
        return
    print(f"    {' | '.join(result.columns)}")
    for row in result.rows[:ROWS_SHOWN]:
        print(f"    {' | '.join('' if value is None else str(value) for value in row)}")
    if len(result.rows) > ROWS_SHOWN:
        count = f"plus de {len(result.rows)}" if result.truncated else len(result.rows)
        print(f"    … {ROWS_SHOWN} premières lignes sur {count}")


def _reason(error: Exception) -> str:
    """Why the sandbox refused or could not run a query; a failure of the connection, by its class only."""
    return str(error) if isinstance(error, sandbox.Refused) else type(error).__name__


# --- accepter and rejeter --------------------------------------------------------------------------


def report_to_review(journal: registry.Registry, number: int) -> registry.Report:
    """The report ``number``, still to review.

    Raises:
        ReviewRefused: if the registry has no such report, or its review is done.
    """
    report = journal.report(number)
    if report is None:
        raise ReviewRefused(f"signalement {number} inconnu")
    if report.review_status != "a_relire":
        raise ReviewRefused(f"signalement {number} déjà relu ({report.review_status})")
    return report


def right_query(report: registry.Report, given: Path | None) -> str:
    """The query to keep: the one of the file, else the corrected one, else the one served if it was right.

    Raises:
        ReviewRefused: if there is none, or the file cannot be read.
    """
    if given is not None:
        try:
            sql = given.read_bytes().decode("utf-8-sig")
        except (OSError, UnicodeDecodeError) as error:
            raise ReviewRefused(f"fichier {given} illisible ({type(error).__name__})") from None
    else:
        sql = report.corrected_sql or (report.sql if report.verdict == "correcte" else None) or ""
    sql = sql.strip().rstrip(";").rstrip()
    if not sql:
        raise ReviewRefused("aucune requête juste dans ce signalement : donner la sienne par --sql FICHIER")
    return sql


def accept(report: registry.Report, sql: str, usage: str, origin: str, run: Run) -> corrections.Correction:
    """The correction of ``report``, every rule of decisions 2 and 4 checked; nothing is written here.

    Raises:
        ReviewRefused: if a question pré-remplie is asked: its text, « cet article », depends on the form; or
            a record of Odoo, which is read by JSON-2 before any reviewed query (plan CP-08).
        corrections.InvalidCorrection: if a rule, that of the sandbox included, refuses the correction.
        sandbox.Refused: if the base refuses the query when it runs.
    """
    if report.preset_id is not None:
        raise ReviewRefused("question pré-remplie : son texte dépend de la fiche ouverte")
    if report.odoo_call is not None:
        raise ReviewRefused("fiche d'Odoo : elle est lue par JSON-2, aucune requête SQL ne la remplace")
    known = corrections.load_corrections()
    question = corrections.new_question(
        report.question,
        sql,
        report.company_ids,
        author=corrections.AUTHORS[origin],
        note="",
        known=known,
    )
    correction = corrections.Correction(question, usage, origin, report.id, utc_today())
    corrections.check_addition(correction, known, **question_sets())
    result = run(sql, report.company_ids)
    print(f"Requête exécutée : {len(result.rows)} lignes pour les sociétés {_companies(report)}")
    _warn(report, sql)
    return correction


def _companies(report: registry.Report) -> str:
    return ", ".join(map(str, report.company_ids))


def write_review(journal: registry.Registry, correction: corrections.Correction, reviewer: str) -> None:
    """Write the line of ``correction`` and its review, both or neither.

    The line is written within the transaction of the registry, and taken back if the transaction fails. A
    registry of before the review is migrated here, as the service does when it starts.

    Raises:
        ReviewRefused: if the report was reviewed meanwhile.
        registry.RegistryError: if the registry cannot be written.
        OSError: if the file cannot be.
        HalfWritten: if the registry fails, then the file cannot be put back.
    """
    journal.migrate()
    before = systems.CORRECTIONS.read_bytes()
    kept = before if before.endswith(b"\n") or not before else before + b"\n"
    try:
        done = journal.review(
            correction.report,
            status="acceptee",
            reviewer=reviewer,
            before_commit=lambda: _write_file(kept + corrections.lines([correction])),
        )
    except BaseException as failure:
        try:
            if systems.CORRECTIONS.read_bytes() != before:
                _write_file(before)
        except OSError:
            raise HalfWritten(
                f"le registre a échoué, et la ligne {correction.question.id} est restée dans "
                f"{systems.CORRECTIONS.name} : la retirer à la main"
            ) from failure
        raise
    if not done:
        raise ReviewRefused(f"signalement {correction.report} déjà relu")


def _write_file(content: bytes) -> None:
    """Write ``corrections.jsonl`` in one go: whole, or left as it was."""
    written = systems.CORRECTIONS.with_suffix(".tmp")
    try:
        written.write_bytes(content)
        os.replace(written, systems.CORRECTIONS)
    finally:
        written.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    """Run one command; 0 when it is done, 1 when it is refused or the registry fails."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # a console of Windows (cp1252) has not every character
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("lister", help="les signalements à relire, avec leurs deux requêtes et leurs lignes")
    accepted = commands.add_parser("accepter", help="garder la requête juste d'un signalement")
    accepted.add_argument("--usage", choices=corrections.USAGES, required=True)
    accepted.add_argument("--sql", type=Path, metavar="FICHIER", help="la requête écrite par le relecteur")
    accepted.add_argument("--origine", choices=tuple(corrections.AUTHORS), default=corrections.REGISTRY)
    rejected = commands.add_parser("rejeter", help="écarter un signalement")
    rejected.add_argument("--motif", required=True, help="pourquoi, gardé au registre")
    for command in (accepted, rejected):
        command.add_argument("number", type=int, metavar="N", help="le numéro du signalement")
        command.add_argument("--relecteur", default=None, help="gardé au registre (la session par défaut)")
    args = parser.parse_args(argv)
    try:
        _run(args)
    except (ReviewRefused, corrections.InvalidCorrection, sandbox.Refused) as refusal:
        print(f"Refusé, rien n'est écrit : {refusal}", file=sys.stderr)
        return 1
    except (config.ConfigError, registry.RegistryError) as error:  # neither quotes the password
        print(f"Échec, rien n'est écrit : {error}", file=sys.stderr)
        return 1
    except HalfWritten as failure:
        print(f"Échec : {failure}", file=sys.stderr)
        return 1
    except OSError as error:
        name = Path(error.filename or systems.CORRECTIONS).name
        print(f"Échec, rien n'est écrit : fichier {name} ({type(error).__name__})", file=sys.stderr)
        return 1
    except psycopg.Error as error:  # of the base of the views; its message may quote the connection
        print(f"Échec, rien n'est écrit : base des vues ({type(error).__name__})", file=sys.stderr)
        return 1
    return 0


def _run(args: argparse.Namespace) -> None:
    journal = registry.Registry(registry.registry_dsn())
    if args.command == "lister":
        reports = journal.reports()
        print(f"{len(reports)} signalements à relire\n")
        run = views_sandbox() if reports else None
        for report in reports:
            show(report, run)
        return
    report = report_to_review(journal, args.number)
    reviewer = args.relecteur or getpass.getuser()
    if args.command == "rejeter":
        if not args.motif.strip():
            raise ReviewRefused("un rejet demande un motif")
        journal.migrate()
        if not journal.review(report.id, status="rejetee", reviewer=reviewer, note=args.motif.strip()):
            raise ReviewRefused(f"signalement {report.id} déjà relu")
        print(f"Signalement {report.id} rejeté")
        return
    sql = right_query(report, args.sql)
    correction = accept(report, sql, args.usage, args.origine, views_sandbox())
    write_review(journal, correction, reviewer)
    print(f"Signalement {report.id} accepté : {correction.question.id}, usage {correction.usage}")


if __name__ == "__main__":
    sys.exit(main())
