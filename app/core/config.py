from __future__ import annotations

import base64
import getpass
import json
import logging
import os
import shutil
import stat
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

APP_NAME = "AI Video Factory Pro"

_LOGGER = logging.getLogger("ai_video_factory")


def _resolve_user_home() -> Path:
    """Resolve the app's user-home directory.

    Honors the ``AI_VIDEO_FACTORY_HOME`` environment variable so the app can be
    run as a portable install, inside a container, or with isolated profiles
    (and so the test-suite can point at a throwaway directory). Falls back to
    ``~/.ai_video_factory_pro`` when the variable is unset or blank.
    """
    override = os.environ.get("AI_VIDEO_FACTORY_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".ai_video_factory_pro"


USER_HOME = _resolve_user_home()
CONFIG_PATH = USER_HOME / "config.json"
DATA_DIR = USER_HOME / "data"
LOG_DIR = USER_HOME / "logs"
TEMP_DIR = USER_HOME / "temp"
OUTPUT_DIR = USER_HOME / "outputs"


def ensure_app_dirs() -> None:
    for path in (USER_HOME, DATA_DIR, LOG_DIR, TEMP_DIR, OUTPUT_DIR):
        path.mkdir(parents=True, exist_ok=True)


def _env_flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def _env_text(name: str, default: str) -> str:
    value = os.getenv(name)
    return value.strip() if isinstance(value, str) and value.strip() else default


@dataclass(slots=True)
class ApiSecrets:
    gemini_api_key: str = ""
    openai_api_key: str = ""
    groq_api_key: str = ""
    openai_compatible_api_key: str = ""
    reup_metadata_api_key: str = ""
    custom_ai_api_key: str = ""
    custom_translation_api_key: str = ""
    custom_video_api_key: str = ""

    def masked(self) -> dict[str, str]:
        return {key: ("***" if value else "") for key, value in asdict(self).items()}


# --- Configuration validation --------------------------------------------------

# Severity levels used by ``AppConfig.validate``. Kept as plain strings so the
# result can be serialised/logged easily and rendered in the UI without imports.
CHECK_OK = "ok"
CHECK_WARN = "warning"
CHECK_ERROR = "error"


@dataclass(slots=True)
class ConfigCheck:
    """One validation result row.

    ``name`` identifies the checked item, ``status`` is one of
    :data:`CHECK_OK` / :data:`CHECK_WARN` / :data:`CHECK_ERROR`, and ``detail``
    is a short human-readable explanation. Detail text must never contain a raw
    secret value — only masked/derived information.
    """

    name: str
    status: str
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status == CHECK_OK


def _binary_runs(binary: str, *, timeout: int = 15) -> tuple[bool, str]:
    """Return ``(works, detail)`` for a binary that supports ``-version``.

    Resolves the binary via the configured path or ``PATH`` and runs
    ``<binary> -version``. Never raises: any failure is reported as
    ``(False, reason)`` so callers can collect warnings instead of crashing.
    """
    name = (binary or "").strip()
    if not name:
        return False, "duong dan rong"
    resolved = name if Path(name).exists() else shutil.which(name)
    if not resolved:
        return False, f"khong tim thay '{name}' tren he thong hoac PATH"
    try:
        result = subprocess.run(
            [resolved, "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"khong chay duoc ({exc})"
    if result.returncode != 0:
        reason = (result.stderr or result.stdout or "").strip().splitlines()
        return False, reason[0] if reason else f"exit code {result.returncode}"
    first_line = (result.stdout or result.stderr or "").strip().splitlines()
    return True, first_line[0] if first_line else "OK"


def _validate_api_key(label: str, value: str) -> ConfigCheck | None:
    """Basic, provider-agnostic API key sanity check.

    Only inspects shape (presence, surrounding/embedded whitespace). Never
    echoes the key itself — at most its length — so logs/UI stay safe.
    """
    if not value:
        return None
    if value != value.strip():
        return ConfigCheck(label, CHECK_WARN, "API key co khoang trang thua o dau/cuoi")
    if any(ch.isspace() for ch in value):
        return ConfigCheck(label, CHECK_WARN, "API key chua khoang trang/xuong dong giua chuoi")
    return ConfigCheck(label, CHECK_OK, f"da nhap ({len(value)} ky tu)")


@dataclass(slots=True)
class AppConfig:
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    tesseract_path: str = "tesseract"
    ytdlp_path: str = "yt-dlp"
    output_dir: str = str(OUTPUT_DIR)
    temp_dir: str = str(TEMP_DIR)
    ai_provider: str = "local"
    custom_ai_endpoint: str = ""
    tts_provider: str = "melo"
    piper_path: str = "piper"
    piper_model_path: str = ""
    video_provider: str = "manual"
    custom_video_endpoint: str = _env_text("REVIEWPHIM_VIDEO_API_ENDPOINT", "")
    custom_video_model: str = _env_text("REVIEWPHIM_VIDEO_API_MODEL", "")
    max_parallel_jobs: int = 1
    gpu_mode: str = "auto"
    render_hardware_accel: str = "auto"
    whisper_model: str = "large-v3-turbo"
    stt_device: str = "cpu"
    default_subtitle_preset: str = "YouTube review"
    default_voice_preset: str = "vi-VN-NamMinhNeural"
    default_render_preset: str = "YouTube 1080p"
    translation_use_system_ai: bool = False
    translation_default_engine: str = "auto"
    nllb_ct2_model_path: str = "models/nllb_ct2"
    nllb_ct2_source_repo: str = "facebook/nllb-200-distilled-600M"
    translation_device: str = "auto"
    translation_quantization: str = "int8"
    argos_package_manager: str = "installed"
    libretranslate_url: str = "http://127.0.0.1:5000"
    openai_compatible_base_url: str = "https://api.groq.com/openai/v1"
    openai_compatible_model: str = "qwen/qwen3-32b"
    ninerouter_base_url: str = _env_text("NINEROUTER_BASE_URL", "https://api.trannhatcse.tokyo/v1")
    ninerouter_model: str = _env_text("NINEROUTER_MODEL", "cx/gpt-5.5")
    ninerouter_local_base_url: str = _env_text("NINEROUTER_LOCAL_BASE_URL", "http://localhost:20128/v1")
    ninerouter_local_model: str = _env_text("NINEROUTER_LOCAL_MODEL", "cx/gpt-5.5")
    groq_translation_mode: str = "auto"
    groq_translation_batch_size: int = 50
    groq_translation_batch_overlap: int = 5
    groq_translation_min_batch_size: int = 10
    groq_translation_max_retry_per_batch: int = 5
    groq_translation_max_concurrency: int = 1
    groq_translation_switch_model_after_errors: int = 2
    groq_translation_request_timeout: int = 300
    groq_translation_use_context: bool = True
    groq_translation_auto_repair: bool = True
    groq_translation_auto_model_fallback: bool = True
    groq_translation_use_cache: bool = True
    reup_metadata_base_url: str = "https://api.trannhatcse.tokyo/v1"
    reup_metadata_model: str = "cx/gpt-5.5"
    reup_metadata_temperature: float = 0.4
    reup_metadata_max_tokens: int = 1200
    reup_metadata_blacklist: str = ""
    custom_translation_endpoint: str = ""
    enable_translation_cache: bool = True
    enable_vietnamese_smoothing: bool = False
    translation_chunk_size: int = 35
    nghitts_enabled: bool = _env_flag("NGHITTS_ENABLED", False)
    nghitts_mode: str = _env_text("NGHITTS_MODE", "local")
    nghitts_url: str = _env_text("NGHITTS_URL", "http://localhost:5173")
    nghitts_model_dir: str = _env_text("NGHITTS_MODEL_DIR", "third_party/nghitts/public/tts-model/vi")
    nghitts_fallback_edge_tts: bool = _env_flag("NGHITTS_FALLBACK_EDGE_TTS", True)
    ui_tab_settings: dict[str, dict[str, Any]] = field(default_factory=dict)
    secrets: ApiSecrets = field(default_factory=ApiSecrets)

    @classmethod
    def load(cls, path: Path | None = None, *, on_error: Callable[[str], None] | None = None) -> AppConfig:
        ensure_app_dirs()
        path = Path(path) if path is not None else CONFIG_PATH
        if not path.exists():
            config = cls()
            config.save(path)
            return config
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (json.JSONDecodeError, OSError) as exc:
            # A corrupt or unreadable config must not crash app startup. Back up the
            # bad file and fall back to defaults so the user can recover.
            message = f"Config khong doc duoc ({exc}); dung cau hinh mac dinh."
            if on_error is not None:
                on_error(message)
            _backup_corrupt_config(path)
            config = cls()
            config.save(path)
            return config
        secrets_data = raw.pop("secrets", {}) or {}
        decoded = {
            key: _decode_secret(value) for key, value in secrets_data.items() if key in ApiSecrets.__dataclass_fields__
        }
        payload: dict[str, Any] = {
            key: value for key, value in raw.items() if key in cls.__dataclass_fields__ and value is not None
        }
        payload["secrets"] = ApiSecrets(**decoded)
        config = cls(**payload)
        Path(config.output_dir).mkdir(parents=True, exist_ok=True)
        Path(config.temp_dir).mkdir(parents=True, exist_ok=True)
        return config

    def save(self, path: Path | None = None) -> None:
        ensure_app_dirs()
        path = Path(path) if path is not None else CONFIG_PATH
        payload = asdict(self)
        payload["secrets"] = {key: _encode_secret(value) for key, value in asdict(self.secrets).items()}
        # Write atomically so a crash mid-write cannot truncate the config file.
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, path)
        _restrict_permissions(path)

    def export_example(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["secrets"] = self.secrets.masked()
        return payload

    def validate(self, *, check_ocr: bool = False) -> list[ConfigCheck]:
        """Validate the config and return a list of :class:`ConfigCheck` rows.

        Designed to never raise: every probe is wrapped so a misconfigured
        environment yields warnings/errors instead of crashing the caller.

        - ``ffmpeg``/``ffprobe`` must exist and answer ``-version``.
        - ``tesseract`` is only checked when ``check_ocr`` is true (OCR is an
          opt-in workflow step, so an absent binary is otherwise irrelevant).
        - API keys get a shape-only sanity check (never logs the value).
        - Output/temp folders are reported as warnings when missing/unwritable.
        """
        checks: list[ConfigCheck] = []

        for label, binary in (("FFmpeg", self.ffmpeg_path), ("FFprobe", self.ffprobe_path)):
            works, detail = _binary_runs(binary)
            checks.append(ConfigCheck(label, CHECK_OK if works else CHECK_ERROR, detail))

        if check_ocr:
            works, detail = _binary_runs(self.tesseract_path)
            # OCR being requested but unavailable is a hard problem for that
            # workflow, but we still surface it as a warning so the rest of the
            # app keeps working.
            checks.append(ConfigCheck("Tesseract (OCR)", CHECK_OK if works else CHECK_WARN, detail))

        for label, value in (
            ("Gemini API key", self.secrets.gemini_api_key),
            ("OpenAI API key", self.secrets.openai_api_key),
            ("Groq API key", self.secrets.groq_api_key),
            ("KRouter/NineRouter API key", self.secrets.openai_compatible_api_key),
            ("Reup metadata API key", self.secrets.reup_metadata_api_key),
            ("Custom AI API key", self.secrets.custom_ai_api_key),
            ("Custom translation API key", self.secrets.custom_translation_api_key),
            ("Custom video API key", self.secrets.custom_video_api_key),
        ):
            check = _validate_api_key(label, value)
            if check is not None:
                checks.append(check)

        for label, raw in (("Output folder", self.output_dir), ("Temp folder", self.temp_dir)):
            checks.append(_validate_directory(label, raw))

        return checks


def _validate_directory(label: str, raw: str) -> ConfigCheck:
    value = (raw or "").strip()
    if not value:
        return ConfigCheck(label, CHECK_WARN, "chua dat duong dan; se dung mac dinh")
    path = Path(value)
    if path.exists():
        if path.is_dir():
            return ConfigCheck(label, CHECK_OK, str(path))
        return ConfigCheck(label, CHECK_ERROR, "duong dan ton tai nhung khong phai thu muc")
    return ConfigCheck(label, CHECK_WARN, "thu muc chua ton tai; se tao khi can")


def _backup_corrupt_config(path: Path) -> None:
    """Move an unreadable config aside so the next save starts clean."""
    try:
        if path.exists():
            backup = path.with_name(f"{path.stem}.corrupt-{int(time.time())}{path.suffix}")
            os.replace(path, backup)
    except OSError:
        pass


def _restrict_permissions(path: Path) -> None:
    """Best-effort tighten a sensitive file to owner read/write only.

    The config (and the Fernet key file) store secrets, so they should not be
    world- or group-readable. On POSIX this is a ``chmod 600``. On Windows
    ``os.chmod`` only toggles the read-only bit and cannot express owner-only
    ACLs, so we additionally try ``icacls`` to strip inherited access and grant
    the current user only. Every step is best-effort: a failure is logged at
    debug level and never raised, so saving config can't crash on locked-down
    or unusual filesystems.
    """
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError as exc:
        _LOGGER.debug("Khong the chmod %s: %s", path, exc)

    if os.name != "nt":
        return

    # Windows: tighten the ACL so only the current user keeps access. This is a
    # best-effort hardening; if icacls is missing or the call fails we keep the
    # file rather than failing the save.
    user = os.environ.get("USERNAME") or os.environ.get("USER")
    if not user:
        return
    try:
        result = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if result.returncode != 0:
            _LOGGER.debug(
                "icacls khong siet duoc quyen %s: %s",
                path,
                (result.stderr or result.stdout or "").strip(),
            )
    except (OSError, subprocess.SubprocessError) as exc:
        _LOGGER.debug("Khong chay duoc icacls cho %s: %s", path, exc)


# --- Secret-at-rest encryption -------------------------------------------------
#
# Secrets (API keys, OAuth refresh tokens) are encrypted at rest with an
# authenticated cipher (Fernet = AES-128-CBC + HMAC-SHA256) using a per-install
# random key stored at ``USER_HOME/.secret.key`` with owner-only permissions.
#
# Ciphertexts are tagged with a version prefix so we can evolve the scheme and
# stay backward compatible:
#   * ``v2:<fernet-token>``  -> authenticated encryption (current).
#   * anything else          -> legacy XOR obfuscation (read-only fallback).
#
# Legacy values are transparently upgraded to v2 the next time they are saved.

_SECRET_V2_PREFIX = "v2:"
_SECRET_KEY_FILENAME = ".secret.key"


def _legacy_secret_key() -> bytes:
    """Machine-derived key used by the deprecated XOR obfuscation scheme.

    Retained only so secrets written by older versions can still be read and
    migrated forward. Never used to *write* new secrets.
    """
    user = os.environ.get("USERNAME") or os.environ.get("USER") or getpass.getuser()
    marker = f"{user}:{USER_HOME}".encode("utf-8", errors="ignore")
    return marker or b"ai-video-factory"


# Backwards-compatible alias (older code/tests referenced ``_secret_key``).
_secret_key = _legacy_secret_key


def _secret_key_path() -> Path:
    return USER_HOME / _SECRET_KEY_FILENAME


def _load_or_create_fernet():
    """Return a ``Fernet`` instance, or ``None`` if cryptography is unavailable.

    The symmetric key is generated once per install and persisted with
    owner-only permissions. Generation is best-effort atomic so concurrent
    processes converge on a single key file.
    """
    try:
        from cryptography.fernet import Fernet
    except Exception:  # pragma: no cover - optional dependency missing
        return None

    key_path = _secret_key_path()
    try:
        if key_path.exists():
            key_bytes = key_path.read_bytes().strip()
            if key_bytes:
                return Fernet(key_bytes)
    except Exception:
        # Unreadable/corrupt key file: fall through and regenerate.
        pass

    try:
        key_path.parent.mkdir(parents=True, exist_ok=True)
        new_key = Fernet.generate_key()
        # Write atomically, then lock down permissions before first use.
        tmp_path = key_path.with_name(f"{key_path.name}.{os.getpid()}.tmp")
        tmp_path.write_bytes(new_key)
        _restrict_permissions(tmp_path)
        os.replace(tmp_path, key_path)
        _restrict_permissions(key_path)
        return Fernet(new_key)
    except Exception:  # pragma: no cover - filesystem edge cases
        return None


def _decode_legacy_secret(value: str) -> str:
    try:
        data = base64.urlsafe_b64decode(value.encode("ascii"))
    except Exception:
        return ""
    key = _legacy_secret_key()
    if not key:
        return ""
    decoded = bytes(byte ^ key[index % len(key)] for index, byte in enumerate(data))
    return decoded.decode("utf-8", errors="ignore")


def _encode_secret(value: str) -> str:
    """Encrypt a secret for at-rest storage.

    Uses authenticated encryption (Fernet) with a per-install key when the
    ``cryptography`` package is available. Falls back to legacy XOR obfuscation
    only if encryption cannot be initialised, so the app never hard-fails on a
    missing optional dependency.
    """
    if not value:
        return ""
    fernet = _load_or_create_fernet()
    if fernet is not None:
        token = fernet.encrypt(value.encode("utf-8")).decode("ascii")
        return f"{_SECRET_V2_PREFIX}{token}"
    # Fallback: legacy obfuscation (better than dropping the secret entirely).
    key = _legacy_secret_key()
    raw = value.encode("utf-8")
    encoded = bytes(byte ^ key[index % len(key)] for index, byte in enumerate(raw))
    return base64.urlsafe_b64encode(encoded).decode("ascii")


def _decode_secret(value: str) -> str:
    if not value:
        return ""
    if value.startswith(_SECRET_V2_PREFIX):
        token = value[len(_SECRET_V2_PREFIX):]
        fernet = _load_or_create_fernet()
        if fernet is None:
            return ""
        try:
            return fernet.decrypt(token.encode("ascii")).decode("utf-8", errors="ignore")
        except Exception:
            # Wrong key (e.g. key file lost/regenerated) or tampered ciphertext.
            return ""
    return _decode_legacy_secret(value)
