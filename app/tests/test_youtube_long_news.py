from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app.services.youtube_long_news import (
    LongNewsOptions,
    build_long_news_script,
    collect_article_visuals,
    load_hot_articles,
)


def _make_db(path: Path, image_path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE news_sources (
                id INTEGER PRIMARY KEY,
                name TEXT,
                url TEXT,
                rss_url TEXT,
                is_active INTEGER
            );
            CREATE TABLE articles (
                id INTEGER PRIMARY KEY,
                source_id INTEGER,
                title TEXT,
                url TEXT,
                content TEXT,
                summary TEXT,
                images TEXT,
                publish_date TEXT,
                category TEXT,
                language TEXT,
                viral_score REAL,
                status TEXT,
                created_at TEXT,
                updated_at TEXT,
                tags TEXT,
                keywords TEXT
            );
            CREATE TABLE article_assets (
                id INTEGER PRIMARY KEY,
                article_id INTEGER,
                type TEXT,
                origin TEXT,
                url TEXT,
                local_path TEXT
            );
            """
        )
        conn.execute(
            "INSERT INTO news_sources (id, name, is_active) VALUES (1, 'VnExpress', 1)"
        )
        conn.execute(
            "INSERT INTO news_sources (id, name, is_active) VALUES (2, 'Inactive', 0)"
        )
        rows = [
            (
                1,
                1,
                "Tin nóng số một",
                "https://example.test/one",
                "Nội dung đầy đủ của tin nóng số một. Có nhiều chi tiết đáng chú ý.",
                "",
                json.dumps(["https://cdn.example.test/one.jpg"]),
                "2026-06-24 08:00:00",
                "Thời sự",
                9.0,
                json.dumps(["metro", "ha noi"]),
            ),
            (
                2,
                1,
                "Tin nóng số hai",
                "https://example.test/two",
                "",
                "Tóm tắt tin số hai.",
                "[]",
                "2026-06-24 09:00:00",
                "Kinh doanh",
                7.0,
                json.dumps(["kinh te"]),
            ),
            (
                3,
                2,
                "Tin nguồn tắt",
                "https://example.test/off",
                "Không được lấy khi chỉ lấy nguồn active.",
                "",
                "[]",
                "2026-06-24 10:00:00",
                "Thời sự",
                100.0,
                "[]",
            ),
        ]
        conn.executemany(
            """
            INSERT INTO articles (
                id, source_id, title, url, content, summary, images, publish_date,
                category, viral_score, tags
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.execute(
            """
            INSERT INTO article_assets (article_id, type, origin, url, local_path)
            VALUES (1, 'image', 'article', 'https://cdn.example.test/local.jpg', ?)
            """,
            (str(image_path),),
        )
        conn.commit()
    finally:
        conn.close()


def test_load_hot_articles_sorts_and_uses_active_sources(tmp_path: Path) -> None:
    image = tmp_path / "article.jpg"
    image.write_bytes(b"img")
    db = tmp_path / "newsflow.db"
    _make_db(db, image)

    articles = load_hot_articles(db, limit=5, active_sources_only=True)

    assert [article.id for article in articles] == [1, 2]
    assert articles[0].source_name == "VnExpress"
    assert articles[0].visuals[:2] == [str(image), "https://cdn.example.test/local.jpg"]


def test_collect_article_visuals_only_returns_assets_from_the_article(tmp_path: Path) -> None:
    image = tmp_path / "article.jpg"
    image.write_bytes(b"img")
    db = tmp_path / "newsflow.db"
    _make_db(db, image)
    article = load_hot_articles(db, limit=1)[0]

    visuals = collect_article_visuals(article)

    assert str(image) in visuals
    assert "https://cdn.example.test/one.jpg" in visuals
    assert all("unrelated" not in value for value in visuals)


def test_build_long_news_script_includes_segments_and_youtube_metadata(tmp_path: Path) -> None:
    image = tmp_path / "article.jpg"
    image.write_bytes(b"img")
    db = tmp_path / "newsflow.db"
    _make_db(db, image)
    articles = load_hot_articles(db, limit=2)

    draft = build_long_news_script(
        articles,
        LongNewsOptions(target_minutes=7, style="Bản tin tối"),
    )

    assert "Bản tin tối" in draft.script_text
    assert "Tin nóng số một" in draft.script_text
    assert "Tin nóng số hai" in draft.script_text
    assert "Chuyển sang tin tiếp theo" in draft.script_text
    assert draft.title.startswith("Bản tin tối")
    assert len(draft.title) <= 100
    assert "Nguồn: VnExpress" in draft.description
    assert {"bản tin", "tin tức"}.issubset(set(draft.tags))
    assert draft.render_image_paths == [str(image)]
