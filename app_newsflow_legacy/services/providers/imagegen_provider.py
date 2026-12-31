"""AI image generation provider abstraction (Requirement 10).

File: app/services/providers/imagegen_provider.py
Purpose: Define the ``ImageGenProvider`` protocol used by the visual service and
    a safe ``PromptBuilder`` that constructs image prompts from an article's
    title/category/keywords while excluding violent content and depictions of
    real, identifiable people (Requirement 10.2). A DALL·E/Stability-style HTTP
    implementation targets a 9:16 size.
Author: NewsFlow AI Team — Content Generation stream
Date: 2026-05-31
"""

from __future__ import annotations

import re
from typing import Protocol, runtime_checkable

import httpx

from app_newsflow_legacy.core.exceptions import VisualError
from app_newsflow_legacy.core.logging import get_logger

logger = get_logger(__name__)

__all__ = [
    "DEFAULT_IMAGE_SIZE",
    "ImageGenProvider",
    "PromptBuilder",
    "StabilityImageProvider",
]

# Target vertical size (9:16) for generated images (Requirement 10.3).
DEFAULT_IMAGE_SIZE = "1080x1920"

# Words that must never appear in a generated-image prompt (safety).
_BANNED_TERMS: frozenset[str] = frozenset(
    {
        "blood",
        "gore",
        "corpse",
        "dead body",
        "weapon",
        "gun",
        "knife",
        "explosion",
        "violence",
        "nude",
        "naked",
    }
)

# Phrases appended to steer away from real people and unsafe content.
_SAFETY_SUFFIX = (
    "editorial illustration, no real or identifiable people, no text, "
    "no logos, safe for work, non-violent, symbolic and abstract"
)

_WORD_RE = re.compile(r"[A-Za-zÀ-ỹ0-9]+")


@runtime_checkable
class ImageGenProvider(Protocol):
    """Protocol for AI image generators.

    Implementations generate raw image bytes for a prompt at a requested size.
    Failures must raise :class:`~app.core.exceptions.VisualError`.
    """

    name: str

    async def generate(self, prompt: str, size: str = DEFAULT_IMAGE_SIZE) -> bytes:
        """Generate an image for ``prompt`` at ``size`` (WxH), returning bytes.

        Raises:
            VisualError: On any generation failure.
        """
        ...


class PromptBuilder:
    """Build safe AI image prompts from article metadata (Requirement 10.2)."""

    @staticmethod
    def _sanitize_terms(terms: list[str]) -> list[str]:
        """Drop banned/unsafe terms from a list of candidate words."""
        safe: list[str] = []
        for term in terms:
            lowered = term.lower().strip()
            if not lowered:
                continue
            if any(banned in lowered for banned in _BANNED_TERMS):
                continue
            safe.append(lowered)
        return safe

    def build(
        self,
        *,
        title: str,
        category: str,
        keywords: list[str] | None = None,
        content: str = "",
    ) -> str:
        """Build a safe, descriptive image prompt.

        Args:
            title: The article title.
            category: The article category value.
            keywords: Optional salient keywords.

        Returns:
            A prompt string that excludes violent content and real people and
            ends with explicit safety guidance.
        """
        title_terms = self._sanitize_terms(_WORD_RE.findall(title))
        keyword_terms = self._sanitize_terms(list(keywords or []))
        content_terms = self._sanitize_terms(_WORD_RE.findall(content))
        subject_terms: list[str] = []
        seen: set[str] = set()
        for term in [*title_terms[:8], *content_terms[:10]]:
            key = term.lower()
            if key in seen:
                continue
            seen.add(key)
            subject_terms.append(term)
        subject = " ".join(subject_terms[:14]) or "current news topic"
        extras = ", ".join(dict.fromkeys(keyword_terms[:6]))
        category_clean = self._sanitize_terms([category])
        category_part = f"{category_clean[0]} news" if category_clean else "news"
        parts = [f"A {category_part} themed vertical background about {subject}"]
        if extras:
            parts.append(extras)
        parts.append(_SAFETY_SUFFIX)
        return ", ".join(parts)

    @staticmethod
    def is_safe(prompt: str) -> bool:
        """Return whether a prompt is free of banned terms.

        Args:
            prompt: The prompt to validate.

        Returns:
            True if no banned term appears in the prompt.
        """
        lowered = prompt.lower()
        return not any(banned in lowered for banned in _BANNED_TERMS)


class StabilityImageProvider:
    """HTTP image provider (Stability/DALL·E-style) targeting 9:16.

    The injected :class:`httpx.AsyncClient` keeps the provider unit-testable; in
    production it posts the prompt and returns the generated image bytes.
    """

    name = "stability"

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
        endpoint: str = "https://api.stability.ai/v2beta/stable-image/generate/core",
    ) -> None:
        """Initialize the provider.

        Args:
            api_key: Provider API key.
            client: Optional shared async HTTP client (injected in tests).
            endpoint: Generation endpoint URL.

        Raises:
            VisualError: If no API key is supplied.
        """
        if not api_key:
            raise VisualError("Image generation API key is required.")
        self._api_key = api_key
        self._client = client
        self._endpoint = endpoint

    async def generate(self, prompt: str, size: str = DEFAULT_IMAGE_SIZE) -> bytes:
        """Generate an image, returning raw bytes.

        Args:
            prompt: The (already safe) prompt.
            size: Target ``WxH`` size string.

        Returns:
            The generated image bytes.

        Raises:
            VisualError: If the prompt is unsafe or the request fails.
        """
        if not PromptBuilder.is_safe(prompt):
            raise VisualError("Refusing to generate image from unsafe prompt.")
        client = self._client or httpx.AsyncClient()
        own_client = self._client is None
        try:
            response = await client.post(
                self._endpoint,
                headers={"authorization": f"Bearer {self._api_key}", "accept": "image/*"},
                json={"prompt": prompt, "size": size, "aspect_ratio": "9:16"},
            )
            response.raise_for_status()
            return response.content
        except httpx.HTTPError as exc:
            raise VisualError(f"Image generation failed: {exc}") from exc
        finally:
            if own_client:
                await client.aclose()
