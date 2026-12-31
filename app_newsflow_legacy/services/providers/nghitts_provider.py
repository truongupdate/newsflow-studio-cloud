"""Local NGHI-TTS (Piper/ONNX) provider — reuses an existing installation.

File: app/services/providers/nghitts_provider.py
Purpose: Expose the offline Vietnamese text-to-speech engine ("NGHI-TTS",
    fine-tuned on Piper TTS, ONNX format, 100% local) without re-downloading any
    model or rewriting the synthesis logic. The engine code, normalization
    scripts, and voice models all live in a separate, already-installed project;
    this module points directly at those files.
Author: NewsFlow AI Team
Date: 2026-05-31

How it works:
    The engine's adapter (``modules.nghitts_adapter.NghiTtsAdapter``) is imported
    at runtime from the external project directory. That module performs a
    top-level ``from app_newsflow_legacy.core.subtitle import SubtitleProcessor`` against *its
    own* project. Because this project also has an ``app`` package (without a
    ``subtitle`` module), we load the external project's ``subtitle.py`` by path
    and register it under ``app.core.subtitle`` in ``sys.modules`` before
    importing the adapter. Nothing is copied; everything is referenced in place.
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app_newsflow_legacy.core.exceptions import ConfigError, TTSProviderError
from app_newsflow_legacy.services.providers.tts_provider import VoiceInfo
from app_newsflow_legacy.services.voice_catalog import filter_allowed_voice_ids, is_allowed_voice_id

if TYPE_CHECKING:
    from app_newsflow_legacy.core.config import TTSConfig

# Module-level guard so the (idempotent) bootstrap runs at most once per process.
_BOOTSTRAP_LOCK = threading.Lock()
_ADAPTER_CLASS: type[Any] | None = None
_ADAPTER_ERROR_CLASS: type[Exception] | None = None


def _bootstrap_engine(base_dir: Path) -> tuple[type[Any], type[Exception]]:
    """Make the external NGHI-TTS engine importable and return its classes.

    Args:
        base_dir: Root of the existing NGHI-TTS project (the directory that
            contains the ``modules`` package and ``app/core/subtitle.py``).

    Returns:
        A tuple of ``(NghiTtsAdapter, NghiTtsError)`` from the external engine.

    Raises:
        ConfigError: If ``base_dir`` or required engine files are missing.
        TTSProviderError: If the engine modules cannot be imported.
    """
    global _ADAPTER_CLASS, _ADAPTER_ERROR_CLASS

    with _BOOTSTRAP_LOCK:
        if _ADAPTER_CLASS is not None and _ADAPTER_ERROR_CLASS is not None:
            return _ADAPTER_CLASS, _ADAPTER_ERROR_CLASS
        base_dir = base_dir.expanduser().resolve()
        if not base_dir.is_dir():
            raise ConfigError(
                f"NGHI-TTS base directory does not exist: {base_dir}"
            )

        adapter_path = base_dir / "modules" / "nghitts_adapter.py"
        if not adapter_path.is_file():
            raise ConfigError(
                f"NGHI-TTS engine not found at {adapter_path}. "
                "Check the configured nghitts_base_dir."
            )

        # Satisfy the engine's top-level `from app_newsflow_legacy.core.subtitle import ...`
        # by loading the external project's subtitle module under that name.
        # Only used by synthesize_srt(); loaded eagerly so the import succeeds.
        if "app_newsflow_legacy.core.subtitle" not in sys.modules:
            subtitle_path = base_dir / "app" / "core" / "subtitle.py"
            if subtitle_path.is_file():
                # Ensure the parent package exists in this interpreter.
                import app_newsflow_legacy.core  # noqa: F401  (current project's package)

                spec = importlib.util.spec_from_file_location(
                    "app_newsflow_legacy.core.subtitle", subtitle_path
                )
                if spec is None or spec.loader is None:  # pragma: no cover
                    raise TTSProviderError(
                        f"Cannot create import spec for {subtitle_path}"
                    )
                module = importlib.util.module_from_spec(spec)
                sys.modules["app_newsflow_legacy.core.subtitle"] = module
                try:
                    spec.loader.exec_module(module)
                except Exception as exc:
                    del sys.modules["app_newsflow_legacy.core.subtitle"]
                    raise TTSProviderError(
                        f"Failed to load NGHI-TTS subtitle module: {exc}"
                    ) from exc

        # Put the external project on the path so `modules.*` resolves there.
        base_dir_str = str(base_dir)
        if base_dir_str not in sys.path:
            sys.path.insert(0, base_dir_str)

        try:
            from modules.nghitts_adapter import (  # type: ignore[import-not-found]
                NghiTtsAdapter,
                NghiTtsError,
            )
        except Exception as exc:
            raise TTSProviderError(
                f"Failed to import NGHI-TTS engine from {base_dir}: {exc}"
            ) from exc

        _ADAPTER_CLASS = NghiTtsAdapter
        _ADAPTER_ERROR_CLASS = NghiTtsError
        return NghiTtsAdapter, NghiTtsError


class NghiTtsProvider:
    """Thin wrapper around the reused offline NGHI-TTS Piper engine.

    The wrapper owns the lifecycle of an external ``NghiTtsAdapter`` instance and
    translates its failures into the project's :class:`TTSProviderError`. It does
    not reimplement any synthesis logic.
    """

    name = "nghitts"

    def __init__(
        self,
        *,
        base_dir: Path,
        model_dir: Path | None = None,
        enabled: bool = True,
        mode: str = "local",
        base_url: str = "http://localhost:5173",
        fallback_edge_tts: bool = False,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        piper_path: str = "piper",
    ) -> None:
        """Initialize the provider and the underlying engine adapter.

        Args:
            base_dir: Root of the existing NGHI-TTS project to reuse.
            model_dir: Directory of pre-downloaded ``.onnx``/``.onnx.json`` voice
                models. Defaults to the engine's bundled Vietnamese directory.
            enabled: Whether the engine is enabled.
            mode: ``"local"`` runs Piper directly; otherwise an HTTP server.
            base_url: Web server URL (only used when ``mode`` != ``"local"``).
            fallback_edge_tts: Allow Edge-TTS fallback. Keep False for offline.
            ffmpeg_path: ``ffmpeg`` binary name or absolute path.
            ffprobe_path: ``ffprobe`` binary name or absolute path.
            piper_path: ``piper`` binary name or absolute path (CLI fallback).

        Raises:
            ConfigError: If the engine files cannot be located.
            TTSProviderError: If the engine cannot be imported or constructed.
        """
        adapter_cls, error_cls = _bootstrap_engine(base_dir)
        self._engine_error = error_cls

        kwargs: dict[str, Any] = {
            "enabled": enabled,
            "mode": mode,
            "base_url": base_url,
            "repo_path": base_dir,
            "fallback_edge_tts": fallback_edge_tts,
            "ffmpeg_path": ffmpeg_path,
            "ffprobe_path": ffprobe_path,
            "piper_path": piper_path,
        }
        if model_dir is not None:
            kwargs["model_dir"] = model_dir

        try:
            self._adapter = adapter_cls(**kwargs)
        except Exception as exc:
            raise TTSProviderError(
                f"Failed to initialize NGHI-TTS adapter: {exc}"
            ) from exc

    @staticmethod
    def discover_model_voices(model_dir: str | Path | None) -> list[str]:
        """Return usable Piper model ids from ``model_dir``.

        A usable model has both ``<voice>.onnx`` and ``<voice>.onnx.json``.
        The model stem is the voice id accepted by NGHI-TTS.
        """
        if model_dir is None:
            return []
        root = Path(model_dir).expanduser()
        if not root.is_dir():
            return []
        voices: list[str] = []
        for model in sorted(root.glob("*.onnx"), key=lambda item: item.stem.lower()):
            if model.with_suffix(model.suffix + ".json").is_file():
                voices.append(model.stem)
        return filter_allowed_voice_ids(voices)

    @classmethod
    def from_config(cls, config: TTSConfig) -> NghiTtsProvider:
        """Build a provider from a :class:`TTSConfig`.

        Args:
            config: The TTS configuration section.

        Returns:
            A configured :class:`NghiTtsProvider`.

        Raises:
            ConfigError: If NGHI-TTS is disabled or ``nghitts_base_dir`` is unset.
        """
        if not config.nghitts_enabled:
            raise ConfigError("NGHI-TTS is disabled (set tts.nghitts_enabled).")
        if config.nghitts_base_dir is None:
            raise ConfigError(
                "NGHI-TTS base directory is not configured "
                "(set tts.nghitts_base_dir / NEWSFLOW_TTS__NGHITTS_BASE_DIR)."
            )
        return cls(
            base_dir=Path(config.nghitts_base_dir),
            model_dir=(
                Path(config.nghitts_model_dir)
                if config.nghitts_model_dir is not None
                else None
            ),
            enabled=config.nghitts_enabled,
            mode=config.nghitts_mode,
            base_url=config.nghitts_url,
            fallback_edge_tts=config.nghitts_fallback_edge_tts,
            ffmpeg_path=config.ffmpeg,
            ffprobe_path=config.ffprobe,
            piper_path=config.piper,
        )

    def runtime_status(self) -> dict[str, Any]:
        """Return the engine's runtime readiness report.

        Returns:
            A mapping describing Python/Piper availability and model counts.

        Raises:
            TTSProviderError: If the status probe fails.
        """
        try:
            return dict(self._adapter.runtime_status())
        except Exception as exc:
            raise TTSProviderError(f"NGHI-TTS status check failed: {exc}") from exc

    def is_ready(self) -> bool:
        """Return whether a usable Piper runtime and at least one model exist."""
        status = self.runtime_status()
        return bool(status.get("runtime_ok")) and bool(status.get("models_ok"))

    def list_voices(self) -> list[str]:
        """Return the names of available voice models.

        Returns:
            A list of model names (file stems, e.g. ``"deepman3909"``).

        Raises:
            TTSProviderError: If the model listing fails.
        """
        try:
            voices = [str(item["name"]) for item in self._adapter.list_models()]
            return filter_allowed_voice_ids(voices)
        except Exception as exc:
            raise TTSProviderError(f"NGHI-TTS list voices failed: {exc}") from exc

    def list_voice_infos(self) -> list[VoiceInfo]:
        """Return selectable metadata for local Vietnamese voice models."""
        return [
            VoiceInfo(voice_id=voice, name=voice, language="vi")
            for voice in self.list_voices()
        ]

    async def synthesize(self, text: str, voice_id: str) -> bytes:
        """Synthesize text and return raw WAV bytes for ``VoiceService``."""
        if not text.strip():
            raise TTSProviderError("Cannot synthesize empty text.")
        self._require_allowed_voice(voice_id)
        with tempfile.TemporaryDirectory(prefix="newsflow-nghitts-") as tmp:
            output = Path(tmp) / f"{voice_id}.wav"
            wav_path = self.synthesize_text(text, voice_id, output)
            try:
                return wav_path.read_bytes()
            except OSError as exc:
                raise TTSProviderError(
                    f"NGHI-TTS output could not be read: {exc}"
                ) from exc

    def default_voice(self) -> str:
        """Return the engine's recommended default voice model name.

        Raises:
            TTSProviderError: If no default can be determined.
        """
        try:
            default = str(self._adapter.get_default_model())
        except Exception as exc:
            raise TTSProviderError(
                f"NGHI-TTS default voice lookup failed: {exc}"
            ) from exc
        if is_allowed_voice_id(default):
            return default
        voices = self.list_voices()
        if voices:
            return voices[0]
        raise TTSProviderError("NGHI-TTS has no approved voice models configured.")

    def normalize_vietnamese(self, text: str) -> str:
        """Normalize Vietnamese text (numbers/dates/money/percent to words).

        Args:
            text: Raw input text.

        Returns:
            Normalized text. Requires Node.js; on failure the engine raises.

        Raises:
            TTSProviderError: If normalization fails (e.g. Node.js missing).
        """
        try:
            return str(self._adapter.normalize_vietnamese_text(text))
        except Exception as exc:
            raise TTSProviderError(
                f"NGHI-TTS Vietnamese normalization failed: {exc}"
            ) from exc

    def synthesize_text(
        self,
        text: str,
        voice: str,
        output_path: str | Path,
        *,
        speed: float = 1.0,
    ) -> Path:
        """Synthesize ``text`` with ``voice`` to a WAV file at ``output_path``.

        Args:
            text: Text to read aloud.
            voice: Voice model name (e.g. ``"deepman3909"``).
            output_path: Destination WAV path.
            speed: Playback speed multiplier; mapped to Piper length_scale.

        Returns:
            The path to the generated WAV file.

        Raises:
            TTSProviderError: If synthesis fails.
        """
        self._require_allowed_voice(voice)
        try:
            result = self._adapter.synthesize_text(
                text, voice, float(speed), Path(output_path)
            )
        except self._engine_error as exc:
            raise TTSProviderError(f"NGHI-TTS synthesis failed: {exc}") from exc
        except Exception as exc:
            raise TTSProviderError(
                f"Unexpected NGHI-TTS synthesis error: {exc}"
            ) from exc
        return Path(result)

    def synthesize_srt(
        self, srt_path: str | Path, voice: str, output_path: str | Path
    ) -> Path:
        """Synthesize an SRT subtitle file into a single timed WAV track.

        Args:
            srt_path: Path to a ``.srt`` subtitle file.
            voice: Voice model name.
            output_path: Destination WAV path.

        Returns:
            The path to the generated WAV file.

        Raises:
            TTSProviderError: If synthesis fails.
        """
        self._require_allowed_voice(voice)
        try:
            result = self._adapter.synthesize_srt(
                Path(srt_path), voice, Path(output_path)
            )
        except self._engine_error as exc:
            raise TTSProviderError(
                f"NGHI-TTS SRT synthesis failed: {exc}"
            ) from exc
        except Exception as exc:
            raise TTSProviderError(
                f"Unexpected NGHI-TTS SRT synthesis error: {exc}"
            ) from exc
        return Path(result)

    @staticmethod
    def _require_allowed_voice(voice: str) -> None:
        voice_id = str(voice or "").strip()
        if not is_allowed_voice_id(voice_id):
            raise TTSProviderError(
                f"NGHI-TTS voice is not in the approved catalog: {voice_id or 'empty'}"
            )
