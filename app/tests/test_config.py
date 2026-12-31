from __future__ import annotations

import json

from app.core.config import AppConfig


def test_app_config_load_accepts_utf8_bom(tmp_path):
    path = tmp_path / "config.json"
    payload = {"ffmpeg_path": "ffmpeg-test", "secrets": {}}
    path.write_text("\ufeff" + json.dumps(payload), encoding="utf-8")

    config = AppConfig.load(path)

    assert config.ffmpeg_path == "ffmpeg-test"


def test_app_config_load_recovers_from_corrupt_file(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{ this is not valid json", encoding="utf-8")
    errors: list[str] = []

    config = AppConfig.load(path, on_error=errors.append)

    # Falls back to defaults instead of raising, and records the problem.
    assert config.ffmpeg_path == "ffmpeg"
    assert errors and "config" in errors[0].lower()
    # The corrupt file is moved aside and a fresh valid config is written.
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8-sig"))
    assert list(tmp_path.glob("config.corrupt-*.json"))


def test_app_config_save_is_atomic_and_roundtrips_secrets(tmp_path):
    path = tmp_path / "config.json"
    config = AppConfig()
    config.secrets.gemini_api_key = "secret-value"
    config.save(path)

    # No leftover temp file from the atomic write.
    assert not list(tmp_path.glob("*.tmp"))
    reloaded = AppConfig.load(path)
    assert reloaded.secrets.gemini_api_key == "secret-value"


def test_resolve_user_home_honors_env_override(tmp_path, monkeypatch):
    import app.core.config as config_module

    monkeypatch.setenv("AI_VIDEO_FACTORY_HOME", str(tmp_path / "custom_home"))
    assert config_module._resolve_user_home() == (tmp_path / "custom_home")

    monkeypatch.delenv("AI_VIDEO_FACTORY_HOME", raising=False)
    assert config_module._resolve_user_home().name == ".ai_video_factory_pro"


def test_encode_secret_uses_authenticated_encryption(tmp_path, monkeypatch):
    """Secrets at rest must be encrypted (v2), not stored as reversible XOR."""
    import base64

    import app.core.config as config_module

    monkeypatch.setattr(config_module, "USER_HOME", tmp_path, raising=False)

    encoded = config_module._encode_secret("refresh-token-xyz")

    # Encrypted with the versioned, authenticated scheme.
    assert encoded.startswith("v2:")
    # The plaintext must not be recoverable via the deprecated XOR scheme.
    assert config_module._decode_legacy_secret(encoded[len("v2:") :]) != "refresh-token-xyz"
    # Round-trips back to the original value.
    assert config_module._decode_secret(encoded) == "refresh-token-xyz"
    # The per-install key file exists and is not the secret itself.
    key_path = config_module._secret_key_path()
    assert key_path.exists()
    assert base64.urlsafe_b64encode(b"refresh-token-xyz").decode() not in key_path.read_text()


def test_decode_secret_reads_legacy_xor_values(tmp_path, monkeypatch):
    """Existing config files written with the old XOR scheme must still load."""
    import base64

    import app.core.config as config_module

    monkeypatch.setattr(config_module, "USER_HOME", tmp_path, raising=False)

    key = config_module._legacy_secret_key()
    raw = b"legacy-api-key"
    legacy_value = base64.urlsafe_b64encode(
        bytes(byte ^ key[index % len(key)] for index, byte in enumerate(raw))
    ).decode("ascii")

    assert config_module._decode_secret(legacy_value) == "legacy-api-key"


def test_decode_secret_fails_safely_on_tampered_or_lost_key(tmp_path, monkeypatch):
    import app.core.config as config_module

    monkeypatch.setattr(config_module, "USER_HOME", tmp_path, raising=False)

    encoded = config_module._encode_secret("top-secret")
    # Key rotation / loss: a fresh key cannot decrypt the old ciphertext.
    config_module._secret_key_path().unlink()
    assert config_module._decode_secret(encoded) == ""
    # Garbage ciphertext never raises.
    assert config_module._decode_secret("v2:not-a-real-token") == ""


def test_encode_secret_handles_empty_value(tmp_path, monkeypatch):
    import app.core.config as config_module

    monkeypatch.setattr(config_module, "USER_HOME", tmp_path, raising=False)
    assert config_module._encode_secret("") == ""
    assert config_module._decode_secret("") == ""


def test_legacy_secret_is_upgraded_to_v2_on_save(tmp_path, monkeypatch):
    """A config written with legacy XOR secrets migrates to v2 after load+save."""
    import base64

    import app.core.config as config_module

    monkeypatch.setattr(config_module, "USER_HOME", tmp_path, raising=False)

    # Build a config file with a legacy-XOR-encoded secret.
    key = config_module._legacy_secret_key()
    raw = b"legacy-token"
    legacy_encoded = base64.urlsafe_b64encode(
        bytes(byte ^ key[index % len(key)] for index, byte in enumerate(raw))
    ).decode("ascii")
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({"secrets": {"gemini_api_key": legacy_encoded}}),
        encoding="utf-8",
    )

    # Load (decodes legacy) then save (re-encodes with v2).
    config = config_module.AppConfig.load(config_path)
    assert config.secrets.gemini_api_key == "legacy-token"
    config.save(config_path)

    on_disk = json.loads(config_path.read_text(encoding="utf-8-sig"))
    stored = on_disk["secrets"]["gemini_api_key"]
    assert stored.startswith("v2:")
    # And it still round-trips to the original plaintext.
    assert config_module._decode_secret(stored) == "legacy-token"


def test_validate_reports_error_when_ffmpeg_missing(tmp_path, monkeypatch):
    import app.core.config as config_module

    monkeypatch.setattr(config_module, "USER_HOME", tmp_path, raising=False)
    config = AppConfig(ffmpeg_path="definitely-not-a-real-binary-xyz", ffprobe_path="also-not-real-xyz")

    checks = config.validate()
    by_name = {check.name: check for check in checks}

    assert by_name["FFmpeg"].status == config_module.CHECK_ERROR
    assert by_name["FFprobe"].status == config_module.CHECK_ERROR
    # validate() must never raise even on a broken environment.
    assert all(check.status in {config_module.CHECK_OK, config_module.CHECK_WARN, config_module.CHECK_ERROR}
               for check in checks)


def test_validate_flags_api_key_with_whitespace_without_leaking_value():
    import app.core.config as config_module

    config = AppConfig()
    secret = "  sk-LEAKED-secret-value  "
    config.secrets.openai_api_key = secret

    checks = config.validate()
    key_checks = [c for c in checks if c.name == "OpenAI API key"]

    assert key_checks, "expected an OpenAI API key check"
    assert key_checks[0].status == config_module.CHECK_WARN
    # The raw secret value must never appear in the detail text.
    assert "LEAKED" not in key_checks[0].detail
    assert secret.strip() not in key_checks[0].detail


def test_validate_clean_api_key_reports_length_only():
    import app.core.config as config_module

    config = AppConfig()
    config.secrets.gemini_api_key = "abcd1234efgh"

    checks = config.validate()
    key_checks = [c for c in checks if c.name == "Gemini API key"]

    assert key_checks and key_checks[0].status == config_module.CHECK_OK
    # Only the length is exposed, not the value itself.
    assert "12 ky tu" in key_checks[0].detail
    assert "abcd1234efgh" not in key_checks[0].detail


def test_validate_missing_directories_are_warnings(tmp_path):
    import app.core.config as config_module

    missing_out = tmp_path / "nope_out"
    missing_temp = tmp_path / "nope_temp"
    config = AppConfig(output_dir=str(missing_out), temp_dir=str(missing_temp))

    checks = config.validate()
    by_name = {check.name: check for check in checks}

    assert by_name["Output folder"].status == config_module.CHECK_WARN
    assert by_name["Temp folder"].status == config_module.CHECK_WARN


def test_validate_checks_tesseract_only_when_requested():
    import app.core.config as config_module

    config = AppConfig(tesseract_path="definitely-not-tesseract-xyz")

    without_ocr = {c.name for c in config.validate(check_ocr=False)}
    assert "Tesseract (OCR)" not in without_ocr

    with_ocr = {c.name: c for c in config.validate(check_ocr=True)}
    assert "Tesseract (OCR)" in with_ocr
    # Missing OCR binary is a warning, not a hard error.
    assert with_ocr["Tesseract (OCR)"].status == config_module.CHECK_WARN


def test_restrict_permissions_never_raises(tmp_path):
    import app.core.config as config_module

    target = tmp_path / "config.json"
    target.write_text("{}", encoding="utf-8")
    # Should be a no-op-safe call regardless of platform/ACL support.
    config_module._restrict_permissions(target)
    assert target.exists()
