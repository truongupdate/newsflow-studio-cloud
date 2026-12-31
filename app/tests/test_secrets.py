from __future__ import annotations

import app.config.secrets as secrets_module
from app.config.secrets import get_env_secret, set_env_secret


def test_set_env_secret_creates_and_updates(tmp_path):
    env_path = tmp_path / ".env"

    set_env_secret("MY_TOKEN", "first", path=env_path)
    content = env_path.read_text(encoding="utf-8")
    assert 'MY_TOKEN="first"' in content

    set_env_secret("MY_TOKEN", "second", path=env_path)
    content = env_path.read_text(encoding="utf-8")
    assert content.count("MY_TOKEN=") == 1
    assert 'MY_TOKEN="second"' in content


def test_set_env_secret_does_not_clobber_prefix_sharing_keys(tmp_path):
    env_path = tmp_path / ".env"
    set_env_secret("API_KEY_SECRET", "outer", path=env_path)
    set_env_secret("API_KEY", "inner", path=env_path)

    content = env_path.read_text(encoding="utf-8")
    assert 'API_KEY_SECRET="outer"' in content
    assert 'API_KEY="inner"' in content
    # Updating the short key must not touch the longer one.
    set_env_secret("API_KEY", "inner2", path=env_path)
    content = env_path.read_text(encoding="utf-8")
    assert 'API_KEY_SECRET="outer"' in content
    assert 'API_KEY="inner2"' in content


def test_set_env_secret_escapes_special_characters(tmp_path):
    env_path = tmp_path / ".env"
    set_env_secret("WEIRD", 'a"b\\c', path=env_path)
    content = env_path.read_text(encoding="utf-8")
    assert r'WEIRD="a\"b\\c"' in content


def test_set_env_secret_writes_atomically_without_temp_leftover(tmp_path):
    env_path = tmp_path / ".env"
    set_env_secret("TOKEN", "value", path=env_path)
    assert not list(tmp_path.glob("*.tmp"))


def test_get_env_secret_reads_from_env_file(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    monkeypatch.setattr(secrets_module, "ENV_PATH", env_path, raising=False)
    monkeypatch.delenv("ROTATING_KEY", raising=False)

    set_env_secret("ROTATING_KEY", "value-1", path=env_path)
    assert get_env_secret("ROTATING_KEY") == "value-1"


def test_get_env_secret_reflects_rotated_value_from_file(tmp_path, monkeypatch):
    # Regression: with load_dotenv(override=False) a value already present in
    # os.environ would mask an updated value in the .env file. The .env file
    # must remain the source of truth so rotated keys are observed.
    env_path = tmp_path / ".env"
    monkeypatch.setattr(secrets_module, "ENV_PATH", env_path, raising=False)
    monkeypatch.delenv("ROTATING_KEY", raising=False)

    set_env_secret("ROTATING_KEY", "old-value", path=env_path)
    assert get_env_secret("ROTATING_KEY") == "old-value"

    # Simulate an external edit of the .env file (e.g. user rotates the key).
    env_path.write_text('ROTATING_KEY="new-value"\n', encoding="utf-8")
    assert get_env_secret("ROTATING_KEY") == "new-value"


def test_get_env_secret_returns_default_when_missing(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    monkeypatch.setattr(secrets_module, "ENV_PATH", env_path, raising=False)
    monkeypatch.delenv("ABSENT_KEY", raising=False)

    assert get_env_secret("ABSENT_KEY", "fallback") == "fallback"
