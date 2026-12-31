"""Repository-backed overview data for the Dashboard page.

File: app/services/dashboard_service.py
Purpose: Provide a small application-service boundary for the landing
    Dashboard so the UI can show real pipeline counts without reaching into
    repositories directly.
Author: NewsFlow AI Team
Date: 2026-06-04
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from app_newsflow_legacy.core.constants import ArticleStatus, RenderStatus, TikTokUploadStatus
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.services.content_intelligence_service import (
    ContentIntelligenceService,
    PerformanceFeedbackAggregator,
    PerformanceSignal,
)

_RECENT_LIMIT = 10

logger = get_logger(__name__)


@dataclass(frozen=True)
class DashboardChartPoint:
    """One compact value used by Dashboard chart widgets."""

    label: str
    value: int


@dataclass(frozen=True)
class DashboardFilters:
    """Filter/sort/page state sent from Dashboard UI to the service."""

    period: str = "all"
    start: datetime | None = None
    end: datetime | None = None
    search: str = ""
    article_status: str | None = None
    video_status: str | None = None
    article_page: int = 1
    video_page: int = 1
    page_size: int = _RECENT_LIMIT
    article_sort: str = "created_at"
    article_descending: bool = True
    video_sort: str = "created_at"
    video_descending: bool = True


@dataclass(frozen=True)
class DashboardArticleSummary:
    """Compact article row shown in the Dashboard recent list."""

    id: int
    title: str
    status: str
    source_name: str
    category: str
    viral_score: float | None
    image_count: int
    created_at: datetime | None
    keywords: tuple[str, ...] = ()
    url: str = ""
    opportunity_score: float | None = None


@dataclass(frozen=True)
class DashboardVideoSummary:
    """Compact video row shown in the Dashboard recent list."""

    id: int
    title: str
    status: str
    progress_percent: int
    duration_sec: float | None
    created_at: datetime | None
    completed_at: datetime | None = None
    file_path: str = ""
    error_message: str = ""

@dataclass(frozen=True)
class DashboardTikTokChannelSummary:
    """TikTok upload counts grouped by account/channel for Dashboard details."""

    account_id: int
    username: str
    display_name: str
    success_count: int
    failed_count: int
    total_count: int
    last_upload_at: datetime | None = None


@dataclass(frozen=True)
class DashboardSnapshot:
    """Point-in-time summary of the content production pipeline."""

    articles_total: int
    articles_approved: int
    videos_rendered: int
    tiktok_uploads: int
    article_status_counts: dict[str, int]
    video_status_counts: dict[str, int]
    videos_total: int = 0
    videos_pending: int = 0
    videos_failed: int = 0
    articles_new: int = 0
    articles_extracted: int = 0
    articles_failed: int = 0
    articles_pending: int = 0
    videos_done: int = 0
    tiktok_attempts: int = 0
    tiktok_failed: int = 0
    completion_rate: float = 0.0
    avg_processing_seconds: float | None = None
    last_crawl_at: datetime | None = None
    last_render_at: datetime | None = None
    last_tiktok_upload_at: datetime | None = None
    article_total_filtered: int = 0
    video_total_filtered: int = 0
    article_page: int = 1
    video_page: int = 1
    page_size: int = _RECENT_LIMIT
    article_trend: tuple[DashboardChartPoint, ...] = ()
    video_trend: tuple[DashboardChartPoint, ...] = ()
    top_sources: tuple[DashboardChartPoint, ...] = ()
    error_breakdown: tuple[DashboardChartPoint, ...] = ()
    tiktok_channels: tuple[DashboardTikTokChannelSummary, ...] = ()
    recent_articles: tuple[DashboardArticleSummary, ...] = ()
    recent_videos: tuple[DashboardVideoSummary, ...] = ()
    top_opportunities: tuple[DashboardArticleSummary, ...] = ()
    rejected_articles: tuple[DashboardArticleSummary, ...] = ()
    best_content_sources: tuple[PerformanceSignal, ...] = ()
    weak_content_sources: tuple[PerformanceSignal, ...] = ()
    best_angle_patterns: tuple[PerformanceSignal, ...] = ()
    best_posting_windows: tuple[PerformanceSignal, ...] = ()

    @classmethod
    def empty(cls) -> DashboardSnapshot:
        """Return an empty snapshot useful for disconnected/filtered states."""
        return cls(
            articles_total=0,
            articles_approved=0,
            videos_rendered=0,
            tiktok_uploads=0,
            article_status_counts={},
            video_status_counts={},
        )


class _CountRepository(Protocol):
    """Repository subset used for total counts."""

    async def count(self, *, filters: dict[str, Any] | None = None) -> int:
        """Return the number of matching rows."""


class _StatusCountRepository(_CountRepository, Protocol):
    """Repository subset used for status breakdowns."""

    async def count_by_status(self) -> dict[str, int]:
        """Return counts grouped by status value."""


class _ArticleDashboardRepository(_StatusCountRepository, Protocol):
    """Article repository subset used by the Dashboard."""

    async def list_feed(
        self,
        *,
        order_by: str = "created_at",
        descending: bool = True,
        limit: int | None = None,
    ) -> list[Any]:
        """Return recent article rows with source/assets loaded."""


class _VideoDashboardRepository(_StatusCountRepository, Protocol):
    """Video repository subset used by the Dashboard."""

    async def list_detailed(
        self,
        *,
        order_by: str = "created_at",
        descending: bool = True,
        limit: int | None = None,
    ) -> list[Any]:
        """Return recent video rows with article metadata loaded."""


class DashboardService:
    """Build Dashboard snapshots from article/video/TikTok repositories."""

    def __init__(
        self,
        article_repo: _ArticleDashboardRepository,
        video_repo: _VideoDashboardRepository,
        tiktok_history_repo: _CountRepository,
    ) -> None:
        """Initialize the service.

        Args:
            article_repo: Article repository exposing totals and status counts.
            video_repo: Video repository exposing totals and render-status counts.
            tiktok_history_repo: TikTok upload-history repository exposing totals.
        """
        self._articles = article_repo
        self._videos = video_repo
        self._tiktok_history = tiktok_history_repo

    async def snapshot(self, filters: DashboardFilters | None = None) -> DashboardSnapshot:
        """Return a current overview snapshot for the Dashboard."""
        filters = filters or DashboardFilters()
        article_status = _coerce_enum(ArticleStatus, filters.article_status)
        video_status = _coerce_enum(RenderStatus, filters.video_status)
        search = filters.search.strip() or None
        article_offset = (max(filters.article_page, 1) - 1) * max(filters.page_size, 1)
        video_offset = (max(filters.video_page, 1) - 1) * max(filters.page_size, 1)

        (
            article_status_counts,
            video_status_counts,
            article_total,
            video_total,
            tiktok_upload_total,
            recent_articles,
            recent_videos,
            article_trend,
            video_trend,
            top_sources,
            last_tiktok_upload,
            tiktok_attempt_total,
            tiktok_by_account,
            performance_rows,
        ) = await asyncio.gather(
            _call_repo(
                self._articles,
                "count_by_status",
                search=search,
                status=article_status,
                created_from=filters.start,
                created_to=filters.end,
            ),
            _call_repo(
                self._videos,
                "count_by_status",
                search=search,
                status=video_status,
                created_from=filters.start,
                created_to=filters.end,
            ),
            _call_repo(
                self._articles,
                "count_feed",
                search=search,
                status=article_status,
                created_from=filters.start,
                created_to=filters.end,
            ),
            _call_repo(
                self._videos,
                "count_detailed",
                search=search,
                status=video_status,
                created_from=filters.start,
                created_to=filters.end,
            ),
            _count_tiktok_success(
                self._tiktok_history,
                created_from=filters.start,
                created_to=filters.end,
            ),
            self._articles.list_feed(
                search=search,
                status=article_status,
                created_from=filters.start,
                created_to=filters.end,
                order_by=filters.article_sort,
                descending=filters.article_descending,
                offset=article_offset,
                limit=filters.page_size,
            ),
            self._videos.list_detailed(
                search=search,
                status=video_status,
                created_from=filters.start,
                created_to=filters.end,
                order_by=filters.video_sort,
                descending=filters.video_descending,
                offset=video_offset,
                limit=filters.page_size,
            ),
            _call_repo(
                self._articles,
                "count_by_day",
                search=search,
                status=article_status,
                created_from=filters.start,
                created_to=filters.end,
                limit=14,
            ),
            _call_repo(
                self._videos,
                "count_by_day",
                search=search,
                status=video_status,
                created_from=filters.start,
                created_to=filters.end,
                limit=14,
            ),
            _call_repo(
                self._articles,
                "count_by_source",
                search=search,
                status=article_status,
                created_from=filters.start,
                created_to=filters.end,
                order_by="created_at", descending=True, limit=_RECENT_LIMIT
            ),
            _latest_tiktok_success_time(
                self._tiktok_history,
                created_from=filters.start,
                created_to=filters.end,
            ),
            _count_tiktok_attempts(
                self._tiktok_history,
                created_from=filters.start,
                created_to=filters.end,
            ),
            _tiktok_by_account(
                self._tiktok_history,
                created_from=filters.start,
                created_to=filters.end,
            ),
            _list_performance_rows(
                self._tiktok_history,
                created_from=filters.start,
                created_to=filters.end,
            ),
        )
        normalized_article_counts = _normalize_counts(article_status_counts)
        normalized_video_counts = _normalize_counts(video_status_counts)
        article_total = int(article_total)
        video_total = int(video_total)
        videos_failed = normalized_video_counts.get(RenderStatus.FAILED.value, 0)
        videos_done = normalized_video_counts.get(RenderStatus.DONE.value, 0)
        articles_new = normalized_article_counts.get(ArticleStatus.NEW.value, 0)
        articles_extracted = normalized_article_counts.get(ArticleStatus.EXTRACTED.value, 0)
        articles_failed = _failed_count(normalized_article_counts)
        recent_article_summaries = tuple(
            _article_summary(row) for row in recent_articles
        )
        recent_video_summaries = tuple(_video_summary(row) for row in recent_videos)
        tiktok_channels = _tiktok_channel_summaries(tiktok_by_account)
        feedback = PerformanceFeedbackAggregator().aggregate(
            performance_rows if isinstance(performance_rows, list | tuple) else []
        )
        tiktok_failed = sum(channel.failed_count for channel in tiktok_channels)
        return DashboardSnapshot(
            articles_total=article_total,
            articles_approved=normalized_article_counts.get(
                ArticleStatus.APPROVED_FOR_RENDER.value, 0
            ),
            videos_rendered=videos_done,
            tiktok_uploads=int(tiktok_upload_total),
            article_status_counts=normalized_article_counts,
            video_status_counts=normalized_video_counts,
            videos_total=video_total,
            videos_pending=_pending_video_count(normalized_video_counts),
            videos_failed=videos_failed,
            articles_new=articles_new,
            articles_extracted=articles_extracted,
            articles_failed=articles_failed,
            articles_pending=_pending_article_count(
                normalized_article_counts, article_total
            ),
            videos_done=videos_done,
            tiktok_attempts=int(tiktok_attempt_total),
            tiktok_failed=tiktok_failed,
            completion_rate=_completion_rate(int(tiktok_upload_total), article_total),
            avg_processing_seconds=_average_processing_seconds(recent_video_summaries),
            last_crawl_at=_latest_datetime(a.created_at for a in recent_article_summaries),
            last_render_at=_latest_datetime(
                v.completed_at or v.created_at for v in recent_video_summaries
            ),
            last_tiktok_upload_at=last_tiktok_upload,
            article_total_filtered=article_total,
            video_total_filtered=video_total,
            article_page=max(filters.article_page, 1),
            video_page=max(filters.video_page, 1),
            page_size=max(filters.page_size, 1),
            article_trend=_chart_points(article_trend),
            video_trend=_chart_points(video_trend),
            top_sources=_chart_points(top_sources),
            error_breakdown=_error_breakdown(
                articles_failed=articles_failed,
                videos_failed=videos_failed,
            ),
            tiktok_channels=tiktok_channels,
            recent_articles=recent_article_summaries,
            recent_videos=recent_video_summaries,
            top_opportunities=_top_opportunities(recent_article_summaries),
            rejected_articles=_rejected_articles(recent_article_summaries),
            best_content_sources=feedback.best_sources,
            weak_content_sources=feedback.weak_sources,
            best_angle_patterns=feedback.best_angle_patterns,
            best_posting_windows=feedback.best_posting_windows,
        )


def _normalize_counts(counts: dict[str, int]) -> dict[str, int]:
    """Return a plain string-to-int count map from repository status rows."""
    normalized: dict[str, int] = {}
    for key, value in counts.items():
        raw_key = str(getattr(key, "value", key))
        normalized[raw_key] = int(value)
    return normalized


async def _call_repo(repo: object, method_name: str, **kwargs: object) -> Any:
    """Call an optional repository method with graceful legacy fallbacks."""
    method = getattr(repo, method_name, None)
    if method is None:
        if method_name in {"count_feed", "count_detailed"}:
            return await repo.count()  # type: ignore[attr-defined]
        if method_name in {"count_by_day", "count_by_source"}:
            return []
        return {}
    try:
        return await method(**kwargs)
    except TypeError:
        return await method()


async def _count_tiktok_success(repo: object, **kwargs: object) -> int:
    """Return successful TikTok upload count with old-repo compatibility."""
    method = getattr(repo, "count_success", None)
    if method is not None:
        try:
            return int(await method(**kwargs))
        except TypeError:
            return int(await method())
    return int(await repo.count(filters={"status": TikTokUploadStatus.SUCCESS}))  # type: ignore[attr-defined]

async def _count_tiktok_attempts(repo: object, **kwargs: object) -> int:
    """Return all TikTok upload attempts with old-repo compatibility."""
    method = getattr(repo, "count_attempts", None)
    if method is not None:
        try:
            return int(await method(**kwargs))
        except TypeError:
            return int(await method())
    try:
        return int(await repo.count())  # type: ignore[attr-defined]
    except TypeError:
        return int(await repo.count(filters=None))  # type: ignore[attr-defined]

async def _tiktok_by_account(repo: object, **kwargs: object) -> object:
    """Return TikTok upload counts grouped by account when supported."""
    method = getattr(repo, "count_by_account", None)
    if method is None:
        return []
    try:
        return await method(**kwargs)
    except TypeError:
        return await method()

async def _list_performance_rows(repo: object, **kwargs: object) -> object:
    """Return local performance rows when the history repo exposes them."""
    method = getattr(repo, "list_performance_rows", None)
    if method is None:
        return []
    try:
        return await method(**kwargs)
    except TypeError:
        return await method()


async def _latest_tiktok_success_time(repo: object, **kwargs: object) -> datetime | None:
    """Return the newest successful TikTok upload time when the repo supports it."""
    method = getattr(repo, "latest_success_time", None)
    if method is None:
        return None
    try:
        value = await method(**kwargs)
    except TypeError:
        value = await method()
    return _optional_datetime(value)


def _coerce_enum(enum_type: type[Any], value: str | None) -> Any | None:
    """Coerce a persisted status string into its enum member if possible."""
    if not value:
        return None
    try:
        return enum_type(value)
    except ValueError:
        return None


def _chart_points(rows: object) -> tuple[DashboardChartPoint, ...]:
    """Normalize repository chart rows into DashboardChartPoint objects."""
    points: list[DashboardChartPoint] = []
    if not isinstance(rows, list | tuple):
        return ()
    for row in rows:
        if isinstance(row, DashboardChartPoint):
            points.append(row)
            continue
        if isinstance(row, list | tuple) and len(row) >= 2:
            label, value = row[0], row[1]
        else:
            label = getattr(row, "label", "")
            value = getattr(row, "value", 0)
        text = str(label or "-")
        points.append(DashboardChartPoint(text, int(value or 0)))
    return tuple(points)

def _tiktok_channel_summaries(
    rows: object,
) -> tuple[DashboardTikTokChannelSummary, ...]:
    """Normalize per-account TikTok aggregate rows for the Dashboard."""
    if not isinstance(rows, list | tuple):
        return ()
    summaries: list[DashboardTikTokChannelSummary] = []
    for row in rows:
        if isinstance(row, DashboardTikTokChannelSummary):
            summaries.append(row)
            continue
        if isinstance(row, list | tuple):
            account_id = _int_at(row, 0)
            username = str(row[1] or "") if len(row) > 1 else ""
            display_name = (
                str(row[2] or username or f"Account {account_id}")
                if len(row) > 2
                else username
            )
            success_count = _int_at(row, 3)
            failed_count = _int_at(row, 4)
            if len(row) > 5 and isinstance(row[5], datetime):
                total_count = success_count + failed_count
                last_upload = _optional_datetime(row[5])
            else:
                total_count = _int_at(row, 5, success_count + failed_count)
                last_upload = _optional_datetime(row[6] if len(row) > 6 else None)
        else:
            account_id = int(getattr(row, "account_id", 0) or 0)
            username = str(getattr(row, "username", "") or "")
            display_name = str(
                getattr(row, "display_name", "") or username or f"Account {account_id}"
            )
            success_count = int(
                getattr(row, "success_count", getattr(row, "uploads", 0)) or 0
            )
            failed_count = int(getattr(row, "failed_count", getattr(row, "failed", 0)) or 0)
            total_count = int(
                getattr(row, "total_count", success_count + failed_count) or 0
            )
            last_upload = _optional_datetime(
                getattr(row, "last_upload_at", getattr(row, "last_upload", None))
            )
        summaries.append(
            DashboardTikTokChannelSummary(
                account_id=account_id,
                username=username,
                display_name=display_name,
                success_count=success_count,
                failed_count=failed_count,
                total_count=total_count,
                last_upload_at=last_upload,
            )
        )
    return tuple(summaries)

def _int_at(row: tuple[object, ...] | list[object], index: int, default: int = 0) -> int:
    """Return an integer tuple/list slot with a fallback."""
    if index >= len(row):
        return default
    return int(row[index] or default)


def _failed_count(counts: dict[str, int]) -> int:
    """Return count buckets that represent failed/error states."""
    return sum(
        int(total)
        for key, total in counts.items()
        if "fail" in key.lower() or "error" in key.lower()
    )


def _pending_article_count(counts: dict[str, int], total: int) -> int:
    """Return article rows that still need downstream processing."""
    terminal = {
        ArticleStatus.RENDERED.value,
        ArticleStatus.PUBLISHED.value,
        ArticleStatus.ARCHIVED.value,
    }
    done = sum(int(counts.get(status, 0)) for status in terminal)
    return max(0, int(total) - done - _failed_count(counts))


def _completion_rate(done: int, total: int) -> float:
    """Return crawl-to-published completion rate as a percent."""
    if total <= 0:
        return 0.0
    return round(max(0.0, min(100.0, (done / total) * 100.0)), 1)


def _latest_datetime(values: object) -> datetime | None:
    """Return the newest datetime from an iterable of optional values."""
    dates = [value for value in values if isinstance(value, datetime)]
    return max(dates) if dates else None


def _average_processing_seconds(videos: tuple[DashboardVideoSummary, ...]) -> float | None:
    """Average render processing time from video created/completed timestamps."""
    durations: list[float] = []
    for video in videos:
        if video.created_at is None or video.completed_at is None:
            continue
        seconds = (video.completed_at - video.created_at).total_seconds()
        if seconds >= 0:
            durations.append(seconds)
    if not durations:
        return None
    return round(sum(durations) / len(durations), 1)


def _error_breakdown(
    *, articles_failed: int, videos_failed: int
) -> tuple[DashboardChartPoint, ...]:
    """Return pipeline error buckets shown in the Dashboard error chart."""
    rows = [
        DashboardChartPoint("Article", articles_failed),
        DashboardChartPoint("Render", videos_failed),
    ]
    return tuple(point for point in rows if point.value > 0)


def _pending_video_count(counts: dict[str, int]) -> int:
    """Return non-terminal video count from grouped render statuses."""
    pending = 0
    for status in RenderStatus:
        if status in (RenderStatus.DONE, RenderStatus.FAILED):
            continue
        pending += counts.get(status.value, 0)
    return pending


def _article_summary(row: Any) -> DashboardArticleSummary:
    """Map a repository article row to a compact Dashboard row."""
    source = getattr(row, "source", None)
    return DashboardArticleSummary(
        id=int(getattr(row, "id", 0) or 0),
        title=_text(getattr(row, "title", None), "Untitled article"),
        status=_status_value(getattr(row, "status", "")),
        source_name=_text(getattr(source, "name", None), "Unknown source"),
        category=_text(getattr(row, "category", None), "-"),
        viral_score=_optional_float(getattr(row, "viral_score", None)),
        image_count=_image_count(row),
        created_at=_optional_datetime(getattr(row, "created_at", None)),
        keywords=_string_tuple(getattr(row, "keywords", None)),
        url=str(getattr(row, "url", "") or ""),
        opportunity_score=_article_opportunity_score(row),
    )


def _video_summary(row: Any) -> DashboardVideoSummary:
    """Map a repository video row to a compact Dashboard row."""
    article = getattr(row, "article", None)
    title = getattr(row, "title", None) or getattr(article, "title", None)
    return DashboardVideoSummary(
        id=int(getattr(row, "id", 0) or 0),
        title=_text(title, "Untitled video"),
        status=_status_value(getattr(row, "render_status", "")),
        progress_percent=_progress_percent(getattr(row, "render_progress", 0.0)),
        duration_sec=_optional_float(getattr(row, "duration_sec", None)),
        created_at=_optional_datetime(getattr(row, "created_at", None)),
        completed_at=_optional_datetime(getattr(row, "completed_at", None)),
        file_path=str(getattr(row, "file_path", "") or ""),
        error_message=str(getattr(row, "error_message", "") or ""),
    )


def _status_value(value: Any) -> str:
    """Return the persisted string value for an enum-like status."""
    return str(getattr(value, "value", value) or "")


def _text(value: Any, default: str) -> str:
    """Return a display-safe single-line text value."""
    text = str(value or "").strip()
    return text if text else default


def _optional_float(value: Any) -> float | None:
    """Return value as float when it is numeric."""
    if isinstance(value, int | float):
        return float(value)
    return None


def _optional_datetime(value: Any) -> datetime | None:
    """Return value when it is a datetime."""
    return value if isinstance(value, datetime) else None


def _string_tuple(value: Any) -> tuple[str, ...]:
    """Return a compact tuple of non-empty strings from JSON-ish values."""
    if not isinstance(value, list | tuple):
        return ()
    return tuple(str(item).strip() for item in value if str(item).strip())


def _image_count(row: Any) -> int:
    """Prefer selected asset count, then raw article image count."""
    assets = getattr(row, "assets", None)
    if isinstance(assets, list | tuple):
        return len(assets)
    images = getattr(row, "images", None)
    if isinstance(images, list | tuple):
        return len(images)
    return 0


def _progress_percent(value: Any) -> int:
    """Normalize progress fractions or percentages to 0-100."""
    progress = _optional_float(value) or 0.0
    if progress <= 1.0:
        progress *= 100
    return max(0, min(100, round(progress)))

def _article_opportunity_score(row: Any) -> float | None:
    """Compute a dashboard-safe opportunity score for recent article rows."""
    try:
        return ContentIntelligenceService().score_article(row).total
    except Exception:
        logger.debug("Article opportunity scoring failed; falling back to viral_score.", exc_info=True)
        return _optional_float(getattr(row, "viral_score", None))

def _top_opportunities(
    articles: tuple[DashboardArticleSummary, ...],
    *,
    limit: int = 5,
) -> tuple[DashboardArticleSummary, ...]:
    """Return the highest-opportunity recent articles."""
    ranked = sorted(
        articles,
        key=lambda article: (
            article.opportunity_score
            if article.opportunity_score is not None
            else article.viral_score or 0.0,
            article.id,
        ),
        reverse=True,
    )
    return tuple(ranked[:limit])

def _rejected_articles(
    articles: tuple[DashboardArticleSummary, ...],
    *,
    limit: int = 5,
) -> tuple[DashboardArticleSummary, ...]:
    """Return recent articles rejected or deprioritized by the pipeline."""
    rejected = [
        article for article in articles
        if article.status == ArticleStatus.LOW_VIRAL_SCORE.value
        or "reject" in article.status.lower()
        or "duplicate" in article.status.lower()
        or "fail" in article.status.lower()
    ]
    rejected.sort(key=lambda article: _summary_datetime_key(article.created_at), reverse=True)
    return tuple(rejected[:limit])

def _summary_datetime_key(value: datetime | None) -> str:
    """Return a sortable timestamp key that avoids naive/aware comparisons."""
    return value.isoformat() if isinstance(value, datetime) else ""


__all__ = [
    "DashboardArticleSummary",
    "DashboardChartPoint",
    "DashboardFilters",
    "DashboardService",
    "DashboardSnapshot",
    "DashboardTikTokChannelSummary",
    "DashboardVideoSummary",
]
