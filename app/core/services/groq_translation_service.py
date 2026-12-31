from __future__ import annotations

import hashlib
import json
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

from app.core.config import DATA_DIR
from app.core.subtitle import SubtitleDocument, SubtitleLine, ms_to_srt_time, srt_time_to_ms
from app.providers.translation_base import (
    CHINESE_GAME_TRANSLATION_GUIDANCE,
    TranslationProgress,
    contains_cjk,
    emit_progress,
    looks_garbled_translation,
    looks_incomplete_vietnamese_translation,
    normalize_language_code,
)

GROQ_DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_DEFAULT_MODEL = "qwen/qwen3-32b"
GROQ_DEFAULT_REQUEST_TIMEOUT = 300
GROQ_TRANSLATION_PROMPT_VERSION = "groq_context_srt_v7_semantic_anchors"
DEFAULT_FAST_MODELS = ("qwen/qwen3-32b",)
DEFAULT_BALANCED_MODELS = ("qwen/qwen3-32b",)
DEFAULT_QUALITY_MODELS = ("qwen/qwen3-32b",)
DEFAULT_FALLBACK_MODELS: tuple[str, ...] = ()
GROQ_REJECTED_TRANSLATION_MODELS = (
    "llama-3.3-70b-versatile",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "meta-llama/llama-4-scout-17b-16e-instruct",
    "llama-3.1-8b-instant",
)


def normalize_groq_translation_model(model: str | None) -> str:
    value = str(model or "").strip()
    if not value or value in GROQ_REJECTED_TRANSLATION_MODELS:
        return GROQ_DEFAULT_MODEL
    return value


def _load_env_secret(name: str) -> str:
    value = os.getenv(name, "").strip()
    if value:
        return value
    try:
        from app.config.secrets import get_env_secret
    except Exception:
        return ""
    return str(get_env_secret(name, "") or "").strip()


def _coerce_positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _translation_timeout_from_settings(settings: Any, default: int = GROQ_DEFAULT_REQUEST_TIMEOUT) -> int:
    value = (
        getattr(settings, "groq_translation_request_timeout", 0)
        or getattr(settings, "ai_translation_timeout", 0)
        or os.getenv("AI_TRANSLATION_TIMEOUT", "").strip()
        or default
    )
    return _coerce_positive_int(value, default)


@dataclass(slots=True)
class GroqTranslationConfig:
    api_key: str = ""
    base_url: str = GROQ_DEFAULT_BASE_URL
    primary_model: str = GROQ_DEFAULT_MODEL
    translation_mode: str = "auto"
    target_language: str = "vi"
    batch_size: int = 50
    batch_overlap: int = 5
    min_batch_size: int = 10
    max_retry_per_batch: int = 5
    max_error_per_model_per_batch: int = 2
    switch_model_after_consecutive_errors: int = 2
    max_concurrency: int = 1
    use_context_translation: bool = True
    use_translation_cache: bool = True
    auto_model_fallback: bool = True
    auto_repair_batches: bool = True
    fallback_on_429: bool = True
    fallback_on_413: bool = True
    fallback_on_timeout: bool = True
    fallback_on_invalid_srt: bool = True
    cooldown_model_after_429_seconds: int = 60
    request_timeout: int = GROQ_DEFAULT_REQUEST_TIMEOUT
    context_max_chars: int = 18_000
    batch_max_chars: int = 12_000
    cache_dir: str = str(DATA_DIR / "groq_translation")
    prompt_version: str = GROQ_TRANSLATION_PROMPT_VERSION
    fast_models: tuple[str, ...] = DEFAULT_FAST_MODELS
    balanced_models: tuple[str, ...] = DEFAULT_BALANCED_MODELS
    quality_models: tuple[str, ...] = DEFAULT_QUALITY_MODELS
    fallback_models: tuple[str, ...] = DEFAULT_FALLBACK_MODELS


@dataclass(slots=True)
class SrtBlock:
    index: int
    timestamp: str
    text: str
    start_ms: int
    end_ms: int

    def to_srt_block(self) -> str:
        return f"{self.index}\n{self.timestamp}\n{self.text.strip()}".strip()


@dataclass(slots=True)
class ContextBatch:
    batch_id: str
    sequence: int
    total_batches: int
    blocks: list[SrtBlock]
    core_start: int = 0

    @property
    def core_blocks(self) -> list[SrtBlock]:
        return self.blocks[self.core_start :]


@dataclass(slots=True)
class SrtValidationResult:
    passed: bool
    errors: list[str] = field(default_factory=list)
    repaired_srt: str = ""
    translated_blocks: list[SrtBlock] = field(default_factory=list)


class GroqTranslationError(RuntimeError):
    pass


class GroqRateLimitError(GroqTranslationError):
    def __init__(self, message: str, *, retry_after_seconds: int = 0):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class GroqRequestTooLargeError(GroqTranslationError):
    pass


class GroqTimeoutError(GroqTranslationError):
    pass


class GroqModelUnavailableError(GroqTranslationError):
    pass


class GroqInvalidResponseError(GroqTranslationError):
    pass


class GroqNeedReviewError(GroqTranslationError):
    pass


def load_groq_config(
    settings: Any | None = None,
    *,
    api_key: str = "",
    base_url: str = "",
    model: str = "",
    cache_dir: str = "",
    overrides: dict[str, Any] | None = None,
) -> GroqTranslationConfig:
    settings = settings or object()
    secrets = getattr(settings, "secrets", object())
    loaded = GroqTranslationConfig(
        api_key=(
            api_key or str(getattr(secrets, "groq_api_key", "") or "").strip() or _load_env_secret("GROQ_API_KEY")
        ),
        base_url=(
            base_url
            or str(getattr(settings, "openai_compatible_base_url", "") or "").strip()
            or str(getattr(settings, "ai_translation_base_url", "") or "").strip()
            or GROQ_DEFAULT_BASE_URL
        ),
        primary_model=normalize_groq_translation_model(
            model
            or str(getattr(settings, "openai_compatible_model", "") or "").strip()
            or str(getattr(settings, "ai_translation_model", "") or "").strip()
            or GROQ_DEFAULT_MODEL
        ),
        translation_mode=str(getattr(settings, "groq_translation_mode", "") or "auto").strip().lower(),
        batch_size=max(
            10,
            int(
                getattr(settings, "groq_translation_batch_size", 0)
                or getattr(settings, "translation_chunk_size", 0)
                or getattr(settings, "ai_translation_chunk_size", 0)
                or 50
            ),
        ),
        batch_overlap=max(
            0,
            int(
                getattr(settings, "groq_translation_batch_overlap", 0)
                or getattr(settings, "ai_translation_overlap", 0)
                or 5
            ),
        ),
        min_batch_size=max(1, int(getattr(settings, "groq_translation_min_batch_size", 10) or 10)),
        max_retry_per_batch=max(1, int(getattr(settings, "groq_translation_max_retry_per_batch", 5) or 5)),
        max_concurrency=max(1, int(getattr(settings, "groq_translation_max_concurrency", 1) or 1)),
        use_context_translation=bool(getattr(settings, "groq_translation_use_context", True)),
        use_translation_cache=bool(
            getattr(settings, "groq_translation_use_cache", getattr(settings, "enable_translation_cache", True))
        ),
        auto_model_fallback=bool(getattr(settings, "groq_translation_auto_model_fallback", True)),
        auto_repair_batches=bool(getattr(settings, "groq_translation_auto_repair", True)),
        switch_model_after_consecutive_errors=max(
            1,
            int(getattr(settings, "groq_translation_switch_model_after_errors", 2) or 2),
        ),
        request_timeout=_translation_timeout_from_settings(settings),
        cache_dir=cache_dir
        or str(
            getattr(settings, "temp_dir", "") or getattr(settings, "cache_dir", "") or (DATA_DIR / "groq_translation")
        ),
    )
    loaded.batch_overlap = min(loaded.batch_overlap, max(0, loaded.batch_size - 1))
    if overrides:
        for key, value in overrides.items():
            if hasattr(loaded, key):
                setattr(loaded, key, value)
    return loaded


def select_groq_model(mode: str, config: GroqTranslationConfig) -> str:
    if mode == "fast":
        return config.fast_models[0]
    if mode == "quality":
        return config.quality_models[0]
    if mode == "balanced":
        return config.balanced_models[0]
    return config.primary_model or config.balanced_models[0]


def get_model_fallback_list(
    config: GroqTranslationConfig,
    *,
    purpose: str = "translation",
    validation_failed: bool = False,
) -> list[str]:
    mode = (config.translation_mode or "auto").strip().lower()
    ordered: list[str] = []
    if purpose == "context":
        ordered.extend(config.quality_models)
        ordered.extend(config.balanced_models)
    elif mode == "fast":
        ordered.extend(config.fast_models)
        ordered.extend(config.balanced_models)
    elif mode == "quality":
        ordered.extend(config.quality_models)
        ordered.extend(config.balanced_models)
    elif mode == "balanced":
        ordered.extend(config.balanced_models)
        ordered.extend(config.quality_models)
        ordered.extend(config.fast_models)
    else:
        if validation_failed:
            ordered.extend(config.quality_models)
        else:
            ordered.extend((config.primary_model,))
            ordered.extend(config.quality_models)
            ordered.extend(config.balanced_models)
            ordered.extend(config.fast_models)
    ordered.extend(config.fallback_models)
    return list(dict.fromkeys(item.strip() for item in ordered if item and item.strip()))


def select_next_available_model(
    models: list[str],
    tried_models: set[str],
    cooldowns: dict[str, float],
    *,
    now: float | None = None,
) -> str | None:
    current = time.time() if now is None else now
    for model in models:
        if model in tried_models:
            continue
        cooldown_until = float(cooldowns.get(model, 0.0) or 0.0)
        if cooldown_until > current:
            continue
        return model
    return None


def cooldown_model(
    cooldowns: dict[str, float],
    model: str,
    *,
    seconds: int,
) -> None:
    cooldowns[model] = time.time() + max(1, int(seconds or 1))


def _timestamp(start_ms: int, end_ms: int) -> str:
    return f"{ms_to_srt_time(start_ms)} --> {ms_to_srt_time(end_ms)}"


def _normalize_text(text: str) -> str:
    lines = [line.rstrip() for line in str(text or "").replace("\r\n", "\n").splitlines()]
    compact = "\n".join(line for line in lines if line.strip())
    compact = re.sub(r"[ \t]+", " ", compact)
    return compact.strip()


def _item_index(item: dict[str, Any], fallback: int) -> int:
    try:
        return int(item.get("index", fallback))
    except (TypeError, ValueError):
        return fallback


def _items_to_blocks(items: list[dict[str, Any]]) -> list[SrtBlock]:
    blocks: list[SrtBlock] = []
    for fallback, item in enumerate(items, start=1):
        start_ms = int(item.get("start_ms") or 0)
        end_ms = int(item.get("end_ms") or start_ms)
        blocks.append(
            SrtBlock(
                index=_item_index(item, fallback),
                timestamp=_timestamp(start_ms, end_ms),
                text=_normalize_text(str(item.get("text") or "")),
                start_ms=start_ms,
                end_ms=end_ms,
            )
        )
    return blocks


def _document_to_items(document: SubtitleDocument) -> list[dict[str, Any]]:
    return [
        {
            "index": line.index,
            "start_ms": line.start_ms,
            "end_ms": line.end_ms,
            "text": line.text,
            "translation": line.translation,
        }
        for line in document.lines
    ]


def _blocks_to_items(blocks: list[SrtBlock], *, original_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    original_by_index = {_item_index(item, index + 1): item for index, item in enumerate(original_items)}
    output: list[dict[str, Any]] = []
    for block in blocks:
        source = dict(original_by_index.get(block.index, {}))
        source["index"] = block.index
        source["start_ms"] = block.start_ms
        source["end_ms"] = block.end_ms
        source["translation"] = block.text
        output.append(source)
    return output


def _blocks_to_srt(blocks: list[SrtBlock]) -> str:
    return "\n\n".join(block.to_srt_block() for block in blocks).strip()


def _strip_markdown_fences(text: str) -> str:
    cleaned = str(text or "").strip()
    cleaned = re.sub(r"^\s*<think>.*?</think>\s*", "", cleaned, flags=re.IGNORECASE | re.DOTALL)
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:srt|json|text)?", "", cleaned, flags=re.IGNORECASE).strip()
        cleaned = re.sub(r"```$", "", cleaned).strip()
    return cleaned.strip()


def _parse_srt_like(text: str, *, strict: bool) -> list[SrtBlock]:
    cleaned = _strip_markdown_fences(text).replace("\r\n", "\n").strip()
    if not cleaned:
        return []
    blocks: list[SrtBlock] = []
    for raw_block in re.split(r"\n\s*\n", cleaned):
        lines = [line.rstrip() for line in raw_block.splitlines() if line.strip()]
        if not lines:
            continue
        idx_pos = 0
        if re.fullmatch(r"\d+", lines[0]):
            index_value = int(lines[0])
            idx_pos = 1
        elif strict:
            raise GroqInvalidResponseError("missing subtitle index")
        else:
            index_value = len(blocks) + 1
        if idx_pos >= len(lines) or "-->" not in lines[idx_pos]:
            if strict:
                raise GroqInvalidResponseError("missing subtitle timestamp")
            continue
        timestamp = " ".join(lines[idx_pos].split())
        match = re.match(
            r"(?P<start>\d+:\d+:\d+[,.]\d+)\s*-->\s*(?P<end>\d+:\d+:\d+[,.]\d+)",
            timestamp,
        )
        if not match:
            if strict:
                raise GroqInvalidResponseError(f"invalid timestamp line: {timestamp}")
            continue
        body = _normalize_text("\n".join(lines[idx_pos + 1 :]))
        blocks.append(
            SrtBlock(
                index=index_value,
                timestamp=f"{match.group('start').replace('.', ',')} --> {match.group('end').replace('.', ',')}",
                text=body,
                start_ms=srt_time_to_ms(match.group("start")),
                end_ms=srt_time_to_ms(match.group("end")),
            )
        )
    return blocks


def _parse_json_segments(payload: str | dict[str, Any] | list[Any]) -> list[tuple[int, str]]:
    if isinstance(payload, str):
        text = _strip_markdown_fences(payload)
        try:
            payload = json.loads(text)
        except Exception:
            return []
    if isinstance(payload, dict):
        payload = (
            payload.get("segments") if isinstance(payload.get("segments"), list) else payload.get("blocks", payload)
        )
    if not isinstance(payload, list):
        return []
    output: list[tuple[int, str]] = []
    for fallback, item in enumerate(payload, start=1):
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("index", item.get("id", fallback)))
        except (TypeError, ValueError):
            index = fallback
        text = _normalize_text(
            str(
                item.get("full_vi")
                or item.get("translation")
                or item.get("text_vi")
                or item.get("text")
                or item.get("vi")
                or ""
            )
        )
        if text:
            output.append((index, text))
    return output


def _extract_translation_sections(text: str) -> list[str]:
    cleaned = _strip_markdown_fences(text).replace("\r\n", "\n").strip()
    if not cleaned:
        return []
    sections: list[str] = []
    for raw_block in re.split(r"\n\s*\n", cleaned):
        lines = [line.rstrip() for line in raw_block.splitlines() if line.strip()]
        if not lines:
            continue
        if re.fullmatch(r"\d+", lines[0]):
            lines = lines[1:]
        if lines and "-->" in lines[0]:
            lines = lines[1:]
        content = _normalize_text("\n".join(lines))
        if content:
            sections.append(content)
    return sections


def _contains_unexpected_non_latin_script(text: str) -> bool:
    for char in str(text or ""):
        if not char.strip():
            continue
        category = unicodedata.category(char)
        if not category or category[0] not in {"L", "M"}:
            continue
        name = unicodedata.name(char, "")
        if "LATIN" in name or "COMBINING" in name:
            continue
        return True
    return False


def validate_translated_srt(
    original_batch: str | list[SrtBlock] | list[dict[str, Any]],
    translated_batch: str | list[SrtBlock] | list[dict[str, Any]],
) -> SrtValidationResult:
    original_blocks = _coerce_blocks(original_batch, strict=True)
    try:
        translated_blocks = _coerce_blocks(translated_batch, strict=True)
    except Exception as exc:
        return SrtValidationResult(False, [f"parse_failed:{exc}"])
    errors: list[str] = []
    if len(original_blocks) != len(translated_blocks):
        errors.append(f"block_count:{len(translated_blocks)}!={len(original_blocks)}")
    seen_indices: set[int] = set()
    for original, translated in zip(original_blocks, translated_blocks, strict=False):
        if translated.index in seen_indices:
            errors.append(f"duplicate_index:{translated.index}")
        seen_indices.add(translated.index)
        if translated.index != original.index:
            errors.append(f"index_changed:{original.index}->{translated.index}")
        if translated.timestamp != original.timestamp:
            errors.append(f"timestamp_changed:{original.index}")
        if not translated.text.strip():
            errors.append(f"empty_text:{original.index}")
        if "```" in translated.text:
            errors.append(f"markdown:{original.index}")
        if translated.text.strip().startswith("{") and translated.text.strip().endswith("}"):
            errors.append(f"json_instead_of_srt:{original.index}")
        if normalize_language_code("vi") == "vi":
            if contains_cjk(translated.text):
                errors.append(f"cjk_leftover:{original.index}")
            if _contains_unexpected_non_latin_script(translated.text):
                errors.append(f"foreign_script:{original.index}")
            if looks_garbled_translation(translated.text):
                errors.append(f"garbled:{original.index}")
            if _looks_suspiciously_incomplete_vi(translated.text):
                errors.append(f"incomplete_vi:{original.index}")
        source_text = original.text.strip()
        translated_text = translated.text.strip()
        if source_text and translated_text:
            semantic_issue = _known_semantic_translation_trap(source_text, translated_text)
            if semantic_issue:
                errors.append(f"semantic_trap:{original.index}:{semantic_issue}")
            if len(translated_text) > max(len(source_text) * 5, len(source_text) + 120):
                errors.append(f"too_long:{original.index}")
    original_chars = sum(len(block.text) for block in original_blocks)
    translated_chars = sum(len(block.text) for block in translated_blocks)
    if original_chars and translated_chars > max(original_chars * 4, original_chars + 800):
        errors.append("total_text_too_long")
    return SrtValidationResult(not errors, errors, translated_blocks=translated_blocks)


def _fold_for_semantic_check(text: str) -> str:
    value = str(text or "").replace("đ", "d").replace("Đ", "D")
    value = unicodedata.normalize("NFKD", value)
    value = "".join(character for character in value if not unicodedata.combining(character))
    value = re.sub(r"\s+", " ", value)
    return value.strip().casefold()


def _known_semantic_translation_trap(source_text: str, translated_text: str) -> str:
    source = str(source_text or "").casefold()
    folded = _fold_for_semantic_check(translated_text)
    if "had my back" in source and re.search(r"\bco lung\b", folded):
        return "had_my_back_literal_lung"
    if "covering for" in source and re.search(r"\btim kiem\b", folded):
        return "covering_for_as_search"
    if "\u4e0d\u8ba4\u8d26" in source_text and re.search(r"\btinh toan\b", folded):
        return "bu_ren_zhang_as_calculate"
    if "\u8d4c\u72d7" in source_text and re.search(r"\b(con cho|nguoi hay danh cuoc)\b", folded):
        return "du_gou_literal"
    if "\u73a9\u9c81\u54e5" in source_text and re.search(r"\b(choi voi|lo ge|lo ghe|rogo)\b", folded):
        return "lu_ge_wrong_game_action_or_name"
    if "\u9c81\u54e5" in source_text and re.search(r"\b(lo ge|lo ghe|rogo)\b", folded):
        return "lu_ge_wrong_name"
    if "\u4e4c\u9c81\u9c81" in source_text and re.search(r"\b(oc lu lu|oc lulu)\b", folded):
        return "uluulu_wrong_name"
    if "\u7edc\u816e\u80e1" in source_text and re.search(
        r"\b(tiger|lese tiger|con ho|small glasses|nho mat kinh)\b", folded
    ):
        return "glasses_beard_hallucination"
    return ""


def repair_translated_srt_format(
    original_batch: str | list[SrtBlock] | list[dict[str, Any]],
    translated_batch: str | list[SrtBlock] | list[dict[str, Any]],
) -> str:
    original_blocks = _coerce_blocks(original_batch, strict=True)
    translations_by_index = dict(_parse_json_segments(translated_batch))
    if not translations_by_index:
        try:
            parsed = _coerce_blocks(translated_batch, strict=False)
        except Exception:
            parsed = []
        for block in parsed:
            if block.text.strip():
                translations_by_index[block.index] = block.text.strip()
    if not translations_by_index:
        sections = _extract_translation_sections(str(translated_batch or ""))
        if len(sections) == len(original_blocks):
            translations_by_index = {
                original.index: section for original, section in zip(original_blocks, sections, strict=False)
            }
    repaired_blocks: list[SrtBlock] = []
    for position, original in enumerate(original_blocks):
        repaired_text = translations_by_index.get(original.index, "")
        if not repaired_text and position < len(_extract_translation_sections(str(translated_batch or ""))):
            repaired_text = _extract_translation_sections(str(translated_batch or ""))[position]
        repaired_blocks.append(
            SrtBlock(
                index=original.index,
                timestamp=original.timestamp,
                text=_normalize_text(repaired_text),
                start_ms=original.start_ms,
                end_ms=original.end_ms,
            )
        )
    return _blocks_to_srt(repaired_blocks)


def split_srt_into_context_batches(
    items_or_blocks: list[dict[str, Any]] | list[SrtBlock],
    batch_size: int,
    batch_overlap: int,
    *,
    max_chars: int = 12_000,
) -> list[ContextBatch]:
    blocks = _coerce_blocks(items_or_blocks, strict=True)
    batch_size = max(1, int(batch_size or 1))
    batch_overlap = max(0, min(int(batch_overlap or 0), max(0, batch_size - 1)))
    if not blocks:
        return []
    step = max(1, batch_size - batch_overlap)
    raw_batches: list[list[SrtBlock]] = []
    start = 0
    while start < len(blocks):
        end = min(len(blocks), start + batch_size)
        while end > start + 1 and _blocks_char_count(blocks[start:end]) > max_chars:
            end -= 1
        raw_batches.append(blocks[start:end])
        if end >= len(blocks):
            break
        start += step
    total = len(raw_batches)
    batches: list[ContextBatch] = []
    for sequence, batch_blocks in enumerate(raw_batches, start=1):
        core_start = 0 if sequence == 1 else min(batch_overlap, len(batch_blocks))
        batches.append(
            ContextBatch(
                batch_id=f"batch_{sequence:04d}",
                sequence=sequence,
                total_batches=total,
                blocks=batch_blocks,
                core_start=core_start,
            )
        )
    return batches


def summarize_previous_translation(translated_srt: str, *, max_chars: int = 600) -> str:
    try:
        blocks = _parse_srt_like(translated_srt, strict=False)
    except Exception:
        blocks = []
    if not blocks:
        return _normalize_text(translated_srt)[:max_chars]
    head = " ".join(block.text.replace("\n", " ") for block in blocks[:3]).strip()
    tail = " ".join(block.text.replace("\n", " ") for block in blocks[-3:]).strip()
    summary = f"Doan vua dich: {head}"
    if tail and tail != head:
        summary += f" | Chot batch: {tail}"
    return summary[:max_chars]


def update_previous_translation_summary(
    previous_translation_summary: str,
    translated_srt: str,
    *,
    max_chars: int = 900,
) -> str:
    current = summarize_previous_translation(translated_srt, max_chars=max_chars)
    if not previous_translation_summary:
        return current
    merged = f"{previous_translation_summary.strip()} || {current}".strip(" |")
    return merged[-max_chars:]


def write_translation_log(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(path)


def cache_translation_result(path: Path, payload: dict[str, Any]) -> None:
    write_translation_log(path, payload)


def load_cached_translation(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def save_translation_checkpoint(path: Path, payload: dict[str, Any]) -> None:
    write_translation_log(path, payload)


def resume_translation_from_checkpoint(path: Path) -> dict[str, Any] | None:
    return load_cached_translation(path)


def handle_groq_rate_limit(error: GroqRateLimitError) -> dict[str, Any]:
    seconds = max(1, int(getattr(error, "retry_after_seconds", 0) or 1))
    return {"type": "429", "retry_after_seconds": seconds, "message": str(error)}


def handle_groq_request_too_large(error: GroqRequestTooLargeError) -> dict[str, Any]:
    return {"type": "413", "message": str(error)}


def handle_groq_timeout(error: GroqTimeoutError) -> dict[str, Any]:
    return {"type": "timeout", "message": str(error)}


def fallback_to_next_model(
    models: list[str],
    tried_models: set[str],
    cooldowns: dict[str, float],
) -> str | None:
    return select_next_available_model(models, tried_models, cooldowns)


def log_model_switch(
    log_entries: list[dict[str, Any]],
    *,
    batch_id: str,
    old_model: str,
    new_model: str,
    reason: str,
    error_count: int,
    batch_size: int,
    retry_count: int,
    status: str,
) -> None:
    log_entries.append(
        {
            "event": "model_switch",
            "timestamp": time.time(),
            "batch_id": batch_id,
            "old_model": old_model,
            "new_model": new_model,
            "reason": reason,
            "error_count": error_count,
            "batch_size": batch_size,
            "retry_count": retry_count,
            "status": status,
        }
    )


def _coerce_blocks(
    payload: str | list[SrtBlock] | list[dict[str, Any]],
    *,
    strict: bool,
) -> list[SrtBlock]:
    if isinstance(payload, str):
        return _parse_srt_like(payload, strict=strict)
    if payload and isinstance(payload[0], SrtBlock):
        return list(payload)  # type: ignore[arg-type]
    if isinstance(payload, list):
        return _items_to_blocks(payload)  # type: ignore[arg-type]
    return []


def _blocks_char_count(blocks: list[SrtBlock]) -> int:
    return sum(len(block.to_srt_block()) + 2 for block in blocks)


def _looks_suspiciously_incomplete_vi(text: str) -> bool:
    normalized = " ".join(str(text or "").replace("\n", " ").split()).strip()
    if not normalized:
        return True
    words = re.findall(r"\w+", normalized, flags=re.UNICODE)
    if len(words) <= 2:
        return False
    if re.search(r"[.!?…]$", normalized):
        return False
    return looks_incomplete_vietnamese_translation(normalized)


def _heuristic_context(full_blocks: list[SrtBlock]) -> dict[str, Any]:
    sample = " ".join(block.text for block in full_blocks[:12]).lower()
    style = "phim / hoi thoai doi thuong"
    if "movie" in sample or "scene" in sample:
        style = "review phim / hoi thoai phim"
    if "bro" in sample or "dude" in sample:
        pronouns = "uu tien xung ho tu nhien nhu cau/toi, anh/em, ong/tao tuy ngu canh"
    else:
        pronouns = "giu xung ho trung tinh va nhat quan"
    return {
        "summary": "Tom tat tu dong khi chua tao duoc global context bang Groq.",
        "setting": "",
        "characters": [],
        "relationship": "",
        "tone": "",
        "vietnamese_pronouns": pronouns,
        "names_to_keep": [],
        "slang_notes": [],
        "translation_style": style,
        "important_context": [],
    }


class GroqTranslationService:
    def __init__(self, config: GroqTranslationConfig):
        self.config = config
        self.base_url = (config.base_url or GROQ_DEFAULT_BASE_URL).rstrip("/")
        self.api_key = str(config.api_key or "").strip()
        self.primary_model = str(config.primary_model or GROQ_DEFAULT_MODEL).strip()
        self.cache_root = Path(config.cache_dir or DATA_DIR / "groq_translation")
        self.cache_root.mkdir(parents=True, exist_ok=True)
        self.final_cache_dir = self.cache_root / "final"
        self.context_cache_dir = self.cache_root / "context"
        self.checkpoint_dir = self.cache_root / "checkpoints"
        self.log_dir = self.cache_root / "logs"
        for directory in (self.final_cache_dir, self.context_cache_dir, self.checkpoint_dir, self.log_dir):
            directory.mkdir(parents=True, exist_ok=True)
        self.model_cooldowns: dict[str, float] = {}
        self._runtime_on_log: Any = None
        self.last_run_metadata: dict[str, Any] = {}
        self.last_model_used: str = ""
        self.last_context_model: str = ""

    def bind_runtime_callbacks(self, *, on_log: Any = None) -> None:
        self._runtime_on_log = on_log

    def validate_config(self) -> bool:
        return bool(self.api_key and "groq.com" in self.base_url.lower())

    def translate_document(
        self,
        document: SubtitleDocument,
        *,
        target_language: str,
        source_language: str,
        progress_callback: Any = None,
        on_log: Any = None,
        should_cancel: Any = None,
        wait_if_paused: Any = None,
        batch_size: int | None = None,
    ) -> SubtitleDocument:
        translated_items = self.translate_srt_items(
            _document_to_items(document),
            source_language,
            target_language,
            chunk_size=batch_size,
            progress_callback=progress_callback,
            on_log=on_log,
            should_cancel=should_cancel,
            wait_if_paused=wait_if_paused,
        )
        lines = [
            SubtitleLine(
                index=int(item.get("index") or 0),
                start_ms=int(item.get("start_ms") or 0),
                end_ms=int(item.get("end_ms") or 0),
                text=str(item.get("text") or ""),
                translation=str(item.get("translation") or ""),
            )
            for item in translated_items
        ]
        return SubtitleDocument(lines, language=target_language)

    def translate_srt_items(
        self,
        items: list[dict[str, Any]],
        source_language: str,
        target_language: str,
        *,
        chunk_size: int | None = None,
        progress_callback: Any = None,
        on_log: Any = None,
        should_cancel: Any = None,
        wait_if_paused: Any = None,
    ) -> list[dict[str, Any]]:
        if not self.validate_config():
            raise GroqTranslationError("Groq chua san sang: thieu GROQ_API_KEY hoac base URL khong phai Groq.")
        if not items:
            return []
        logger = on_log or self._runtime_on_log
        source_code = normalize_language_code(source_language) or "auto"
        target_code = normalize_language_code(target_language) or self.config.target_language
        blocks = _items_to_blocks(items)
        source_srt = _blocks_to_srt(blocks)
        run_key = self._run_key(blocks, source_code, target_code)
        final_cache_path = self.final_cache_dir / f"{run_key}.json"
        checkpoint_path = self.checkpoint_dir / f"{run_key}.json"
        log_path = self.log_dir / f"{run_key}.json"
        effective_batch_size = max(1, int(chunk_size or self.config.batch_size or 50))
        effective_batch_overlap = min(self.config.batch_overlap, max(0, effective_batch_size - 1))
        cached = load_cached_translation(final_cache_path) if self.config.use_translation_cache else None
        if cached and cached.get("translated_items"):
            self._log(logger, f"[groq] cache_hit final={final_cache_path}")
            translated_items = cached.get("translated_items") or []
            self.last_run_metadata = cached
            emit_progress(
                progress_callback,
                TranslationProgress(
                    engine="groq",
                    done=len(items),
                    total=len(items),
                    chunk=1,
                    total_chunks=1,
                    lines_per_minute=0.0,
                    message="cache",
                ),
            )
            return translated_items

        checkpoint = resume_translation_from_checkpoint(checkpoint_path) or {}
        completed_batches: dict[str, Any] = dict(checkpoint.get("completed_batches") or {})
        need_review_batches: list[dict[str, Any]] = list(checkpoint.get("need_review_batches") or [])
        translated_by_index: dict[int, str] = {}
        for batch_payload in completed_batches.values():
            for index_text in batch_payload.get("core_translations", {}).items():
                try:
                    translated_by_index[int(index_text[0])] = str(index_text[1])
                except (TypeError, ValueError):
                    continue
        previous_summary = str(checkpoint.get("previous_translation_summary") or "")
        log_entries: list[dict[str, Any]] = list(checkpoint.get("log_entries") or [])
        if checkpoint.get("global_context"):
            global_context = checkpoint.get("global_context")
            self.last_context_model = str(checkpoint.get("context_model") or "")
            self._log(logger, f"[groq] checkpoint_resume translated_batches={len(completed_batches)}")
        else:
            global_context = self.create_translation_context(
                source_srt,
                source_code,
                target_code,
                logger=logger,
            )
            checkpoint["global_context"] = global_context
            checkpoint["context_model"] = self.last_context_model
            save_translation_checkpoint(
                checkpoint_path,
                {
                    **checkpoint,
                    "version": 1,
                    "cache_key": run_key,
                    "source_language": source_code,
                    "target_language": target_code,
                    "completed_batches": completed_batches,
                    "need_review_batches": need_review_batches,
                    "previous_translation_summary": previous_summary,
                    "log_entries": log_entries,
                },
            )

        batches = split_srt_into_context_batches(
            blocks,
            effective_batch_size,
            effective_batch_overlap,
            max_chars=self.config.batch_max_chars,
        )
        total = sum(len(batch.core_blocks) for batch in batches)
        done = len(translated_by_index)
        started_at = time.monotonic()
        emit_progress(
            progress_callback,
            TranslationProgress(
                engine="groq",
                done=done,
                total=total,
                chunk=0,
                total_chunks=len(batches),
                lines_per_minute=0.0,
                message="start",
            ),
        )
        available_models = self.get_available_groq_models(logger=logger)
        for batch in batches:
            if batch.batch_id in completed_batches:
                continue
            if wait_if_paused:
                wait_if_paused()
            if should_cancel and should_cancel():
                raise GroqTranslationError("Da dung dich theo yeu cau.")
            translated_srt, batch_meta = self._translate_context_batch(
                batch,
                global_context,
                previous_summary,
                source_code,
                target_code,
                available_models=available_models,
                logger=logger,
            )
            batch_validation = validate_translated_srt(batch.blocks, translated_srt)
            if not batch_validation.passed and self.config.auto_repair_batches:
                repaired = repair_translated_srt_format(batch.blocks, translated_srt)
                repaired_validation = validate_translated_srt(batch.blocks, repaired)
                if repaired_validation.passed:
                    translated_srt = repaired
                    batch_validation = repaired_validation
                    batch_meta["repaired"] = True
                    self._log(logger, f"[groq] batch={batch.batch_id} repaired_format=true")
            if not batch_validation.passed and len(batch.blocks) > self.config.min_batch_size:
                smaller_size = max(self.config.min_batch_size, len(batch.blocks) // 2)
                self._log(logger, f"[groq] batch={batch.batch_id} invalid_srt split_smaller={smaller_size}")
                nested_items = self.translate_srt_items(
                    _blocks_to_items(batch.blocks, original_items=items),
                    source_code,
                    target_code,
                    chunk_size=smaller_size,
                    progress_callback=None,
                    on_log=logger,
                    should_cancel=should_cancel,
                    wait_if_paused=wait_if_paused,
                )
                nested_blocks = _items_to_blocks(
                    [{**item, "text": str(item.get("translation") or "")} for item in nested_items]
                )
                translated_srt = _blocks_to_srt(nested_blocks)
                batch_validation = validate_translated_srt(batch.blocks, translated_srt)
            if not batch_validation.passed:
                need_review_batches.append(
                    {
                        "batch_id": batch.batch_id,
                        "sequence": batch.sequence,
                        "errors": batch_validation.errors,
                        "source_srt": _blocks_to_srt(batch.blocks),
                    }
                )
                save_translation_checkpoint(
                    checkpoint_path,
                    {
                        **checkpoint,
                        "version": 1,
                        "cache_key": run_key,
                        "source_language": source_code,
                        "target_language": target_code,
                        "global_context": global_context,
                        "context_model": self.last_context_model,
                        "completed_batches": completed_batches,
                        "need_review_batches": need_review_batches,
                        "previous_translation_summary": previous_summary,
                        "log_entries": log_entries,
                    },
                )
                raise GroqNeedReviewError(
                    f"Groq dich batch {batch.batch_id} khong dat sau retry/fallback: {batch_validation.errors}"
                )

            batch_blocks = batch_validation.translated_blocks
            core_translations: dict[str, str] = {
                str(block.index): block.text for block in batch_blocks[batch.core_start :]
            }
            for block in batch_blocks[batch.core_start :]:
                translated_by_index[block.index] = block.text
            previous_summary = update_previous_translation_summary(previous_summary, translated_srt)
            done = len(translated_by_index)
            batch_meta.update(
                {
                    "translated_srt": translated_srt,
                    "core_translations": core_translations,
                    "previous_translation_summary": previous_summary,
                }
            )
            completed_batches[batch.batch_id] = batch_meta
            log_entries.extend(batch_meta.get("log_entries", []))
            save_translation_checkpoint(
                checkpoint_path,
                {
                    **checkpoint,
                    "version": 1,
                    "cache_key": run_key,
                    "source_language": source_code,
                    "target_language": target_code,
                    "global_context": global_context,
                    "context_model": self.last_context_model,
                    "completed_batches": completed_batches,
                    "need_review_batches": need_review_batches,
                    "previous_translation_summary": previous_summary,
                    "log_entries": log_entries,
                },
            )
            elapsed = max(0.001, time.monotonic() - started_at)
            emit_progress(
                progress_callback,
                TranslationProgress(
                    engine="groq",
                    done=done,
                    total=total,
                    chunk=batch.sequence,
                    total_chunks=len(batches),
                    lines_per_minute=done / elapsed * 60.0,
                    message=f"batch {batch.sequence}/{len(batches)}",
                ),
            )

        translated_items: list[dict[str, Any]] = []
        for item in items:
            index = _item_index(item, len(translated_items) + 1)
            translated_items.append(
                {**item, "translation": translated_by_index.get(index, str(item.get("text") or ""))}
            )
        translated_blocks = [
            SrtBlock(
                index=_item_index(item, position + 1),
                timestamp=_timestamp(int(item.get("start_ms") or 0), int(item.get("end_ms") or 0)),
                text=str(item.get("translation") or ""),
                start_ms=int(item.get("start_ms") or 0),
                end_ms=int(item.get("end_ms") or 0),
            )
            for position, item in enumerate(translated_items)
        ]
        translated_srt = _blocks_to_srt(translated_blocks)
        final_validation = validate_translated_srt(blocks, translated_srt)
        if not final_validation.passed:
            raise GroqTranslationError(f"Ban dich cuoi cung khong hop le: {final_validation.errors}")
        result_payload = {
            "provider": "groq",
            "base_url": self.base_url,
            "primary_model": self.primary_model,
            "context_model": self.last_context_model,
            "last_model_used": self.last_model_used,
            "translation_mode": self.config.translation_mode,
            "source_language": source_code,
            "target_language": target_code,
            "batch_size": effective_batch_size,
            "batch_overlap": effective_batch_overlap,
            "global_context": global_context,
            "translated_items": translated_items,
            "translated_srt": translated_srt,
            "completed_batches": completed_batches,
            "need_review_batches": need_review_batches,
            "log_entries": log_entries,
            "log_path": str(log_path),
            "checkpoint_path": str(checkpoint_path),
            "cache_path": str(final_cache_path),
        }
        cache_translation_result(final_cache_path, result_payload)
        write_translation_log(log_path, result_payload)
        self.last_run_metadata = result_payload
        return translated_items

    def translate_full_srt_with_groq(
        self,
        source_srt: str,
        *,
        source_language: str,
        target_language: str,
        on_log: Any = None,
    ) -> str:
        document = SubtitleDocument.from_dict(
            SubtitleDocument(
                [
                    SubtitleLine(
                        index=block.index,
                        start_ms=block.start_ms,
                        end_ms=block.end_ms,
                        text=block.text,
                    )
                    for block in _parse_srt_like(source_srt, strict=True)
                ],
                language=source_language,
            ).to_dict()
        )
        translated = self.translate_document(
            document,
            target_language=target_language,
            source_language=source_language,
            on_log=on_log,
        )
        return _blocks_to_srt(
            [
                SrtBlock(
                    index=line.index,
                    timestamp=_timestamp(line.start_ms, line.end_ms),
                    text=line.translation,
                    start_ms=line.start_ms,
                    end_ms=line.end_ms,
                )
                for line in translated.lines
            ]
        )

    def get_available_groq_models(self, *, logger: Any = None) -> list[str]:
        configured = get_model_fallback_list(self.config)
        try:
            response = requests.get(
                f"{self.base_url}/models",
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=30,
            )
            if response.status_code >= 400:
                return configured
            data = response.json()
        except Exception:
            return configured
        model_ids = [str(item.get("id") or "").strip() for item in (data.get("data") or []) if isinstance(item, dict)]
        available = [model for model in configured if model in model_ids]
        if available:
            self._log(logger, f"[groq] available_models={', '.join(available[:8])}")
            return available
        return configured

    def create_translation_context(
        self,
        full_srt: str,
        source_language: str,
        target_language: str,
        *,
        logger: Any = None,
    ) -> dict[str, Any]:
        context_key = hashlib.sha256(
            json.dumps(
                {
                    "srt": full_srt,
                    "source": source_language,
                    "target": target_language,
                    "prompt_version": self.config.prompt_version,
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        cache_path = self.context_cache_dir / f"{context_key}.json"
        cached = load_cached_translation(cache_path) if self.config.use_translation_cache else None
        if cached:
            self.last_context_model = str(cached.get("model") or "")
            self._log(logger, f"[groq] context_cache_hit path={cache_path}")
            return cached.get("context") or _heuristic_context(_parse_srt_like(full_srt, strict=False))
        compacted_srt = self._compact_context_srt(full_srt)
        prompt = (
            "Ban la AI phan tich ngu canh cho dich phu de video.\n\n"
            "Hay doc toan bo phu de/transcript duoi day va tao ngu canh dich sang tieng Viet.\n\n"
            "Yeu cau phan tich:\n"
            "1. Noi dung chinh cua video.\n"
            "2. Boi canh cau chuyen.\n"
            "3. Cac nhan vat/nguoi noi neu nhan ra.\n"
            "4. Quan he giua cac nhan vat.\n"
            "5. Cam xuc va giong dieu chung.\n"
            "6. Cach xung ho tieng Viet nen dung.\n"
            "7. Cac ten rieng can giu nguyen.\n"
            "8. Tu long, meme, cau noi an y can dich theo ngu canh.\n"
            "   Neu la noi dung game tieng Trung, can nhan dien thuat ngu game, gacha, tu long, va cau bi cat qua line break.\n"
            "9. Phong cach dich phu hop cho video ngan/phim/TikTok.\n"
            "10. Cac luu y de ban dich khong bi roi rac.\n\n"
            "Output phai la JSON hop le:\n"
            "{\n"
            '  "summary": "...",\n'
            '  "setting": "...",\n'
            '  "characters": [],\n'
            '  "relationship": "...",\n'
            '  "tone": "...",\n'
            '  "vietnamese_pronouns": "...",\n'
            '  "names_to_keep": [],\n'
            '  "slang_notes": [],\n'
            '  "translation_style": "...",\n'
            '  "important_context": []\n'
            "}\n\n"
            "Khong dich SRT o buoc nay. Chi phan tich ngu canh.\n\n"
            f"SOURCE_LANGUAGE: {source_language or 'auto'}\n"
            f"TARGET_LANGUAGE: {target_language}\n\n"
            f"NOI DUNG SRT:\n{compacted_srt}"
        )
        available_models = set(self.get_available_groq_models(logger=logger))
        models = [
            model
            for model in get_model_fallback_list(self.config, purpose="context")
            if model and (not available_models or model in available_models)
        ]
        if not models:
            models = [model for model in get_model_fallback_list(self.config, purpose="context") if model]
        tried: set[str] = set()
        errors_by_model: dict[str, int] = {}
        while True:
            model = select_next_available_model(models, tried, self.model_cooldowns)
            if model is None:
                heuristic = _heuristic_context(_parse_srt_like(full_srt, strict=False))
                cache_translation_result(cache_path, {"model": "", "context": heuristic, "heuristic": True})
                self._log(logger, "[groq] context_all_models_failed heuristic_context=true")
                return heuristic
            try:
                raw, _usage = self._chat_completion(
                    model=model,
                    system_prompt="Ban la AI phan tich ngu canh subtitle video. Chi tra JSON hop le.",
                    user_prompt=prompt,
                )
                parsed = self._parse_context_json(raw)
                self.last_context_model = model
                cache_translation_result(cache_path, {"model": model, "context": parsed})
                self._log(logger, f"[groq] context_created model={model}")
                return parsed
            except GroqRateLimitError as exc:
                tried.add(model)
                errors_by_model[model] = errors_by_model.get(model, 0) + 1
                info = handle_groq_rate_limit(exc)
                cooldown_model(
                    self.model_cooldowns,
                    model,
                    seconds=info["retry_after_seconds"] or self.config.cooldown_model_after_429_seconds,
                )
                self._log(logger, f"[groq] context_model_switch old={model} reason=429")
            except Exception as exc:
                errors_by_model[model] = errors_by_model.get(model, 0) + 1
                if errors_by_model[model] >= self.config.switch_model_after_consecutive_errors:
                    tried.add(model)
                self._log(logger, f"[groq] context_model_failed model={model} reason={exc}")

    def _translate_context_batch(
        self,
        batch: ContextBatch,
        global_context: dict[str, Any],
        previous_translation_summary: str,
        source_language: str,
        target_language: str,
        *,
        available_models: list[str],
        logger: Any = None,
    ) -> tuple[str, dict[str, Any]]:
        batch_size = len(batch.blocks)
        source_srt = _blocks_to_srt(batch.blocks)
        batch_key = hashlib.sha256(
            json.dumps(
                {
                    "batch_id": batch.batch_id,
                    "source_srt": source_srt,
                    "source_language": source_language,
                    "target_language": target_language,
                    "mode": self.config.translation_mode,
                    "prompt_version": self.config.prompt_version,
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        batch_cache_path = self.cache_root / "batch_cache" / f"{batch_key}.json"
        batch_cache_path.parent.mkdir(parents=True, exist_ok=True)
        cached = load_cached_translation(batch_cache_path) if self.config.use_translation_cache else None
        if cached and cached.get("translated_srt"):
            validation = validate_translated_srt(batch.blocks, str(cached.get("translated_srt") or ""))
            if validation.passed:
                self.last_model_used = str(cached.get("model") or "")
                self._log(logger, f"[groq] batch_cache_hit batch={batch.batch_id} model={self.last_model_used}")
                return str(cached.get("translated_srt") or ""), {
                    "batch_id": batch.batch_id,
                    "sequence": batch.sequence,
                    "model": self.last_model_used,
                    "used_cache": True,
                    "log_entries": cached.get("log_entries") or [],
                    "usage": cached.get("usage") or {},
                    "elapsed_seconds": 0.0,
                }
        models = self._ordered_translation_models(available_models, source_language, target_language)
        model_error_count: dict[str, int] = {}
        tried_models: set[str] = set()
        log_entries: list[dict[str, Any]] = []
        current_blocks = list(batch.blocks)
        current_batch_size = batch_size
        attempt = 0
        while True:
            model = select_next_available_model(models, tried_models, self.model_cooldowns)
            if model is None:
                if current_batch_size > self.config.min_batch_size:
                    current_batch_size = max(self.config.min_batch_size, current_batch_size // 2)
                    raise GroqInvalidResponseError(
                        f"Tat ca model Groq deu loi cho {batch.batch_id}; can split smaller {current_batch_size}"
                    )
                raise GroqNeedReviewError(f"Khong con model Groq kha dung cho {batch.batch_id}")
            attempt += 1
            started = time.monotonic()
            prompt = self._batch_translation_prompt(
                current_batch=current_blocks,
                global_context=global_context,
                previous_translation_summary=previous_translation_summary,
                source_language=source_language,
                target_language=target_language,
            )
            self._log(
                logger,
                f"[groq] batch={batch.batch_id} seq={batch.sequence}/{batch.total_batches} "
                f"model={model} size={len(current_blocks)} retry={attempt}",
            )
            try:
                translated_srt, usage = self._chat_completion(
                    model=model,
                    system_prompt=(
                        "Ban la AI dich phu de video chuyen nghiep. "
                        "Ban dich hoi thoai phim/video/TikTok sang tieng Viet theo dung ngu canh. "
                        "Ban uu tien sat nghia va dung y nhan vat hon toc do. "
                        "Ban phai giu nguyen format SRT."
                    ),
                    user_prompt=prompt,
                )
                validation = validate_translated_srt(current_blocks, translated_srt)
                if not validation.passed and self.config.auto_repair_batches:
                    repaired = repair_translated_srt_format(current_blocks, translated_srt)
                    repaired_validation = validate_translated_srt(current_blocks, repaired)
                    if repaired_validation.passed:
                        translated_srt = repaired
                        validation = repaired_validation
                if validation.passed:
                    elapsed = max(0.001, time.monotonic() - started)
                    self.last_model_used = model
                    batch_payload = {
                        "translated_srt": translated_srt,
                        "model": model,
                        "usage": usage,
                        "log_entries": log_entries,
                    }
                    cache_translation_result(batch_cache_path, batch_payload)
                    return translated_srt, {
                        "batch_id": batch.batch_id,
                        "sequence": batch.sequence,
                        "model": model,
                        "used_cache": False,
                        "usage": usage,
                        "elapsed_seconds": elapsed,
                        "log_entries": log_entries,
                    }
                model_error_count[model] = model_error_count.get(model, 0) + 1
                log_entries.append(
                    {
                        "event": "validation_failed",
                        "batch_id": batch.batch_id,
                        "model": model,
                        "errors": validation.errors,
                        "attempt": attempt,
                        "timestamp": time.time(),
                    }
                )
                self._log(logger, f"[groq] batch={batch.batch_id} model={model} invalid_srt={validation.errors}")
                if model_error_count[model] >= self.config.switch_model_after_consecutive_errors:
                    tried_models.add(model)
                    new_model = fallback_to_next_model(models, tried_models, self.model_cooldowns) or ""
                    log_model_switch(
                        log_entries,
                        batch_id=batch.batch_id,
                        old_model=model,
                        new_model=new_model,
                        reason="invalid_srt",
                        error_count=model_error_count[model],
                        batch_size=len(current_blocks),
                        retry_count=attempt,
                        status="switch",
                    )
            except GroqRateLimitError as exc:
                model_error_count[model] = model_error_count.get(model, 0) + 1
                info = handle_groq_rate_limit(exc)
                cooldown_model(
                    self.model_cooldowns,
                    model,
                    seconds=info["retry_after_seconds"] or self.config.cooldown_model_after_429_seconds,
                )
                tried_models.add(model)
                new_model = fallback_to_next_model(models, tried_models, self.model_cooldowns) or ""
                self._log(logger, f"[groq] batch={batch.batch_id} 429 model={model} next={new_model}")
                log_model_switch(
                    log_entries,
                    batch_id=batch.batch_id,
                    old_model=model,
                    new_model=new_model,
                    reason="429",
                    error_count=model_error_count[model],
                    batch_size=len(current_blocks),
                    retry_count=attempt,
                    status="cooldown",
                )
            except GroqRequestTooLargeError:
                model_error_count[model] = model_error_count.get(model, 0) + 1
                self._log(logger, f"[groq] batch={batch.batch_id} 413 model={model} size={len(current_blocks)}")
                if len(current_blocks) > self.config.min_batch_size:
                    smaller_batches = split_srt_into_context_batches(
                        current_blocks,
                        max(self.config.min_batch_size, len(current_blocks) // 2),
                        0,
                        max_chars=max(1000, self.config.batch_max_chars // 2),
                    )
                    translated_blocks: list[SrtBlock] = []
                    for nested in smaller_batches:
                        nested_srt, _nested_meta = self._translate_context_batch(
                            nested,
                            global_context,
                            previous_translation_summary,
                            source_language,
                            target_language,
                            available_models=available_models,
                            logger=logger,
                        )
                        translated_blocks.extend(validate_translated_srt(nested.blocks, nested_srt).translated_blocks)
                    return _blocks_to_srt(translated_blocks), {
                        "batch_id": batch.batch_id,
                        "sequence": batch.sequence,
                        "model": model,
                        "used_cache": False,
                        "usage": {},
                        "elapsed_seconds": 0.0,
                        "log_entries": log_entries,
                        "split_smaller": True,
                    }
                if model_error_count[model] >= self.config.switch_model_after_consecutive_errors:
                    tried_models.add(model)
            except GroqTimeoutError:
                model_error_count[model] = model_error_count.get(model, 0) + 1
                self._log(logger, f"[groq] batch={batch.batch_id} timeout model={model}")
                if model_error_count[model] >= self.config.switch_model_after_consecutive_errors:
                    tried_models.add(model)
            except Exception as exc:
                model_error_count[model] = model_error_count.get(model, 0) + 1
                self._log(logger, f"[groq] batch={batch.batch_id} model={model} error={exc}")
                if model_error_count[model] >= self.config.switch_model_after_consecutive_errors:
                    tried_models.add(model)
            if attempt >= self.config.max_retry_per_batch and model in tried_models:
                break
        raise GroqNeedReviewError(f"Groq khong dich duoc batch {batch.batch_id} sau fallback.")

    def _compact_context_srt(self, full_srt: str) -> str:
        cleaned = _strip_markdown_fences(full_srt).strip()
        if len(cleaned) <= self.config.context_max_chars:
            return cleaned
        blocks = _parse_srt_like(cleaned, strict=False)
        if not blocks:
            return cleaned[: self.config.context_max_chars]
        total = len(blocks)
        selected = [*blocks[: min(40, total)]]
        middle_start = max(0, total // 2 - 20)
        selected.extend(blocks[middle_start : middle_start + 40])
        selected.extend(blocks[max(0, total - 40) :])
        deduped = list(dict.fromkeys(block.to_srt_block() for block in selected))
        compacted = "\n\n".join(deduped)
        return compacted[: self.config.context_max_chars]

    def _ordered_translation_models(
        self,
        available_models: list[str],
        source_language: str,
        target_language: str,
    ) -> list[str]:
        available = set(available_models or [])
        target_code = normalize_language_code(target_language)
        if target_code == "vi":
            ordered = [
                *self.config.quality_models,
                *self.config.balanced_models,
                *self.config.fast_models,
                *self.config.fallback_models,
            ]
        else:
            ordered = get_model_fallback_list(self.config)
        if self.primary_model and target_code != "vi":
            ordered = [self.primary_model, *ordered]
        return [
            model
            for model in dict.fromkeys(item.strip() for item in ordered if item and item.strip())
            if not available or model in available
        ]

    def _batch_translation_prompt(
        self,
        *,
        current_batch: list[SrtBlock],
        global_context: dict[str, Any],
        previous_translation_summary: str,
        source_language: str,
        target_language: str,
    ) -> str:
        return (
            f"Hay dich batch SRT duoi day sang {target_language}.\n\n"
            "QUAN TRONG:\n"
            "Dich cham va can than duoc uu tien hon dich nhanh.\n"
            "Ban phai dua vao GLOBAL_CONTEXT va PREVIOUS_TRANSLATION_SUMMARY de hieu toan bo cuoc tro chuyen.\n"
            "Khong duoc dich tung dong doc lap nhu Google Dich.\n"
            "do not translate each subtitle line in isolation; hay doc lien mach neu cau bi cat qua line break.\n"
            "Cau sau phai bam cau truoc.\n"
            "Xung ho phai nhat quan.\n"
            "Giong dieu phai phu hop nhan vat va tinh huong.\n\n"
            f"{CHINESE_GAME_TRANSLATION_GUIDANCE}\n"
            f"GLOBAL_CONTEXT:\n{json.dumps(global_context, ensure_ascii=False, indent=2)}\n\n"
            f"PREVIOUS_TRANSLATION_SUMMARY:\n{previous_translation_summary or '(bat dau video)'}\n\n"
            f"SOURCE_LANGUAGE:\n{source_language}\n\n"
            f"TARGET_LANGUAGE:\n{target_language}\n\n"
            f"CURRENT_BATCH_SRT:\n{_blocks_to_srt(current_batch)}\n\n"
            "QUY TAC DICH:\n"
            "1. Giu nguyen so thu tu subtitle.\n"
            "2. Giu nguyen timestamp.\n"
            "3. Chi dich noi dung thoai.\n"
            "4. Khong thay doi dong thoi gian.\n"
            "5. Khong them giai thich.\n"
            "6. Khong them markdown.\n"
            "7. Khong bo sot cau.\n"
            "8. Khong gop sai block.\n"
            "9. Khong tach sai block.\n"
            "10. Dich tu nhien nhu loi thoai phim tieng Viet.\n"
            "11. Dich sat nghia nhung khong word-by-word.\n"
            "12. Neu cau qua dai, rut gon cho de doc phu de nhung van du y.\n"
            "13. Neu co tu long, meme, mia mai, an y thi dich theo nghia thuc te trong ngu canh.\n"
            "14. Neu la ten rieng, giu nguyen.\n"
            "15. Neu cau goc ngan, ban dich cung nen ngan.\n"
            "16. Khong dung van phong cung nhu Google Dich.\n"
            "17. Giu xung ho nhat quan tu dau den cuoi.\n"
            "18. Khong doi nghia nhan vat dang noi.\n"
            "19. Khong lam mat cam xuc cau thoai.\n"
            "20. Khong dich qua dai gay kho doc phu de.\n\n"
            "QUY TAC SEMANTIC ANCHORS CHO VIDEO LONG TIENG:\n"
            "21. Luon giu chu the, hanh dong, doi tuong, ten rieng, con so, thoi gian, phu dinh, cau hoi, cau lenh va punchline.\n"
            "22. Chi bo filler nhu yo/okay/uh/ah/lap vo nghia; khong bo action/object de lam cau ngan.\n"
            "23. 'hold my poodle' phai con y giu poodle; 'Santa's coming' phai con y Santa/Noel toi.\n"
            "24. Neu can rut gon, rut gon cach noi truoc; khong tao cau cut mat nghia nhu 'Khong e' hay '10 gio sang mai 10 gio sang mai'.\n\n"
            "OUTPUT:\n"
            "Chi tra ve SRT da dich cua CURRENT_BATCH.\n"
            "Khong giai thich.\n"
            "Khong ghi chu.\n"
            "Khong markdown."
        )

    def _chat_completion(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[str, dict[str, Any]]:
        try:
            response = requests.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.0,
                    "max_tokens": 8192,
                },
                timeout=(15, self.config.request_timeout),
            )
        except requests.Timeout as exc:
            raise GroqTimeoutError(f"Groq timeout model={model}") from exc
        except requests.RequestException as exc:
            raise GroqTranslationError(f"Groq network error model={model}: {exc}") from exc
        if response.status_code >= 400:
            self._raise_api_error(response, model=model)
        try:
            data = response.json()
        except ValueError as exc:
            raise GroqInvalidResponseError(f"Groq non-JSON envelope model={model}") from exc
        content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
        if not str(content or "").strip():
            raise GroqInvalidResponseError(f"Groq empty content model={model}")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return str(content or ""), usage

    def _raise_api_error(self, response: requests.Response, *, model: str) -> None:
        body = str(response.text or "")[:1000]
        lower = body.casefold()
        retry_after = 0
        try:
            retry_after = int(response.headers.get("retry-after", "0") or "0")
        except Exception:
            retry_after = 0
        if response.status_code == 429 or any(
            marker in lower
            for marker in (
                "rate limit",
                "rate_limit_exceeded",
                "quota",
                "too many requests",
                "rpm",
                "rpd",
                "tpm",
                "tpd",
            )
        ):
            raise GroqRateLimitError(
                f"Groq 429/rate limit model={model}: {body}",
                retry_after_seconds=retry_after or self.config.cooldown_model_after_429_seconds,
            )
        if response.status_code == 413 or any(
            marker in lower
            for marker in (
                "request entity too large",
                "context length",
                "prompt too large",
                "input tokens too large",
            )
        ):
            raise GroqRequestTooLargeError(f"Groq 413/context too large model={model}: {body}")
        if response.status_code in {408, 504} or "timeout" in lower:
            raise GroqTimeoutError(f"Groq timeout model={model}: {body}")
        if response.status_code in {404, 503} or "model" in lower and ("unavailable" in lower or "not found" in lower):
            raise GroqModelUnavailableError(f"Groq model unavailable model={model}: {body}")
        raise GroqTranslationError(f"Groq HTTP {response.status_code} model={model}: {body}")

    def _parse_context_json(self, content: str) -> dict[str, Any]:
        cleaned = _strip_markdown_fences(content)
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            cleaned = cleaned[start : end + 1]
        try:
            data = json.loads(cleaned)
        except Exception as exc:
            raise GroqInvalidResponseError(f"Groq context JSON invalid: {exc}") from exc
        if not isinstance(data, dict):
            raise GroqInvalidResponseError("Groq context JSON is not object")
        normalized = {
            "summary": str(data.get("summary") or ""),
            "setting": str(data.get("setting") or ""),
            "characters": data.get("characters") if isinstance(data.get("characters"), list) else [],
            "relationship": str(data.get("relationship") or ""),
            "tone": str(data.get("tone") or ""),
            "vietnamese_pronouns": str(data.get("vietnamese_pronouns") or ""),
            "names_to_keep": data.get("names_to_keep") if isinstance(data.get("names_to_keep"), list) else [],
            "slang_notes": data.get("slang_notes") if isinstance(data.get("slang_notes"), list) else [],
            "translation_style": str(data.get("translation_style") or ""),
            "important_context": data.get("important_context")
            if isinstance(data.get("important_context"), list)
            else [],
        }
        return normalized

    def _run_key(self, blocks: list[SrtBlock], source_language: str, target_language: str) -> str:
        payload = {
            "blocks": [
                {
                    "index": block.index,
                    "start_ms": block.start_ms,
                    "end_ms": block.end_ms,
                    "text": block.text,
                }
                for block in blocks
            ],
            "source_language": source_language,
            "target_language": target_language,
            "base_url": self.base_url,
            "primary_model": self.primary_model,
            "translation_mode": self.config.translation_mode,
            "batch_size": self.config.batch_size,
            "batch_overlap": self.config.batch_overlap,
            "prompt_version": self.config.prompt_version,
        }
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

    def _log(self, callback: Any, message: str) -> None:
        if callable(callback):
            callback(message)


def create_translation_context(
    full_srt: str,
    source_language: str,
    target_language: str,
    *,
    service: GroqTranslationService | None = None,
    config: GroqTranslationConfig | None = None,
    on_log: Any = None,
) -> dict[str, Any]:
    runtime = service or GroqTranslationService(config or load_groq_config())
    return runtime.create_translation_context(full_srt, source_language, target_language, logger=on_log)


def translate_srt_batch_with_groq(
    current_batch: str,
    global_context: dict[str, Any],
    previous_translation_summary: str,
    source_language: str,
    target_language: str,
    model: str,
    *,
    service: GroqTranslationService | None = None,
    config: GroqTranslationConfig | None = None,
) -> str:
    runtime = service or GroqTranslationService(config or load_groq_config(overrides={"primary_model": model}))
    blocks = _parse_srt_like(current_batch, strict=True)
    batch = ContextBatch(batch_id="adhoc_batch", sequence=1, total_batches=1, blocks=blocks, core_start=0)
    translated, _meta = runtime._translate_context_batch(
        batch,
        global_context,
        previous_translation_summary,
        source_language,
        target_language,
        available_models=runtime.get_available_groq_models(),
    )
    return translated


def translate_full_srt_with_groq(
    source_srt_content: str,
    *,
    source_language: str,
    target_language: str = "vi",
    service: GroqTranslationService | None = None,
    config: GroqTranslationConfig | None = None,
    on_log: Any = None,
) -> str:
    runtime = service or GroqTranslationService(config or load_groq_config())
    return runtime.translate_full_srt_with_groq(
        source_srt_content,
        source_language=source_language,
        target_language=target_language,
        on_log=on_log,
    )
