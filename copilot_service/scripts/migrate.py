"""Apply the SQL migrations of ``mizan_analytics`` to ``mizan20`` or its copy (CP-01, plan CP-01-SEC).

Needs the instance of ``../odoo`` started (``docker compose -f ../odoo/docker-compose.yml up -d``). No
password: ``psql`` runs in the ``db`` container. ``--base`` takes ``mizan20`` (the default) or
``mizan20_hist``, the copy that holds the history of SIM-06, and nothing else.

Usage:
    uv run python copilot_service/scripts/migrate.py --rollback   # apply, check, then roll back: a dry run
    uv run python copilot_service/scripts/migrate.py              # apply and commit (Marc only)
    uv run python copilot_service/scripts/migrate.py --base mizan20_hist
"""

import argparse
import subprocess
import sys

from mizan_text2sql.migrations import DATABASE, DATABASES, migrate, migration_files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rollback", action="store_true", help="roll back instead of committing")
    parser.add_argument("--base", choices=DATABASES, default=DATABASE, help=f"default: {DATABASE}")
    args = parser.parse_args(argv)
    try:
        result = migrate(rollback=args.rollback, database=args.base)
    except (FileNotFoundError, ValueError) as error:
        print(f"Échec, rien n'est envoyé à {args.base} : {error}", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print(
            f"Délai dépassé : psql peut encore tourner dans le conteneur db. Vérifier pg_stat_activity sur "
            f"{args.base} avant de relancer.",
            file=sys.stderr,
        )
        return 1
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    if result.returncode != 0:
        print(f"Échec : aucune migration n'est validée sur {args.base}.", file=sys.stderr)
        return result.returncode
    names = ", ".join(path.name for path in migration_files())
    print(f"{names} : appliquées sur {args.base}, puis {'annulées' if args.rollback else 'validées'}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
