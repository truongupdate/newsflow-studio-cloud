from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from app.core.facebook_upload_manager import FacebookUploadPlan, ItemStatus, PostItem, PostKind

@dataclass(frozen=True, slots=True)
class FacebookNewsArticle:
    article_id: str
    title: str
    content: str = ""
    source_name: str = ""
    category: str = ""
    published_at: datetime | None = None
    url: str = ""
    image_path: str = ""
    image_url: str = ""

def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").replace("\r", " ").replace("\n", "\n").split())

def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    raw = str(value or "").strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(raw[:19], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None

def article_from_mapping(row: Any) -> FacebookNewsArticle:
    getter = row.get if isinstance(row, dict) else lambda key, default=None: row[key] if key in row.keys() else default
    content = getter("content", "") or getter("summary", "")
    published_at = (
        getter("published_at", None)
        or getter("publish_date", None)
        or getter("created_at", None)
    )
    return FacebookNewsArticle(
        article_id=str(getter("article_id", None) or getter("id", "")),
        title=_clean_text(getter("title", "")),
        content=_clean_text(content),
        source_name=_clean_text(getter("source_name", "") or getter("source", "")),
        category=_clean_text(getter("category", "")),
        published_at=_parse_datetime(published_at),
        url=_clean_text(getter("url", "")),
        image_path=_clean_text(
            getter("image_path", "")
            or getter("local_path", "")
            or getter("thumbnail_path", "")
        ),
        image_url=_clean_text(
            getter("image_url", "")
            or getter("thumbnail", "")
            or getter("image", "")
        ),
    )

def build_news_post_message(article: FacebookNewsArticle) -> str:
    return _clean_text(article.title)

def build_news_comment_message(article: FacebookNewsArticle, *, content_limit: int = 5000) -> str:
    title = _clean_text(article.title)
    body = _clean_text(article.content)
    if content_limit > 0 and len(body) > content_limit:
        body = body[:content_limit].rsplit(" ", 1)[0].rstrip(" ,.;:") + "..."
    footer: list[str] = []
    if article.source_name:
        footer.append(f"Nguồn: {article.source_name}")
    if article.category:
        footer.append(f"Chủ đề: {article.category}")
    if article.published_at:
        footer.append(f"Thời gian: {article.published_at.strftime('%Y-%m-%d %H:%M')}")
    sections = [part for part in [body or title, " / ".join(footer)] if part]
    return "\n\n".join(sections)

def create_news_post_items(
    plan: FacebookUploadPlan,
    articles: Iterable[FacebookNewsArticle | dict[str, Any]],
    *,
    account_id: str,
    start_time: datetime | None,
    gap_minutes: int,
    limit: int | None = None,
    publish_kind: str | PostKind = PostKind.POST,
    include_comment: bool = True,
) -> list[PostItem]:
    available_slots = _remaining_post_slots_for_account(plan, account_id)
    effective_limit = limit
    if available_slots is not None:
        effective_limit = available_slots if effective_limit is None else min(effective_limit, available_slots)
    if effective_limit is not None and effective_limit <= 0:
        return []
    added: list[PostItem] = []
    seen_urls = {
        (str(item.metadata.get("source_article_url") or ""), str(item.assigned_account_id or ""))
        for item in plan.items
        if item.metadata.get("source_article_url")
    }
    seen_ids = {
        (str(item.metadata.get("source_article_id") or ""), str(item.assigned_account_id or ""))
        for item in plan.items
        if item.metadata.get("source_article_id")
    }
    for raw in articles:
        if effective_limit is not None and len(added) >= effective_limit:
            break
        article = raw if isinstance(raw, FacebookNewsArticle) else article_from_mapping(raw)
        if not article.title:
            continue
        url_key = (article.url, account_id)
        id_key = (article.article_id, account_id)
        if article.url and url_key in seen_urls:
            continue
        if article.article_id and id_key in seen_ids:
            continue
        kind = _coerce_news_publish_kind(publish_kind)
        item = _add_news_item(plan, article, kind=kind)
        item.title = article.title
        item.assigned_account_id = account_id
        item.status = ItemStatus.SCHEDULED if start_time else ItemStatus.ASSIGNED
        if start_time:
            item.schedule_time = start_time + timedelta(minutes=max(0, gap_minutes) * len(added))
        item.metadata.update(
            {
                "auto_news_post": "1",
                "source_article_id": article.article_id,
                "source_article_url": article.url,
                "source_name": article.source_name,
                "category": article.category,
                "publish_surface": kind.value.lower(),
            }
        )
        if include_comment:
            item.metadata["auto_news_comment"] = build_news_comment_message(article)
        if article.image_url:
            item.metadata["source_image_url"] = article.image_url
        if article.url:
            seen_urls.add(url_key)
        if article.article_id:
            seen_ids.add(id_key)
        added.append(item)
    return added

def _coerce_news_publish_kind(value: str | PostKind) -> PostKind:
    if isinstance(value, PostKind):
        return value
    normalized = str(value or "").strip().lower()
    aliases = {
        "post": PostKind.POST,
        "text": PostKind.POST,
        "link": PostKind.POST,
        "photo": PostKind.POST,
        "image": PostKind.POST,
        "ảnh": PostKind.POST,
        "story": PostKind.STORY,
    }
    return aliases.get(normalized, PostKind.POST)

def _add_news_item(
    plan: FacebookUploadPlan,
    article: FacebookNewsArticle,
    *,
    kind: PostKind,
) -> PostItem:
    message = build_news_post_message(article)
    image_path = _existing_image_path(article.image_path)
    if kind is PostKind.STORY:
        item = PostItem.from_path(image_path or "", kind=PostKind.STORY, message=message)
        if not image_path:
            item.file_path = ""
            item.file_name = ""
        plan.items.append(item)
    elif image_path:
        item = PostItem.from_path(image_path, kind=PostKind.POST, message=message)
        plan.items.append(item)
    else:
        item = plan.add_text_post(message)
    item.kind = kind
    item.message = message
    item.link = article.url if kind is PostKind.POST and not image_path else ""
    return item

def _existing_image_path(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    path = Path(raw)
    if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}:
        return str(path)
    return ""

def _remaining_post_slots_for_account(plan: FacebookUploadPlan, account_id: str) -> int | None:
    account = plan.account_by_id.get(str(account_id or ""))
    if account is None:
        return 0
    remaining = account.remaining_today
    if remaining is None:
        return None
    active_statuses = {
        ItemStatus.ASSIGNED,
        ItemStatus.SCHEDULED,
        ItemStatus.PENDING,
        ItemStatus.WAITING,
        ItemStatus.UPLOADING,
        ItemStatus.PROCESSING,
    }
    already_planned = sum(
        1
        for item in plan.items
        if item.assigned_account_id == account.account_id
        and item.status in active_statuses
    )
    return max(0, remaining - already_planned)

def _candidate_db_paths() -> list[Path]:
    return [Path("data/newsflow.db"), Path.cwd() / "data" / "newsflow.db"]

def load_news_articles_for_facebook(
    *,
    db_path: str | Path | None = None,
    limit: int = 20,
    use_news_feed_settings: bool = True,
) -> list[FacebookNewsArticle]:
    path = Path(db_path) if db_path else next((p for p in _candidate_db_paths() if p.exists()), None)
    if path is None or not path.exists():
        return []

    source_names: set[str] = set()
    categories: set[str] = set()
    if use_news_feed_settings:
        try:
            from app.services.auto_publish.news_feed_reader import load_news_feed_settings

            settings = load_news_feed_settings()
            feeds = settings.resolve_feeds() if settings else []
            source_names = {feed.source_name for feed in feeds}
            categories = {feed.category for feed in feeds}
        except Exception:
            source_names = set()
            categories = set()

    sql = """
        SELECT
            a.id,
            a.title,
            COALESCE(a.content, a.summary, '') AS content,
            a.summary,
            a.url,
            a.category,
            a.publish_date,
            a.created_at,
            COALESCE(ns.name, '') AS source_name,
            COALESCE(aa.local_path, '') AS image_path,
            COALESCE(aa.url, '') AS image_url
        FROM articles a
        LEFT JOIN news_sources ns ON ns.id = a.source_id
        LEFT JOIN (
            SELECT article_id, MIN(local_path) AS local_path, MIN(url) AS url
            FROM article_assets
            WHERE type IN ('image', 'photo', '')
            GROUP BY article_id
        ) aa ON aa.article_id = a.id
        WHERE COALESCE(a.title, '') != ''
        ORDER BY COALESCE(a.publish_date, a.created_at) DESC, a.id DESC
        LIMIT ?
    """
    fallback_sql = """
        SELECT
            a.id,
            a.title,
            COALESCE(a.content, a.summary, '') AS content,
            a.summary,
            a.url,
            a.category,
            a.publish_date,
            a.created_at,
            COALESCE(ns.name, '') AS source_name,
            '' AS image_path,
            '' AS image_url
        FROM articles a
        LEFT JOIN news_sources ns ON ns.id = a.source_id
        WHERE COALESCE(a.title, '') != ''
        ORDER BY COALESCE(a.publish_date, a.created_at) DESC, a.id DESC
        LIMIT ?
    """
    conn = sqlite3.connect(str(path))
    try:
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(sql, (max(1, int(limit)) * 4,)).fetchall()
        except sqlite3.OperationalError:
            rows = conn.execute(fallback_sql, (max(1, int(limit)) * 4,)).fetchall()
    finally:
        conn.close()

    articles: list[FacebookNewsArticle] = []
    for row in rows:
        article = article_from_mapping(row)
        if source_names and article.source_name and article.source_name not in source_names:
            continue
        if categories and article.category and article.category not in categories:
            continue
        articles.append(article)
        if len(articles) >= limit:
            break
    return articles
