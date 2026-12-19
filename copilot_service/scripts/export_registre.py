"""Export of the registry of the copilot service, as a set for retraining (plan HITL-02-CP-06, decision 13).

HITL-03. From ``Mizan/``, the registry started (``copilot_service/docker-compose.yml``)::

    uv run python copilot_service/scripts/export_registre.py --sortie outputs/registre

Writes ``query_log.csv`` and ``correction.csv`` into the folder, in UTF-8 with LF line ends, one header and
one record by line of the table. The registry is reached as ``mizan_registre``, on ``127.0.0.1:5434`` by
default (``MIZAN_REGISTRY_HOST``, ``MIZAN_REGISTRY_PORT``, ``MIZAN_REGISTRY_DB``), with
``MIZAN_REGISTRY_PASSWORD`` read by ``config`` (environment, then ``.env``). It prints the counts of records
only: never the password, never a line of the registry.
"""

import argparse
import sys
from pathlib import Path

from mizan_text2sql import config
from mizan_text2sql.service import registry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sortie", type=Path, required=True, help="dossier où écrire les deux CSV")
    args = parser.parse_args(argv)
    try:
        counts = registry.Registry(registry.registry_dsn()).export(args.sortie)
    except (config.ConfigError, registry.RegistryError) as error:  # neither quotes the password
        print(f"Échec de l'export du registre : {error}", file=sys.stderr)
        return 1
    print(
        " ; ".join(f"{name} : {count} enregistrements" for name, count in counts.items())
        + f" ; écrits dans {args.sortie}"  # no arrow: a console of Windows (cp1252) could not print it
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
