"""Reader of the API credentials from the repository ``.env`` (plan CP-02, lot 3, Marc 2026-11-16).

Only the code reads ``.env``; the executant never opens it. The keys ``MISTRAL_API_KEY`` and ``GROQ_API_KEY``,
and the token of the service ``MIZAN_COPILOT_TOKEN`` (plan HITL-02-CP-06, decision 10), are read here and
never printed, logged or carried by an error. The loader refuses a ``.env`` where the same key appears twice,
naming the key but no value (decision of Marc, 2026-11-16).
"""

import os
import re
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"  # Mizan/.env, as sandbox.ENV_FILE


class ConfigError(RuntimeError):
    """A problem with the configuration; its message never carries a secret value."""


class DuplicateKey(ConfigError):
    """A ``.env`` where a key appears twice: refused, the key named, no value shown."""


def parse_env(text: str) -> dict[str, str]:
    """Parse the text of a ``.env`` into ``{key: value}``, refusing a key that appears twice.

    Blank lines and those starting with ``#`` are ignored, as is a line without ``=``. The value is stripped.
    A key seen twice raises :class:`DuplicateKey`, naming the key but never a value.

    Raises:
        DuplicateKey: if any key appears more than once.
    """
    values: dict[str, str] = {}
    duplicates: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.partition("=")[0].strip()
        if not key:
            continue
        if key in values and key not in duplicates:
            duplicates.append(key)
        values[key] = stripped.partition("=")[2].strip()
    if duplicates:
        raise DuplicateKey(
            f"clé en double dans .env : {', '.join(sorted(duplicates))} (aucune valeur affichée)"
        )
    return values


def env_values() -> dict[str, str]:
    """The key/value pairs of ``.env``, or an empty dict if it is absent; a duplicate key is refused.

    Raises:
        DuplicateKey: if ``.env`` holds the same key twice.
    """
    if not ENV_FILE.exists():
        return {}
    return parse_env(ENV_FILE.read_text("utf-8-sig"))  # PowerShell may write a BOM


def setting(variable: str, default: str | None = None) -> str | None:
    """A setting that is no secret, from the environment or else from ``.env``; ``default`` if set nowhere.

    An empty value counts as none. The service reads its engine, mode, base and delays here (plan
    HITL-02-CP-06, lot 2); its token and the keys go through :func:`api_key` and :func:`api_keys`.

    Raises:
        DuplicateKey: if ``.env`` holds the same key twice.
    """
    return os.environ.get(variable) or env_values().get(variable) or default


def api_key(variable: str) -> str:
    """The API key named ``variable``, from the environment or else from ``.env``; never printed.

    Raises:
        ConfigError: if it is set nowhere; the message names the variable, never a value.
        DuplicateKey: if ``.env`` holds the same key twice.
    """
    key = os.environ.get(variable) or env_values().get(variable)
    if not key:
        raise ConfigError(
            f"{variable} absente : la mettre dans l'environnement ou dans .env (voir .env.example)"
        )
    return key


def api_keys(variable: str) -> list[str]:
    """The keys of ``variable``: itself, then ``<variable>_1``, ``<variable>_2`` … in numeric order.

    Each name is read from the environment, or else from ``.env``; a key given under two names is kept once;
    none is ever printed.
    Several keys let the API client go on with the next one on a 429 (décision de Marc, 20 novembre 2026).

    Raises:
        ConfigError: if none is set; the message names the variable, never a value.
        DuplicateKey: if ``.env`` holds the same name twice.
    """
    values = env_values()
    pattern = re.compile(rf"{re.escape(variable)}_(\d+)")
    numbered = sorted(
        (int(found.group(1)), name) for name in {*os.environ, *values} if (found := pattern.fullmatch(name))
    )
    keys: list[str] = []
    for name in (variable, *(name for _, name in numbered)):
        key = os.environ.get(name) or values.get(name)
        if key and key not in keys:
            keys.append(key)
    if not keys:
        raise ConfigError(
            f"{variable} absente, ni {variable}_1… : la mettre dans l'environnement ou dans .env "
            "(voir .env.example)"
        )
    return keys
