from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable

from app.core.youtube_upload_manager import normalize_tags


DEFAULT_DB_PATH = Path("data") / "newsflow.db"
DEFAULT_OUTPUT_DIR = Path("output") / "youtube_long_news"


@dataclass(slots=True, frozen=True)
class LongNewsArticle:
    id: int
    title: str
    url: str = ""
    content: str = ""
    summary: str = ""
    source_name: str = ""
    category: str = ""
    publish_date: str = ""
    viral_score: float = 0.0
    tags: list[str] = field(default_factory=list)
    visuals: list[str] = field(default_factory=list)

    @property
    def narration_source(self) -> str:
        return self.summary.strip() or self.content.strip()


@dataclass(slots=True, frozen=True)
class LongNewsOptions:
    target_minutes: int = 7
    style: str = "Tổng hợp tin nóng"
    max_segment_chars: int = 850


@dataclass(slots=True, frozen=True)
class LongNewsDraft:
    script_text: str
    title: str
    description: str
    tags: list[str]
    articles: list[LongNewsArticle]
    render_image_paths: list[str]


def load_hot_articles(
    db_path: str | Path = DEFAULT_DB_PATH,
    *,
    limit: int = 10,
    categories: Iterable[str] | None = None,
    source_ids: Iterable[int | str] | None = None,
    active_sources_only: bool = True,
) -> list[LongNewsArticle]:
    """Load hot articles from the NewsFlow SQLite DB.

    This function intentionally uses only article-owned media. It does not
    trigger web image search, because long news videos should stay on-topic.
    """
    path = Path(db_path)
    if not path.exists():
        return []

    category_values = [str(item).strip() for item in categories or [] if str(item).strip()]
    source_values = [str(item).strip() for item in source_ids or [] if str(item).strip()]
    params: list[object] = []
    where = ["COALESCE(a.title, '') <> ''"]
    if active_sources_only:
        where.append("COALESCE(ns.is_active, 1) = 1")
    if category_values:
        placeholders = ", ".join("?" for _ in category_values)
        where.append(f"COALESCE(a.category, '') IN ({placeholders})")
        params.extend(category_values)
    if source_values:
        placeholders = ", ".join("?" for _ in source_values)
        where.append(f"CAST(a.source_id AS TEXT) IN ({placeholders})")
        params.extend(source_values)
    params.append(max(1, int(limit)))

    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            f"""
            SELECT
                a.id, a.source_id, a.title, a.url, a.content, a.summary, a.images,
                a.publish_date, a.category, a.viral_score, a.tags, a.keywords,
                a.created_at, ns.name AS source_name
            FROM articles a
            LEFT JOIN news_sources ns ON ns.id = a.source_id
            WHERE {' AND '.join(where)}
            ORDER BY
                COALESCE(a.viral_score, 0) DESC,
                COALESCE(a.publish_date, a.created_at) DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        articles: list[LongNewsArticle] = []
        for row in rows:
            article_id = int(row["id"])
            visuals = _load_article_visuals(conn, article_id, row["images"])
            articles.append(
                LongNewsArticle(
                    id=article_id,
                    title=str(row["title"] or "").strip(),
                    url=str(row["url"] or "").strip(),
                    content=_clean_text(str(row["content"] or "")),
                    summary=_clean_text(str(row["summary"] or "")),
                    source_name=str(row["source_name"] or "").strip(),
                    category=str(row["category"] or "").strip(),
                    publish_date=str(row["publish_date"] or row["created_at"] or "").strip(),
                    viral_score=float(row["viral_score"] or 0.0),
                    tags=normalize_tags([*_json_list(row["tags"]), *_json_list(row["keywords"])]),
                    visuals=visuals,
                )
            )
        return articles
    finally:
        conn.close()


def collect_article_visuals(article: LongNewsArticle) -> list[str]:
    """Return the article-owned visual references, de-duplicated."""
    return _dedupe([value for value in article.visuals if str(value).strip()])


def build_long_news_script(
    articles: Iterable[LongNewsArticle],
    options: LongNewsOptions | None = None,
) -> LongNewsDraft:
    selected = list(articles)
    if not selected:
        raise ValueError("Chưa có bài báo nào để tạo video dài.")
    opts = options or LongNewsOptions()
    style = (opts.style or "Tổng hợp tin nóng").strip()
    target_minutes = max(5, min(10, int(opts.target_minutes or 7)))

    intro = (
        f"{style} hôm nay. Xin chào quý vị, sau đây là những tin đáng chú ý "
        f"được tổng hợp trong khoảng {target_minutes} phút."
    )
    parts = [intro]
    for index, article in enumerate(selected, start=1):
        source = f" Theo {article.source_name}," if article.source_name else ""
        body = _segment_body(article, max_chars=max(240, opts.max_segment_chars))
        parts.append(
            "\n".join(
                [
                    f"Tin thứ {index}: {article.title}.",
                    f"{source} {body}".strip(),
                ]
            )
        )
        if index < len(selected):
            parts.append("Chuyển sang tin tiếp theo.")
    parts.append(
        "Đó là những tin chính trong bản tin này. Cảm ơn quý vị đã theo dõi, "
        "hãy đăng ký kênh để cập nhật các bản tin tiếp theo."
    )
    script_text = "\n\n".join(part for part in parts if part.strip())

    title = _trim_title(f"{style}: {selected[0].title}")
    description = _build_description(selected, target_minutes, style)
    tags = normalize_tags(["bản tin", "tin tức", style, *(tag for article in selected for tag in article.tags)])
    render_image_paths = _render_image_paths(selected)
    return LongNewsDraft(
        script_text=script_text,
        title=title,
        description=description,
        tags=tags,
        articles=selected,
        render_image_paths=render_image_paths,
    )


def _load_article_visuals(conn: sqlite3.Connection, article_id: int, images_value: object) -> list[str]:
    visuals: list[str] = []
    try:
        rows = conn.execute(
            """
            SELECT local_path, url
            FROM article_assets
            WHERE article_id = ?
              AND LOWER(COALESCE(type, 'image')) IN ('image', 'photo', 'thumbnail')
            ORDER BY id ASC
            """,
            (article_id,),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    for row in rows:
        local_path = str(row["local_path"] or "").strip()
        url = str(row["url"] or "").strip()
        if local_path and Path(local_path).exists():
            visuals.append(local_path)
        if url:
            visuals.append(url)
    visuals.extend(_json_list(images_value))
    return _dedupe(visuals)


def _segment_body(article: LongNewsArticle, *, max_chars: int) -> str:
    text = article.narration_source or article.title
    text = _clean_text(text)
    if len(text) <= max_chars:
        return text
    trimmed = text[:max_chars].rsplit(" ", 1)[0].strip()
    return f"{trimmed}."


def _build_description(articles: list[LongNewsArticle], target_minutes: int, style: str) -> str:
    lines = [f"{style} khoảng {target_minutes} phút.", "", "Các tin trong video:"]
    for index, article in enumerate(articles, start=1):
        when = f" - {article.publish_date}" if article.publish_date else ""
        source = article.source_name or "Không rõ nguồn"
        lines.append(f"{index}. {article.title}")
        lines.append(f"   Nguồn: {source}{when}")
        if article.url:
            lines.append(f"   Link: {article.url}")
    text = "\n".join(lines).strip()
    return text[:5000]


def _render_image_paths(articles: Iterable[LongNewsArticle]) -> list[str]:
    paths: list[str] = []
    for article in articles:
        for visual in article.visuals:
            path = Path(str(visual))
            if path.exists() and path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
                paths.append(str(path))
    return _dedupe(paths)


def _json_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        text = str(value or "").strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            return [text]
        if isinstance(parsed, dict):
            raw = list(parsed.values())
        elif isinstance(parsed, list):
            raw = parsed
        else:
            raw = [parsed]
    return [str(item).strip() for item in raw if str(item).strip()]


def _dedupe(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        clean = str(value or "").strip()
        if not clean or clean in seen:
            continue
        seen.add(clean)
        result.append(clean)
    return result


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _trim_title(text: str) -> str:
    clean = _clean_text(text)
    if len(clean) <= 100:
        return clean
    return clean[:97].rstrip() + "..."


def output_name_for_draft(draft: LongNewsDraft, *, now: datetime | None = None) -> str:
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", draft.title).strip("_").lower()[:36] or "long_news"
    return f"{slug}_{stamp}.mp4"
