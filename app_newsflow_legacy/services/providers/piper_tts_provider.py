"""Offline Piper TTS provider (self-contained, no external project).

File: app/services/providers/piper_tts_provider.py
Purpose: Provide a fully offline, free :class:`TTSProvider` backed by the
    ``piper-tts`` Python package and a local ``.onnx`` voice model. Unlike the
    NGHI-TTS provider (which reuses a separate installed project), this provider
    needs only a model file on disk, so it works out of the box once a voice is
    downloaded. It synthesizes WAV bytes that the ``VoiceService`` normalizes to
    MP3 with FFmpeg.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-06-02
"""

from __future__ import annotations

import io
import wave
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app_newsflow_legacy.core.exceptions import TTSProviderError
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.providers.tts_provider import VoiceInfo
from app_newsflow_legacy.services.voice_catalog import filter_allowed_model_paths, is_allowed_voice_id

logger = get_logger(__name__)

__all__ = [
    "DEFAULT_LENGTH_SCALE",
    "DEFAULT_NOISE_SCALE",
    "DEFAULT_NOISE_W_SCALE",
    "MultiPiperTTSProvider",
    "PiperTTSProvider",
    "VoiceExpression",
]


# Expressive synthesis defaults (Piper/VITS prosody knobs).
#
# Each Vietnamese voice model ships conservative defaults in its ``.onnx.json``
# (``noise_scale=0.667``, ``noise_w=0.8``, ``length_scale=1.0``) which sound
# flat and monotone. Raising the two noise scales injects pitch/intonation and
# cadence variation, which is what makes the narration feel like it has emotion
# instead of a robotic read. Values are clamped to safe ranges before use so a
# misconfiguration cannot produce garbled audio.
DEFAULT_NOISE_SCALE = 0.8  # pitch / intonation variation (main "emotion" lever)
DEFAULT_NOISE_W_SCALE = 0.9  # phoneme-duration variation (natural, less robotic)
DEFAULT_LENGTH_SCALE = 1.0  # overall pace (>1 slower / more deliberate)


@dataclass(frozen=True)
class VoiceExpression:
    """Prosody settings that make a Piper voice sound expressive.

    Attributes:
        noise_scale: Pitch/intonation variability. Higher is more expressive
            (typical range 0.5-1.0; model default is 0.667).
        noise_w_scale: Phoneme-duration variability for natural rhythm
            (typical range 0.6-1.0; model default is 0.8).
        length_scale: Overall pace multiplier; >1.0 is slower/more deliberate.
    """

    noise_scale: float = DEFAULT_NOISE_SCALE
    noise_w_scale: float = DEFAULT_NOISE_W_SCALE
    length_scale: float = DEFAULT_LENGTH_SCALE

    @classmethod
    def expressive(cls) -> VoiceExpression:
        """Return the default expressive preset used across the app."""
        return cls()

    def clamped(self) -> VoiceExpression:
        """Return a copy with each knob clamped to a safe synthesis range."""
        return VoiceExpression(
            noise_scale=_clamp(self.noise_scale, 0.0, 1.5, DEFAULT_NOISE_SCALE),
            noise_w_scale=_clamp(self.noise_w_scale, 0.0, 1.5, DEFAULT_NOISE_W_SCALE),
            length_scale=_clamp(self.length_scale, 0.5, 2.0, DEFAULT_LENGTH_SCALE),
        )


def _clamp(value: object, low: float, high: float, fallback: float) -> float:
    """Return ``value`` as a float clamped to ``[low, high]`` (or ``fallback``)."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    if number != number:  # NaN guard
        return fallback
    return max(low, min(high, number))


class PiperTTSProvider:
    """A ``TTSProvider`` backed by a local Piper ``.onnx`` voice model.

    The model is loaded lazily on first synthesis and cached for the provider's
    lifetime. Synthesis runs synchronously (Piper is CPU-bound); the voice
    service calls it from a worker thread so the UI never blocks. An expressive
    :class:`VoiceExpression` is applied per synthesis so the narration carries
    intonation and cadence instead of a flat, monotone read.
    """

    name = "piper"

    def __init__(
        self,
        *,
        model_path: str | Path,
        voice_name: str | None = None,
        language: str = "vi",
        expression: VoiceExpression | None = None,
    ) -> None:
        """Initialize the provider.

        Args:
            model_path: Path to the Piper ``.onnx`` model file (its
                ``.onnx.json`` config must sit next to it).
            voice_name: Display name reported by :meth:`list_voices`.
            language: Language code the model speaks.
            expression: Prosody settings controlling expressiveness. Defaults to
                the expressive preset so voices do not sound monotone.

        Raises:
            TTSProviderError: If the model file does not exist.
        """
        self._model_path = Path(model_path)
        if not self._model_path.is_file():
            raise TTSProviderError(
                f"Piper voice model not found: {self._model_path}"
            )
        candidate_voice = str(voice_name or self._model_path.stem).strip()
        if not is_allowed_voice_id(candidate_voice):
            raise TTSProviderError(
                f"Piper voice model is not in the approved catalog: {candidate_voice}"
            )
        self._voice_name = candidate_voice
        self._language = language
        self._expression = (expression or VoiceExpression.expressive()).clamped()
        self._voice: Any | None = None

    def _load_voice(self) -> Any:
        """Load and cache the Piper voice model.

        Returns:
            The loaded ``PiperVoice`` instance.

        Raises:
            TTSProviderError: If piper-tts is missing or the model fails to load.
        """
        if self._voice is not None:
            return self._voice
        try:
            from piper import PiperVoice
        except ImportError as exc:  # pragma: no cover - dependency pinned
            raise TTSProviderError("piper-tts is not installed.") from exc
        try:
            self._voice = PiperVoice.load(str(self._model_path))
        except Exception as exc:
            raise TTSProviderError(
                f"Failed to load Piper voice {self._model_path}: {exc}"
            ) from exc
        return self._voice

    def list_voices(self) -> list[VoiceInfo]:
        """Return the single local voice this provider exposes."""
        return [
            VoiceInfo(
                voice_id=self._voice_name,
                name=self._voice_name,
                language=self._language,
            )
        ]

    async def synthesize(self, text: str, voice_id: str) -> bytes:
        """Synthesize ``text`` into WAV audio bytes (offline).

        The model is fixed per provider instance, so a non-empty ``voice_id``
        must match the configured local voice id.

        Args:
            text: The text to synthesize (already TTS-normalized by the caller).
            voice_id: Requested voice id. Must match the configured local voice
                when supplied.

        Returns:
            WAV-encoded audio bytes.

        Raises:
            TTSProviderError: On empty input or any synthesis failure.
        """
        if not text.strip():
            raise TTSProviderError("Cannot synthesize empty text.")
        requested = str(voice_id or "").strip()
        if requested and requested != self._voice_name:
            raise TTSProviderError(
                f"Piper voice '{self._voice_name}' does not support voice "
                f"'{requested}'."
            )
        import asyncio

        return await asyncio.to_thread(self._synthesize_sync, text)

    def _synthesize_sync(self, text: str) -> bytes:
        """Run Piper synthesis to an in-memory WAV (blocking).

        Applies the provider's :class:`VoiceExpression` so the output carries
        natural intonation and cadence rather than a flat, monotone read.

        Args:
            text: The text to synthesize.

        Returns:
            WAV-encoded audio bytes.

        Raises:
            TTSProviderError: On any synthesis failure.
        """
        voice = self._load_voice()
        syn_config = self._build_syn_config()
        buffer = io.BytesIO()
        try:
            with wave.open(buffer, "wb") as wav_file:
                self._synthesize_wav(voice, text, wav_file, syn_config)
        except Exception as exc:
            raise TTSProviderError(f"Piper synthesis failed: {exc}") from exc
        return buffer.getvalue()

    def _build_syn_config(self) -> Any | None:
        """Build a Piper ``SynthesisConfig`` from the expressive settings.

        Returns ``None`` when the installed Piper build predates
        ``SynthesisConfig`` (older API), so synthesis still works without the
        expressiveness knobs rather than failing.
        """
        try:
            from piper.config import SynthesisConfig
        except ImportError:  # pragma: no cover - older piper without the config
            return None
        expression = self._expression
        return SynthesisConfig(
            length_scale=expression.length_scale,
            noise_scale=expression.noise_scale,
            noise_w_scale=expression.noise_w_scale,
        )

    @staticmethod
    def _synthesize_wav(
        voice: Any, text: str, wav_file: wave.Wave_write, syn_config: Any | None
    ) -> None:
        """Call ``synthesize_wav``, passing the config only when supported.

        Older Piper builds (and the test stub) accept just ``(text, wav_file)``,
        so the expressive ``syn_config`` is forwarded only when both it and a
        compatible signature are available.
        """
        if syn_config is not None:
            try:
                voice.synthesize_wav(text, wav_file, syn_config=syn_config)
                return
            except TypeError:
                # Fall back to the minimal signature (e.g. stubbed voices).
                pass
        voice.synthesize_wav(text, wav_file)

class MultiPiperTTSProvider:
    """A Piper provider catalog backed by several local ``.onnx`` models."""

    name = "piper"

    def __init__(
        self,
        *,
        model_paths: Sequence[str | Path],
        language: str = "vi",
        expression: VoiceExpression | None = None,
    ) -> None:
        """Initialize a local voice catalog from model paths.

        Each model's filename stem becomes its selectable ``voice_id``. For
        example, ``chieuthanh.onnx`` is exposed as ``chieuthanh``.

        Args:
            model_paths: Paths to the local ``.onnx`` voice models.
            language: Language code shared by the models.
            expression: Prosody settings applied to every voice so the
                narration is expressive rather than monotone. Defaults to the
                expressive preset.
        """
        self._providers: dict[str, PiperTTSProvider] = {}
        self._language = language
        self._expression = expression or VoiceExpression.expressive()
        allowed_model_paths = filter_allowed_model_paths(
            [Path(path) for path in model_paths]
        )
        for model_path in allowed_model_paths:
            voice_id = model_path.stem.strip()
            if not voice_id or voice_id in self._providers:
                continue
            self._providers[voice_id] = PiperTTSProvider(
                model_path=model_path,
                voice_name=voice_id,
                language=language,
                expression=self._expression,
            )
        if not self._providers:
            raise TTSProviderError("No Piper voice models are configured.")

    def list_voices(self) -> list[VoiceInfo]:
        """Return all local Piper voices in configured order."""
        return [
            VoiceInfo(voice_id=voice_id, name=voice_id, language=self._language)
            for voice_id in self._providers
        ]

    async def synthesize(self, text: str, voice_id: str) -> bytes:
        """Synthesize with the local model matching ``voice_id``."""
        requested = str(voice_id or "").strip()
        if not requested:
            requested = next(iter(self._providers))
        provider = self._providers.get(requested)
        if provider is None:
            raise TTSProviderError(
                f"Piper catalog does not support voice '{requested}'."
            )
        return await provider.synthesize(text, requested)
