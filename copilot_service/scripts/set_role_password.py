"""Give a role of the copilot the login and the password of ``MIZAN_COPILOT_DB_PASSWORD`` (SEC-05, CP-01-SEC).

Prerequisite of lot 2 of plan CP-01-SEC for ``mizan_copilot``, on ``mizan20``, and of lot 2 of plan QR2 for
``mizan_copilot_brut``, the role of the raw schema of CP-09, on ``mizan20_hist``; for Marc only: the change is
committed. The password is read from the environment only, and psql, in the ``db`` container of ``../odoo``,
receives its SCRAM-SHA-256 verifier, never the password. Run it again to change the password.

Usage (PowerShell):
    $env:MIZAN_COPILOT_DB_PASSWORD = "<mot de passe>"
    uv run python copilot_service/scripts/set_role_password.py [--role mizan_copilot_brut]
    Remove-Item Env:MIZAN_COPILOT_DB_PASSWORD
"""

import argparse
import os
import subprocess
import sys

from mizan_text2sql.migrations import ROLES, login_sql, run_psql


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--role", choices=ROLES, default="mizan_copilot", help="défaut : mizan_copilot")
    args = parser.parse_args(argv)
    role, base = args.role, ROLES[args.role]
    password = os.environ.get("MIZAN_COPILOT_DB_PASSWORD")
    if not password:
        print("MIZAN_COPILOT_DB_PASSWORD absent de l'environnement : rien n'est envoyé.", file=sys.stderr)
        return 1
    try:
        result = run_psql(login_sql(password, role), timeout=60, database=base)
    except ValueError:
        print("Mot de passe refusé, rien n'est envoyé : il doit être en ASCII imprimable.", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print(f"Délai dépassé : vérifier sur {base} si {role} a changé.", file=sys.stderr)
        return 1
    except OSError as error:  # docker absent from PATH
        print(f"docker introuvable, rien n'est envoyé : {error.strerror}", file=sys.stderr)
        return 1
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    if result.returncode != 0:
        print(f"Échec : {role} n'a pas changé sur {base}.", file=sys.stderr)
        return result.returncode
    print(f"{role} peut se connecter à {base} avec ce mot de passe.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
