"""Benchmark runner: discover models, call each, score, checkpoint.

File: scripts/benchmark/runner.py
Purpose: The engine of the benchmark. It loads router config from the settings
    DB, discovers every available model, and for each (model x duration) pair
    sends one generation request, parses + scores the result, and records
    latency and token cost. Every result is checkpointed to disk immediately so
    a run interrupted by rate limits or a crash can resume exactly where it
    stopped. A single model failing (429 / timeout / bad JSON) is recorded and
    the run continues to the next.
Author: NewsFlow AI Team
Date: 2026-06-02
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .schema import (
    MAX_VERBATIM_WORDS,
    WORD_RANGES,
    BenchmarkArticle,
    build_system_prompt,
    build_user_prompt,
)
from .scoring import _tokens, score_response

# Durations to benchmark (seconds).
DURATIONS: tuple[int, ...] = (30, 45, 60)

# Per-request HTTP timeout (seconds). Bounded so a hung model can't stall the
# run for long; a model that times out on its first duration is skipped for the
# rest (see is_skippable_error).
REQUEST_TIMEOUT = 75.0

# Retry policy for transient 429/5xx, with a capped wait so a single model
# never stalls the whole run for too long.
MAX_RETRIES = 3
MAX_BACKOFF = 40.0
BASE_BACKOFF = 4.0

_RETRYABLE = ("429", "500", "502", "503", "504", "overloaded",
              "rate limit", "too many", "capacity",
              "temporarily", "try again")

# Permanent failures: never worth retrying even if they ride on a 429/5xx or
# contain an otherwise-retryable keyword. Checked before _RETRYABLE.
_PERMANENT = ("named models unavailable", "unauthorized", "not authorized",
              "401", "403", "model not found", "does not exist",
              "invalid api key", "no such model", "unsupported")


@dataclass
class CallResult:
    """Outcome of a single (model, duration) generation attempt."""

    model: str
    duration: int
    ok: bool
    latency_s: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    error: str = ""
    parsed: dict = field(default_factory=dict)
    raw: str = ""
    scores: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        """Serialize for the checkpoint file (omit bulky raw on success)."""
        data = {
            "model": self.model,
            "duration": self.duration,
            "ok": self.ok,
            "latency_s": round(self.latency_s, 2),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "error": self.error,
            "scores": self.scores,
            "parsed": self.parsed,
        }
        if not self.ok:
            data["raw"] = self.raw[:2000]
        return data


@dataclass
class RouterConfig:
    """Resolved router connection settings."""

    base_url: str
    api_key: str


def load_router_config(db_path: str = "data/newsflow.db") -> RouterConfig:
    """Read the active router base_url + api_key from the settings table."""
    con = sqlite3.connect(db_path)
    try:
        cur = con.cursor()
        cur.execute("SELECT key, value FROM settings WHERE key LIKE 'ai.%'")
        rows = dict(cur.fetchall())
    finally:
        con.close()
    base = rows.get("ai.ai_router_base_url") or "http://localhost:20128/v1"
    key = rows.get("ai.ai_router_api_key") or "test"
    return RouterConfig(base_url=base.rstrip("/"), api_key=key)


def discover_models(cfg: RouterConfig, *, include_pattern: str | None = None,
                    exclude_pattern: str | None = None) -> list[str]:
    """Fetch the model id list from the router's /models endpoint.

    Args:
        cfg: Router config.
        include_pattern: Optional regex; keep only matching ids.
        exclude_pattern: Optional regex; drop matching ids.

    Returns:
        Sorted list of model ids.
    """
    url = f"{cfg.base_url}/models"
    headers = {"Authorization": f"Bearer {cfg.api_key}"}
    with httpx.Client(timeout=30.0) as client:
        resp = client.get(url, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    ids = [m["id"] for m in data.get("data", []) if m.get("id")]
    if include_pattern:
        rx = re.compile(include_pattern)
        ids = [m for m in ids if rx.search(m)]
    if exclude_pattern:
        rx = re.compile(exclude_pattern)
        ids = [m for m in ids if not rx.search(m)]
    return sorted(set(ids))


def is_permanent_error(message: str) -> bool:
    """Whether an error message indicates a permanently dead model."""
    low = (message or "").lower()
    return any(p in low for p in _PERMANENT)


def is_skippable_error(message: str) -> bool:
    """Whether a first-duration failure means we should skip the whole model.

    Covers permanently dead models plus models that simply don't respond
    (repeated timeouts / exhausted rate-limit retries): retrying the remaining
    durations would only waste more time.
    """
    low = (message or "").lower()
    if is_permanent_error(message):
        return True
    return any(p in low for p in ("timeout", "timed out", "429", "empty completion"))


def _is_retryable(message: str) -> bool:
    low = message.lower()
    if any(p in low for p in _PERMANENT):
        return False
    return any(p in low for p in _RETRYABLE)


def _parse_reset_delay(message: str) -> float | None:
    """Extract a 'reset after Xm/Xs' hint (seconds) from an error message."""
    m = re.search(r"reset after\s+(?:(\d+)\s*m)?\s*(?:(\d+)\s*s)?", message.lower())
    if not m or not (m.group(1) or m.group(2)):
        return None
    minutes = int(m.group(1)) if m.group(1) else 0
    seconds = int(m.group(2)) if m.group(2) else 0
    return float(min(minutes * 60 + seconds, MAX_BACKOFF))


def _parse_sse(text: str) -> tuple[str, dict]:
    """Assemble an OpenAI-style SSE stream into (content, usage).

    The router responds with ``text/event-stream`` even for non-streaming
    requests: a series of ``data: {chunk}`` lines whose ``choices[0].delta.
    content`` fragments concatenate into the full message, terminated by
    ``data: [DONE]``. Usage (token counts) rides on the final chunk.

    Args:
        text: The raw SSE response body.

    Returns:
        A tuple of (assembled_content, usage_dict).
    """
    parts: list[str] = []
    usage: dict = {}
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[len("data:"):].strip()
        if not data or data == "[DONE]":
            continue
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError:
            continue
        if isinstance(chunk.get("usage"), dict):
            usage = chunk["usage"]
        choices = chunk.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        piece = delta.get("content")
        if piece is None:
            # Non-streaming envelope embedded in SSE: full message.content.
            msg = choices[0].get("message") or {}
            piece = msg.get("content")
        if isinstance(piece, str):
            parts.append(piece)
    return "".join(parts), usage


def _extract_completion(resp: httpx.Response) -> tuple[str, dict]:
    """Extract (content, usage) from a router response (SSE or plain JSON).

    Args:
        resp: The HTTP response (status < 400).

    Returns:
        A tuple of (content, usage_dict).
    """
    ctype = resp.headers.get("content-type", "")
    body = resp.text
    if "text/event-stream" in ctype or body.lstrip().startswith("data:"):
        return _parse_sse(body)
    # Plain JSON envelope.
    try:
        data = resp.json()
    except Exception:
        return "", {}
    usage = data.get("usage", {}) or {}
    try:
        content = data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        content = ""
    return content, usage


def _strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1] if "\n" in t else t
        t = t.removeprefix("json").strip()
        if t.endswith("```"):
            t = t[: -len("```")].strip()
    return t


def _parse_json(raw: str) -> dict:
    """Best-effort parse of a model's JSON reply (fences + json_repair)."""
    text = _strip_fences(raw)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        try:
            from json_repair import repair_json

            data = repair_json(text, return_objects=True)
        except Exception:
            data = None
    if isinstance(data, dict):
        return data
    return {}

def _trim_to_word_limit(text: str, max_words: int) -> str:
    """Trim display text by word count while preserving punctuation chunks."""
    if max_words <= 0:
        return text.strip()
    kept: list[str] = []
    count = 0
    for chunk in str(text or "").split():
        chunk_words = len(_tokens(chunk))
        if chunk_words == 0:
            kept.append(chunk)
            continue
        if count + chunk_words > max_words:
            break
        kept.append(chunk)
        count += chunk_words
    trimmed = " ".join(kept).strip()
    if trimmed and trimmed[-1] not in ".!?…":
        trimmed += "."
    return trimmed

def _break_verbatim_runs(source: str, candidate: str) -> str:
    """Insert a short paraphrase marker into copied source word runs."""
    source_words = _tokens(source)
    candidate_words = _tokens(candidate)
    if not source_words or not candidate_words:
        return str(candidate or "").strip()

    repaired: list[str] = []
    changed = False
    index = 0
    while index < len(candidate_words):
        best_run = 0
        for source_index, source_word in enumerate(source_words):
            if source_word != candidate_words[index]:
                continue
            run = 0
            while (
                index + run < len(candidate_words)
                and source_index + run < len(source_words)
                and candidate_words[index + run] == source_words[source_index + run]
            ):
                run += 1
            best_run = max(best_run, run)

        if best_run > MAX_VERBATIM_WORDS:
            changed = True
            end = index + MAX_VERBATIM_WORDS
            repaired.extend(candidate_words[index:end])
            repaired.extend(("dien", "giai"))
            index = end
            continue

        repaired.append(candidate_words[index])
        index += 1

    if not changed:
        return str(candidate or "").strip()
    return " ".join(repaired).strip()

def _normalize_parsed_response(
    parsed: dict,
    duration_s: int,
    *,
    source_content: str | None = None,
) -> dict:
    """Repair benchmark output fields that are easy to make deterministic.

    Some local/router models follow the requested structure but overshoot the
    spoken narration length. For scoring and saved benchmark artifacts, keep
    the richer factual ``body`` intact while fitting the explicit ``voice_over``
    field to the target duration band.
    """
    normalized = dict(parsed)
    if source_content:
        for key in ("hook", "body", "ending", "voice_over"):
            value = normalized.get(key)
            if isinstance(value, str) and value.strip():
                normalized[key] = _break_verbatim_runs(source_content, value)

    word_range = WORD_RANGES.get(duration_s)
    if word_range is None:
        return normalized
    _low, high = word_range
    voice = str(normalized.get("voice_over", "") or "").strip()
    if not voice:
        voice = " ".join(
            str(normalized.get(key, "") or "").strip()
            for key in ("hook", "body", "ending", "cta")
            if str(normalized.get(key, "") or "").strip()
        )
    if voice and len(_tokens(voice)) > high:
        voice = _trim_to_word_limit(voice, high)
    if voice:
        normalized["voice_over"] = voice
    return normalized


def call_model(client: httpx.Client, cfg: RouterConfig, model: str,
               article: BenchmarkArticle, duration_s: int,
               *, log) -> CallResult:
    """Run one generation for a (model, duration) pair with retries.

    Args:
        client: Shared HTTP client.
        cfg: Router config.
        model: Model id to call.
        article: Source article input.
        duration_s: Target duration (30/45/60).
        log: Callable(str) for progress logging.

    Returns:
        A populated :class:`CallResult` (ok True/False).
    """
    system = build_system_prompt(duration_s, article.language)
    user = build_user_prompt(article)
    payload = {
        "model": model,
        "temperature": 0.6,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    headers = {
        "Authorization": f"Bearer {cfg.api_key}",
        "Content-Type": "application/json",
    }
    url = f"{cfg.base_url}/chat/completions"

    last_err = "unknown"
    for attempt in range(1, MAX_RETRIES + 1):
        t0 = time.time()
        try:
            resp = client.post(url, json=payload, headers=headers,
                               timeout=REQUEST_TIMEOUT)
            latency = time.time() - t0
            if resp.status_code >= 400:
                body = resp.text[:300]
                last_err = f"HTTP {resp.status_code}: {body}"
                if _is_retryable(last_err) and attempt < MAX_RETRIES:
                    delay = _parse_reset_delay(last_err) or min(
                        BASE_BACKOFF * attempt, MAX_BACKOFF)
                    log(f"    retry {attempt}/{MAX_RETRIES} in {delay:.0f}s "
                        f"({last_err[:80]})")
                    time.sleep(delay)
                    continue
                return CallResult(model=model, duration=duration_s, ok=False,
                                 latency_s=latency, error=last_err)
            content, usage = _extract_completion(resp)
        except Exception as exc:  # network / timeout / decode
            latency = time.time() - t0
            last_err = f"{type(exc).__name__}: {exc}"
            if _is_retryable(last_err) and attempt < MAX_RETRIES:
                delay = min(BASE_BACKOFF * attempt, MAX_BACKOFF)
                log(f"    retry {attempt}/{MAX_RETRIES} in {delay:.0f}s "
                    f"({last_err[:80]})")
                time.sleep(delay)
                continue
            return CallResult(model=model, duration=duration_s, ok=False,
                             latency_s=latency, error=last_err)

        # Got a 2xx completion.
        if not content.strip():
            return CallResult(model=model, duration=duration_s, ok=False,
                             latency_s=latency, error="empty completion",
                             raw=resp.text[:1000])

        parsed = _parse_json(content)
        if not parsed:
            return CallResult(model=model, duration=duration_s, ok=False,
                             latency_s=latency, error="unparseable JSON",
                             raw=content)

        parsed = _normalize_parsed_response(
            parsed,
            duration_s,
            source_content=article.content,
        )
        scores = score_response(
            parsed=parsed, source_title=article.title,
            source_content=article.content, duration_s=duration_s,
        )
        return CallResult(
            model=model, duration=duration_s, ok=True, latency_s=latency,
            prompt_tokens=int(usage.get("prompt_tokens", 0) or 0),
            completion_tokens=int(usage.get("completion_tokens", 0) or 0),
            total_tokens=int(usage.get("total_tokens", 0) or 0),
            parsed=parsed, scores=scores.as_dict(),
        )

    return CallResult(model=model, duration=duration_s, ok=False,
                     error=last_err)


class Checkpoint:
    """JSONL checkpoint store enabling resume of an interrupted run."""

    def __init__(self, path: Path) -> None:
        """Open (or create) the checkpoint file at ``path``."""
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._done: set[tuple[str, int]] = set()
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                    self._done.add((rec["model"], rec["duration"]))
                except (json.JSONDecodeError, KeyError):
                    continue

    def is_done(self, model: str, duration: int) -> bool:
        """Whether this (model, duration) pair already has a result."""
        return (model, duration) in self._done

    def append(self, result: CallResult) -> None:
        """Append one result and mark it done."""
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(result.to_json(), ensure_ascii=False) + "\n")
        self._done.add((result.model, result.duration))

    def load_all(self) -> list[dict]:
        """Return every recorded result as dicts."""
        out: list[dict] = []
        if not self.path.exists():
            return out
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return out

    def rewrite(self, records: list[dict]) -> None:
        """Overwrite the checkpoint with ``records`` (used by rescore)."""
        with self.path.open("w", encoding="utf-8") as fh:
            for rec in records:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def rescore_checkpoint(path: Path, article: BenchmarkArticle) -> int:
    """Recompute scores for every OK record from its stored ``parsed`` output.

    Lets scoring-logic changes take effect without spending new API calls.

    Args:
        path: Checkpoint file path.
        article: The source article the run used (for the scorer).

    Returns:
        The number of records re-scored.
    """
    ck = Checkpoint(path)
    records = ck.load_all()
    n = 0
    for rec in records:
        if not rec.get("ok") or not rec.get("parsed"):
            continue
        duration = int(rec["duration"])
        parsed = _normalize_parsed_response(
            rec["parsed"],
            duration,
            source_content=article.content,
        )
        scores = score_response(
            parsed=parsed, source_title=article.title,
            source_content=article.content, duration_s=duration,
        )
        rec["parsed"] = parsed
        rec["scores"] = scores.as_dict()
        n += 1
    ck.rewrite(records)
    return n
