"""Text-to-speech provider abstraction (Requirement 9.1).

File: app/services/providers/tts_provider.py
Purpose: Define the ``TTSProvider`` protocol used by the voice service plus a
    ``TTSRegistry`` that resolves providers in a configurable priority order
    (e.g. ElevenLabs, Vbee, FPT AI) and falls through to the next provider on
    failure. Concrete cloud implementations call their HTTP APIs; all of them
    are mockable via the protocol in tests.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-05-31
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import httpx

from app_newsflow_legacy.core.exceptions import TTSProviderError
from app_newsflow_legacy.core.logging import get_logger

logger = get_logger(__name__)

__all__ = [
    "ElevenLabsProvider",
    "FptProvider",
    "TTSProvider",
    "TTSRegistry",
    "VbeeProvider",
    "VoiceInfo",
]


@dataclass(frozen=True)
class VoiceInfo:
    """Metadata describing a selectable synthesized voice.

    Attributes:
        voice_id: Provider-specific voice identifier.
        name: Human-readable voice name.
        language: Primary language code the voice speaks.
    """

    voice_id: str
    name: str
    language: str = "en"


@runtime_checkable
class TTSProvider(Protocol):
    """Protocol for text-to-speech providers.

    Implementations synthesize narration audio bytes (MP3) for given text and
    voice id, and expose the voices they support. Failures must raise
    :class:`~app.core.exceptions.TTSProviderError`.
    """

    name: str

    async def synthesize(self, text: str, voice_id: str) -> bytes:
        """Synthesize ``text`` with ``voice_id`` into MP3 audio bytes.

        Raises:
            TTSProviderError: On any synthesis failure.
        """
        ...

    def list_voices(self) -> list[VoiceInfo]:
        """Return the voices this provider supports."""
        ...


class _HttpTTSProvider:
    """Shared base for HTTP-backed TTS providers.

    Concrete subclasses set their endpoint, headers, and request body builder.
    The injected :class:`httpx.AsyncClient` keeps the provider unit-testable with
    a mock transport.
    """

    name: str = "http"

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
        voices: list[VoiceInfo] | None = None,
    ) -> None:
        """Initialize the provider.

        Args:
            api_key: Provider API key.
            client: Optional shared async HTTP client (injected in tests).
            voices: Optional override of the provider's voice catalog.

        Raises:
            TTSProviderError: If no API key is supplied.
        """
        if not api_key:
            raise TTSProviderError(f"{self.name} API key is required.")
        self._api_key = api_key
        self._client = client
        self._voices = voices or []

    def list_voices(self) -> list[VoiceInfo]:
        """Return the configured voice catalog."""
        return list(self._voices)

    def _endpoint(self, voice_id: str) -> str:  # pragma: no cover - overridden
        """Return the synthesis endpoint URL for a voice."""
        raise NotImplementedError

    def _headers(self, voice_id: str) -> dict[str, str]:  # pragma: no cover - overridden
        """Return request headers including authentication."""
        raise NotImplementedError

    def _body(self, text: str, voice_id: str) -> dict[str, object]:  # pragma: no cover
        """Return the JSON request body for synthesis."""
        raise NotImplementedError

    async def synthesize(self, text: str, voice_id: str) -> bytes:
        """POST to the provider endpoint and return raw audio bytes.

        Args:
            text: Text to synthesize.
            voice_id: Provider voice identifier.

        Returns:
            The synthesized MP3 audio bytes.

        Raises:
            TTSProviderError: On any HTTP or transport failure.
        """
        if not text.strip():
            raise TTSProviderError("Cannot synthesize empty text.")
        client = self._client or httpx.AsyncClient()
        own_client = self._client is None
        try:
            response = await client.post(
                self._endpoint(voice_id),
                headers=self._headers(voice_id),
                json=self._body(text, voice_id),
            )
            response.raise_for_status()
            return response.content
        except httpx.HTTPError as exc:
            raise TTSProviderError(f"{self.name} synthesis failed: {exc}") from exc
        finally:
            if own_client:
                await client.aclose()


class ElevenLabsProvider(_HttpTTSProvider):
    """ElevenLabs TTS provider."""

    name = "elevenlabs"

    def _endpoint(self, voice_id: str) -> str:
        """Return the ElevenLabs text-to-speech endpoint for a voice."""
        return f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"

    def _headers(self, voice_id: str) -> dict[str, str]:
        """Return ElevenLabs auth and accept headers."""
        return {"xi-api-key": self._api_key, "accept": "audio/mpeg"}

    def _body(self, text: str, voice_id: str) -> dict[str, object]:
        """Return the ElevenLabs synthesis request body."""
        return {"text": text, "model_id": "eleven_multilingual_v2"}


class VbeeProvider(_HttpTTSProvider):
    """Vbee (Vietnamese) TTS provider."""

    name = "vbee"

    def _endpoint(self, voice_id: str) -> str:
        """Return the Vbee synthesis endpoint."""
        return "https://vbee.vn/api/v1/tts"

    def _headers(self, voice_id: str) -> dict[str, str]:
        """Return Vbee bearer-auth headers."""
        return {"Authorization": f"Bearer {self._api_key}"}

    def _body(self, text: str, voice_id: str) -> dict[str, object]:
        """Return the Vbee synthesis request body."""
        return {"input_text": text, "voice_code": voice_id, "audio_type": "mp3"}


class FptProvider(_HttpTTSProvider):
    """FPT.AI (Vietnamese) TTS provider."""

    name = "fpt"

    def _endpoint(self, voice_id: str) -> str:
        """Return the FPT.AI synthesis endpoint."""
        return "https://api.fpt.ai/hmi/tts/v5"

    def _headers(self, voice_id: str) -> dict[str, str]:
        """Return FPT.AI api-key and voice headers."""
        return {"api-key": self._api_key, "voice": voice_id}

    def _body(self, text: str, voice_id: str) -> dict[str, object]:
        """Return the FPT.AI synthesis request body (text in body)."""
        return {"text": text}


class TTSRegistry:
    """Resolve TTS providers in priority order with fallback (Requirement 9.1)."""

    def __init__(self) -> None:
        """Initialize an empty registry."""
        self._providers: dict[str, TTSProvider] = {}
        self._order: list[str] = []

    def register(self, provider: TTSProvider) -> None:
        """Register a provider, appending it to the fallback order.

        Args:
            provider: The provider to register (keyed by its ``name``).
        """
        self._providers[provider.name] = provider
        if provider.name not in self._order:
            self._order.append(provider.name)

    def set_priority(self, order: list[str]) -> None:
        """Set the provider fallback order by name.

        Unknown names are ignored; registered providers omitted from ``order``
        are appended afterward so they remain reachable.

        Args:
            order: Provider names in desired priority order.
        """
        known = [name for name in order if name in self._providers]
        rest = [name for name in self._order if name not in known]
        self._order = known + rest

    @property
    def order(self) -> list[str]:
        """Return provider names in current priority order."""
        return list(self._order)

    def list_voices(self) -> list[VoiceInfo]:
        """Return the unique voices exposed by registered providers."""
        voices: list[VoiceInfo] = []
        seen: set[str] = set()
        for name in self._order:
            try:
                provider_voices = self._providers[name].list_voices()
            except Exception as exc:  # pragma: no cover - defensive catalog lookup
                logger.warning("TTS provider %s voice catalog unavailable: %s", name, exc)
                continue
            for voice in provider_voices:
                voice_id = str(voice.voice_id).strip()
                if not voice_id or voice_id in seen:
                    continue
                voices.append(voice)
                seen.add(voice_id)
        return voices

    def supports_voice(self, voice_id: str, *, provider_name: str | None = None) -> bool:
        """Return whether the current registry can synthesize ``voice_id``.

        When ``provider_name`` is supplied, support is checked against that
        specific registered provider. This lets callers reject stale cached
        audio from a provider that is no longer active for the selected voice.
        """
        requested = str(voice_id or "").strip()
        if provider_name:
            provider = self._providers.get(provider_name)
            if provider is None:
                return False
            try:
                return self._supports_voice(provider, requested)
            except Exception as exc:  # pragma: no cover - defensive catalog lookup
                logger.warning(
                    "TTS provider %s voice support check failed: %s",
                    provider_name,
                    exc,
                )
                return False

        if not requested:
            return bool(self._order)
        for name in self._order:
            try:
                if self._supports_voice(self._providers[name], requested):
                    return True
            except Exception as exc:  # pragma: no cover - defensive catalog lookup
                logger.warning(
                    "TTS provider %s voice support check failed: %s", name, exc
                )
        return False

    @staticmethod
    def _supports_voice(provider: TTSProvider, voice_id: str) -> bool:
        """Return whether a provider explicitly supports ``voice_id``.

        An empty catalog means the provider accepts dynamic ids, so it remains
        eligible. Explicit catalogs, such as the single local Piper model, must
        match the requested voice exactly.
        """
        requested = voice_id.strip()
        if not requested:
            return True
        voices = provider.list_voices()
        if not voices:
            return True
        return any(str(voice.voice_id).strip() == requested for voice in voices)

    async def synthesize(self, text: str, voice_id: str) -> tuple[str, bytes]:
        """Synthesize using the first provider that succeeds.

        Args:
            text: Text to synthesize.
            voice_id: Voice identifier passed to each provider.

        Returns:
            A tuple of ``(provider_name, audio_bytes)`` from the first success.

        Raises:
            TTSProviderError: If no providers are registered or all of them fail.
        """
        if not self._order:
            raise TTSProviderError("No TTS providers are registered.")
        last_exc: TTSProviderError | None = None
        requested_voice_id = str(voice_id or "").strip()
        skipped_unsupported: list[str] = []
        for name in self._order:
            provider = self._providers[name]
            if requested_voice_id and not self._supports_voice(provider, requested_voice_id):
                logger.info(
                    "Skipping TTS provider %s: voice %s is not in its catalog.",
                    name,
                    requested_voice_id,
                )
                skipped_unsupported.append(name)
                continue
            try:
                audio = await provider.synthesize(text, voice_id)
                return name, audio
            except TTSProviderError as exc:
                logger.warning("TTS provider %s failed: %s", name, exc)
                last_exc = exc
        if last_exc is None and skipped_unsupported:
            available = ", ".join(voice.voice_id for voice in self.list_voices()) or "none"
            raise TTSProviderError(
                f"No TTS provider supports voice '{requested_voice_id}'. "
                f"Available voices: {available}."
            )
        assert last_exc is not None
        raise last_exc
