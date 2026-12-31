"""Application-wide constants and enumerations.

File: app/core/constants.py
Purpose: Centralize status enums, category definitions, and tunable defaults so
    no magic strings or numbers are scattered across the codebase.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

from enum import Enum


class ArticleStatus(str, Enum):
    """Lifecycle status of an article as it moves through the pipeline."""

    NEW = "new"
    EXTRACTED = "extracted"
    SCORED = "scored"
    APPROVED_FOR_RENDER = "approved_for_render"
    LOW_VIRAL_SCORE = "low_viral_score"
    SCRIPTED = "scripted"
    RENDERED = "rendered"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class FactCheckStatus(str, Enum):
    """Outcome of the fact-check voting process."""

    PENDING = "pending"
    VERIFIED = "verified"
    NEEDS_REVIEW = "needs_review"
    MANUAL_REVIEW = "manual_review"


class RenderStatus(str, Enum):
    """Status of a video render job and its production-pipeline stages.

    ``PENDING``/``RENDERING``/``DONE``/``FAILED`` are the canonical terminal and
    in-flight states used by the render service. The intermediate members model
    the AI-news production pipeline (summarize → script → voice → subtitles →
    assets → render) so the Video Queue can surface fine-grained progress. The
    UI renders ``DONE`` as "Completed".
    """

    PENDING = "pending"
    PREPARING = "preparing"
    SUMMARIZING = "summarizing"
    GENERATING_SCRIPT = "generating_script"
    GENERATING_VOICE = "generating_voice"
    GENERATING_SUBTITLES = "generating_subtitles"
    COLLECTING_ASSETS = "collecting_assets"
    RENDERING = "rendering"
    DONE = "done"
    FAILED = "failed"

    @property
    def is_terminal(self) -> bool:
        """Return whether the status is a final state (done or failed)."""
        return self in (RenderStatus.DONE, RenderStatus.FAILED)

    @property
    def is_active(self) -> bool:
        """Return whether the render is actively progressing (not queued/terminal)."""
        return self not in (
            RenderStatus.PENDING,
            RenderStatus.DONE,
            RenderStatus.FAILED,
        )

    @property
    def label(self) -> str:
        """Return a human-readable label for display in the UI."""
        return _RENDER_STATUS_LABELS.get(self, self.value.replace("_", " ").title())

class TikTokAccountStatus(str, Enum):
    """Login/session state for a stored TikTok account."""

    UNKNOWN = "unknown"
    LOGGED_IN = "logged_in"
    EXPIRED = "expired"
    INVALID = "invalid"

    @property
    def label(self) -> str:
        """Return a human-readable label for display in the UI."""
        return _TIKTOK_ACCOUNT_STATUS_LABELS.get(
            self, self.value.replace("_", " ").title()
        )

class TikTokUploadStatus(str, Enum):
    """Status values for TikTok scheduled posts and upload queue items."""

    PENDING = "pending"
    SCHEDULED = "scheduled"
    RETRYING = "retrying"
    UPLOADING = "uploading"
    BLOCKED = "blocked"
    DRY_RUN = "dry_run"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def label(self) -> str:
        """Return a human-readable label for display in the UI."""
        return _TIKTOK_UPLOAD_STATUS_LABELS.get(
            self, self.value.replace("_", " ").title()
        )

class TikTokVideoStatus(str, Enum):
    """Lifecycle status for imported TikTok source videos."""

    NOT_POSTED = "not_posted"
    QUEUED = "queued"
    UPLOADING = "uploading"
    UPLOADED = "uploaded"
    FAILED = "failed"

    @property
    def label(self) -> str:
        """Return a human-readable label for display in the UI."""
        return _TIKTOK_VIDEO_STATUS_LABELS.get(
            self, self.value.replace("_", " ").title()
        )

class JobType(str, Enum):
    """Durable central queue job types."""

    SCRIPT = "script"
    VOICE = "voice"
    COVER = "cover"
    IMAGE = "image"
    RENDER = "render"
    EXPORT = "export"
    TIKTOK_UPLOAD = "tiktok_upload"

    @property
    def worker_group(self) -> str:
        """Return the worker group that may execute this job type."""
        if self == JobType.SCRIPT:
            return "ai"
        if self in (JobType.COVER, JobType.IMAGE):
            return "media"
        if self == JobType.VOICE:
            return "tts"
        if self in (JobType.RENDER, JobType.EXPORT):
            return "render"
        if self == JobType.TIKTOK_UPLOAD:
            return "tiktok"
        return "default"

class JobStatus(str, Enum):
    """Durable central queue lifecycle statuses."""

    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    RETRYING = "retrying"
    CANCELLED = "cancelled"
    PAUSED = "paused"
    BLOCKED = "blocked"
    FAILED_DEPENDENCY = "failed_dependency"

    @property
    def is_terminal(self) -> bool:
        """Return whether this status no longer needs worker processing."""
        return self in {
            JobStatus.SUCCESS,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
            JobStatus.FAILED_DEPENDENCY,
        }


class ScriptDuration(str, Enum):
    """Supported script length presets."""

    SHORT_15 = "short_15"
    MEDIUM_30 = "medium_30"
    LONG_60 = "long_60"
    LONG_90 = "long_90"
    LONG_120 = "long_120"
    LONG_150 = "long_150"
    CUSTOM = "custom"
    # AUTO is resolved at generation time: the script service analyzes the source
    # article length and picks the most suitable concrete preset.
    AUTO = "auto"


class AssetOrigin(str, Enum):
    """Where a visual asset came from."""

    ARTICLE = "article"
    AI = "ai"
    STOCK = "stock"
    WEB = "web"

class AIProviderType(str, Enum):
    """Supported AI provider backends configurable in AI Settings."""

    OPENAI = "openai"
    GEMINI = "gemini"
    CLAUDE = "claude"
    OPENROUTER = "openrouter"
    OLLAMA = "ollama"
    LM_STUDIO = "lm_studio"
    AI_ROUTER = "ai_router"
    AI_9ROUTER = "ai_9router"
    CUSTOM = "custom"

    @property
    def label(self) -> str:
        """Return a human-readable label for display in the UI."""
        return _AI_PROVIDER_LABELS.get(self, self.value.replace("_", " ").title())

    @property
    def needs_api_key(self) -> bool:
        """Return whether this provider type requires a cloud API key."""
        return self in (
            AIProviderType.OPENAI,
            AIProviderType.GEMINI,
            AIProviderType.CLAUDE,
            AIProviderType.OPENROUTER,
            AIProviderType.AI_9ROUTER,
        )

    @property
    def needs_base_url(self) -> bool:
        """Return whether this provider type requires a base URL."""
        return self in (
            AIProviderType.OLLAMA,
            AIProviderType.LM_STUDIO,
            AIProviderType.AI_ROUTER,
            AIProviderType.AI_9ROUTER,
            AIProviderType.CUSTOM,
        )


class AIModelRole(str, Enum):
    """Roles a configured AI model can be assigned to in the pipeline."""

    CHAT = "chat"
    SUMMARY = "summary"
    SCRIPT = "script"
    SEO = "seo"
    TRANSLATION = "translation"

    @property
    def label(self) -> str:
        """Return a human-readable label for display in the UI."""
        return _AI_MODEL_ROLE_LABELS.get(self, self.value.replace("_", " ").title())


class PromptType(str, Enum):
    """Editable AI prompt templates configurable in AI Settings."""

    SUMMARY = "summary"
    REWRITE = "rewrite"
    SCRIPT = "script"
    SEO = "seo"
    TRANSLATION = "translation"

    @property
    def label(self) -> str:
        """Return a human-readable label for display in the UI."""
        return _PROMPT_TYPE_LABELS.get(self, self.value.replace("_", " ").title())


class ContentStatus(str, Enum):
    """Lifecycle status of a content item inside the AI Content Studio."""

    DRAFT = "draft"
    PROCESSING = "processing"
    READY = "ready"
    VIDEO_CREATED = "video_created"
    PUBLISHED = "published"
    ERROR = "error"

    @property
    def label(self) -> str:
        """Return a human-readable label for display in the UI."""
        return _CONTENT_STATUS_LABELS.get(self, self.value.replace("_", " ").title())


class ContentJobStatus(str, Enum):
    """Status of a Content Job in the AI Content Studio queue."""

    WAITING = "waiting"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        """Return whether the status is a final state."""
        return self in (
            ContentJobStatus.COMPLETED,
            ContentJobStatus.FAILED,
            ContentJobStatus.CANCELLED,
        )

    @property
    def can_start(self) -> bool:
        """Return whether a job in this status can be started/resumed."""
        return self in (
            ContentJobStatus.WAITING,
            ContentJobStatus.PAUSED,
            ContentJobStatus.FAILED,
            ContentJobStatus.CANCELLED,
        )

    @property
    def label(self) -> str:
        """Return a human-readable label for display in the UI."""
        return _CONTENT_JOB_STATUS_LABELS.get(self, self.value.replace("_", " ").title())


class ContentJobStep(str, Enum):
    """Ordered pipeline steps for a Content Job."""

    QUEUED = "queued"
    ANALYZE = "analyze"
    SUMMARY = "summary"
    SCRIPT = "script"
    CAPTION = "caption"
    HASHTAGS = "hashtags"
    THUMBNAIL_TEXT = "thumbnail_text"
    GATHER_IMAGES = "gather_images"
    SAVE_RESULT = "save_result"
    DONE = "done"

    @property
    def label(self) -> str:
        """Return a human-readable label for display in the UI."""
        return _CONTENT_JOB_STEP_LABELS.get(self, self.value.replace("_", " ").title())


# Ordered pipeline steps (excluding QUEUED and DONE which are boundary markers).
CONTENT_JOB_STEP_ORDER: tuple[ContentJobStep, ...] = (
    ContentJobStep.ANALYZE,
    ContentJobStep.SUMMARY,
    ContentJobStep.SCRIPT,
    ContentJobStep.CAPTION,
    ContentJobStep.HASHTAGS,
    ContentJobStep.THUMBNAIL_TEXT,
    ContentJobStep.GATHER_IMAGES,
    ContentJobStep.SAVE_RESULT,
)


def content_job_progress_for(step: ContentJobStep) -> float:
    """Return a 0..1 progress fraction for a content-job pipeline step.

    ``QUEUED`` maps to 0.0, ``DONE`` maps to 1.0, and intermediate steps are
    evenly distributed between them.

    Args:
        step: The current pipeline step.

    Returns:
        A progress fraction in ``[0.0, 1.0]``.
    """
    if step == ContentJobStep.QUEUED:
        return 0.0
    if step == ContentJobStep.DONE:
        return 1.0
    try:
        position = CONTENT_JOB_STEP_ORDER.index(step)
    except ValueError:
        return 0.0
    # Each completed step contributes equally; finishing the last step = 1.0.
    return round((position + 1) / len(CONTENT_JOB_STEP_ORDER), 4)


class NewsCategory(str, Enum):
    """Article categories used for viral scoring and feed classification."""

    ACCIDENT = "accident"
    FIRE = "fire"
    SHOWBIZ = "showbiz"
    DRAMA = "drama"
    TECHNOLOGY = "technology"
    SPORTS = "sports"
    BUSINESS = "business"
    POLITICS = "politics"
    # Extended sections so the feed can show the real chuyên mục an operator
    # selects (the coarse set above could not represent these).
    WORLD = "world"
    LAW = "law"
    EDUCATION = "education"
    HEALTH = "health"
    LIFESTYLE = "lifestyle"
    TRAVEL = "travel"
    SCIENCE = "science"
    CULTURE = "culture"
    AUTO = "auto"
    REAL_ESTATE = "real_estate"
    YOUTH = "youth"
    OPINION = "opinion"
    OTHER = "other"

    @property
    def label(self) -> str:
        """Return the Vietnamese display label for this category."""
        return _NEWS_CATEGORY_LABELS.get(self, self.value.replace("_", " ").title())


# Vietnamese display labels for article categories (shown in the News Feed).
_NEWS_CATEGORY_LABELS: dict[NewsCategory, str] = {
    NewsCategory.ACCIDENT: "Tai nạn",
    NewsCategory.FIRE: "Hỏa hoạn",
    NewsCategory.SHOWBIZ: "Giải trí",
    NewsCategory.DRAMA: "Drama",
    NewsCategory.TECHNOLOGY: "Công nghệ",
    NewsCategory.SPORTS: "Thể thao",
    NewsCategory.BUSINESS: "Kinh doanh",
    NewsCategory.POLITICS: "Thời sự",
    NewsCategory.WORLD: "Thế giới",
    NewsCategory.LAW: "Pháp luật",
    NewsCategory.EDUCATION: "Giáo dục",
    NewsCategory.HEALTH: "Sức khỏe",
    NewsCategory.LIFESTYLE: "Đời sống",
    NewsCategory.TRAVEL: "Du lịch",
    NewsCategory.SCIENCE: "Khoa học",
    NewsCategory.CULTURE: "Văn hóa",
    NewsCategory.AUTO: "Xe",
    NewsCategory.REAL_ESTATE: "Bất động sản",
    NewsCategory.YOUTH: "Giới trẻ",
    NewsCategory.OPINION: "Ý kiến",
    NewsCategory.OTHER: "Khác",
}


def category_display(value: object) -> str:
    """Return the Vietnamese display label for a stored category value.

    Args:
        value: A category value (string or :class:`NewsCategory`), possibly None.

    Returns:
        The localized label, or an empty string when ``value`` is empty. Unknown
        values fall back to a title-cased version of the raw value.
    """
    if value is None:
        return ""
    raw = str(getattr(value, "value", value)).strip()
    if not raw:
        return ""
    try:
        return NewsCategory(raw).label
    except ValueError:
        return raw.replace("_", " ").title()


# Default base viral scores per category (0-100). Overridable via settings.
CATEGORY_BASE_SCORES: dict[NewsCategory, int] = {
    NewsCategory.ACCIDENT: 85,
    NewsCategory.FIRE: 80,
    NewsCategory.SHOWBIZ: 75,
    NewsCategory.DRAMA: 78,
    NewsCategory.TECHNOLOGY: 70,
    NewsCategory.SPORTS: 70,
    NewsCategory.BUSINESS: 68,
    NewsCategory.POLITICS: 72,
    # Extended sections (Req: feed parity with real chuyen muc).
    NewsCategory.WORLD: 68,
    NewsCategory.LAW: 72,
    NewsCategory.EDUCATION: 66,
    NewsCategory.HEALTH: 70,
    NewsCategory.LIFESTYLE: 68,
    NewsCategory.TRAVEL: 66,
    NewsCategory.SCIENCE: 68,
    NewsCategory.CULTURE: 66,
    NewsCategory.AUTO: 66,
    NewsCategory.REAL_ESTATE: 66,
    NewsCategory.YOUTH: 68,
    NewsCategory.OPINION: 64,
    NewsCategory.OTHER: 58,
}

# Pipeline default thresholds (overridable via configuration/settings).
DEFAULT_VIRAL_THRESHOLD: int = 60
DEFAULT_QUALITY_THRESHOLD: float = 0.6
DEFAULT_CRAWL_INTERVAL_MINUTES: int = 15

# Extraction minimums.
MIN_CONTENT_LENGTH: int = 300
MIN_TITLE_LENGTH: int = 10
MAX_EXTRACTION_RETRIES: int = 3

# Maximum number of articles extracted concurrently in the extraction stage.
# Extraction is network-bound (one HTTP fetch + parse per article), so a bounded
# pool of concurrent workers dramatically speeds up a large batch while staying
# polite to the source sites.
DEFAULT_EXTRACTION_CONCURRENCY: int = 8

# Script word-count targets per duration (min, max).
#
# Calibrated to a natural narration pace of ~2.5 spoken words per second for
# vertical-video news (Vietnamese/English), then kept within roughly +/-10% of
# the selected seconds so the script and video queue duration stay aligned. The
# midpoint of each band equals seconds x 2.5 words.
SCRIPT_WORD_RANGES: dict[ScriptDuration, tuple[int, int]] = {
    ScriptDuration.SHORT_15: (34, 41),    # ~15s  (mid ~= 38 words)
    ScriptDuration.MEDIUM_30: (68, 82),   # ~30s  (mid ~= 75 words)
    ScriptDuration.LONG_60: (135, 165),   # ~60s  (mid ~= 150 words)
    ScriptDuration.LONG_90: (203, 247),   # ~90s  (mid ~= 225 words)
    ScriptDuration.LONG_120: (270, 330),  # ~120s (mid ~= 300 words)
    ScriptDuration.LONG_150: (338, 412),  # ~150s (mid ~= 375 words)
    ScriptDuration.CUSTOM: (68, 82),
    # AUTO is resolved to a concrete preset before scoring; this entry is only a
    # defensive fallback if it is ever read directly.
    ScriptDuration.AUTO: (68, 82),
}

# Nominal seconds for each concrete script-duration preset. Single source of
# truth shared by the UI labels and the script service's duration hints.
SCRIPT_DURATION_SECONDS: dict[ScriptDuration, int] = {
    ScriptDuration.SHORT_15: 15,
    ScriptDuration.MEDIUM_30: 30,
    ScriptDuration.LONG_60: 60,
    ScriptDuration.LONG_90: 90,
    ScriptDuration.LONG_120: 120,
    ScriptDuration.LONG_150: 150,
}

# Maximum consecutive verbatim words allowed from a source article.
MAX_VERBATIM_WORDS: int = 10

# Crawl rate limiting.
MAX_REQUESTS_PER_SECOND_PER_SOURCE: float = 1.0
MAX_CRAWL_RETRIES: int = 3

# Theme identifiers.
THEME_DARK: str = "dark"
THEME_LIGHT: str = "light"
DEFAULT_THEME: str = THEME_DARK

# Settings key for persisted theme preference.
SETTINGS_KEY_THEME: str = "ui.theme"

# Settings key for persisted UI language preference.
SETTINGS_KEY_LANGUAGE: str = "ui.language"

# Settings key prefix for persisted per-component theme color overrides. The
# Theme Editor stores one JSON object per theme name under
# ``ui.theme_overrides.<theme>`` (e.g. ``ui.theme_overrides.dark``).
SETTINGS_KEY_THEME_OVERRIDES_PREFIX: str = "ui.theme_overrides"


def theme_overrides_key(theme_name: str) -> str:
    """Return the settings key holding color overrides for a theme.

    Args:
        theme_name: The theme identifier (e.g. ``"dark"``).

    Returns:
        The dotted settings key (e.g. ``"ui.theme_overrides.dark"``).
    """
    return f"{SETTINGS_KEY_THEME_OVERRIDES_PREFIX}.{theme_name}"

# Human-readable labels for render-pipeline statuses (shown in the Video Queue).
_RENDER_STATUS_LABELS: dict[RenderStatus, str] = {
    RenderStatus.PENDING: "Pending",
    RenderStatus.PREPARING: "Preparing",
    RenderStatus.SUMMARIZING: "Summarizing",
    RenderStatus.GENERATING_SCRIPT: "Generating Script",
    RenderStatus.GENERATING_VOICE: "Generating Voice",
    RenderStatus.GENERATING_SUBTITLES: "Generating Subtitles",
    RenderStatus.COLLECTING_ASSETS: "Collecting Assets",
    RenderStatus.RENDERING: "Rendering",
    RenderStatus.DONE: "Completed",
    RenderStatus.FAILED: "Failed",
}

# Ordered render-pipeline stages used to derive a coarse progress estimate when
# no explicit per-video progress has been persisted yet.
RENDER_PIPELINE_ORDER: tuple[RenderStatus, ...] = (
    RenderStatus.PENDING,
    RenderStatus.PREPARING,
    RenderStatus.SUMMARIZING,
    RenderStatus.GENERATING_SCRIPT,
    RenderStatus.GENERATING_VOICE,
    RenderStatus.GENERATING_SUBTITLES,
    RenderStatus.COLLECTING_ASSETS,
    RenderStatus.RENDERING,
    RenderStatus.DONE,
)

# Human-readable labels for TikTok account/session states.
_TIKTOK_ACCOUNT_STATUS_LABELS: dict[TikTokAccountStatus, str] = {
    TikTokAccountStatus.UNKNOWN: "Unknown",
    TikTokAccountStatus.LOGGED_IN: "Logged In",
    TikTokAccountStatus.EXPIRED: "Expired",
    TikTokAccountStatus.INVALID: "Invalid",
}

# Human-readable labels for TikTok uploads, schedules, and queue items.
_TIKTOK_UPLOAD_STATUS_LABELS: dict[TikTokUploadStatus, str] = {
    TikTokUploadStatus.PENDING: "Pending",
    TikTokUploadStatus.SCHEDULED: "Scheduled",
    TikTokUploadStatus.RETRYING: "Retrying",
    TikTokUploadStatus.UPLOADING: "Uploading",
    TikTokUploadStatus.BLOCKED: "Blocked",
    TikTokUploadStatus.DRY_RUN: "Dry Run",
    TikTokUploadStatus.SUCCESS: "Success",
    TikTokUploadStatus.FAILED: "Failed",
    TikTokUploadStatus.CANCELLED: "Cancelled",
}

_TIKTOK_VIDEO_STATUS_LABELS: dict[TikTokVideoStatus, str] = {
    TikTokVideoStatus.NOT_POSTED: "Not Posted",
    TikTokVideoStatus.QUEUED: "Queued",
    TikTokVideoStatus.UPLOADING: "Uploading",
    TikTokVideoStatus.UPLOADED: "Uploaded",
    TikTokVideoStatus.FAILED: "Failed",
}

# Human-readable labels for AI provider types (shown in AI Settings).
_AI_PROVIDER_LABELS: dict[AIProviderType, str] = {
    AIProviderType.OPENAI: "OpenAI",
    AIProviderType.GEMINI: "Gemini",
    AIProviderType.CLAUDE: "Claude",
    AIProviderType.OPENROUTER: "OpenRouter",
    AIProviderType.OLLAMA: "Ollama",
    AIProviderType.LM_STUDIO: "LM Studio",
    AIProviderType.AI_ROUTER: "AI Router (Local)",
    AIProviderType.AI_9ROUTER: "AI 9router",
    AIProviderType.CUSTOM: "Custom OpenAI Compatible",
}

# Human-readable labels for AI model roles (shown in AI Settings).
_AI_MODEL_ROLE_LABELS: dict[AIModelRole, str] = {
    AIModelRole.CHAT: "Chat Model",
    AIModelRole.SUMMARY: "Summary Model",
    AIModelRole.SCRIPT: "Script Model",
    AIModelRole.SEO: "SEO Model",
    AIModelRole.TRANSLATION: "Translation Model",
}

# Human-readable labels for editable prompt types (shown in AI Settings).
_PROMPT_TYPE_LABELS: dict[PromptType, str] = {
    PromptType.SUMMARY: "Summary Prompt",
    PromptType.REWRITE: "Rewrite Prompt",
    PromptType.SCRIPT: "Script Prompt",
    PromptType.SEO: "SEO Prompt",
    PromptType.TRANSLATION: "Translation Prompt",
}

# Human-readable labels for content-item status (shown in the Content Studio).
_CONTENT_STATUS_LABELS: dict[ContentStatus, str] = {
    ContentStatus.DRAFT: "Draft",
    ContentStatus.PROCESSING: "Processing",
    ContentStatus.READY: "Ready",
    ContentStatus.VIDEO_CREATED: "Video Created",
    ContentStatus.PUBLISHED: "Published",
    ContentStatus.ERROR: "Error",
}

# Human-readable labels for Content Job statuses (shown in the queue).
_CONTENT_JOB_STATUS_LABELS: dict[ContentJobStatus, str] = {
    ContentJobStatus.WAITING: "Waiting",
    ContentJobStatus.RUNNING: "Running",
    ContentJobStatus.PAUSED: "Paused",
    ContentJobStatus.COMPLETED: "Completed",
    ContentJobStatus.FAILED: "Failed",
    ContentJobStatus.CANCELLED: "Cancelled",
}

# Human-readable labels for Content Job pipeline steps (shown in progress).
_CONTENT_JOB_STEP_LABELS: dict[ContentJobStep, str] = {
    ContentJobStep.QUEUED: "Queued",
    ContentJobStep.ANALYZE: "Analyzing Article",
    ContentJobStep.SUMMARY: "Generating Summary",
    ContentJobStep.SCRIPT: "Generating Script",
    ContentJobStep.CAPTION: "Generating Caption",
    ContentJobStep.HASHTAGS: "Generating Hashtags",
    ContentJobStep.THUMBNAIL_TEXT: "Generating Thumbnail Text",
    ContentJobStep.GATHER_IMAGES: "Gathering Images",
    ContentJobStep.SAVE_RESULT: "Saving Result",
    ContentJobStep.DONE: "Done",
}

# Defaults for the local AI Router proxy and public 9Router endpoint.
DEFAULT_AI_ROUTER_BASE_URL: str = "http://localhost:20128/v1"
DEFAULT_AI_ROUTER_MODEL: str = "auto"
DEFAULT_AI_9ROUTER_BASE_URL: str = "https://api.trannhatcse.tokyo/v1"
DEFAULT_AI_9ROUTER_MODEL: str = "cx/gpt-5.5"

# Default model names suggested per provider type (used to seed AI Settings).
DEFAULT_MODELS_BY_PROVIDER: dict[AIProviderType, str] = {
    AIProviderType.OPENAI: "gpt-4o-mini",
    AIProviderType.GEMINI: "gemini-2.5-flash",
    AIProviderType.CLAUDE: "claude-3-5-sonnet-latest",
    AIProviderType.OPENROUTER: "openai/gpt-4o-mini",
    AIProviderType.OLLAMA: "qwen3:4b",
    AIProviderType.LM_STUDIO: "local-model",
    AIProviderType.AI_ROUTER: DEFAULT_AI_ROUTER_MODEL,
    AIProviderType.AI_9ROUTER: DEFAULT_AI_9ROUTER_MODEL,
    AIProviderType.CUSTOM: "gpt-4o-mini",
}

# Default base URLs for OpenAI-compatible provider types.
DEFAULT_BASE_URLS: dict[AIProviderType, str] = {
    AIProviderType.OLLAMA: "http://localhost:11434/v1",
    AIProviderType.LM_STUDIO: "http://localhost:1234/v1",
    AIProviderType.AI_ROUTER: DEFAULT_AI_ROUTER_BASE_URL,
    AIProviderType.AI_9ROUTER: DEFAULT_AI_9ROUTER_BASE_URL,
    AIProviderType.CUSTOM: "http://localhost:8000/v1",
}

# Supported batch sizes for bulk content generation (Content Studio).
CONTENT_BATCH_SIZES: tuple[int, ...] = (10, 20, 50, 100)

# --- AI Content Studio settings (keys, choices, defaults) ---


# Supported batch sizes for bulk content generation (Content Studio).
CONTENT_BATCH_SIZES: tuple[int, ...] = (10, 20, 50, 100)

# --- AI Content Studio settings (keys, choices, defaults) ---

# Persisted setting keys for the AI model + auto-content configuration. Editing
# these in Settings overrides the file/env config at runtime for the studio.
SETTINGS_KEY_AI_PROVIDER: str = "ai.provider"
SETTINGS_KEY_AI_OPENAI_KEY: str = "ai.openai_api_key"
SETTINGS_KEY_AI_OPENAI_MODEL: str = "ai.openai_model"
SETTINGS_KEY_AI_GEMINI_KEY: str = "ai.gemini_api_key"
SETTINGS_KEY_AI_GEMINI_MODEL: str = "ai.gemini_model"
SETTINGS_KEY_AI_GEMINI_KEY_LIST: str = "ai.gemini_api_key_list"
SETTINGS_KEY_AI_GEMINI_KEY_MODE: str = "ai.gemini_api_key_mode"
SETTINGS_KEY_AI_9ROUTER_KEY: str = "ai.ai_9router_api_key"
SETTINGS_KEY_AI_9ROUTER_MODEL: str = "ai.ai_9router_model"
SETTINGS_KEY_AI_9ROUTER_BASE_URL: str = "ai.ai_9router_base_url"
SETTINGS_KEY_AI_ROUTER_KEY: str = "ai.ai_router_api_key"
SETTINGS_KEY_AI_ROUTER_MODEL: str = "ai.ai_router_model"
SETTINGS_KEY_AI_ROUTER_BASE_URL: str = "ai.ai_router_base_url"
SETTINGS_KEY_AI_OLLAMA_ENABLED: str = "ai.ollama_enabled"
SETTINGS_KEY_AI_OLLAMA_BASE_URL: str = "ai.ollama_base_url"
SETTINGS_KEY_AI_OLLAMA_MODEL: str = "ai.ollama_model"
SETTINGS_KEY_AI_TEMPERATURE: str = "ai.temperature"
SETTINGS_KEY_AUTO_GENERATE: str = "content.auto_generate"
SETTINGS_KEY_DEFAULT_DURATION: str = "content.default_duration"
SETTINGS_KEY_IMAGE_SOURCE: str = "content.image_source"

# --- Batch thread-count (Số luồng) settings ---

# Operator-chosen maximum number of items processed concurrently within a single
# batch operation. Two namespaced keys persist the preference per batch surface
# via the existing ``settings`` table (no schema migration). Content generation
# remains lightly parallel by default; MoviePy render defaults to two heavy
# jobs on capable machines so 30-minute batches finish more videos without
# flooding CPU/RAM with too many 40+ layer renders.
# Values are clamped to ``1..16`` at the UI/service boundary.
SETTINGS_RENDER_THREADS: str = "studio.render.threads"
SETTINGS_CONTENT_THREADS: str = "studio.content.threads"

# Default thread count applied when no value is persisted yet for content
# batch surfaces.
DEFAULT_BATCH_THREADS: int = 2
DEFAULT_RENDER_THREADS: int = 2

# Whether the Video Studio render-telemetry panel (the "Kết xuất"/Render block
# with progress, task, ETA, FPS, CPU, GPU) is collapsed. Persisted so the
# operator's choice survives an app restart and can be toggled at any time.
SETTINGS_RENDER_PANEL_COLLAPSED: str = "studio.render.panel_collapsed"

# Providers selectable in the AI Content Studio settings (OpenAI + Gemini per
# the configured keys). Values match :class:`AIProviderType` member values.
AI_STUDIO_PROVIDERS: tuple[str, ...] = (
    AIProviderType.OPENAI.value,
    AIProviderType.GEMINI.value,
    AIProviderType.AI_9ROUTER.value,
    AIProviderType.AI_ROUTER.value,
    AIProviderType.OLLAMA.value,
)

# Image source priority strategies for the studio's visual selection.
IMAGE_SOURCE_ARTICLE_ONLY: str = "article_only"
IMAGE_SOURCE_ARTICLE_THEN_STOCK: str = "article_then_stock"
IMAGE_SOURCE_STOCK_ONLY: str = "stock_only"
IMAGE_SOURCE_OPTIONS: tuple[str, ...] = (
    IMAGE_SOURCE_ARTICLE_THEN_STOCK,
    IMAGE_SOURCE_ARTICLE_ONLY,
    IMAGE_SOURCE_STOCK_ONLY,
)

# Defaults for the AI Content Studio settings.
DEFAULT_AI_PROVIDER: str = AIProviderType.OPENAI.value
DEFAULT_AI_TEMPERATURE: float = 0.4
DEFAULT_AUTO_GENERATE: bool = False
DEFAULT_CONTENT_DURATION: str = ScriptDuration.MEDIUM_30.value
DEFAULT_IMAGE_SOURCE: str = IMAGE_SOURCE_ARTICLE_THEN_STOCK

# Curated, selectable model names per provider for the Settings dropdowns. The
# combos are editable, so an operator can still type a model not listed here.
OPENAI_MODELS: tuple[str, ...] = (
    "gpt-4o-mini",
    "gpt-4o",
    "gpt-4.1-mini",
    "gpt-4.1",
    "gpt-4.1-nano",
    "o4-mini",
    "o3",
    "o3-mini",
    "o3-pro",
    "codex-mini",
)
GEMINI_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.5-live-translate",
    "gemini-3.1-pro",
    "gemini-3.1-flash-lite",
    "gemini-3.1-flash-tts",
    "gemini-3.0-flash",
    "gemini-3.0-flash-live",
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
    "gemini-2.0-flash-exp",
    "gemini-1.5-pro",
    "gemini-1.5-flash",
)
OLLAMA_MODELS: tuple[str, ...] = (
    "qwen3:4b",
    "qwen3:8b",
    "qwen3:14b",
    "llama3.1",
    "llama3.2",
    "mistral",
)
AI_ROUTER_MODELS: tuple[str, ...] = (
    DEFAULT_AI_9ROUTER_MODEL,
    "auto",
    # OpenAI
    "openai/gpt-4.1",
    "openai/gpt-4.1-mini",
    "openai/gpt-4.1-nano",
    "openai/gpt-4o",
    "openai/gpt-4o-mini",
    "openai/o3",
    "openai/o3-mini",
    "openai/o3-pro",
    "openai/o4-mini",
    # OpenAI Codex
    "cx/gpt-5.5-review",
    "cx/gpt-5.4",
    "cx/gpt-5.4-review",
    "cx/gpt-5.4-mini",
    "cx/gpt-5.4-mini-review",
    "cx/gpt-5.3-codex",
    "cx/gpt-5.3-codex-review",
    "cx/gpt-5.3-codex-high",
    "cx/gpt-5.3-codex-high-review",
    "cx/gpt-5.3-codex-low",
    "cx/gpt-5.3-codex-low-review",
    "cx/gpt-5.3-codex-none",
    "cx/gpt-5.3-codex-none-review",
    "cx/gpt-5.3-codex-spark",
    "cx/gpt-5.3-codex-spark-review",
    "cx/gpt-5.3-codex-xhigh",
    "cx/gpt-5.3-codex-xhigh-review",
    "cx/gpt-5.2",
    "cx/gpt-5.2-review",
    "cx/gpt-5.2-codex",
    "cx/gpt-5.2-codex-review",
    "cx/gpt-5.1",
    "cx/gpt-5.1-review",
    "cx/gpt-5.1-codex",
    "cx/gpt-5.1-codex-review",
    "cx/gpt-5.1-codex-max",
    "cx/gpt-5.1-codex-max-review",
    "cx/gpt-5.1-codex-mini",
    "cx/gpt-5.1-codex-mini-review",
    "cx/gpt-5.1-codex-mini-high",
    "cx/gpt-5.1-codex-mini-high-review",
    "cx/gpt-5-codex",
    "cx/gpt-5-codex-review",
    "cx/gpt-5-codex-mini",
    "cx/gpt-5-codex-mini-review",
    # Google Gemini
    "google/gemini-2.5-flash",
    "google/gemini-2.5-pro",
    "google/gemini-2.0-flash",
    "google/gemini-2.0-flash-lite",
    "google/gemini-1.5-pro",
    "google/gemini-1.5-flash",
    # Anthropic Claude
    "anthropic/claude-sonnet-4",
    "anthropic/claude-opus-4",
    "anthropic/claude-3.5-sonnet",
    "anthropic/claude-3.5-haiku",
    # Claude Code
    "cc/claude-opus-4",
    "cc/claude-sonnet-4",
    # Meta Llama
    "meta/llama-4-maverick",
    "meta/llama-4-scout",
    "meta/llama-3.3-70b",
    # DeepSeek
    "deepseek/deepseek-r1",
    "deepseek/deepseek-v3",
    "deepseek/deepseek-chat",
    # Qwen
    "qwen/qwen3-235b",
    "qwen/qwen3-30b",
    "qwen/qwen3-coder",
    # Mistral
    "mistral/mistral-large",
    "mistral/codestral",
    "mistral/mistral-small",
    # xAI Grok
    "xai/grok-3",
    "xai/grok-3-mini",
    # Free models (via iFlow/Kiro)
    "if/kimi-k2",
    "if/kimi-k2-thinking",
    "if/deepseek-r1",
    "if/qwen3-235b",
    "kiro/claude-sonnet-4",
    # Kiro AI (via 9Router)
    "kr/claude-opus-4.8",
    "kr/claude-sonnet-4.5",
    "kr/claude-haiku-4.5",
    "kr/deepseek-3.2",
    "kr/qwen3-coder-next",
    "kr/glm-5",
    "kr/MiniMax-M2.5",
    "kr/claude-sonnet-4.5-thinking",
    "kr/claude-haiku-4.5-thinking",
    "kr/claude-sonnet-4.5-agentic",
    "kr/claude-haiku-4.5-agentic",
    "kr/claude-sonnet-4.5-thinking-agentic",
    "kr/claude-haiku-4.5-thinking-agentic",
    # Claude Relay (via 9Router, cl/ prefix)
    "cl/kwaipilot/kat-coder-pro",
    "cl/openai/gpt-5.4",
    "cl/openai/gpt-5.3-codex",
    "cl/google/gemini-3.1-pro-preview",
    "cl/google/gemini-3.1-flash-lite-preview",
    "cl/anthropic/claude-opus-4.7",
    "cl/anthropic/claude-opus-4.6",
    "cl/anthropic/claude-sonnet-4.6",
    # Kilo Code (via 9Router, kc/ prefix)
    "kc/google/gemini-2.5-flash",
    "kc/deepseek/deepseek-reasoner",
    "kc/deepseek/deepseek-chat",
    "kc/anthropic/claude-opus-4-20250514",
    "kc/anthropic/claude-sonnet-4-20250514",
    # Cursor (via 9Router, cu/ prefix)
    "cu/default",
    "cu/gemini-3-flash-preview",
    "cu/gpt-5.2-codex",
    "cu/claude-4.6-sonnet-medium-thinking",
    "cu/claude-4.6-opus-max",
    "cu/claude-4.5-sonnet",
    "cu/claude-4.5-sonnet-thinking",
    "cu/claude-4.5-opus",
    "cu/claude-4.5-opus-high",
    "cu/claude-4.5-haiku",
    # GitHub Copilot (via 9Router, gh/ prefix)
    "gh/gpt-3.5-turbo",
    "gh/gpt-4",
    "gh/gpt-4.1",
    "gh/gpt-4o",
    "gh/gpt-4o-mini",
    "gh/gpt-5-mini",
    "gh/gpt-5.2",
    "gh/gpt-5.2-codex",
    "gh/gpt-5.3-codex",
    "gh/gpt-5.4",
    "gh/gpt-5.4-mini",
    "gh/claude-haiku-4.5",
    "gh/claude-sonnet-4",
    "gh/claude-sonnet-4.5",
    "gh/claude-sonnet-4.6",
    "gh/claude-opus-4.5",
    "gh/claude-opus-4.6",
    "gh/claude-opus-4.7",
    "gh/gemini-2.5-pro",
    "gh/gemini-3-flash-preview",
    "gh/gemini-3.1-pro-preview",
    "gh/grok-code-fast-1",
    "gh/goldeneye-free-auto",
    "gh/oswe-vscode-prime",
)

# Supported default video durations in seconds (Video Settings).
VIDEO_DURATION_PRESETS: tuple[int, ...] = (30, 60, 90, 180)

# Default output resolution for generated videos. Vertical 720p keeps short-form
# batches fast while still looking good after platform recompression.
DEFAULT_VIDEO_RESOLUTION: str = "720x1280"

# UI style variants (dark, modern themes).
UI_STYLE_LINEAR: str = "linear"
UI_STYLE_RAYCAST: str = "raycast"
UI_STYLES: tuple[str, ...] = (UI_STYLE_LINEAR, UI_STYLE_RAYCAST)

# Built-in default prompt templates seeded into the ai_prompts table. Each uses
# ``{content}`` (and optionally ``{title}``/``{language}``) placeholders filled
# at generation time.
DEFAULT_PROMPTS: dict[PromptType, str] = {
    PromptType.SUMMARY: (
        "You are a concise news editor. Summarize the following article in 3-4 "
        "clear sentences, preserving the key facts and figures.\n\n"
        "Title: {title}\n\nArticle:\n{content}"
    ),
    PromptType.REWRITE: (
        "Rewrite the following news article in your own words to be original, "
        "engaging, and free of plagiarism while keeping all facts accurate.\n\n"
        "Title: {title}\n\nArticle:\n{content}"
    ),
    PromptType.SCRIPT: (
        "You are a viral short-video scriptwriter. Turn the following article "
        "into a punchy narration script with a strong hook, a clear body, and a "
        "memorable ending suitable for a vertical video.\n\n"
        "Title: {title}\n\nArticle:\n{content}"
    ),
    PromptType.SEO: (
        "Act as an SEO specialist. From the following article produce an "
        "SEO-optimized title, a list of target keywords, and relevant hashtags.\n\n"
        "Title: {title}\n\nArticle:\n{content}"
    ),
    PromptType.TRANSLATION: (
        "Translate the following text into {language}. Keep the tone natural and "
        "preserve meaning and formatting.\n\nText:\n{content}"
    ),
}


def render_progress_for(status: RenderStatus) -> float:
    """Return a 0..1 progress fraction implied by a render-pipeline stage.

    Used as a fallback when a video has no explicitly persisted progress value.
    ``FAILED`` keeps whatever progress the prior stage implied (mapped here to
    the rendering stage) so the bar does not jump to full on failure.

    Args:
        status: The current render status.

    Returns:
        A progress fraction in ``[0.0, 1.0]``.
    """
    if status == RenderStatus.DONE:
        return 1.0
    if status == RenderStatus.FAILED:
        return RENDER_PIPELINE_ORDER.index(RenderStatus.RENDERING) / (
            len(RENDER_PIPELINE_ORDER) - 1
        )
    try:
        position = RENDER_PIPELINE_ORDER.index(status)
    except ValueError:  # pragma: no cover - defensive for unknown members
        return 0.0
    return round(position / (len(RENDER_PIPELINE_ORDER) - 1), 4)
