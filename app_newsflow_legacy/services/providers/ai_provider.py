"""AI provider abstraction (shared contract).

File: app/services/providers/ai_provider.py
Purpose: Define the ``AIProvider`` protocol used by both the ingestion stream
    (viral scoring) and the content-generation stream (script generation), plus
    an OpenAI-backed implementation and a ``ProviderRegistry`` for resolving and
    falling back between configured providers.

    The protocol mirrors the "Provider abstractions" section of the design
    document exactly::

        class AIProvider(Protocol):
            async def complete_json(self, system: str, user: str,
                                    schema: type[T]) -> T: ...

    ``schema`` is a Pydantic model type; ``complete_json`` returns a validated
    instance of that model parsed from the provider's JSON response.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import mimetypes
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ValidationError

from app_newsflow_legacy.core.constants import (
    DEFAULT_AI_9ROUTER_BASE_URL,
    DEFAULT_AI_9ROUTER_MODEL,
    DEFAULT_AI_ROUTER_BASE_URL,
    DEFAULT_AI_ROUTER_MODEL,
)
from app_newsflow_legacy.core.exceptions import AIProviderError
from app_newsflow_legacy.core.logging import get_logger, redact_sensitive_text

_LOG = get_logger(__name__)

# Schema type variable: every AI completion is validated into a Pydantic model.
SchemaT = TypeVar("SchemaT", bound=BaseModel)

# Retry configuration for transient API errors (503, 429, rate limits).
_MAX_RETRIES = 15
_RETRY_BASE_DELAY = 3.0  # seconds; reduced for faster feedback

# Connection drops (vs. server-side rate limits) almost always recover on the
# next attempt -- local OpenAI-compatible routers routinely drop a socket under
# concurrent batch load. Give those a larger budget with a short, fixed delay so
# a single transient drop does not fail the whole article, while rate-limit /
# "reset after" errors keep the conservative single retry (a long cooldown is
# better surfaced than waited out repeatedly).
_CONNECTION_MAX_RETRIES = 4
_CONNECTION_RETRY_DELAY = 2.0  # seconds

# Substrings identifying a dropped/timed-out connection (a subset of the
# retryable patterns below) that warrants the larger connection retry budget.
_CONNECTION_PATTERNS: tuple[str, ...] = (
    "connection error",
    "connection reset",
    "connection aborted",
    "connection refused",
    "connection closed",
    "remote end closed",
    "timed out",
    "timeout",
)

# Cloud APIs usually fail fast enough at 60s, but local OpenAI-compatible
# backends can spend longer loading a model before the first token is returned.
_DEFAULT_REQUEST_TIMEOUT_SECONDS = 60.0
_LOCAL_AI_REQUEST_TIMEOUT_SECONDS = 300.0

# Substrings in error messages that indicate a retryable transient failure.
_RETRYABLE_PATTERNS: tuple[str, ...] = (
    "503",
    "429",
    "403",
    "overloaded",
    "unavailable",
    "rate limit",
    "high demand",
    "capacity",
    "temporarily",
    "try again",
    "reset after",
    "connection error",
    "connection reset",
    "connection aborted",
    "connection refused",
    "connection closed",
    "remote end closed",
    "timed out",
    "timeout",
    "did not match schema",
    "type=missing",
    "field required",
)

# Substrings indicating a *permanent* failure that retrying can never fix (e.g.
# the selected model isn't available for this account/provider). These take
# precedence over the retryable patterns so we fail fast instead of waiting out
# a bogus "reset after Ns" cooldown the router appends to every error.
_NON_RETRYABLE_PATTERNS: tuple[str, ...] = (
    "model_not_supported",
    "model not supported",
    "model_not_found",
    "model not found",
    "does not exist",
    "invalid_request_error",
    "unsupported",
    "not authorized",
    "unauthorized",
    "401",
    "invalid api key",
    "authentication",
)


def _parse_reset_delay(message: str) -> float | None:
    """Extract a "reset after Xm/Xs" delay (seconds) from an error message.

    9Router signals a per-account quota cooldown via messages like
    ``HTTP 403 (reset after 2m)``. When present, we wait that long (capped)
    instead of the default fixed delay so the next attempt lands after reset.

    Args:
        message: The error message to inspect.

    Returns:
        The delay in seconds, or None when no reset hint is found.
    """
    import re

    match = re.search(r"reset after\s+(\d+)\s*([ms])", message.lower())
    if not match:
        return None
    value = int(match.group(1))
    unit = match.group(2)
    seconds = value * 60 if unit == "m" else value
    # Cap the wait so we never block indefinitely on a long cooldown.
    return float(min(seconds, 150))


def _is_retryable(exc: Exception) -> bool:
    """Return True if the exception looks like a transient server error.

    Checks the exception message (and any chained cause) for patterns that
    indicate the request can be retried after a short delay.

    Args:
        exc: The exception to inspect.

    Returns:
        True if the error is likely transient and worth retrying.
    """
    msg = str(exc).lower()
    cause_msg = str(exc.__cause__).lower() if exc.__cause__ else ""
    combined = msg + " " + cause_msg
    # Permanent failures (e.g. model_not_supported) must never be retried, even
    # when the router decorates them with a "reset after Ns" hint.
    if any(pattern in combined for pattern in _NON_RETRYABLE_PATTERNS):
        return False
    return any(pattern in combined for pattern in _RETRYABLE_PATTERNS)

def _is_connection_error(exc: Exception) -> bool:
    """Return True when the failure is a dropped/timed-out connection.

    Connection drops differ from server-side rate limits: they almost always
    succeed on a quick retry, so callers grant them a larger retry budget.

    Args:
        exc: The exception to inspect.

    Returns:
        True if the error message looks like a transient connection drop.
    """
    msg = str(exc).lower()
    cause_msg = str(exc.__cause__).lower() if exc.__cause__ else ""
    combined = msg + " " + cause_msg
    if any(pattern in combined for pattern in _NON_RETRYABLE_PATTERNS):
        return False
    return any(pattern in combined for pattern in _CONNECTION_PATTERNS)


async def _retry_on_transient(
    coro_factory: Callable[[], Any],
    *,
    provider_name: str,
    max_retries: int = _MAX_RETRIES,
    base_delay: float = _RETRY_BASE_DELAY,
) -> Any:
    """Execute a coroutine factory with retry on transient failures.

    Args:
        coro_factory: Zero-arg callable that returns an awaitable.
        provider_name: Provider name for logging.
        max_retries: Maximum retry attempts for general transient errors
            (rate limits, 5xx). Connection drops use a larger built-in budget
            (:data:`_CONNECTION_MAX_RETRIES`) since they recover quickly.
        base_delay: Delay in seconds before retrying a general transient error
            (overridden by an explicit "reset after" cooldown when present).

    Returns:
        The result of the awaitable on success.

    Raises:
        AIProviderError: If all retries are exhausted.
    """
    attempt = 0
    while True:
        try:
            return await coro_factory()
        except Exception as exc:
            # Connection drops recover on a quick retry, so they get a larger
            # budget with a short fixed delay; other transient errors keep the
            # caller-supplied (conservative) budget and backoff.
            if _is_connection_error(exc):
                attempt_limit = max(max_retries, _CONNECTION_MAX_RETRIES)
                retry_delay: float = _CONNECTION_RETRY_DELAY
            elif _is_retryable(exc):
                attempt_limit = max_retries
                # Prefer an explicit "reset after Xm" cooldown when present.
                reset_delay = _parse_reset_delay(str(exc))
                retry_delay = reset_delay if reset_delay is not None else base_delay
            else:
                raise
            if attempt >= attempt_limit:
                raise
            _LOG.warning(
                "%s: transient error (attempt %d/%d), retrying in %.0fs: %s",
                provider_name,
                attempt + 1,
                attempt_limit + 1,
                retry_delay,
                redact_sensitive_text(exc),
            )
            await asyncio.sleep(retry_delay)
            attempt += 1


@runtime_checkable
class AIConfigLike(Protocol):
    """Structural shape of the AI configuration consumed by ``build_ai_registry``.

    Satisfied by :class:`app.core.config.AIConfig`. Declared here so the provider
    module stays decoupled from the config module (no import cycle) while keeping
    the registry builder fully typed.
    """

    provider: str
    priority: list[str]
    openai_api_key: str | None
    openai_model: str
    gemini_api_key: str | None
    gemini_model: str
    claude_api_key: str | None
    claude_model: str
    openrouter_api_key: str | None
    openrouter_model: str
    openrouter_base_url: str
    ollama_enabled: bool
    ollama_base_url: str
    ollama_model: str
    ai_9router_api_key: str | None
    ai_9router_base_url: str
    ai_9router_model: str
    ai_router_api_key: str | None
    ai_router_base_url: str
    ai_router_model: str


@runtime_checkable
class AIProvider(Protocol):
    """Protocol for AI providers returning structured JSON completions.

    Implementations call an underlying LLM with a system and user prompt and
    must return an instance of ``schema`` parsed and validated from the model's
    JSON output. Failures (network, malformed JSON, schema validation) must be
    raised as :class:`~app.core.exceptions.AIProviderError`.
    """

    async def complete_json(
        self, system: str, user: str, schema: type[SchemaT]
    ) -> SchemaT:
        """Return a schema-validated JSON completion.

        Args:
            system: System prompt establishing role/instructions.
            user: User prompt containing the task input.
            schema: Pydantic model type the response must conform to.

        Returns:
            A validated instance of ``schema``.

        Raises:
            AIProviderError: On transport failure, invalid JSON, or validation
                failure.
        """
        ...

def _normalize_script_response(data: dict) -> dict:
    """Attempt to normalize a Gemini response that has content but wrong keys.

    Common failure mode: Gemini returns a flat dict with 'title' and other text
    but missing 'hook', 'body', 'ending'. This tries to salvage the response.
    """
    required = {"hook", "body", "ending", "title"}
    if required.issubset(data.keys()):
        return data  # Already valid

    # If Gemini returned text content under wrong/missing keys, try to remap
    # Look for any string values that could serve as content
    text_values = [v for v in data.values() if isinstance(v, str) and len(v) > 10]
    if len(text_values) >= 3:
        # Assume longest is body, first short one is hook, last is ending
        sorted_by_len = sorted(text_values, key=len)
        if "hook" not in data:
            data["hook"] = sorted_by_len[0]
        if "body" not in data:
            data["body"] = sorted_by_len[-1]
        if "ending" not in data:
            data["ending"] = sorted_by_len[1] if len(sorted_by_len) > 2 else sorted_by_len[0]
    return data



def parse_into_schema(raw: str, schema: type[SchemaT]) -> SchemaT:
    """Parse a raw JSON string into a validated Pydantic model with robust fallback."""
    import json
    
    text = raw.strip()
    # Robust extraction: find first { or [ and last } or ]
    start_brace = text.find('{')
    start_bracket = text.find('[')
    start = -1
    if start_brace >= 0 and start_bracket >= 0: start = min(start_brace, start_bracket)
    elif start_brace >= 0: start = start_brace
    elif start_bracket >= 0: start = start_bracket
    
    if start >= 0:
        end_brace = text.rfind('}')
        end_bracket = text.rfind(']')
        end = max(end_brace, end_bracket)
        if end >= start:
            text = text[start:end+1]

    try:
        data = json.loads(text)
        
        # Cleanup common Gemini Flash Lite hallucinations
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, list) and all(isinstance(i, str) for i in v):
                    if k in ["hook", "body", "ending", "title", "caption", "narration"]:
                        data[k] = " ".join(v)
                if isinstance(v, str) and v.strip() == "":
                    if k in ["hook", "body", "ending", "title", "caption", "narration"]:
                        data[k] = "."
        
        return schema.model_validate(data)
    except Exception as exc:
        raise AIProviderError(f"AI response was not valid JSON or schema mismatch: {exc}") from exc

def _strip_model_preamble(text: str) -> str:
    """Remove local-model thinking/preamble text before the JSON payload."""
    cleaned = re.sub(r"(?is)^\s*(?:<think>.*?</think>\s*)+", "", text).strip()
    fence_start = cleaned.find("```")
    json_starts = [idx for idx in (cleaned.find("{"), cleaned.find("[")) if idx >= 0]
    if fence_start >= 0 and (not json_starts or fence_start < min(json_starts)):
        return cleaned[fence_start:].strip()
    if cleaned.startswith("{") or cleaned.startswith("["):
        return cleaned
    if not json_starts:
        return cleaned
    return cleaned[min(json_starts) :].strip()


def _repair_json(text: str) -> object | None:
    """Attempt to repair and parse malformed JSON from an LLM response.

    Uses the ``json_repair`` library to fix common defects (unescaped quotes,
    trailing commas, missing brackets, truncated output). Returns the parsed
    object, or None when repair is unavailable or produces nothing usable.

    Args:
        text: The raw (possibly malformed) JSON text.

    Returns:
        The parsed object on success, otherwise None.
    """
    try:
        from json_repair import repair_json

        repaired = repair_json(text, return_objects=True)
        # repair_json returns "" for unrecoverable input; treat as failure.
        if repaired == "" or repaired is None:
            return None
        return repaired
    except Exception:  # pragma: no cover - defensive: any repair failure
        return None


def _image_content_parts(user: str, image_paths: list[str]) -> list[dict[str, object]]:
    """Build OpenAI chat content parts from prompt text and local image files."""
    parts: list[dict[str, object]] = [{"type": "text", "text": user}]
    for raw_path in image_paths:
        path = Path(raw_path)
        try:
            image_bytes = path.read_bytes()
        except OSError as exc:
            raise AIProviderError(f"Could not read image for AI request: {path}") from exc
        mime_type = mimetypes.guess_type(path.name)[0]
        if not mime_type or not mime_type.startswith("image/"):
            mime_type = "image/jpeg"
        encoded = base64.b64encode(image_bytes).decode("ascii")
        parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime_type};base64,{encoded}"},
            }
        )
    return parts

class OpenAIProvider:
    """OpenAI-backed :class:`AIProvider` using JSON-mode chat completions.

    The OpenAI client is injected (or lazily constructed) so the provider can be
    unit-tested with a fake client and so the heavy SDK import stays optional at
    runtime.
    """

    name = "openai"

    def __init__(
        self,
        api_key: str,
        *,
        model: str = "gpt-4o-mini",
        client: object | None = None,
        temperature: float = 0.4,
        request_timeout: float = _DEFAULT_REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        """Initialize the provider.

        Args:
            api_key: OpenAI API key.
            model: Chat model name.
            client: Optional pre-built async client (e.g. ``AsyncOpenAI`` or a
                test double). When omitted it is created lazily on first use.
            temperature: Sampling temperature for completions.
            request_timeout: SDK request timeout in seconds.

        Raises:
            AIProviderError: If no API key is provided.
        """
        if not api_key:
            raise AIProviderError("OpenAI API key is required.")
        self._api_key = api_key
        self._model = model
        self._client = client
        self._owns_client = client is None
        self._temperature = temperature
        self._request_timeout = request_timeout
        self._active_client_uses = 0

    def _create_client(self) -> object:
        """Create a fresh async OpenAI client for the current event loop.

        Returns:
            An object exposing ``chat.completions.create`` (awaitable).

        Raises:
            AIProviderError: If the OpenAI SDK is not installed.
        """
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:  # pragma: no cover - SDK always installed
            raise AIProviderError("openai package is not installed.") from exc
        return AsyncOpenAI(api_key=self._api_key, timeout=self._request_timeout)

    def _get_client(self) -> object:
        """Return the shared injected/test client, constructing when requested.

        Normal runtime requests use :meth:`_acquire_request_client` so each
        worker thread gets a client bound to its own event loop. This method is
        retained for injected clients and tests that intentionally install a
        shared owned client on the provider instance.
        """
        if self._client is None:
            self._client = self._create_client()
            self._owns_client = True
        return self._client

    def _acquire_request_client(self) -> tuple[object, bool]:
        """Return a client plus whether it is shared on this provider.

        Async SDK clients are event-loop-bound. In batch video generation the
        same provider instance is used from multiple worker threads, so an
        owned runtime client must be local to the current request. Injected
        clients and tests that explicitly set ``_client`` keep the old shared
        lifecycle.
        """
        if self._client is not None:
            self._begin_client_use()
            return self._client, True
        return self._create_client(), False

    async def _release_request_client(self, client: object, shared: bool) -> None:
        """Close or release a client acquired for one provider request."""
        if shared:
            await self._end_client_use()
            return
        await self._close_client(client)

    def _begin_client_use(self) -> None:
        """Mark one active completion using the shared SDK client."""
        self._active_client_uses += 1

    async def _end_client_use(self) -> None:
        """Close the owned SDK client after the last active completion exits."""
        self._active_client_uses = max(0, self._active_client_uses - 1)
        if self._active_client_uses == 0:
            await self._close_owned_client()

    async def _close_owned_client(self) -> None:
        """Close a shared owned async SDK client before its event loop exits."""
        if self._client is None or not self._owns_client:
            return
        client = self._client
        self._client = None
        await self._close_client(client)

    async def _close_client(self, client: object) -> None:
        """Best-effort close for OpenAI-compatible async SDK clients."""
        try:
            close = getattr(client, "aclose", None)
            if close is None:
                close = getattr(client, "close", None)
            if close is not None:
                result = close()
                if inspect.isawaitable(result):
                    await result
        except Exception as exc:  # pragma: no cover - best-effort cleanup
            _LOG.warning(
                "%s: failed to close AI client: %s",
                self.name,
                redact_sensitive_text(exc),
            )

    async def complete_json(
        self, system: str, user: str, schema: type[SchemaT]
    ) -> SchemaT:
        """Call OpenAI in JSON mode and validate the result against ``schema``.

        Args:
            system: System prompt.
            user: User prompt.
            schema: Pydantic model type for the expected response.

        Returns:
            A validated instance of ``schema``.

        Raises:
            AIProviderError: On transport failure, empty/invalid JSON, or schema
                validation failure.
        """
        client, shared_client = self._acquire_request_client()

        async def _do_request() -> SchemaT:
            try:
                create = client.chat.completions.create  # type: ignore[attr-defined]
                response = await create(
                    model=self._model,
                    temperature=self._temperature,
                    response_format={"type": "json_object"},
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                )
            except AIProviderError:
                raise
            except Exception as exc:
                raise AIProviderError(
                    f"OpenAI request failed: {redact_sensitive_text(exc)}"
                ) from exc

            content = _extract_content(response)
            if not content:
                raise AIProviderError("OpenAI returned an empty completion.")
            return parse_into_schema(content, schema)

        try:
            return await _retry_on_transient(_do_request, provider_name=self.name)
        finally:
            await self._release_request_client(client, shared_client)


    async def complete_json_with_images(
        self,
        system: str,
        user: str,
        image_paths: list[str],
        schema: type[SchemaT],
    ) -> SchemaT:
        """Call OpenAI with text plus local images and validate JSON output."""
        content_parts = _image_content_parts(user, image_paths)

        client, shared_client = self._acquire_request_client()

        async def _do_request() -> SchemaT:
            try:
                create = client.chat.completions.create  # type: ignore[attr-defined]
                response = await create(
                    model=self._model,
                    temperature=self._temperature,
                    response_format={"type": "json_object"},
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": content_parts},
                    ],
                )
            except AIProviderError:
                raise
            except Exception as exc:
                raise AIProviderError(
                    f"OpenAI request failed: {redact_sensitive_text(exc)}"
                ) from exc

            content = _extract_content(response)
            if not content:
                raise AIProviderError("OpenAI returned an empty completion.")
            return parse_into_schema(content, schema)

        try:
            return await _retry_on_transient(_do_request, provider_name=self.name)
        finally:
            await self._release_request_client(client, shared_client)

def _extract_content(response: object) -> str | None:
    """Extract ``choices[0].message.content`` from an OpenAI-style response.

    Args:
        response: The response object returned by the client.

    Returns:
        The message content string, or None if it cannot be located.
    """
    choices = getattr(response, "choices", None)
    if not choices:
        return None
    message = getattr(choices[0], "message", None)
    if message is None:
        return None
    content = getattr(message, "content", None)
    return content if isinstance(content, str) else None


def _extract_responses_output_text(data: object) -> str | None:
    """Extract text from an OpenAI Responses-style JSON payload."""
    if not isinstance(data, dict):
        return None
    output_text = data.get("output_text")
    if isinstance(output_text, str) and output_text.strip():
        return output_text

    output = data.get("output")
    if not isinstance(output, list):
        return None
    parts: list[str] = []
    for item in output:
        if not isinstance(item, dict):
            continue
        content = item.get("content")
        if isinstance(content, str) and content.strip():
            parts.append(content)
        elif isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text)
    return "\n".join(parts) if parts else None

class ProviderRegistry:
    """Resolves an :class:`AIProvider` and applies an ordered fallback chain.

    Providers are registered under a name. ``resolve`` returns the primary (or a
    named) provider; ``complete_json`` tries each provider in priority order,
    falling through to the next on :class:`AIProviderError` and raising only if
    all configured providers fail.
    """

    def __init__(self) -> None:
        """Initialize an empty registry."""
        self._providers: dict[str, AIProvider] = {}
        self._order: list[str] = []

    def register(self, name: str, provider: AIProvider, *, primary: bool = False) -> None:
        """Register a provider under a name.

        Args:
            name: Unique provider key (e.g. ``"openai"``).
            provider: The provider instance.
            primary: If True, place this provider at the front of the fallback
                order.
        """
        self._providers[name] = provider
        if name in self._order:
            self._order.remove(name)
        if primary:
            self._order.insert(0, name)
        else:
            self._order.append(name)

    @property
    def names(self) -> list[str]:
        """Return registered provider names in fallback order."""
        return list(self._order)

    def resolve(self, name: str | None = None) -> AIProvider:
        """Return a provider by name, or the primary provider if name is None.

        Args:
            name: Optional provider name. When omitted, the first provider in
                the fallback order is returned.

        Returns:
            The resolved :class:`AIProvider`.

        Raises:
            AIProviderError: If the registry is empty or the name is unknown.
        """
        if name is not None:
            try:
                return self._providers[name]
            except KeyError as exc:
                raise AIProviderError(f"Unknown AI provider: {name!r}") from exc
        if not self._order:
            raise AIProviderError("No AI providers are registered.")
        return self._providers[self._order[0]]

    async def complete_json(
        self, system: str, user: str, schema: type[SchemaT]
    ) -> SchemaT:
        """Try each provider in order until one returns a valid result.

        Args:
            system: System prompt.
            user: User prompt.
            schema: Expected Pydantic model type.

        Returns:
            A validated instance of ``schema`` from the first provider to
            succeed.

        Raises:
            AIProviderError: If no providers are registered or all of them fail.
        """
        if not self._order:
            raise AIProviderError("No AI providers are registered.")
        last_exc: AIProviderError | None = None
        for name in self._order:
            try:
                return await self._providers[name].complete_json(system, user, schema)
            except AIProviderError as exc:
                _LOG.warning(
                    "AI provider %s failed: %s",
                    name,
                    redact_sensitive_text(exc),
                )
                last_exc = exc
        assert last_exc is not None
        raise last_exc


def build_default_registry(
    *,
    api_key: str | None,
    model: str = "gpt-4o-mini",
    client_factory: Callable[[], object] | None = None,
) -> ProviderRegistry:
    """Build a registry with the OpenAI provider registered as primary.

    Args:
        api_key: OpenAI API key; if falsy, the registry is returned empty so the
            caller can fall back to rule-based logic.
        model: OpenAI model name.
        client_factory: Optional factory producing a pre-built client (tests).

    Returns:
        A :class:`ProviderRegistry`, possibly empty when no key is configured.
    """
    registry = ProviderRegistry()
    if api_key:
        client = client_factory() if client_factory is not None else None
        registry.register(
            "openai",
            OpenAIProvider(api_key, model=model, client=client),
            primary=True,
        )
    return registry


def _extract_text_attr(response: object) -> str | None:
    """Extract a top-level ``.text`` string from a response object.

    Used by SDKs (e.g. Google Gemini) that expose the completion as a single
    ``text`` attribute.

    Args:
        response: The response object returned by the client.

    Returns:
        The text content, or None if it is missing or not a string.
    """
    text = getattr(response, "text", None)
    return text if isinstance(text, str) else None


def _extract_block_text(response: object) -> str | None:
    """Extract ``content[0].text`` from an Anthropic-style response.

    Args:
        response: The response object returned by the client.

    Returns:
        The first content block's text, or None if it cannot be located.
    """
    content = getattr(response, "content", None)
    if not content:
        return None
    first = content[0]
    text = getattr(first, "text", None)
    return text if isinstance(text, str) else None


class GeminiProvider:
    """Google Gemini-backed :class:`AIProvider` using JSON response mode.

    The ``google-genai`` client is injected (or lazily constructed) so the
    provider is unit-testable with a fake client and the SDK import stays
    optional at runtime. The fake/real client must expose
    ``aio.models.generate_content`` as an awaitable returning an object with a
    ``text`` attribute.
    """

    name = "gemini"

    def __init__(
        self,
        api_key: str,
        *,
        api_key_list: str = "",
        api_key_mode: str = "Ngẫu nhiên",
        model: str = "gemini-2.5-flash",
        client: object | None = None,
        temperature: float = 0.4,
    ) -> None:
        """Initialize the provider.

        Args:
            api_key: Google Generative AI API key.
            api_key_list: Comma-separated list of Gemini API keys.
            api_key_mode: "random" or "round-robin".
            model: Gemini model name.
            client: Optional pre-built client.
            temperature: Sampling temperature for completions.

        Raises:
            AIProviderError: If no API key is provided.
        """
        import random
        keys = [k.strip() for k in api_key_list.split(",") if k.strip()]
        if api_key and api_key not in keys:
            keys.insert(0, api_key)
        
        if not keys:
            raise AIProviderError("Gemini API key is required.")
        
        self._api_keys = keys
        self._api_key_mode = api_key_mode
        self._api_key_index = 0
        self._api_key = keys[0]
        self._model = model
        self._client = client
        self._clients: dict[str, object] = {}
        self._temperature = temperature

    def _get_client(self) -> object:
        """Return the Gemini client, constructing it on first use.

        Returns:
            An object exposing ``aio.models.generate_content`` (awaitable).

        Raises:
            AIProviderError: If the ``google-genai`` SDK is not installed.
        """
        import random
        if getattr(self, "_api_key_mode", "").lower() in ("lần lượt", "round-robin", "sequential"):
            key = self._api_keys[self._api_key_index % len(self._api_keys)]
            self._api_key_index += 1
        else:
            key = random.choice(self._api_keys)
            
        if self._client is not None:
            return self._client
            
        if key not in self._clients:
            try:
                from google import genai
            except ImportError as exc:
                raise AIProviderError("google-genai package is not installed.") from exc
            self._clients[key] = genai.Client(api_key=key)
            
        return self._clients[key]

    async def complete_json(
        self, system: str, user: str, schema: type[SchemaT]
    ) -> SchemaT:
        """Call Gemini in JSON mode and validate the result against ``schema``.

        Args:
            system: System prompt (sent as ``system_instruction``).
            user: User prompt (sent as the content body).
            schema: Pydantic model type for the expected response.

        Returns:
            A validated instance of ``schema``.

        Raises:
            AIProviderError: On transport failure, empty/invalid JSON, or schema
                validation failure.
        """
        async def _do_request() -> SchemaT:
            client = self._get_client()
            try:
                generate = client.aio.models.generate_content  # type: ignore[attr-defined]
                response = await generate(
                    model=self._model,
                    contents=user,
                    config={
                        "system_instruction": system,
                        "response_mime_type": "application/json",
                        "temperature": self._temperature,
                    },
                )
            except AIProviderError:
                raise
            except Exception as exc:
                raise AIProviderError(
                    f"Gemini request failed: {redact_sensitive_text(exc)}"
                ) from exc

            content = _extract_text_attr(response)
            if not content:
                raise AIProviderError("Gemini returned an empty completion.")
            return parse_into_schema(content, schema)

        return await _retry_on_transient(_do_request, provider_name=self.name)


class ClaudeProvider:
    """Anthropic Claude-backed :class:`AIProvider` returning JSON.

    The ``anthropic`` client is injected (or lazily constructed) so the provider
    is unit-testable with a fake client and the SDK import stays optional. The
    client must expose ``messages.create`` as an awaitable returning an object
    whose ``content[0].text`` holds the completion.
    """

    name = "claude"

    def __init__(
        self,
        api_key: str,
        *,
        model: str = "claude-3-5-sonnet-latest",
        client: object | None = None,
        temperature: float = 0.4,
        max_tokens: int = 4096,
    ) -> None:
        """Initialize the provider.

        Args:
            api_key: Anthropic API key.
            model: Claude model name.
            client: Optional pre-built async client or test double. Created
                lazily on first use when omitted.
            temperature: Sampling temperature for completions.
            max_tokens: Maximum tokens to generate.

        Raises:
            AIProviderError: If no API key is provided.
        """
        if not api_key:
            raise AIProviderError("Claude API key is required.")
        self._api_key = api_key
        self._model = model
        self._client = client
        self._temperature = temperature
        self._max_tokens = max_tokens

    def _get_client(self) -> object:
        """Return the async Anthropic client, constructing it on first use.

        Returns:
            An object exposing ``messages.create`` (awaitable).

        Raises:
            AIProviderError: If the ``anthropic`` SDK is not installed.
        """
        if self._client is None:
            try:
                from anthropic import AsyncAnthropic
            except ImportError as exc:  # pragma: no cover - SDK optional
                raise AIProviderError("anthropic package is not installed.") from exc
            self._client = AsyncAnthropic(api_key=self._api_key)
        return self._client

    async def complete_json(
        self, system: str, user: str, schema: type[SchemaT]
    ) -> SchemaT:
        """Call Claude and validate the JSON result against ``schema``.

        Args:
            system: System prompt; a JSON-only instruction is appended.
            user: User prompt containing the task input.
            schema: Pydantic model type for the expected response.

        Returns:
            A validated instance of ``schema``.

        Raises:
            AIProviderError: On transport failure, empty/invalid JSON, or schema
                validation failure.
        """
        async def _do_request() -> SchemaT:
            client = self._get_client()
            try:
                create = client.messages.create  # type: ignore[attr-defined]
                response = await create(
                    model=self._model,
                    max_tokens=self._max_tokens,
                    temperature=self._temperature,
                    system=f"{system}\n\nRespond with a single valid JSON object and nothing else.",
                    messages=[{"role": "user", "content": user}],
                )
            except AIProviderError:
                raise
            except Exception as exc:
                raise AIProviderError(
                    f"Claude request failed: {redact_sensitive_text(exc)}"
                ) from exc

            content = _extract_block_text(response)
            if not content:
                raise AIProviderError("Claude returned an empty completion.")
            return parse_into_schema(content, schema)

        return await _retry_on_transient(_do_request, provider_name=self.name)


class OpenAICompatibleProvider(OpenAIProvider):
    """OpenAI Chat Completions-compatible provider for OpenRouter/Ollama.

    Reuses :class:`OpenAIProvider`'s JSON-mode completion flow but points the
    client at a custom ``base_url``. Keyless local backends (e.g. Ollama) are
    supported by passing ``api_key=None``; a placeholder key is used so the
    underlying SDK constructs without complaint.

    For non-OpenAI models routed through proxies (e.g. Claude via 9Router),
    ``response_format`` is omitted since many backends don't support JSON mode.
    Instead the system prompt is amended with a JSON-only instruction.
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        model: str = "gpt-4o-mini",
        client: object | None = None,
        temperature: float = 0.4,
        name: str = "openai_compatible",
        request_timeout: float = _DEFAULT_REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        """Initialize the provider.

        Args:
            base_url: OpenAI-compatible API base URL.
            api_key: Optional API key (omit for keyless local backends).
            model: Model name to request.
            client: Optional pre-built async client or test double.
            temperature: Sampling temperature.
            name: Provider name used as the registry key.
            request_timeout: SDK request timeout in seconds.
        """
        super().__init__(
            api_key or "not-needed",
            model=model,
            client=client,
            temperature=temperature,
            request_timeout=request_timeout,
        )
        self._base_url = base_url
        self.name = name

    def _create_client(self) -> object:
        """Create a fresh async client bound to ``base_url``.

        Returns:
            An object exposing ``chat.completions.create`` (awaitable).

        Raises:
            AIProviderError: If the OpenAI SDK is not installed.
        """
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:  # pragma: no cover - SDK always installed
            raise AIProviderError("openai package is not installed.") from exc
        return AsyncOpenAI(
            api_key=self._api_key,
            base_url=self._base_url,
            timeout=self._request_timeout,
        )

    def _use_json_mode(self) -> bool:
        """Return whether to use ``response_format: json_object``.

        Non-OpenAI models (Claude, Gemini, etc.) routed through proxies often
        do not support the JSON mode flag. We detect this by checking if the
        model name starts with a known OpenAI prefix.
        """
        model_lower = self._model.lower()
        # Only use json_object mode for actual OpenAI models
        openai_prefixes = ("gpt-", "o1", "o3", "o4", "openai/", "cx/")
        return any(model_lower.startswith(p) for p in openai_prefixes)

    def _request_failure_message(self, exc: Exception) -> str:
        """Return a provider-specific transport error for compatible endpoints."""
        return (
            f"{self.name} request failed "
            f"(model={redact_sensitive_text(self._model)}, "
            f"base_url={redact_sensitive_text(self._base_url)}): "
            f"{redact_sensitive_text(exc)}"
        )

    async def complete_json(
        self, system: str, user: str, schema: type[SchemaT]
    ) -> SchemaT:
        """Call the compatible endpoint and validate the JSON result.

        When the model is not a native OpenAI model, skips ``response_format``
        and instead appends a JSON instruction to the system prompt.
        """
        use_json = self._use_json_mode()

        client, shared_client = self._acquire_request_client()

        async def _do_request() -> SchemaT:
            sys_prompt = system
            if not use_json:
                sys_prompt = (
                    f"{system}\n\nYou MUST respond with ONLY a valid JSON object. "
                    "No markdown, no explanation, no extra text — just raw JSON."
                )
            try:
                create = client.chat.completions.create  # type: ignore[attr-defined]
                kwargs: dict[str, object] = {
                    "model": self._model,
                    "temperature": self._temperature,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user},
                    ],
                }
                if use_json:
                    kwargs["response_format"] = {"type": "json_object"}
                response = await create(**kwargs)
            except AIProviderError:
                raise
            except Exception as exc:
                raise AIProviderError(self._request_failure_message(exc)) from exc

            content = _extract_content(response)
            if not content:
                raise AIProviderError("Provider returned an empty completion.")
            return parse_into_schema(content, schema)

        try:
            return await _retry_on_transient(_do_request, provider_name=self.name)
        finally:
            await self._release_request_client(client, shared_client)


    async def complete_json_with_images(
        self,
        system: str,
        user: str,
        image_paths: list[str],
        schema: type[SchemaT],
    ) -> SchemaT:
        """Call an OpenAI-compatible vision model and validate JSON output."""
        use_json = self._use_json_mode()
        content_parts = _image_content_parts(user, image_paths)

        client, shared_client = self._acquire_request_client()

        async def _do_request() -> SchemaT:
            sys_prompt = system
            if not use_json:
                sys_prompt = (
                    f"{system}\n\nYou MUST respond with ONLY a valid JSON object. "
                    "No markdown, no explanation, no extra text -- just raw JSON."
                )
            try:
                create = client.chat.completions.create  # type: ignore[attr-defined]
                kwargs: dict[str, object] = {
                    "model": self._model,
                    "temperature": self._temperature,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": content_parts},
                    ],
                }
                if use_json:
                    kwargs["response_format"] = {"type": "json_object"}
                response = await create(**kwargs)
            except AIProviderError:
                raise
            except Exception as exc:
                raise AIProviderError(self._request_failure_message(exc)) from exc

            content = _extract_content(response)
            if not content:
                raise AIProviderError("Provider returned an empty completion.")
            return parse_into_schema(content, schema)

        try:
            return await _retry_on_transient(_do_request, provider_name=self.name)
        finally:
            await self._release_request_client(client, shared_client)

class AI9RouterResponsesProvider:
    """Public 9Router provider using the Responses wire API.

    RouterHub's public endpoint accepts the same base URL as OpenAI-compatible
    providers but GPT 5.x routes are served through ``/responses``. Calling
    ``/chat/completions`` for those models returns 403 "blocked", so this
    adapter uses the wire API expected by the public 9Router service.
    """

    name = "ai_9router"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str = DEFAULT_AI_9ROUTER_MODEL,
        client: object | None = None,
        temperature: float = 0.4,
        request_timeout: float = _LOCAL_AI_REQUEST_TIMEOUT_SECONDS,
    ) -> None:
        """Initialize the public 9Router Responses provider."""
        if not api_key:
            raise AIProviderError("AI 9router API key is required.")
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._client = client
        self._temperature = temperature
        self._request_timeout = request_timeout

    def _responses_url(self) -> str:
        """Return the ``/responses`` endpoint for the configured base URL."""
        if self._base_url.endswith("/responses"):
            return self._base_url
        return f"{self._base_url}/responses"

    def _create_client(self) -> object:
        """Create a fresh HTTP client for one Responses request."""
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover - dependency is pinned
            raise AIProviderError("httpx package is not installed.") from exc
        return httpx.AsyncClient(timeout=self._request_timeout)

    def _acquire_request_client(self) -> tuple[object, bool]:
        """Return an injected shared client or a short-lived HTTP client."""
        if self._client is not None:
            return self._client, True
        return self._create_client(), False

    async def _release_request_client(self, client: object, shared: bool) -> None:
        """Close short-lived HTTP clients after the request finishes."""
        if shared:
            return
        close = getattr(client, "aclose", None)
        if close is None:
            return
        result = close()
        if inspect.isawaitable(result):
            await result

    def _request_failure_message(self, exc: Exception) -> str:
        """Return a provider-specific transport error for Responses calls."""
        return (
            f"{self.name} request failed "
            f"(model={redact_sensitive_text(self._model)}, "
            f"base_url={redact_sensitive_text(self._base_url)}): "
            f"{redact_sensitive_text(exc)}"
        )

    async def complete_json(
        self, system: str, user: str, schema: type[SchemaT]
    ) -> SchemaT:
        """Call 9Router ``/responses`` and validate the JSON result."""
        client, shared_client = self._acquire_request_client()

        async def _do_request() -> SchemaT:
            payload = {
                "model": self._model,
                "instructions": (
                    f"{system}\n\nYou MUST respond with ONLY a valid JSON object. "
                    "No markdown, no explanation, no extra text -- just raw JSON."
                ),
                "input": user,
                "temperature": self._temperature,
            }
            try:
                post = client.post  # type: ignore[attr-defined]
                response = await post(
                    self._responses_url(),
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=self._request_timeout,
                )
                status_code = int(getattr(response, "status_code", 0) or 0)
                if status_code >= 400:
                    body = str(getattr(response, "text", "") or "")[:800]
                    raise AIProviderError(f"HTTP {status_code}: {body}")
                try:
                    data = response.json()
                except Exception as exc:
                    raise AIProviderError("Responses API did not return JSON.") from exc
            except AIProviderError:
                raise
            except Exception as exc:
                raise AIProviderError(self._request_failure_message(exc)) from exc

            content = _extract_responses_output_text(data)
            if not content:
                raise AIProviderError("AI 9router returned an empty completion.")
            return parse_into_schema(content, schema)

        try:
            return await _retry_on_transient(_do_request, provider_name=self.name)
        except AIProviderError as exc:
            if str(exc).startswith(f"{self.name} request failed"):
                raise
            raise AIProviderError(self._request_failure_message(exc)) from exc
        finally:
            await self._release_request_client(client, shared_client)

def _order_providers(
    available: dict[str, AIProvider], priority: list[str], active: str | None
) -> list[str]:
    """Return provider names ordered: active first, then priority, then rest.

    Args:
        available: Mapping of name → constructed provider.
        priority: Desired priority order by name (unknown names ignored).
        active: The active/primary provider name, placed first if available.

    Returns:
        An ordered, de-duplicated list of available provider names.
    """
    ordered: list[str] = []
    if active is not None and active in available:
        ordered.append(active)
    for name in priority:
        if name in available and name not in ordered:
            ordered.append(name)
    for name in available:
        if name not in ordered:
            ordered.append(name)
    return ordered


def build_ai_registry(
    ai_config: AIConfigLike,
    *,
    active: str | None = None,
    priority: list[str] | None = None,
    temperature: float | None = None,
    client_factories: dict[str, object] | None = None,
) -> ProviderRegistry:
    """Build a registry from multi-provider configuration (Requirement 18).

    Registers every provider that has valid configuration, ordered by the
    configured priority with the active provider first. The returned registry's
    fallthrough (``complete_json``) tries each provider in order on
    :class:`AIProviderError` (Property 12).

    Args:
        ai_config: The AI configuration (an :class:`~app.core.config.AIConfig`
            or any object exposing the same attributes).
        active: Optional override of the active/primary provider name; defaults
            to ``ai_config.provider``.
        priority: Optional override of the priority order; defaults to
            ``ai_config.priority``.
        temperature: Optional sampling temperature applied to every constructed
            provider. When ``None`` each provider keeps its own default.
        client_factories: Optional mapping of provider name → pre-built client
            (used by tests to inject fakes).

    Returns:
        A :class:`ProviderRegistry`; empty when no provider is configured so the
        caller can surface an actionable "configure a provider" message.
    """
    factories = client_factories or {}
    available: dict[str, AIProvider] = {}

    # Effective sampling temperature; fall back to the providers' shared default
    # (0.4) when no override is supplied so every provider receives a concrete
    # float (keeps the call sites simple and fully typed).
    temp = 0.4 if temperature is None else temperature

    if ai_config.openai_api_key:
        available["openai"] = OpenAIProvider(
            ai_config.openai_api_key,
            model=ai_config.openai_model,
            client=factories.get("openai"),
            temperature=temp,
        )
    if getattr(ai_config, "gemini_api_key", None) or getattr(ai_config, "gemini_api_key_list", None):
        available["gemini"] = GeminiProvider(
            api_key=getattr(ai_config, "gemini_api_key", "") or "",
            api_key_list=getattr(ai_config, "gemini_api_key_list", None) or "",
            api_key_mode=getattr(ai_config, "gemini_api_key_mode", None) or "Ngẫu nhiên",
            model=ai_config.gemini_model,
            client=factories.get("gemini"),
            temperature=temp,
        )
    if ai_config.claude_api_key:
        available["claude"] = ClaudeProvider(
            ai_config.claude_api_key,
            model=ai_config.claude_model,
            client=factories.get("claude"),
            temperature=temp,
        )
    if ai_config.openrouter_api_key:
        available["openrouter"] = OpenAICompatibleProvider(
            base_url=ai_config.openrouter_base_url,
            api_key=ai_config.openrouter_api_key,
            model=ai_config.openrouter_model,
            client=factories.get("openrouter"),
            name="openrouter",
            temperature=temp,
        )
    if ai_config.ollama_enabled:
        available["ollama"] = OpenAICompatibleProvider(
            base_url=ai_config.ollama_base_url,
            api_key=None,
            model=ai_config.ollama_model,
            client=factories.get("ollama"),
            name="ollama",
            temperature=temp,
            request_timeout=_LOCAL_AI_REQUEST_TIMEOUT_SECONDS,
        )
    ai_9router_api_key = getattr(ai_config, "ai_9router_api_key", None)
    if ai_9router_api_key:
        available["ai_9router"] = AI9RouterResponsesProvider(
            base_url=getattr(
                ai_config,
                "ai_9router_base_url",
                DEFAULT_AI_9ROUTER_BASE_URL,
            ),
            api_key=ai_9router_api_key,
            model=getattr(ai_config, "ai_9router_model", DEFAULT_AI_9ROUTER_MODEL),
            client=factories.get("ai_9router"),
            temperature=temp,
            request_timeout=_LOCAL_AI_REQUEST_TIMEOUT_SECONDS,
        )
    active_provider = active or ai_config.provider
    ai_router_api_key = getattr(ai_config, "ai_router_api_key", None)
    if ai_router_api_key or active_provider == "ai_router":
        available["ai_router"] = OpenAICompatibleProvider(
            base_url=getattr(
                ai_config,
                "ai_router_base_url",
                DEFAULT_AI_ROUTER_BASE_URL,
            ),
            api_key=ai_router_api_key or None,
            model=getattr(ai_config, "ai_router_model", DEFAULT_AI_ROUTER_MODEL),
            client=factories.get("ai_router"),
            name="ai_router",
            temperature=temp,
            request_timeout=_LOCAL_AI_REQUEST_TIMEOUT_SECONDS,
        )

    registry = ProviderRegistry()
    order = priority if priority is not None else list(ai_config.priority)
    for name in _order_providers(available, order, active or ai_config.provider):
        registry.register(name, available[name])
    return registry


class PingReply(BaseModel):
    """Schema for the tiny connectivity check sent by :func:`ping_provider`."""

    reply: str


class UnconfiguredProvider:
    """Placeholder :class:`AIProvider` used when no AI key is configured.

    Lets the script-dependent services wire up so the UI renders read-only;
    any actual generation call raises an actionable :class:`AIProviderError`
    telling the operator to configure a provider in Settings, instead of the
    composition root silently leaving the script tools unwired.
    """

    name = "unconfigured"

    async def complete_json(
        self, system: str, user: str, schema: type[SchemaT]
    ) -> SchemaT:
        """Always raise: no provider is configured to satisfy the request."""
        raise AIProviderError(
            "No AI provider is configured. Add an API key in Settings to "
            "enable script generation."
        )


async def ping_provider(provider: AIProvider) -> str:
    """Send a minimal prompt to verify a provider responds (Settings "Test").

    Asks the model to echo a short JSON object so success proves end-to-end
    connectivity: valid API key, reachable endpoint, and schema-valid JSON.

    Args:
        provider: The provider to probe.

    Returns:
        The model's ``reply`` string (non-empty on success).

    Raises:
        AIProviderError: On transport failure, invalid JSON, or empty reply.
    """
    result = await provider.complete_json(
        "You are a connectivity check. Reply ONLY with compact JSON.",
        'Respond with exactly {"reply": "ok"}.',
        PingReply,
    )
    reply = result.reply.strip()
    if not reply:
        raise AIProviderError("Provider returned an empty reply.")
    return reply
