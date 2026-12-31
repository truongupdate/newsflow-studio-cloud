"""Local SQLite store for the desktop post queue.

Persists each created/synced post so the queue survives an app restart (R12.8).
Standalone (own table + connection) to keep the module self-contained and easy to
test against a throwaway path.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from app.config.paths import STORAGE_DIR
from app.social_manager.models import Post, QueueItem, map_post_state

DEFAULT_DB_PATH = STORAGE_DIR / "social_manager" / "post_queue.sqlite"


class PostQueueStore:
    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS social_post_queue (
                    post_id TEXT PRIMARY KEY,
                    integration_id TEXT NOT NULL DEFAULT '',
                    platform TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL DEFAULT '',
                    publish_date TEXT,
                    local_state TEXT NOT NULL DEFAULT 'Pending',
                    release_url TEXT
                )
                """
            )

    def upsert(self, item: QueueItem) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO social_post_queue
                    (post_id, integration_id, platform, content, publish_date, local_state, release_url)
                VALUES (:post_id, :integration_id, :platform, :content, :publish_date, :local_state, :release_url)
                ON CONFLICT(post_id) DO UPDATE SET
                    integration_id=excluded.integration_id,
                    platform=excluded.platform,
                    content=excluded.content,
                    publish_date=excluded.publish_date,
                    local_state=excluded.local_state,
                    release_url=excluded.release_url
                """,
                {
                    "post_id": item.post_id,
                    "integration_id": item.integration_id,
                    "platform": item.platform,
                    "content": item.content,
                    "publish_date": item.publish_date.isoformat() if item.publish_date else None,
                    "local_state": item.local_state,
                    "release_url": item.release_url,
                },
            )

    def list(self, *, state: str | None = None) -> list[QueueItem]:
        query = "SELECT * FROM social_post_queue"
        params: tuple = ()
        if state:
            query += " WHERE local_state = ?"
            params = (state,)
        query += " ORDER BY COALESCE(publish_date, '') DESC, post_id"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [_row_to_item(row) for row in rows]

    def sync_from_remote(self, posts: Iterable[Post]) -> int:
        """Upsert queue items from a remote ``GET /posts`` result."""
        count = 0
        for post in posts:
            platform = ""
            integration_id = ""
            if post.integration is not None:
                platform = post.integration.providerIdentifier or ""
                integration_id = post.integration.id or ""
            self.upsert(
                QueueItem(
                    post_id=post.id,
                    integration_id=integration_id,
                    platform=platform,
                    content=post.content or "",
                    publish_date=post.publishDate,
                    local_state=map_post_state(post.state),
                    release_url=post.releaseURL,
                )
            )
            count += 1
        return count

    def delete(self, post_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM social_post_queue WHERE post_id = ?", (post_id,))


def _row_to_item(row: sqlite3.Row) -> QueueItem:
    publish_date = None
    if row["publish_date"]:
        try:
            publish_date = datetime.fromisoformat(row["publish_date"])
        except ValueError:
            publish_date = None
    return QueueItem(
        post_id=row["post_id"],
        integration_id=row["integration_id"],
        platform=row["platform"],
        content=row["content"],
        publish_date=publish_date,
        local_state=row["local_state"],
        release_url=row["release_url"],
    )
