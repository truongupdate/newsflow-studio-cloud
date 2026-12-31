from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from app.core.config import AppConfig
from app.core.reup.models import normalize_platform, normalize_tags

logger = logging.getLogger(__name__)

DEFAULT_REUP_METADATA_BASE_URL = "https://api.trannhatcse.tokyo/v1"

# Resolution table for the OpenAI-compatible providers exposed in
# Settings → AI provider. Each entry is (base_url_key, default_base_url,
# api_key_key, model_key, default_model). Gemini / Claude are intentionally
# omitted: their SDKs don't speak the /chat/completions wire format this
# service uses, so we'd silently fail. The user picks one of these in the
# Settings page; falling back to the legacy reup_metadata_* fields keeps
# old profiles working until they switch.
_AI_PROVIDER_PROFILES: dict[str, tuple[str, str, str, str, str]] = {
    "openai": (
        "ai.openai_base_url",
        "https://api.openai.com/v1",
        "ai.openai_api_key",
        "ai.openai_model",
        "gpt-4o-mini",
    ),
    "ai_router": (
        "ai.ai_router_base_url",
        "http://localhost:20128/v1",
        "ai.ai_router_api_key",
        "ai.ai_router_model",
        "auto",
    ),
    "ai_9router": (
        "ai.ai_9router_base_url",
        "https://api.trannhatcse.tokyo/v1",
        "ai.ai_9router_api_key",
        "ai.ai_9router_model",
        "cx/gpt-5.5",
    ),
    "ollama": (
        "ai.ollama_base_url",
        "http://localhost:11434/v1",
        "",  # ollama is keyless
        "ai.ollama_model",
        "qwen3:4b",
    ),
    "openrouter": (
        "ai.openrouter_base_url",
        "https://openrouter.ai/api/v1",
        "ai.openrouter_api_key",
        "ai.openrouter_model",
        "openai/gpt-4o-mini",
    ),
}


def _load_global_ai_settings() -> dict[str, Any]:
    """Read every ``ai.*`` row out of the settings SQLite table.

    This is the SAME table Settings → AI provider writes to and that
    Content Studio / Auto Publish read from in
    ``app.services.auto_publish.content_studio_script._load_ai_settings``.
    Reading it here lets the Reup tab honour the user's global model choice
    instead of always pinning to ``api.trannhatcse.tokyo/cx/gpt-5.5``.

    Returns ``{}`` on any error so callers can fall back cleanly.
    """
    candidates = [Path("data/newsflow.db"), Path.cwd() / "data" / "newsflow.db"]
    db_path = next((p for p in candidates if p.exists()), None)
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
        logger.debug("AIMetadata: failed to read ai.* settings: %s", exc)
        return {}

    def _decode(value: str, type_tag: str) -> Any:
        type_tag = (type_tag or "str").lower()
        if type_tag == "bool":
            return value.strip().lower() in {"true", "1", "yes", "on"}
        if type_tag == "int":
            try:
                return int(value)
            except (TypeError, ValueError):
                return 0
        if type_tag == "float":
            try:
                return float(value)
            except (TypeError, ValueError):
                return 0.0
        if type_tag == "json":
            try:
                return json.loads(value)
            except (ValueError, TypeError):
                return None
        return value

    return {row["key"]: _decode(row["value"], row["type"] or "str") for row in rows}
TITLE_LIMITS = {
    "youtube": 100,
    "tiktok": 150,
    "facebook": 120,
    "facebook-reels": 120,
}
HASHTAG_LIMITS = {
    "youtube": (2, 4),
    "tiktok": (2, 4),
    "facebook": (2, 4),
    "facebook-reels": (2, 4),
}
DESCRIPTION_LIMITS = {
    "youtube": 5000,
    "tiktok": 2200,
    "facebook": 500,
    "facebook-reels": 500,
}


def _strip_inline_hashtags(value: str) -> str:
    text = re.sub(r"(?:^|\s)#[\w\-]+", " ", str(value or ""), flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()

def _truncate_with_ellipsis(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    return text[: limit - 3].rstrip() + "..."
TITLE_FORMULAS = (
    "Số + kết quả cụ thể + thời gian (vd: '3 cách X trong 5 phút')",
    "Tương phản/phủ định (vd: 'Đừng làm X nếu chưa biết Y')",
    "Curiosity gap với entity cụ thể (vd: 'Tại sao [tên cụ thể] lại...')",
    "Tiết lộ/bí mật + lợi ích (vd: 'Bí mật giúp X tăng Y%')",
    "Câu hỏi trực diện vào pain point (vd: 'Bạn có đang... ?')",
)


@dataclass(slots=True)
class AIMetadataResult:
    titles: list[str]
    description: str
    hashtags: list[str]
    hooks: list[str]
    captions: list[str]
    raw: dict[str, Any]


class AIMetadataService:
    """Generate Reup metadata via the AI provider the user picked in Settings.

    Resolution order for base_url / api_key / model:
      1. ``ai.provider`` from the global Settings → AI provider panel (same
         table Content Studio + Auto Publish read). When set, we use the
         matching ``ai.<provider>_*`` rows so the model in this tab matches
         what the rest of the app uses.
      2. Legacy ``reup_metadata_*`` fields on AppConfig (for users who
         configured the Reup tab directly before the Settings panel existed).
      3. ``openai_compatible_*`` AppConfig fields (deeper legacy fallback).
      4. Hard-coded ``api.trannhatcse.tokyo`` only as the absolute last resort.
    """

    def __init__(self, config: AppConfig | None = None, session: requests.Session | None = None):
        self.config = config or AppConfig.load()
        self.session = session or requests.Session()
        # Cache the global settings read once per service instance so we don't
        # hit SQLite on every property access.
        self._ai_settings = _load_global_ai_settings()

    def is_configured(self) -> bool:
        return bool(self.api_key and self.base_url and self.model)

    def _global_provider(self) -> tuple[str, str, str, str, str] | None:
        """Return the active provider's (base_url, key_setting, default_url,
        model_setting, default_model) tuple, or ``None`` if Settings is unset
        or points to a provider we don't speak (Gemini/Claude have their own
        SDK wire formats and bypass this service)."""
        provider = str(self._ai_settings.get("ai.provider") or "").strip().lower()
        if not provider:
            return None
        return _AI_PROVIDER_PROFILES.get(provider)

    @property
    def base_url(self) -> str:
        profile = self._global_provider()
        if profile is not None:
            base_key, default_url, _, _, _ = profile
            url = str(self._ai_settings.get(base_key) or default_url).strip()
            if url:
                return url.rstrip("/")
        return (
            self.config.reup_metadata_base_url
            or self.config.openai_compatible_base_url
            or DEFAULT_REUP_METADATA_BASE_URL
        ).rstrip("/")

    @property
    def api_key(self) -> str:
        profile = self._global_provider()
        if profile is not None:
            _, _, key_setting, _, _ = profile
            if key_setting:
                key = str(self._ai_settings.get(key_setting) or "").strip()
                if key:
                    return key
            else:
                # Keyless provider (e.g. local Ollama). Return a placeholder so
                # is_configured() doesn't reject it; the request still goes out
                # without a real Bearer header (we strip it below in _chat_json).
                return "no-key-needed"
        return (
            self.config.secrets.reup_metadata_api_key
            or self.config.secrets.openai_compatible_api_key
        )

    @property
    def model(self) -> str:
        profile = self._global_provider()
        if profile is not None:
            _, _, _, model_key, default_model = profile
            model = str(self._ai_settings.get(model_key) or default_model).strip()
            if model:
                return model
        return (
            self.config.reup_metadata_model
            or self.config.openai_compatible_model
            or "cx/gpt-5.5"
        )

    def generate_metadata(
        self,
        *,
        platform: str,
        video_path: str,
        transcript: str = "",
        content_type: str = "Tuy chinh",
        language: str = "Tiếng Việt",
        style: str = "Tự nhiên",
        extra_prompt: str = "",
    ) -> AIMetadataResult:
        if not self.is_configured():
            raise RuntimeError("Chua cau hinh AI Metadata API.")
        context = transcript.strip() or self._fallback_context(video_path)
        prompt = self._build_prompt(
            platform=platform,
            file_name=Path(video_path).name,
            content_type=content_type,
            language=language,
            style=style,
            extra_prompt=extra_prompt,
            context=context,
        )
        data = self._chat_json(prompt)
        text = str((((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or "").strip()
        parsed = self._parse_json_response(text)
        return self._normalize_result(parsed, platform=platform)

    def generate_thumbnail_ideas(
        self,
        *,
        platform: str,
        video_path: str,
        transcript: str = "",
        content_type: str = "Tuy chinh",
        language: str = "Tiếng Việt",
        style: str = "Tự nhiên",
        extra_prompt: str = "",
    ) -> dict[str, str]:
        if not self.is_configured():
            raise RuntimeError("Chua cau hinh AI Metadata API.")
        context = transcript.strip() or self._fallback_context(video_path)
        prompt = (
            "Tra ve JSON duy nhat theo schema:\n"
            '{"short_text":"","color_mood":"","layout":"","image_prompt":""}\n'
            "Yeu cau:\n"
            "- short_text <= 6 tu\n"
            "- color_mood mo ta bang tu khoa ngan\n"
            "- layout mo ta bo cuc thumbnail ngan gon\n"
            "- image_prompt la prompt tao anh neu co image API\n"
            f"platform={normalize_platform(platform)}\n"
            f"file_name={Path(video_path).name}\n"
            f"content_type={content_type}\n"
            f"language={language}\n"
            f"style={style}\n"
            f"extra_prompt={extra_prompt}\n"
            f"context:\n{context[:8000]}"
        )
        data = self._chat_json(prompt)
        parsed = self._parse_json_response(
            str((((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or "").strip()
        )
        blacklist_terms = self._blacklist_terms()
        short_text = re.sub(r"\s+", " ", str(parsed.get("short_text") or "")).strip()
        if short_text:
            short_text = " ".join(short_text.split()[:6])
        return {
            "short_text": self._filter_blacklist_text(short_text, blacklist_terms),
            "color_mood": self._filter_blacklist_text(str(parsed.get("color_mood") or "").strip(), blacklist_terms),
            "layout": self._filter_blacklist_text(str(parsed.get("layout") or "").strip(), blacklist_terms),
            "image_prompt": self._filter_blacklist_text(str(parsed.get("image_prompt") or "").strip(), blacklist_terms),
        }

    def _chat_json(self, prompt: str) -> dict[str, Any]:
        payload = {
            "model": self.model,
            "temperature": float(self.config.reup_metadata_temperature or 0.4),
            "max_tokens": int(self.config.reup_metadata_max_tokens or 1200),
            "messages": [
                {"role": "system", "content": "Return strict JSON only."},
                {"role": "user", "content": prompt},
            ],
        }
        # Keyless providers (e.g. local Ollama) signal themselves by returning
        # the "no-key-needed" placeholder from `api_key`; don't send a fake
        # Bearer header in that case — Ollama rejects it.
        headers = {"Content-Type": "application/json"}
        if self.api_key and self.api_key != "no-key-needed":
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            response = self.session.post(
                f"{self.base_url}/chat/completions",
                headers=headers,
                json=payload,
                timeout=90,
            )
        except Exception as exc:
            raise RuntimeError(f"AI Metadata request failed: {exc}") from exc
        self._force_utf8_response(response)
        if response.status_code >= 400:
            raise RuntimeError(f"AI Metadata HTTP {response.status_code}: {response.text[:400]}")
        return self._response_json(response)

    def _force_utf8_response(self, response: requests.Response) -> None:
        content_type = str(getattr(response, "headers", {}).get("content-type") or "").lower()
        if "charset=" not in content_type:
            response.encoding = "utf-8"

    def _response_json(self, response: requests.Response) -> dict[str, Any]:
        text = str(response.text or "").strip()
        if not text:
            raise RuntimeError("AI Metadata khong tra ve JSON hop le.")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        decoder = json.JSONDecoder()
        try:
            obj, _end = decoder.raw_decode(text)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

        try:
            obj = response.json()
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass

        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line == "data: [DONE]":
                continue
            if line.startswith("data:"):
                line = line[5:].strip()
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                return obj
        raise RuntimeError("AI Metadata khong tra ve JSON hop le.")

    def apply_platform_limits(self, title: str, *, platform: str) -> str:
        limit = TITLE_LIMITS.get(normalize_platform(platform), 100)
        title = _strip_inline_hashtags(str(title or ""))
        title = re.sub(r"\s+", " ", title).strip()
        return _truncate_with_ellipsis(title, limit)

    def apply_description_limits(self, description: str, *, platform: str) -> str:
        limit = DESCRIPTION_LIMITS.get(normalize_platform(platform), 500)
        text = _strip_inline_hashtags(str(description or ""))
        text = re.sub(r"\s+", " ", text).strip()
        return _truncate_with_ellipsis(text, limit)

    def dedup_hashtags(self, hashtags: list[str] | str) -> list[str]:
        return normalize_tags(hashtags)

    def create_channel_variants(
        self, base: AIMetadataResult, channels: list[str], *, platform: str
    ) -> dict[str, AIMetadataResult]:
        variants: dict[str, AIMetadataResult] = {}
        for index, channel in enumerate(channels):
            prefix = ["Review", "Goc nhin", "Tong hop", "Ban moi", "Clip hot"][index % 5]
            titles = [self.apply_platform_limits(f"{prefix}: {title}", platform=platform) for title in base.titles]
            tags = self.dedup_hashtags([*base.hashtags, re.sub(r"[^a-zA-Z0-9]+", "", channel)[:20]])
            _, hashtag_max = HASHTAG_LIMITS.get(normalize_platform(platform), (2, 4))
            tags = tags[:hashtag_max]
            description = base.description
            if channel:
                description = f"{base.description}\n\nKenh phu hop: {channel}"
            captions = [f"{caption} | {index + 1}" if caption else caption for caption in base.captions][:3]
            variants[channel] = AIMetadataResult(
                titles=titles,
                description=description,
                hashtags=tags,
                hooks=base.hooks,
                captions=captions,
                raw=base.raw,
            )
        return variants

    def _fallback_context(self, video_path: str) -> str:
        source = Path(video_path)
        candidates = [
            source.with_suffix(".srt"),
            source.with_suffix(".vtt"),
            source.with_suffix(".ass"),
            source.with_suffix(".ssa"),
            source.with_suffix(".txt"),
            source.with_suffix(".transcript.txt"),
        ]
        for candidate in candidates:
            if candidate.exists():
                text = candidate.read_text(encoding="utf-8", errors="ignore")
                cleaned = self._clean_transcript_text(text)
                if cleaned:
                    return cleaned[:12000]
        return source.stem

    def _build_prompt(
        self,
        *,
        platform: str,
        file_name: str,
        content_type: str,
        language: str,
        style: str,
        extra_prompt: str,
        context: str,
    ) -> str:
        blacklist = str(self.config.reup_metadata_blacklist or "").strip()
        normalized_platform = normalize_platform(platform)
        title_limit = TITLE_LIMITS.get(normalized_platform, 100)
        hashtag_min, hashtag_max = HASHTAG_LIMITS.get(normalized_platform, (2, 4))
        platform_rules = self._platform_rules(normalized_platform, title_limit)
        formulas = "\n".join(f"  + {item}" for item in TITLE_FORMULAS)
        return (
            "Tao metadata video chuan SEO/discovery cho tung nen tang dang JSON voi schema:\n"
            '{"titles":[""],"description":"","hashtags":[""],"hooks":[""],"captions":[""]}\n'
            f"platform={normalized_platform}\n"
            f"file_name={file_name}\n"
            f"content_type={content_type}\n"
            f"language={language}\n"
            f"style={style}\n"
            f"blacklist={blacklist}\n"
            f"extra_prompt={extra_prompt}\n"
            "Yeu cau chung:\n"
            "- 5 titles, moi title dung 1 trong cac cong thuc duoi day, khong title chung chung kieu 'Review hay nhat':\n"
            f"{formulas}\n"
            f"- title <= {title_limit} ky tu, front-load tu khoa quan trong nhat trong 60 ky tu dau\n"
            "- 1 description: dong dau BAT BUOC la hook (cau hoi/so lieu/loi hua), khong phai cau gioi thieu chung\n"
            f"- {hashtag_min}-{hashtag_max} hashtags niche + on-trend, khong lap, khong dung tag chung chung (#fyp #viral #trending) tru khi platform yeu cau\n"
            "- 3 hooks dang 1 cau ngan duoi 12 tu, dung de mo dau video\n"
            "- 3 captions ngan dung cho overlay/share\n"
            "- Output JSON thuan, khong giai thich, khong markdown\n"
            f"Quy tac rieng cho {normalized_platform}:\n"
            f"{platform_rules}\n"
            f"context:\n{context[:12000]}"
        )

    def _platform_rules(self, platform: str, title_limit: int) -> str:
        if platform == "youtube":
            return (
                "- Official limits: title <= 100 ky tu, description <= 5000 ky tu\n"
                "- Title: front-load keyword chinh trong 60 ky tu dau de hien tren feed/search mobile\n"
                "- Description: 2-3 dong dau = hook + value + CTA (xem het, subscribe), phan con lai co the dai hon nhung khong nhieu chu thua\n"
                "- Co the them timestamp 00:00 neu video dai\n"
                "- Hashtag dat cuoi description, uu tien 2-4 tag niche; avoid excessive tags vi YouTube coi day la spam risk\n"
                "- Tags chi ho tro loi sai chinh ta; title + thumbnail + description moi la metadata chinh\n"
                "- Tone chuyen nghiep nhung gan gui, tranh clickbait qua lo"
            )
        if platform == "tiktok":
            return (
                "- Official Direct Post caption/title max: 2200 UTF-16 runes\n"
                "- Caption ngan, giong noi tu nhien nhu noi chuyen, viet thuong, co the dung emoji vua phai\n"
                "- Hook trong 1-2 giay dau cuc ky quan trong, title cung phai la hook luon\n"
                "- Hashtag it ma chuan niche, KHONG spam tag chung\n"
                "- Tranh tu chinh thong/quang cao, uu tien tu khoa cong dong dang dung\n"
                f"- Title co the toi {title_limit} ky tu nhung dat hieu qua nhat la 50-80 ky tu"
            )
        if platform in {"facebook-reels", "facebook"}:
            return (
                "- Hook cam xuc hoac to mo o cau dau, mobile feed chi hien 2-3 dong dau\n"
                "- Caption ngan gon, co the chia dong de de doc tren mobile\n"
                "- Hashtag 2-4 tag co chon loc: uu tien tag tin tuc + tag cu the theo chu de/nhan vat/dia diem\n"
                "- Khong spam tag rac (#fyp #viral #trending); uu tien tag tieng Viet, khong dau, dung ngu canh\n"
                "- Title khong nhoi hashtag; neu can chi them toi da 1-2 hashtag cuoi title\n"
                "- Co the them 1 cau hoi cuoi caption de tang comment/engagement\n"
                "- Tranh link ngoai trong caption (thuat toan giam reach)"
            )
        return "- Toi uu cho mobile feed, hook manh cau dau, hashtag niche"

    def _parse_json_response(self, text: str) -> dict[str, Any]:
        if not text:
            raise RuntimeError("AI Metadata khong tra ve noi dung.")
        raw = text.strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
            if not match:
                raise RuntimeError("AI Metadata khong tra ve JSON hop le.") from exc
            return json.loads(match.group(0))

    def _normalize_result(self, payload: dict[str, Any], *, platform: str) -> AIMetadataResult:
        normalized_platform = normalize_platform(platform)
        blacklist_terms = self._blacklist_terms()
        titles = [
            self._filter_blacklist_text(self.apply_platform_limits(item, platform=normalized_platform), blacklist_terms)
            for item in (payload.get("titles") or [])
            if str(item).strip()
        ]
        titles = [title for title in titles if title]
        description = self._filter_blacklist_text(str(payload.get("description") or "").strip(), blacklist_terms)
        description = self.apply_description_limits(description, platform=normalized_platform)
        hashtags = [
            tag
            for tag in self.dedup_hashtags(payload.get("hashtags") or [])
            if self._filter_blacklist_text(tag, blacklist_terms)
        ]
        _, hashtag_max = HASHTAG_LIMITS.get(normalized_platform, (2, 4))
        hooks = [str(item).strip() for item in (payload.get("hooks") or []) if str(item).strip()][:3]
        captions = [str(item).strip() for item in (payload.get("captions") or []) if str(item).strip()][:3]
        hooks = [self._filter_blacklist_text(item, blacklist_terms) for item in hooks]
        captions = [self._filter_blacklist_text(item, blacklist_terms) for item in captions]
        hooks = [item for item in hooks if item]
        captions = [item for item in captions if item]
        if not titles:
            raise RuntimeError("AI Metadata khong tao duoc title hop le.")
        return AIMetadataResult(
            titles=titles[:5],
            description=description,
            hashtags=hashtags[:hashtag_max],
            hooks=hooks,
            captions=captions,
            raw=payload,
        )

    def _blacklist_terms(self) -> list[str]:
        raw = str(self.config.reup_metadata_blacklist or "").strip()
        if not raw:
            return []
        terms: list[str] = []
        for item in re.split(r"[\n,;|]+", raw):
            value = item.strip()
            if value and value.lower() not in {term.lower() for term in terms}:
                terms.append(value)
        return terms

    def _filter_blacklist_text(self, value: str, blacklist_terms: list[str]) -> str:
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        if not text or not blacklist_terms:
            return text
        filtered = text
        for term in blacklist_terms:
            pattern = re.compile(re.escape(term), flags=re.IGNORECASE)
            filtered = pattern.sub("", filtered)
        filtered = re.sub(r"\s+", " ", filtered).strip(" ,.-")
        return filtered

    def _clean_transcript_text(self, text: str) -> str:
        cleaned = re.sub(r"\{[^}]*\}", " ", str(text or ""))
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        cleaned = re.sub(r"^\s*\d+\s*$", " ", cleaned, flags=re.MULTILINE)
        cleaned = re.sub(r"\b\d{2}:\d{2}:\d{2}(?:[.,]\d{1,3})?\b", " ", cleaned)
        cleaned = re.sub(r"\b\d{2}:\d{2}(?::\d{2})?\s*-->\s*\d{2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?\b", " ", cleaned)
        cleaned = re.sub(r"\[[^\]]+\]", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned
