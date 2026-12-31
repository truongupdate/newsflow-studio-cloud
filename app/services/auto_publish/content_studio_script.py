"""Bridge Auto Publish script generation to Content Studio's ScriptService.

The provider/model/key Auto Publish uses MUST match what the user picked in the
global ``Settings → AI provider`` panel — same provider Content Studio + Video
Studio talk to. Those values live under ``ai.*`` keys in the SQLite settings
table (e.g. ``ai.provider``, ``ai.openai_api_key``, ``ai.ai_router_model``,
``ai.temperature``). Reading from ``studio.script.*`` was wrong and made AP
silently fall back to the localhost AI Router default — which is why the user
saw "kiro/claude-opus-4.8" instead of their configured GPT-4.

This module reads ``ai.*`` directly (sync, no asyncio loop needed for AP's
worker thread) and constructs the same provider class Studio uses.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass
from typing import Any

from app.services.auto_publish.studio_settings_reader import _candidate_db_paths, _deserialize
from app.services.auto_publish.narration_sanitizer import sanitize_article_text_for_script
from app.services.auto_publish.script_timing import (
    clamp_narration_seconds,
    narration_word_range,
    target_narration_words,
)
from app_newsflow_legacy.core.constants import (
    DEFAULT_AI_9ROUTER_BASE_URL,
    DEFAULT_AI_9ROUTER_MODEL,
    DEFAULT_AI_ROUTER_BASE_URL,
    DEFAULT_AI_ROUTER_MODEL,
    ScriptDuration,
)
from app_newsflow_legacy.services.providers.ai_provider import (
    AI9RouterResponsesProvider,
    ClaudeProvider,
    GeminiProvider,
    OpenAICompatibleProvider,
    OpenAIProvider,
)
from app_newsflow_legacy.services.script_service import ScriptService

logger = logging.getLogger(__name__)


@dataclass
class _ArticleForScript:
    title: str
    content: str
    language: str = "vi"


def _run_async(coro):
    """Run an async coro from a sync context (AP runs on a worker thread)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    result: dict[str, Any] = {}

    def worker() -> None:
        try:
            result["value"] = asyncio.run(coro)
        except Exception as exc:
            result["error"] = exc

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join()
    if "error" in result:
        raise result["error"]
    return result.get("value")


def _load_ai_settings() -> dict[str, Any]:
    """Read every ``ai.*`` setting from the SQLite settings table.

    Same source the Settings tab writes to and that Studio's
    ``_resolve_ai_overrides`` reads from. Returns ``{}`` on any error so the
    caller can fall back to defaults.
    """
    import sqlite3

    db_path = next((p for p in _candidate_db_paths() if p.exists()), None)
    if db_path is None:
        return {}
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT key, value, type FROM settings WHERE key LIKE 'ai.%'"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning("Auto Publish: failed to read ai.* settings: %s", exc)
        return {}
    return {
        row["key"]: _deserialize(row["value"], row["type"] or "str") for row in rows
    }


def _ai_text(ai_settings: dict[str, Any], key: str, default: str = "") -> str:
    value = ai_settings.get(key)
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def _ai_float(ai_settings: dict[str, Any], key: str, default: float) -> float:
    value = ai_settings.get(key)
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _build_provider(ai_settings: dict[str, Any]):
    """Construct the same provider Studio's ``_resolve_ai_overrides`` would.

    The active provider name comes from ``ai.provider``. Per-provider key /
    model / base_url use the matching ``ai.<provider>_*`` rows. Temperature is
    shared across providers via ``ai.temperature``.
    """
    active = _ai_text(ai_settings, "ai.provider", "ai_router").lower()
    temperature = _ai_float(ai_settings, "ai.temperature", 0.4)

    if active == "openai":
        api_key = _ai_text(ai_settings, "ai.openai_api_key", "")
        if not api_key:
            raise ValueError("ai.openai_api_key is empty — open Settings → AI provider and add it")
        return OpenAIProvider(
            api_key,
            model=_ai_text(ai_settings, "ai.openai_model", "gpt-4o-mini"),
            temperature=temperature,
        )

    if active == "gemini":
        api_key = _ai_text(ai_settings, "ai.gemini_api_key", "")
        if not api_key:
            raise ValueError("ai.gemini_api_key is empty — open Settings → AI provider and add it")
        return GeminiProvider(
            api_key,
            model=_ai_text(ai_settings, "ai.gemini_model", "gemini-2.5-flash"),
            temperature=temperature,
        )

    if active == "claude":
        api_key = _ai_text(ai_settings, "ai.claude_api_key", "")
        if not api_key:
            raise ValueError("ai.claude_api_key is empty — open Settings → AI provider and add it")
        return ClaudeProvider(
            api_key,
            model=_ai_text(ai_settings, "ai.claude_model", "claude-3-5-sonnet-latest"),
            temperature=temperature,
        )

    if active == "ai_9router":
        return AI9RouterResponsesProvider(
            base_url=_ai_text(
                ai_settings, "ai.ai_9router_base_url", DEFAULT_AI_9ROUTER_BASE_URL
            ),
            api_key=_ai_text(ai_settings, "ai.ai_9router_api_key", ""),
            model=_ai_text(ai_settings, "ai.ai_9router_model", DEFAULT_AI_9ROUTER_MODEL),
            temperature=temperature,
        )

    if active == "ollama":
        return OpenAICompatibleProvider(
            base_url=_ai_text(
                ai_settings, "ai.ollama_base_url", "http://localhost:11434/v1"
            ),
            api_key=None,
            model=_ai_text(ai_settings, "ai.ollama_model", "qwen3:4b"),
            name="ollama",
            temperature=temperature,
        )

    if active == "openrouter":
        return OpenAICompatibleProvider(
            base_url=_ai_text(
                ai_settings, "ai.openrouter_base_url", "https://openrouter.ai/api/v1"
            ),
            api_key=_ai_text(ai_settings, "ai.openrouter_api_key", "") or None,
            model=_ai_text(ai_settings, "ai.openrouter_model", "openai/gpt-4o-mini"),
            name="openrouter",
            temperature=temperature,
        )

    # Default / "ai_router": local AI Router proxy (often keyless).
    return OpenAICompatibleProvider(
        base_url=_ai_text(
            ai_settings, "ai.ai_router_base_url", DEFAULT_AI_ROUTER_BASE_URL
        ),
        api_key=_ai_text(ai_settings, "ai.ai_router_api_key", "") or None,
        model=_ai_text(ai_settings, "ai.ai_router_model", DEFAULT_AI_ROUTER_MODEL),
        name="ai_router",
        temperature=temperature,
    )


def build_content_studio_ai_provider():
    """Build the provider selected in the shared Studio AI settings."""
    return _build_provider(_load_ai_settings())


def generate_script_with_content_studio(
    *,
    article: dict[str, Any],
    analysis: dict[str, Any],
    script_cfg: dict[str, Any],
    studio_settings: dict[str, Any],
    duration: int,
) -> dict[str, str]:
    """Generate one script via Content Studio's validated ScriptService.

    Provider config is taken from the global ``Settings → AI provider`` panel
    (the ``ai.*`` keys), not from ``studio.script.*`` — that's how Studio +
    Content Studio resolve providers, and AP must match so the same key the
    user pasted in Settings is the one calling the API.

    Custom prompt overrides come from either the AP dialog
    (``script_cfg.custom_instructions``) or Studio's ``studio.script.prompt``.
    """
    title = str(
        article.get("title")
        or script_cfg.get("title")
        or analysis.get("topic")
        or "News update"
    ).strip()
    content = sanitize_article_text_for_script(
        title=title,
        summary=str(article.get("summary") or ""),
        body=str(article.get("body") or ""),
        content=str(article.get("content") or ""),
        description=str(analysis.get("description") or ""),
    )
    if not content:
        raise ValueError("Content Studio script generation needs article body text")

    language = str(
        script_cfg.get("language") or article.get("language") or "vi"
    ).strip() or "vi"
    target_seconds = clamp_narration_seconds(duration)
    minimum_words, maximum_words = narration_word_range(target_seconds)
    target_words = target_narration_words(target_seconds)

    # Fold AP dialog knobs (must/avoid/banned/audience/tone/max_words) into the
    # custom_prompt so they actually reach ScriptService — previously they were
    # only honored by the legacy fallback path, which meant users tweaking
    # "tránh nhắc tới" / "cấm tuyệt đối" in the dialog saw no effect when
    # inherit_from_studio was on (the default).
    ap_extras: list[str] = []
    if script_cfg.get("tone"):
        ap_extras.append(f"Giọng điệu yêu cầu: {script_cfg['tone']}.")
    if script_cfg.get("audience"):
        ap_extras.append(f"Đối tượng người xem: {script_cfg['audience']}.")
    if script_cfg.get("max_words"):
        ap_extras.append(
            f"Tuyệt đối không vượt quá {max(90, int(script_cfg['max_words']))} từ tổng cộng."
        )
    if script_cfg.get("must_keywords"):
        ap_extras.append(
            f"Phải nhắc tới các từ khóa sau khi có trong bài: {script_cfg['must_keywords']}."
        )
    if script_cfg.get("avoid_keywords"):
        ap_extras.append(
            f"Tránh nhắc tới: {script_cfg['avoid_keywords']}."
        )
    if script_cfg.get("banned_words"):
        ap_extras.append(
            f"Cấm tuyệt đối các từ/cụm sau: {script_cfg['banned_words']}."
        )
    if script_cfg.get("include_cta") is False:
        ap_extras.append("Không thêm call-to-action ở kết.")
    if script_cfg.get("include_hashtags") is False:
        ap_extras.append("Không thêm hashtag vào lời đọc.")
    ap_extras.extend(
        [
            f"Kịch bản lời đọc dài khoảng {target_seconds} giây, mục tiêu {target_words} từ, ưu tiên {minimum_words}-{maximum_words} từ và không vượt quá {maximum_words} từ; nếu bài ít thông tin có thể ngắn hơn {minimum_words} từ.",
            "Chuẩn hóa định dạng ngày/tháng thành chữ viết rõ ràng (ví dụ: ngày 23 tháng 8). Viết rõ các đơn vị đo lường và ký hiệu (ví dụ: km -> ki-lô-mét, % -> phần trăm, độ C -> độ C).",
            "Loại bỏ hoàn toàn các liên kết, văn bản điều hướng rác (như tại đây, click vào link, xem thêm theo đường dẫn).",
            "Viết câu ngắn gọn, ngắt nghỉ hợp lý bằng dấu chấm/phẩy để mô hình TTS không bị hụt hơi hoặc đọc vấp.",
            "Phân tách rõ ràng từng bản tin đơn lẻ, mỗi video chỉ chứa 1 chủ đề tin tức duy nhất.",
            "Giữ đủ dữ kiện chính của bài: nhân vật/chủ thể, địa điểm, thời gian, con số quan trọng, diễn biến, tác động hoặc khuyến cáo.",
            "Không thêm câu hỏi, lời kêu gọi hoặc lời kết sáo rỗng nếu bài báo không có.",
            "Không lặp 2-3 câu mở đầu cùng một ý; tiêu đề đã đọc rồi thì câu sau phải thêm dữ kiện mới.",
            "Không dùng câu/cụm đệm rỗng như 'thông tin này', 'tin này đang được chú ý', 'tin sức khỏe này đáng chú ý', 'đang gây quan tâm' nếu không kèm dữ kiện cụ thể.",
            "Ưu tiên dữ kiện nghe được: ai, ở đâu, khi nào, con số nào, diễn biến chính, vì sao đáng chú ý.",
            "Tóm tắt bài báo là phần bắt buộc phải giữ nghĩa: không được bỏ mốc thời gian, chủ thể, số liệu, nguyên nhân, tác động hoặc khuyến cáo đã nêu trong tóm tắt.",
            "Với thuật ngữ dễ đọc sai như World Cup, AI, API, tên nước/đội, hãy viết rõ ràng, nhất quán và tránh nhồi quá nhiều tên riêng trong một câu.",
            "CHỈ DẪN VISUAL: Gợi ý b-roll khớp thời gian thực với kịch bản đọc; yêu cầu Zoom nhẹ (Ken Burns) cho ảnh tĩnh; Headline tóm tắt tối đa 2 dòng (chiếm không quá 20% khung hình dưới).",
        ]
    )

    base_custom = (
        str(
            script_cfg.get("custom_instructions")
            or studio_settings.get("studio.script.prompt")
            or ""
        ).strip()
    )
    custom_prompt = (
        " ".join([base_custom, *ap_extras]).strip() or None
        if (base_custom or ap_extras)
        else None
    )

    ai_settings = _load_ai_settings()
    provider = _build_provider(ai_settings)
    active_name = _ai_text(ai_settings, "ai.provider", "ai_router")
    model_for_record = _ai_text(
        ai_settings, f"ai.{active_name}_model", "studio-script"
    )
    logger.info(
        "Auto Publish: ScriptService routing -> provider=%s model=%s temp=%.2f",
        active_name,
        model_for_record,
        _ai_float(ai_settings, "ai.temperature", 0.4),
    )

    service = ScriptService(provider, None, ai_model=model_for_record)
    variants = _run_async(
        service.generate(
            _ArticleForScript(title=title, content=content, language=language),
            ScriptDuration.CUSTOM,
            n=1,
            target_seconds=target_seconds,
            custom_prompt=custom_prompt,
            persist=False,
        )
    )
    if not variants:
        raise ValueError("Content Studio ScriptService returned no variants")

    result = variants[0]
    narration = result.narration
    return {
        "title": result.title,
        "hook": result.hook,
        "script": narration,
        "caption": result.caption,
        "hashtags": " ".join(result.hashtags),
        "keywords": ", ".join(result.keywords),
        "source": "content_studio",
    }
