"""Loader of the API credentials (``config.py``) — plan CP-02, lot 3, décision de Marc du 16 novembre 2026.

Only the code reads ``.env``; the executant never opens it. The loader refuses a ``.env`` where the same key
appears twice, **naming the key but no value**. No test here reads the real ``.env``: each parses its text.
"""

import pytest
from mizan_text2sql import config

SECRET = "sk-ne-doit-jamais-apparaitre-123456"


def test_parse_env_reads_pairs_and_ignores_comments_and_blanks() -> None:
    """Blank lines, comments and lines without ``=`` are ignored; values are stripped."""
    text = "# commentaire\n\nMISTRAL_API_KEY = abc \nGROQ_API_KEY=def\npas_une_ligne\n"
    values = config.parse_env(text)
    assert values == {"MISTRAL_API_KEY": "abc", "GROQ_API_KEY": "def"}


def test_a_duplicate_key_is_refused() -> None:
    """A key that appears twice raises ``DuplicateKey`` (décision de Marc, 2026-11-16)."""
    text = f"MISTRAL_API_KEY={SECRET}\nGROQ_API_KEY=xyz\nMISTRAL_API_KEY={SECRET}\n"
    with pytest.raises(config.DuplicateKey) as error:
        config.parse_env(text)
    assert "MISTRAL_API_KEY" in str(error.value)


def test_the_refusal_never_shows_a_value() -> None:
    """The duplicate-key error names the key but never a value (no secret in a message)."""
    text = f"GROQ_API_KEY={SECRET}\nGROQ_API_KEY={SECRET}\n"
    with pytest.raises(config.DuplicateKey) as error:
        config.parse_env(text)
    assert SECRET not in str(error.value)


def test_api_key_reads_from_the_environment_first(monkeypatch) -> None:
    """``api_key`` takes the variable from the environment when it is set, without touching ``.env``."""
    monkeypatch.setenv("MISTRAL_API_KEY", SECRET)
    assert config.api_key("MISTRAL_API_KEY") == SECRET


def test_api_key_reads_from_env_file_when_absent(monkeypatch, tmp_path) -> None:
    """When the variable is not in the environment, ``api_key`` reads it from ``.env``."""
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text(f"GROQ_API_KEY={SECRET}\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_FILE", env)
    assert config.api_key("GROQ_API_KEY") == SECRET


def test_api_key_absent_everywhere_names_the_variable_not_a_value(monkeypatch, tmp_path) -> None:
    """A missing variable raises ``ConfigError`` naming the variable, never a value."""
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "absent.env")
    with pytest.raises(config.ConfigError) as error:
        config.api_key("MISTRAL_API_KEY")
    assert "MISTRAL_API_KEY" in str(error.value)


def test_an_env_written_with_a_bom_keeps_the_first_key(monkeypatch, tmp_path) -> None:
    """Un ``.env`` écrit avec un BOM (PowerShell) reste lisible : première clé lue (utf-8-sig, point 3e)."""
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_bytes(b"\xef\xbb\xbfMISTRAL_API_KEY=" + SECRET.encode() + b"\nGROQ_API_KEY=x\n")  # BOM en tête
    monkeypatch.setattr(config, "ENV_FILE", env)
    assert config.api_key("MISTRAL_API_KEY") == SECRET  # la première clé n'est pas « ﻿MISTRAL_API_KEY »


# --- Several keys of one provider (décision de Marc, 20 novembre 2026, lot 1 de QR2) ------------------


def _clear_groq(monkeypatch) -> None:
    import os

    for name in [name for name in os.environ if name.startswith("GROQ_API_KEY")]:
        monkeypatch.delenv(name)


def test_api_keys_gives_the_variable_then_its_numbered_keys_in_numeric_order(monkeypatch, tmp_path) -> None:
    """``GROQ_API_KEY``, then ``GROQ_API_KEY_1``, ``_2`` … ``_10``, from the environment or ``.env``."""
    _clear_groq(monkeypatch)
    env = tmp_path / ".env"
    text = "GROQ_API_KEY_10=k10\nGROQ_API_KEY=k0\nGROQ_API_KEY_2=k2\nMISTRAL_API_KEY=m\nGROQ_API_KEY_X=x\n"
    env.write_text(text, encoding="utf-8")
    monkeypatch.setattr(config, "ENV_FILE", env)
    monkeypatch.setenv("GROQ_API_KEY_1", "k1")
    assert config.api_keys("GROQ_API_KEY") == ["k0", "k1", "k2", "k10"]


def test_api_keys_keeps_a_key_given_twice_once(monkeypatch, tmp_path) -> None:
    """The same key under two names is tried once; the base variable may be absent."""
    _clear_groq(monkeypatch)
    env = tmp_path / ".env"
    env.write_text("GROQ_API_KEY_1=k1\nGROQ_API_KEY_2=k1\nGROQ_API_KEY_3=k3\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_FILE", env)
    assert config.api_keys("GROQ_API_KEY") == ["k1", "k3"]


def test_api_keys_absent_everywhere_names_the_variable_not_a_value(monkeypatch, tmp_path) -> None:
    """No key at all raises ``ConfigError`` naming the variable, never a value."""
    _clear_groq(monkeypatch)
    env = tmp_path / ".env"
    env.write_text(f"MISTRAL_API_KEY={SECRET}\n", encoding="utf-8")
    monkeypatch.setattr(config, "ENV_FILE", env)
    with pytest.raises(config.ConfigError) as error:
        config.api_keys("GROQ_API_KEY")
    assert "GROQ_API_KEY" in str(error.value) and SECRET not in str(error.value)
