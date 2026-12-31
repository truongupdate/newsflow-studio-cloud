"""Application configuration loader.

File: app/core/config.py
Purpose: Load and validate application configuration from (in increasing order of
    precedence) in-code defaults, a YAML config file, environment variables, and
    explicit runtime overrides. Fails fast with a clear error on missing or
    invalid required values.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, ValidationError
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from app_newsflow_legacy.core.constants import (
    DEFAULT_AI_9ROUTER_BASE_URL,
    DEFAULT_AI_9ROUTER_MODEL,
    DEFAULT_AI_ROUTER_BASE_URL,
    DEFAULT_AI_ROUTER_MODEL,
    DEFAULT_CRAWL_INTERVAL_MINUTES,
    DEFAULT_EXTRACTION_CONCURRENCY,
    DEFAULT_QUALITY_THRESHOLD,
    DEFAULT_VIRAL_THRESHOLD,
)
from app_newsflow_legacy.core.exceptions import ConfigError

ENV_PREFIX = "NEWSFLOW_"

# Module-level holder for the YAML path consulted by the custom settings source.
# Set transiently by load_config() while a config instance is being built.
_active_yaml_path: Path | None = None


class _YamlConfigSource(PydanticBaseSettingsSource):
    """Pydantic settings source that reads values from a YAML file.

    Placed below environment variables in the source order so that env vars
    override YAML, while YAML overrides in-code defaults.
    """

    def __init__(self, settings_cls: type[BaseSettings]) -> None:
        """Load the YAML file (if any) referenced by the active path."""
        super().__init__(settings_cls)
        self._data: dict[str, Any] = {}
        if _active_yaml_path is not None and _active_yaml_path.exists():
            self._data = _load_yaml(_active_yaml_path)

    def get_field_value(
        self, field: Any, field_name: str
    ) -> tuple[Any, str, bool]:  # pragma: no cover - exercised via __call__
        """Return the raw value for a single field from the YAML data."""
        value = self._data.get(field_name)
        return value, field_name, False

    def __call__(self) -> dict[str, Any]:
        """Return the full mapping of YAML-provided values."""
        return dict(self._data)


class AIConfig(BaseModel):
    """Configuration for AI text/JSON providers.

    Supports multiple pluggable providers (OpenAI, Gemini, Claude, and
    OpenAI-compatible backends OpenRouter/Ollama). ``provider`` names the active
    (primary) provider; ``priority`` orders the fallback chain. Keys/models are
    optional so only configured providers are registered (Requirement 18).
    """

    provider: str = "openai"
    priority: list[str] = Field(
        default_factory=lambda: [
            "openai",
            "gemini",
            "claude",
            "openrouter",
            "ai_9router",
            "ai_router",
            "ollama",
        ]
    )

    # OpenAI
    openai_api_key: str | None = None
    openai_model: str = "gpt-4o-mini"

    # Google Gemini
    gemini_api_key: str | None = None
    gemini_api_key_list: str | None = None
    gemini_api_key_mode: str = "random"
    gemini_model: str = "gemini-2.5-flash"

    # Anthropic Claude
    claude_api_key: str | None = None
    claude_model: str = "claude-3-5-sonnet-latest"

    # OpenRouter (OpenAI-compatible)
    openrouter_api_key: str | None = None
    openrouter_model: str = "openai/gpt-4o-mini"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    # Ollama (local, OpenAI-compatible; keyless)
    ollama_enabled: bool = False
    ollama_base_url: str = "http://localhost:11434/v1"
    ollama_model: str = "qwen3:4b"

    # Public 9Router endpoint (OpenAI-compatible)
    ai_9router_api_key: str | None = None
    ai_9router_base_url: str = DEFAULT_AI_9ROUTER_BASE_URL
    ai_9router_model: str = DEFAULT_AI_9ROUTER_MODEL

    # Local AI Router proxy (OpenAI-compatible; usually keyless)
    ai_router_api_key: str | None = None
    ai_router_base_url: str = DEFAULT_AI_ROUTER_BASE_URL
    ai_router_model: str = DEFAULT_AI_ROUTER_MODEL

    # AI image generation (Stability/DALL·E-style, used by the "Generate AI
    # Images" action). When unset, AI image generation falls back to stock.
    image_api_key: str | None = None
    image_endpoint: str = (
        "https://api.stability.ai/v2beta/stable-image/generate/core"
    )


class TTSConfig(BaseModel):
    """Configuration for text-to-speech providers.

    In addition to the cloud providers, this includes settings for the local,
    offline NGHI-TTS engine (Piper/ONNX) that is reused from an existing
    installation by pointing directly at its files (no model is re-downloaded).
    """

    elevenlabs_api_key: str | None = None
    vbee_api_key: str | None = None
    fpt_api_key: str | None = None
    # Voice synthesis uses the local, offline NGHI-TTS engine only. The cloud
    # provider adapters remain available but are not part of the default chain.
    priority: list[str] = Field(default_factory=lambda: ["nghitts"])

    # --- NGHI-TTS local engine (offline Piper) ---
    # Whether the local NGHI-TTS engine is available for use.
    nghitts_enabled: bool = False
    # "local" runs Piper directly (no web server). Any other value uses nghitts_url.
    nghitts_mode: str = "local"
    # Only consulted when nghitts_mode != "local".
    nghitts_url: str = "http://localhost:5173"
    # Root of the existing NGHI-TTS project to reuse (code + scripts live here).
    # When None, the provider falls back to the engine's own bundled defaults.
    nghitts_base_dir: Path | None = None
    # Directory holding the pre-downloaded voice models (.onnx + .onnx.json).
    nghitts_model_dir: Path | None = None
    # Keep False for 100% offline operation.
    nghitts_fallback_edge_tts: bool = False
    # External binaries (PATH names or absolute paths).
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    piper: str = "piper"
    # --- Self-contained Piper voice (offline, no external NGHI-TTS project) ---
    # Path to a Piper ``.onnx`` voice model (its ``.onnx.json`` sits beside it).
    # When set, a keyless offline ``PiperTTSProvider`` is registered so the
    # "Generate Video" action produces a real voiceover out of the box.
    piper_model_path: Path | None = None
    # Language the Piper model speaks (drives Vietnamese text normalization).
    piper_language: str = "vi"
    # --- Expressiveness (Piper/VITS prosody) ---
    # The Vietnamese voice models default to flat, monotone delivery. These knobs
    # add intonation and natural rhythm so the narration sounds like it has
    # emotion. Higher noise values = more expressive; length > 1.0 = slower pace.
    voice_noise_scale: float = 0.8  # pitch / intonation variation (0.0-1.5)
    voice_noise_w_scale: float = 0.9  # phoneme-duration variation (0.0-1.5)
    voice_length_scale: float = 1.0  # overall pace (0.5-2.0; >1.0 is slower)


class AppConfig(BaseSettings):
    """Top-level application configuration.

    Values are resolved with the following precedence (highest last):
    in-code defaults < YAML file < environment variables < runtime overrides.

    Nested settings use a double-underscore delimiter in environment variables,
    e.g. ``NEWSFLOW_AI__OPENAI_API_KEY``.
    """

    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Define source precedence (highest first).

        Order: runtime init overrides > environment variables > dotenv > YAML
        file > in-code defaults. This guarantees env vars beat YAML values.
        """
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            _YamlConfigSource(settings_cls),
            file_secret_settings,
        )

    # Core paths
    db_path: Path = Path("data/newsflow.db")
    log_dir: Path = Path("logs")
    output_dir: Path = Path("output")
    cache_dir: Path = Path("cache")

    # Logging
    log_level: str = "INFO"
    log_json: bool = False

    # Crawler
    crawl_interval_minutes: int = DEFAULT_CRAWL_INTERVAL_MINUTES

    # Pipeline thresholds
    viral_threshold: int = DEFAULT_VIRAL_THRESHOLD
    quality_threshold: float = DEFAULT_QUALITY_THRESHOLD

    # Article extraction stage: number of articles fetched/extracted in parallel.
    extraction_concurrency: int = DEFAULT_EXTRACTION_CONCURRENCY

    # Credential vault
    vault_key: str | None = None

    # Nested provider configs
    ai: AIConfig = Field(default_factory=AIConfig)
    tts: TTSConfig = Field(default_factory=TTSConfig)


def _load_yaml(path: Path) -> dict[str, Any]:
    """Load a YAML config file into a dict.

    Args:
        path: Path to the YAML file.

    Returns:
        Parsed mapping, or an empty dict if the file is empty.

    Raises:
        ConfigError: If the file exists but cannot be parsed or is not a mapping.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:  # pragma: no cover - filesystem edge
        raise ConfigError(f"Cannot read config file: {path} ({exc})") from exc

    try:
        data = yaml.safe_load(raw) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in config file {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError(f"Config file {path} must contain a mapping at the top level.")
    return data


def load_config(
    yaml_path: Path | str | None = None,
    overrides: dict[str, Any] | None = None,
) -> AppConfig:
    """Build the application configuration.

    Precedence (lowest to highest): in-code defaults, YAML file, environment
    variables, then explicit runtime ``overrides``.

    Args:
        yaml_path: Optional path to a YAML config file.
        overrides: Optional mapping of values that take highest precedence.

    Returns:
        A validated :class:`AppConfig`.

    Raises:
        ConfigError: If required values are missing or validation fails.
    """
    global _active_yaml_path

    previous = _active_yaml_path
    _active_yaml_path = Path(yaml_path) if yaml_path is not None else None
    try:
        config = AppConfig(**(overrides or {}))
    except ValidationError as exc:
        missing = ", ".join(
            ".".join(str(loc) for loc in err["loc"]) for err in exc.errors()
        )
        raise ConfigError(f"Invalid configuration: {missing} ({exc})") from exc
    finally:
        _active_yaml_path = previous

    return config


def require(config: AppConfig, *keys: str) -> None:
    """Assert that the given top-level config attributes are not None.

    Use this for values that are optional in the schema but required for a
    particular operation (e.g. an API key before calling a provider).

    Args:
        config: The configuration object to check.
        *keys: Attribute paths (dotted for nested) that must be set.

    Raises:
        ConfigError: If any named value is None.
    """
    for key in keys:
        value: Any = config
        for part in key.split("."):
            value = getattr(value, part, None)
            if value is None:
                raise ConfigError(f"Required configuration value is missing: '{key}'")
# Compatibility exports for app.core.database
# These match the new app/core/config.py structure
from pathlib import Path
import os

def _compat_user_home() -> Path:
    override = os.environ.get("AI_VIDEO_FACTORY_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".ai_video_factory_pro"

DATA_DIR = _compat_user_home() / "data"
LOG_DIR = _compat_user_home() / "logs"
TEMP_DIR = _compat_user_home() / "temp"
OUTPUT_DIR = _compat_user_home() / "outputs"

def ensure_app_dirs() -> None:
    """Ensure application directories exist."""
    for path in (DATA_DIR.parent, DATA_DIR, LOG_DIR, TEMP_DIR, OUTPUT_DIR):
        path.mkdir(parents=True, exist_ok=True)
