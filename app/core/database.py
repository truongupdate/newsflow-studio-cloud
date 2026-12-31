from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.core.config import DATA_DIR, ensure_app_dirs
from app.core.reup.campaigns import MetadataTemplate, ReupCampaign, ReupCampaignTarget, ReupVideoAsset
from app.core.reup.models import ReupJob

DB_PATH = DATA_DIR / "ai_video_factory.db"
SCHEMA_VERSION = 4


@dataclass(slots=True)
class JobRecord:
    job_id: str
    source: str
    job_type: str = "workflow"
    status: str = "pending"
    step: str = "created"
    progress: int = 0
    output_path: str = ""
    error: str = ""
    payload: dict[str, Any] | None = None
    input_path: str = ""
    input_type: str = "video"
    workflow_type: str = ""


class _SharedConnection:
    """Context-manager wrapper around a thread-local ``sqlite3.Connection``.

    Existing call sites use ``with database.connect() as db: db.execute(...)``.
    To let worker threads reuse a single connection (instead of opening a new
    one and re-applying PRAGMAs on every query), ``connect()`` returns this
    wrapper. ``__enter__`` hands back the real connection so ``db.execute(...)``
    keeps working unchanged, while ``__exit__`` only commits/rolls back —
    matching ``sqlite3.Connection`` semantics — but NEVER closes, so the
    connection stays cached for the next query.

    Nested ``with database.connect()`` blocks on the same thread are
    reference-counted via the shared thread-local state so only the outermost
    block finalizes the transaction.
    """

    __slots__ = ("_connection", "_state")

    def __init__(self, connection: sqlite3.Connection, state: threading.local) -> None:
        self._connection = connection
        self._state = state

    def __getattr__(self, name: str) -> Any:
        # Delegate any direct attribute access (e.g. when the wrapper is used
        # without a ``with`` block) to the underlying connection.
        return getattr(self._connection, name)

    def __enter__(self) -> sqlite3.Connection:
        self._state.depth = getattr(self._state, "depth", 0) + 1
        return self._connection

    def __exit__(self, exc_type, exc, tb) -> bool:
        self._state.depth = getattr(self._state, "depth", 1) - 1
        if self._state.depth > 0:
            # Inner nested block on the same thread: defer commit/rollback to
            # the outermost ``with`` so the whole unit of work stays atomic.
            return False
        if exc_type is None:
            self._connection.commit()
        else:
            self._connection.rollback()
        return False


class AppDatabase:
    def __init__(self, path: Path | None = None):
        ensure_app_dirs()
        self.path = Path(path) if path is not None else DATA_DIR / "ai_video_factory.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Per-thread connection cache. Each worker thread (e.g. the BatchQueue
        # ThreadPoolExecutor) reuses one connection so PRAGMAs are applied once
        # rather than on every query, and check_same_thread stays satisfied.
        self._local = threading.local()
        self._connections_lock = threading.Lock()
        self._connections: list[sqlite3.Connection] = []
        self.migrate()

    def _thread_connection(self) -> sqlite3.Connection:
        """Return (creating if needed) this thread's cached connection."""
        connection = getattr(self._local, "connection", None)
        if connection is None:
            connection = sqlite3.connect(self.path, timeout=30)
            connection.row_factory = sqlite3.Row
            self._apply_connection_pragmas(connection)
            self._local.connection = connection
            self._local.depth = 0
            with self._connections_lock:
                self._connections.append(connection)
        return connection

    def connect(self) -> sqlite3.Connection:
        # Reuse this thread's connection and wrap it so the well-established
        # ``with self.connect() as db`` pattern still commits/rolls back, but
        # keeps the connection alive for subsequent queries on the same thread.
        connection = self._thread_connection()
        return _SharedConnection(connection, self._local)  # type: ignore[return-value]

    def close(self) -> None:
        """Close and forget the calling thread's cached connection (if any)."""
        connection = getattr(self._local, "connection", None)
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error:
                pass
            with self._connections_lock:
                try:
                    self._connections.remove(connection)
                except ValueError:
                    pass
        self._local.connection = None
        self._local.depth = 0

    def dispose(self) -> None:
        """Close every cached connection across all threads (call on app exit)."""
        self.close()
        with self._connections_lock:
            connections = list(self._connections)
            self._connections.clear()
        for connection in connections:
            try:
                connection.close()
            except sqlite3.Error:
                # check_same_thread forbids closing another thread's connection
                # from here; ignore — it is released when that thread/GC ends.
                pass

    @staticmethod
    def _apply_connection_pragmas(connection: sqlite3.Connection) -> None:
        # PRAGMA busy_timeout is per-connection in SQLite. Worker threads keep
        # their own cached connection via connect(); without this they would use
        # the default 0ms timeout and raise "database is locked" immediately on
        # contention instead of waiting. journal_mode=WAL is persisted at the
        # database level but is cheap and idempotent to assert here as well.
        # These PRAGMAs now run once per thread connection, not once per query.
        try:
            connection.execute("PRAGMA busy_timeout=30000")
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute("PRAGMA foreign_keys=ON")
        except sqlite3.Error:
            # Never let PRAGMA tuning prevent a usable connection from returning.
            pass

    def migrate(self) -> None:
        with self.connect() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    job_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    step TEXT NOT NULL,
                    progress INTEGER NOT NULL DEFAULT 0,
                    output_path TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._ensure_job_columns(db)
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS presets (
                    name TEXT PRIMARY KEY,
                    preset_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS render_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    output_path TEXT NOT NULL,
                    duration_seconds REAL,
                    created_at REAL NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS character_cards (
                    name TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS characters (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    age TEXT NOT NULL DEFAULT '',
                    gender TEXT NOT NULL DEFAULT '',
                    face_description TEXT NOT NULL DEFAULT '',
                    hair TEXT NOT NULL DEFAULT '',
                    outfit TEXT NOT NULL DEFAULT '',
                    accessories TEXT NOT NULL DEFAULT '',
                    body_type TEXT NOT NULL DEFAULT '',
                    personality TEXT NOT NULL DEFAULT '',
                    art_style TEXT NOT NULL DEFAULT '',
                    negative_traits TEXT NOT NULL DEFAULT '',
                    reference_images_json TEXT NOT NULL DEFAULT '[]',
                    primary_reference_image TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS trend_cards (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            self._ensure_trend_columns(db)
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS reup_jobs (
                    id TEXT PRIMARY KEY,
                    campaign_id TEXT NOT NULL DEFAULT '',
                    video_id TEXT NOT NULL DEFAULT '',
                    platform TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    channel_id TEXT NOT NULL DEFAULT '',
                    video_path TEXT NOT NULL,
                    processed_video_path TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    thumbnail_path TEXT NOT NULL DEFAULT '',
                    privacy TEXT NOT NULL DEFAULT 'private',
                    schedule_time TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    progress INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT NOT NULL DEFAULT '',
                    options_json TEXT NOT NULL DEFAULT '{}',
                    max_retries INTEGER NOT NULL DEFAULT 3,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    delay_seconds INTEGER NOT NULL DEFAULT 5,
                    remote_id TEXT NOT NULL DEFAULT '',
                    remote_url TEXT NOT NULL DEFAULT '',
                    publish_url TEXT NOT NULL DEFAULT '',
                    log_path TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    started_at REAL NOT NULL DEFAULT 0,
                    finished_at REAL NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._ensure_reup_columns(db)
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS reup_job_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    level TEXT NOT NULL DEFAULT 'info',
                    message TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS reup_campaigns (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'draft',
                    schedule_mode TEXT NOT NULL DEFAULT 'now',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS reup_videos (
                    id TEXT PRIMARY KEY,
                    campaign_id TEXT NOT NULL DEFAULT '',
                    path TEXT NOT NULL,
                    file_path TEXT NOT NULL DEFAULT '',
                    file_name TEXT NOT NULL DEFAULT '',
                    thumbnail_path TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    duration REAL NOT NULL DEFAULT 0,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    size INTEGER NOT NULL DEFAULT 0,
                    width INTEGER NOT NULL DEFAULT 0,
                    height INTEGER NOT NULL DEFAULT 0,
                    ratio TEXT NOT NULL DEFAULT '',
                    resolution TEXT NOT NULL DEFAULT '',
                    codec TEXT NOT NULL DEFAULT '',
                    video_hash TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'new',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS reup_campaign_targets (
                    id TEXT PRIMARY KEY,
                    campaign_id TEXT NOT NULL,
                    video_id TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft',
                    schedule_time TEXT NOT NULL DEFAULT '',
                    job_id TEXT NOT NULL DEFAULT '',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS metadata_templates (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    platform TEXT NOT NULL DEFAULT 'all',
                    title_template TEXT NOT NULL DEFAULT '{title}',
                    description_template TEXT NOT NULL DEFAULT '',
                    hashtag_template TEXT NOT NULL DEFAULT '',
                    tag_template TEXT NOT NULL DEFAULT '',
                    thumbnail_rule TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT '',
                    privacy TEXT NOT NULL DEFAULT 'private',
                    schedule_rule TEXT NOT NULL DEFAULT '',
                    is_default INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS platform_limits (
                    id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    max_videos_per_day INTEGER NOT NULL DEFAULT 0,
                    delay_seconds INTEGER NOT NULL DEFAULT 0,
                    allowed_windows_json TEXT NOT NULL DEFAULT '[]',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    updated_at REAL NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS uploaded_video_history (
                    id TEXT PRIMARY KEY,
                    video_hash TEXT NOT NULL,
                    identity_hash TEXT NOT NULL DEFAULT '',
                    video_path TEXT NOT NULL DEFAULT '',
                    platform TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    remote_id TEXT NOT NULL DEFAULT '',
                    remote_url TEXT NOT NULL DEFAULT '',
                    publish_url TEXT NOT NULL DEFAULT '',
                    campaign_id TEXT NOT NULL DEFAULT '',
                    job_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    uploaded_at REAL NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS reup_file_actions (
                    id TEXT PRIMARY KEY,
                    video_path TEXT NOT NULL,
                    action TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT '',
                    message TEXT NOT NULL DEFAULT '',
                    related_job_ids_json TEXT NOT NULL DEFAULT '[]',
                    remote_urls_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS social_accounts (
                    id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    account_id TEXT NOT NULL DEFAULT '',
                    channel_id TEXT NOT NULL DEFAULT '',
                    page_id TEXT NOT NULL DEFAULT '',
                    open_id TEXT NOT NULL DEFAULT '',
                    avatar_url TEXT NOT NULL DEFAULT '',
                    group_name TEXT NOT NULL DEFAULT '',
                    access_token_encrypted TEXT NOT NULL DEFAULT '',
                    refresh_token_encrypted TEXT NOT NULL DEFAULT '',
                    token_expires_at REAL NOT NULL DEFAULT 0,
                    scopes TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'disconnected',
                    token_status TEXT NOT NULL DEFAULT '',
                    quota_status TEXT NOT NULL DEFAULT '',
                    daily_limit INTEGER NOT NULL DEFAULT 0,
                    posted_today INTEGER NOT NULL DEFAULT 0,
                    is_default INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_checked_at REAL NOT NULL DEFAULT 0
                )
                """
            )
            self._ensure_reup_bulk_columns(db)
            self._ensure_social_account_columns(db)
            # Auto Publish Jobs table for automated video publishing pipeline
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS auto_publish_jobs (
                    id TEXT PRIMARY KEY,
                    source_type TEXT NOT NULL,
                    source_value TEXT NOT NULL,
                    topic TEXT NOT NULL DEFAULT '',
                    voice_style TEXT NOT NULL DEFAULT 'casual',
                    duration_sec INTEGER NOT NULL DEFAULT 30,
                    aspect_ratio TEXT NOT NULL DEFAULT '9:16',
                    platforms TEXT NOT NULL DEFAULT '[]',
                    caption TEXT NOT NULL DEFAULT '',
                    hashtags TEXT NOT NULL DEFAULT '',
                    scheduled_at REAL,
                    auto_publish INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    current_step TEXT NOT NULL DEFAULT '',
                    progress INTEGER NOT NULL DEFAULT 0,
                    error_log TEXT NOT NULL DEFAULT '',
                    output_video_path TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            db.execute("CREATE INDEX IF NOT EXISTS idx_reup_jobs_status ON reup_jobs(status)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_reup_jobs_platform ON reup_jobs(platform)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_reup_logs_job_id ON reup_job_logs(job_id)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_reup_campaigns_status ON reup_campaigns(status)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_reup_videos_campaign ON reup_videos(campaign_id)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_reup_targets_campaign ON reup_campaign_targets(campaign_id)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_reup_targets_video ON reup_campaign_targets(video_id)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_metadata_templates_platform ON metadata_templates(platform)")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_uploaded_history_lookup ON uploaded_video_history(video_hash, platform, account_id)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_uploaded_history_identity_lookup ON uploaded_video_history(identity_hash, platform, account_id)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS idx_reup_file_actions_video ON reup_file_actions(video_path)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_social_accounts_platform ON social_accounts(platform)")
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_social_accounts_platform_account ON social_accounts(platform, account_id)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS idx_auto_publish_jobs_status ON auto_publish_jobs(status)")
            # Hot-path indexes for the jobs table. The dashboard/batch UI and the
            # batch queue repeatedly run "ORDER BY updated_at DESC LIMIT ?" and
            # filter by (job_type, status); without these every refresh is a full
            # table scan + sort.
            db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_updated_at ON jobs(updated_at DESC)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_type_status ON jobs(job_type, status)")
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def _ensure_job_columns(self, db: sqlite3.Connection) -> None:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)").fetchall()}
        additions = {
            "input_path": "TEXT NOT NULL DEFAULT ''",
            "input_type": "TEXT NOT NULL DEFAULT 'video'",
            "workflow_type": "TEXT NOT NULL DEFAULT ''",
            "current_step": "TEXT NOT NULL DEFAULT ''",
            "error_message": "TEXT NOT NULL DEFAULT ''",
            "settings_json": "TEXT NOT NULL DEFAULT '{}'",
            "attempts": "INTEGER NOT NULL DEFAULT 0",
            "max_retries": "INTEGER NOT NULL DEFAULT 1",
            "log_path": "TEXT NOT NULL DEFAULT ''",
        }
        for name, definition in additions.items():
            if name not in columns:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition}")
        db.execute("UPDATE jobs SET input_path=source WHERE input_path=''")
        db.execute("UPDATE jobs SET workflow_type=job_type WHERE workflow_type=''")
        db.execute("UPDATE jobs SET current_step=step WHERE current_step=''")
        db.execute("UPDATE jobs SET error_message=error WHERE error_message=''")
        db.execute("UPDATE jobs SET settings_json=payload_json WHERE settings_json='{}' AND payload_json!='{}'")

    def _ensure_trend_columns(self, db: sqlite3.Connection) -> None:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(trend_cards)").fetchall()}
        additions = {
            "trend_id": "TEXT NOT NULL DEFAULT ''",
            "niche": "TEXT NOT NULL DEFAULT ''",
            "country": "TEXT NOT NULL DEFAULT ''",
            "language": "TEXT NOT NULL DEFAULT ''",
            "platform": "TEXT NOT NULL DEFAULT ''",
            "source_url": "TEXT NOT NULL DEFAULT ''",
            "updated_at": "REAL NOT NULL DEFAULT 0",
        }
        for name, definition in additions.items():
            if name not in columns:
                db.execute(f"ALTER TABLE trend_cards ADD COLUMN {name} {definition}")
        db.execute("UPDATE trend_cards SET trend_id='trend_' || id WHERE trend_id=''")
        db.execute("UPDATE trend_cards SET updated_at=created_at WHERE updated_at=0")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_trend_cards_trend_id ON trend_cards(trend_id)")

    def _ensure_reup_columns(self, db: sqlite3.Connection) -> None:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(reup_jobs)").fetchall()}
        additions = {
            "campaign_id": "TEXT NOT NULL DEFAULT ''",
            "video_id": "TEXT NOT NULL DEFAULT ''",
            "channel_id": "TEXT NOT NULL DEFAULT ''",
            "processed_video_path": "TEXT NOT NULL DEFAULT ''",
            "options_json": "TEXT NOT NULL DEFAULT '{}'",
            "max_retries": "INTEGER NOT NULL DEFAULT 3",
            "retry_count": "INTEGER NOT NULL DEFAULT 0",
            "attempts": "INTEGER NOT NULL DEFAULT 0",
            "delay_seconds": "INTEGER NOT NULL DEFAULT 5",
            "remote_id": "TEXT NOT NULL DEFAULT ''",
            "remote_url": "TEXT NOT NULL DEFAULT ''",
            "publish_url": "TEXT NOT NULL DEFAULT ''",
            "file_action": "TEXT NOT NULL DEFAULT ''",
            "log_path": "TEXT NOT NULL DEFAULT ''",
            "started_at": "REAL NOT NULL DEFAULT 0",
            "finished_at": "REAL NOT NULL DEFAULT 0",
        }
        for name, definition in additions.items():
            if name not in columns:
                db.execute(f"ALTER TABLE reup_jobs ADD COLUMN {name} {definition}")

    def _ensure_reup_bulk_columns(self, db: sqlite3.Connection) -> None:
        table_additions: dict[str, dict[str, str]] = {
            "reup_job_logs": {
                "level": "TEXT NOT NULL DEFAULT 'info'",
            },
            "reup_campaigns": {
                "description": "TEXT NOT NULL DEFAULT ''",
                "schedule_mode": "TEXT NOT NULL DEFAULT 'now'",
            },
            "reup_videos": {
                "file_path": "TEXT NOT NULL DEFAULT ''",
                "file_name": "TEXT NOT NULL DEFAULT ''",
                "thumbnail_path": "TEXT NOT NULL DEFAULT ''",
                "size": "INTEGER NOT NULL DEFAULT 0",
                "ratio": "TEXT NOT NULL DEFAULT ''",
                "resolution": "TEXT NOT NULL DEFAULT ''",
                "codec": "TEXT NOT NULL DEFAULT ''",
                "video_hash": "TEXT NOT NULL DEFAULT ''",
            },
            "uploaded_video_history": {
                "remote_url": "TEXT NOT NULL DEFAULT ''",
                "uploaded_at": "REAL NOT NULL DEFAULT 0",
                "identity_hash": "TEXT NOT NULL DEFAULT ''",
            },
            "social_accounts": {
                "group_name": "TEXT NOT NULL DEFAULT ''",
                "token_status": "TEXT NOT NULL DEFAULT ''",
                "quota_status": "TEXT NOT NULL DEFAULT ''",
                "daily_limit": "INTEGER NOT NULL DEFAULT 0",
                "posted_today": "INTEGER NOT NULL DEFAULT 0",
            },
        }
        for table, additions in table_additions.items():
            columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})").fetchall()}
            for name, definition in additions.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        db.execute("UPDATE reup_videos SET file_path=path WHERE file_path=''")
        db.execute("UPDATE reup_videos SET file_name=path WHERE file_name=''")
        db.execute("UPDATE reup_videos SET size=size_bytes WHERE size=0 AND size_bytes>0")
        db.execute("UPDATE uploaded_video_history SET remote_url=publish_url WHERE remote_url=''")
        db.execute("UPDATE uploaded_video_history SET uploaded_at=created_at WHERE uploaded_at=0")

    def _ensure_social_account_columns(self, db: sqlite3.Connection) -> None:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(social_accounts)").fetchall()}
        additions = {
            "metadata_json": "TEXT NOT NULL DEFAULT '{}'",
            "last_checked_at": "REAL NOT NULL DEFAULT 0",
            "group_name": "TEXT NOT NULL DEFAULT ''",
            "token_status": "TEXT NOT NULL DEFAULT ''",
            "quota_status": "TEXT NOT NULL DEFAULT ''",
            "daily_limit": "INTEGER NOT NULL DEFAULT 0",
            "posted_today": "INTEGER NOT NULL DEFAULT 0",
        }
        for name, definition in additions.items():
            if name not in columns:
                db.execute(f"ALTER TABLE social_accounts ADD COLUMN {name} {definition}")

    def upsert_job(self, job: JobRecord) -> None:
        now = time.time()
        payload_json = json.dumps(job.payload or {}, ensure_ascii=False)
        input_path = job.input_path or job.source
        workflow_type = job.workflow_type or job.job_type
        current_step = job.step
        error_message = job.error
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO jobs (
                    job_id, source, job_type, status, step, progress, output_path,
                    error, payload_json, created_at, updated_at,
                    input_path, input_type, workflow_type, current_step, error_message, settings_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    source=excluded.source,
                    job_type=excluded.job_type,
                    status=excluded.status,
                    step=excluded.step,
                    progress=excluded.progress,
                    output_path=excluded.output_path,
                    error=excluded.error,
                    payload_json=excluded.payload_json,
                    input_path=excluded.input_path,
                    input_type=excluded.input_type,
                    workflow_type=excluded.workflow_type,
                    current_step=excluded.current_step,
                    error_message=excluded.error_message,
                    settings_json=excluded.settings_json,
                    updated_at=excluded.updated_at
                """,
                (
                    job.job_id,
                    job.source,
                    job.job_type,
                    job.status,
                    job.step,
                    job.progress,
                    job.output_path,
                    job.error,
                    payload_json,
                    now,
                    now,
                    input_path,
                    job.input_type,
                    workflow_type,
                    current_step,
                    error_message,
                    payload_json,
                ),
            )

    def _job_update_assignments(self, changes: dict[str, Any]) -> tuple[list[str], list[Any]]:
        aliases = {
            "step": "current_step",
            "error": "error_message",
            "payload_json": "settings_json",
        }
        allowed = {
            "status",
            "step",
            "progress",
            "output_path",
            "error",
            "input_path",
            "input_type",
            "workflow_type",
            "current_step",
            "error_message",
            "settings_json",
            "attempts",
            "max_retries",
            "log_path",
        }
        assignments = [f"{key}=?" for key in changes if key in allowed]
        values = [changes[key] for key in changes if key in allowed]
        for legacy_key, new_key in aliases.items():
            if legacy_key in changes and new_key not in changes:
                assignments.append(f"{new_key}=?")
                values.append(changes[legacy_key])
            if new_key in changes and legacy_key not in changes and legacy_key in {"step", "error"}:
                assignments.append(f"{legacy_key}=?")
                values.append(changes[new_key])
        return assignments, values

    def update_job(self, job_id: str, **changes: Any) -> None:
        assignments, values = self._job_update_assignments(changes)
        if not assignments:
            return
        values.extend([time.time(), job_id])
        with self.connect() as db:
            db.execute(
                f"UPDATE jobs SET {', '.join(assignments)}, updated_at=? WHERE job_id=?",
                values,
            )

    def try_update_job_status(self, job_id: str, expected_statuses: set[str], **changes: Any) -> bool:
        assignments, values = self._job_update_assignments(changes)
        statuses = [str(status) for status in expected_statuses if str(status)]
        if not assignments or not statuses:
            return False
        placeholders = ",".join("?" for _ in statuses)
        values.extend([time.time(), job_id, *statuses])
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                f"""
                UPDATE jobs
                SET {", ".join(assignments)}, updated_at=?
                WHERE job_id=? AND status IN ({placeholders})
                """,
                values,
            )
            return int(cursor.rowcount or 0) == 1

    def update_job_payload(self, job_id: str, payload: dict[str, Any]) -> None:
        payload_json = json.dumps(payload, ensure_ascii=False)
        with self.connect() as db:
            db.execute(
                "UPDATE jobs SET payload_json=?, settings_json=?, updated_at=? WHERE job_id=?",
                (payload_json, payload_json, time.time(), job_id),
            )

    def add_render_history(self, job_id: str, output_path: str, duration_seconds: float | None = None) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO render_history (job_id, output_path, duration_seconds, created_at) VALUES (?, ?, ?, ?)",
                (job_id, output_path, duration_seconds, time.time()),
            )

    def list_jobs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM jobs ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_job(row) for row in rows]

    def list_jobs_by_type(
        self,
        job_type_prefix: str,
        *,
        statuses: set[str] | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """Return jobs whose job_type starts with ``job_type_prefix``.

        Pushes the (job_type, status) filtering into SQLite so callers do not
        load and filter the entire jobs table in Python. Uses idx_jobs_type_status.
        """
        query = "SELECT * FROM jobs WHERE job_type LIKE ?"
        params: list[Any] = [f"{job_type_prefix}%"]
        status_list = [str(status) for status in (statuses or set()) if str(status)]
        if status_list:
            placeholders = ",".join("?" for _ in status_list)
            query += f" AND status IN ({placeholders})"
            params.extend(status_list)
        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(limit)
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        return [self._row_to_job(row) for row in rows]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        return self._row_to_job(row) if row else None

    def delete_jobs(self, job_ids: list[str]) -> None:
        if not job_ids:
            return
        placeholders = ",".join("?" for _ in job_ids)
        with self.connect() as db:
            db.execute(f"DELETE FROM jobs WHERE job_id IN ({placeholders})", job_ids)

    def clear_jobs_by_status(self, statuses: list[str], *, job_type_prefix: str = "") -> int:
        if not statuses:
            return 0
        placeholders = ",".join("?" for _ in statuses)
        params: list[Any] = list(statuses)
        query = f"DELETE FROM jobs WHERE status IN ({placeholders})"
        if job_type_prefix:
            query += " AND job_type LIKE ?"
            params.append(f"{job_type_prefix}%")
        with self.connect() as db:
            cursor = db.execute(query, params)
            return int(cursor.rowcount or 0)

    def save_preset(self, name: str, preset_type: str, payload: dict[str, Any]) -> None:
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO presets (name, preset_type, payload_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    preset_type=excluded.preset_type,
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                (name, preset_type, json.dumps(payload, ensure_ascii=False), time.time()),
            )

    def load_preset(self, name: str) -> dict[str, Any]:
        with self.connect() as db:
            row = db.execute("SELECT payload_json FROM presets WHERE name=?", (name,)).fetchone()
        return json.loads(row["payload_json"]) if row else {}

    def list_presets(self, preset_type: str | None = None) -> dict[str, dict[str, Any]]:
        query = "SELECT name, payload_json FROM presets"
        params: tuple[Any, ...] = ()
        if preset_type:
            query += " WHERE preset_type=?"
            params = (preset_type,)
        query += " ORDER BY updated_at DESC"
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        return {row["name"]: json.loads(row["payload_json"] or "{}") for row in rows}

    def delete_preset(self, name: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM presets WHERE name=?", (name,))

    def save_character_card(self, name: str, payload: dict[str, Any]) -> None:
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO character_cards (name, payload_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET payload_json=excluded.payload_json, updated_at=excluded.updated_at
                """,
                (name, json.dumps(payload, ensure_ascii=False), time.time()),
            )

    def load_character_card(self, name: str) -> dict[str, Any]:
        with self.connect() as db:
            row = db.execute("SELECT payload_json FROM character_cards WHERE name=?", (name,)).fetchone()
        return json.loads(row["payload_json"]) if row else {}

    def save_trend_card(self, payload: dict[str, Any]) -> str:
        now = time.time()
        trend_id = str(payload.get("trend_id") or payload.get("id") or f"trend_{int(now * 1000)}")
        created_at = float(payload.get("created_at") or now)
        updated_at = float(payload.get("updated_at") or now)
        title = str(payload.get("title") or "Untitled trend")
        payload = dict(payload)
        payload["trend_id"] = trend_id
        payload["created_at"] = created_at
        payload["updated_at"] = updated_at
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO trend_cards (
                    trend_id, title, niche, country, language, platform, source_url,
                    payload_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trend_id) DO UPDATE SET
                    title=excluded.title,
                    niche=excluded.niche,
                    country=excluded.country,
                    language=excluded.language,
                    platform=excluded.platform,
                    source_url=excluded.source_url,
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                (
                    trend_id,
                    title,
                    str(payload.get("niche") or ""),
                    str(payload.get("country") or ""),
                    str(payload.get("language") or ""),
                    str(payload.get("platform") or ""),
                    str(payload.get("source_url") or ""),
                    json.dumps(payload, ensure_ascii=False),
                    created_at,
                    updated_at,
                ),
            )
        return trend_id

    def get_trend_card(self, trend_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM trend_cards WHERE trend_id=?", (trend_id,)).fetchone()
        return self._row_to_trend(row) if row else None

    def list_trend_cards(
        self, *, search: str = "", niche: str = "", platform: str = "", country: str = ""
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM trend_cards WHERE 1=1"
        params: list[Any] = []
        if search:
            query += " AND (title LIKE ? OR niche LIKE ? OR payload_json LIKE ?)"
            term = f"%{search}%"
            params.extend([term, term, term])
        if niche:
            query += " AND niche=?"
            params.append(niche)
        if platform:
            query += " AND platform=?"
            params.append(platform)
        if country:
            query += " AND country=?"
            params.append(country)
        query += " ORDER BY updated_at DESC"
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        return [self._row_to_trend(row) for row in rows]

    def delete_trend_card(self, trend_id: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM trend_cards WHERE trend_id=?", (trend_id,))

    def upsert_reup_job(self, job: ReupJob) -> None:
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO reup_jobs (
                    id, platform, account_id, video_path, title, description, tags_json,
                    thumbnail_path, privacy, schedule_time, status, progress, error_message,
                    options_json, max_retries, attempts, delay_seconds, remote_id, publish_url, file_action,
                    log_path, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    platform=excluded.platform,
                    account_id=excluded.account_id,
                    video_path=excluded.video_path,
                    title=excluded.title,
                    description=excluded.description,
                    tags_json=excluded.tags_json,
                    thumbnail_path=excluded.thumbnail_path,
                    privacy=excluded.privacy,
                    schedule_time=excluded.schedule_time,
                    status=excluded.status,
                    progress=excluded.progress,
                    error_message=excluded.error_message,
                    options_json=excluded.options_json,
                    max_retries=excluded.max_retries,
                    attempts=excluded.attempts,
                    delay_seconds=excluded.delay_seconds,
                    remote_id=excluded.remote_id,
                    publish_url=excluded.publish_url,
                    file_action=excluded.file_action,
                    log_path=excluded.log_path,
                    updated_at=excluded.updated_at
                """,
                job.to_db_tuple(),
            )

    def update_reup_job(self, job_id: str, **changes: Any) -> None:
        assignments, values = self._reup_update_assignments(changes)
        if not assignments:
            return
        values.extend([time.time(), job_id])
        with self.connect() as db:
            db.execute(
                f"UPDATE reup_jobs SET {', '.join(assignments)}, updated_at=? WHERE id=?",
                values,
            )

    def _reup_update_assignments(self, changes: dict[str, Any]) -> tuple[list[str], list[Any]]:
        allowed = {
            "campaign_id",
            "video_id",
            "platform",
            "account_id",
            "channel_id",
            "video_path",
            "processed_video_path",
            "title",
            "description",
            "tags_json",
            "thumbnail_path",
            "privacy",
            "schedule_time",
            "status",
            "progress",
            "error_message",
            "options_json",
            "max_retries",
            "retry_count",
            "attempts",
            "delay_seconds",
            "remote_id",
            "remote_url",
            "publish_url",
            "file_action",
            "log_path",
            "started_at",
            "finished_at",
        }
        assignments = [f"{key}=?" for key in changes if key in allowed]
        values = [changes[key] for key in changes if key in allowed]
        return assignments, values

    def try_update_reup_status(self, job_id: str, expected_statuses: set[str], **changes: Any) -> bool:
        assignments, values = self._reup_update_assignments(changes)
        statuses = [str(status) for status in expected_statuses if str(status)]
        if not assignments or not statuses:
            return False
        placeholders = ",".join("?" for _ in statuses)
        values.extend([time.time(), job_id, *statuses])
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                f"""
                UPDATE reup_jobs
                SET {", ".join(assignments)}, updated_at=?
                WHERE id=? AND status IN ({placeholders})
                """,
                values,
            )
            return int(cursor.rowcount or 0) == 1

    def get_reup_job(self, job_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM reup_jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row else None

    def list_reup_jobs(self, *, limit: int = 200, platform: str = "") -> list[dict[str, Any]]:
        query = "SELECT * FROM reup_jobs"
        params: list[Any] = []
        if platform:
            query += " WHERE platform=?"
            params.append(platform)
        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(limit)
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def delete_reup_jobs(self, job_ids: list[str]) -> None:
        if not job_ids:
            return
        placeholders = ",".join("?" for _ in job_ids)
        with self.connect() as db:
            db.execute(f"DELETE FROM reup_jobs WHERE id IN ({placeholders})", job_ids)
            db.execute(f"DELETE FROM reup_job_logs WHERE job_id IN ({placeholders})", job_ids)

    def append_reup_log(self, job_id: str, message: str) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO reup_job_logs (job_id, message, created_at) VALUES (?, ?, ?)",
                (job_id, message, time.time()),
            )

    def list_reup_logs(self, job_id: str, *, limit: int = 500) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM reup_job_logs WHERE job_id=? ORDER BY id DESC LIMIT ?",
                (job_id, limit),
            ).fetchall()
        result = [dict(row) for row in rows]
        result.reverse()
        return result

    def upsert_reup_campaign(self, campaign: ReupCampaign) -> str:
        now = time.time()
        campaign.updated_at = now
        if not campaign.created_at:
            campaign.created_at = now
        description = str(campaign.payload.get("description") or "")
        schedule_mode = str(campaign.payload.get("schedule_mode") or "now")
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO reup_campaigns (id, name, description, status, schedule_mode, payload_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    description=excluded.description,
                    status=excluded.status,
                    schedule_mode=excluded.schedule_mode,
                    payload_json=excluded.payload_json,
                    updated_at=excluded.updated_at
                """,
                (
                    campaign.id,
                    campaign.name,
                    description,
                    campaign.status,
                    schedule_mode,
                    json.dumps(campaign.payload, ensure_ascii=False),
                    campaign.created_at,
                    campaign.updated_at,
                ),
            )
        return campaign.id

    def list_reup_campaigns(self, *, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM reup_campaigns ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_with_json(row, "payload_json", "payload") for row in rows]

    def get_reup_campaign(self, campaign_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM reup_campaigns WHERE id=?", (campaign_id,)).fetchone()
        return self._row_with_json(row, "payload_json", "payload") if row else None

    def upsert_reup_video(self, video: ReupVideoAsset) -> str:
        now = time.time()
        video.updated_at = now
        if not video.created_at:
            video.created_at = now
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO reup_videos (
                    id, campaign_id, path, file_path, file_name, thumbnail_path, title,
                    description, tags_json, duration, size_bytes, size, width, height,
                    ratio, resolution, codec, video_hash, status, metadata_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    campaign_id=excluded.campaign_id,
                    path=excluded.path,
                    file_path=excluded.file_path,
                    file_name=excluded.file_name,
                    thumbnail_path=excluded.thumbnail_path,
                    title=excluded.title,
                    description=excluded.description,
                    tags_json=excluded.tags_json,
                    duration=excluded.duration,
                    size_bytes=excluded.size_bytes,
                    size=excluded.size,
                    width=excluded.width,
                    height=excluded.height,
                    ratio=excluded.ratio,
                    resolution=excluded.resolution,
                    codec=excluded.codec,
                    video_hash=excluded.video_hash,
                    status=excluded.status,
                    metadata_json=excluded.metadata_json,
                    updated_at=excluded.updated_at
                """,
                (
                    video.id,
                    video.campaign_id,
                    video.path,
                    video.path,
                    Path(video.path).name,
                    str(video.metadata.get("thumbnail_path") or ""),
                    video.title,
                    video.description,
                    json.dumps(video.tags, ensure_ascii=False),
                    video.duration,
                    video.size_bytes,
                    video.size_bytes,
                    video.width,
                    video.height,
                    str(video.metadata.get("ratio") or ""),
                    str(
                        video.metadata.get("resolution")
                        or (f"{video.width}x{video.height}" if video.width and video.height else "")
                    ),
                    str(video.metadata.get("codec") or ""),
                    str(video.metadata.get("video_hash") or ""),
                    video.status,
                    json.dumps(video.metadata, ensure_ascii=False),
                    video.created_at,
                    video.updated_at,
                ),
            )
        return video.id

    def list_reup_videos(self, campaign_id: str = "", *, limit: int = 2000) -> list[dict[str, Any]]:
        query = "SELECT * FROM reup_videos"
        params: list[Any] = []
        if campaign_id:
            query += " WHERE campaign_id=?"
            params.append(campaign_id)
        query += " ORDER BY created_at ASC LIMIT ?"
        params.append(limit)
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        return [
            self._row_with_json(self._row_with_json(row, "tags_json", "tags"), "metadata_json", "metadata")
            for row in rows
        ]

    def upsert_reup_campaign_target(self, target: ReupCampaignTarget) -> str:
        target.normalized()
        now = time.time()
        target.updated_at = now
        if not target.created_at:
            target.created_at = now
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO reup_campaign_targets (
                    id, campaign_id, video_id, platform, account_id, status,
                    schedule_time, job_id, metadata_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    campaign_id=excluded.campaign_id,
                    video_id=excluded.video_id,
                    platform=excluded.platform,
                    account_id=excluded.account_id,
                    status=excluded.status,
                    schedule_time=excluded.schedule_time,
                    job_id=excluded.job_id,
                    metadata_json=excluded.metadata_json,
                    updated_at=excluded.updated_at
                """,
                (
                    target.id,
                    target.campaign_id,
                    target.video_id,
                    target.platform,
                    target.account_id,
                    target.status,
                    target.schedule_time,
                    target.job_id,
                    json.dumps(target.metadata, ensure_ascii=False),
                    target.created_at,
                    target.updated_at,
                ),
            )
        return target.id

    def list_reup_campaign_targets(self, campaign_id: str = "", *, limit: int = 5000) -> list[dict[str, Any]]:
        query = "SELECT * FROM reup_campaign_targets"
        params: list[Any] = []
        if campaign_id:
            query += " WHERE campaign_id=?"
            params.append(campaign_id)
        query += " ORDER BY created_at ASC LIMIT ?"
        params.append(limit)
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        return [self._row_with_json(row, "metadata_json", "metadata") for row in rows]

    def save_metadata_template(self, template: MetadataTemplate) -> str:
        template.updated_at = time.time()
        if not template.created_at:
            template.created_at = template.updated_at
        record = template.to_record()
        with self.connect() as db:
            if template.is_default:
                db.execute(
                    "UPDATE metadata_templates SET is_default=0 WHERE platform IN (?, 'all')",
                    (template.platform,),
                )
            db.execute(
                """
                INSERT INTO metadata_templates (
                    id, name, platform, title_template, description_template, hashtag_template,
                    tag_template, thumbnail_rule, category, privacy, schedule_rule,
                    is_default, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    platform=excluded.platform,
                    title_template=excluded.title_template,
                    description_template=excluded.description_template,
                    hashtag_template=excluded.hashtag_template,
                    tag_template=excluded.tag_template,
                    thumbnail_rule=excluded.thumbnail_rule,
                    category=excluded.category,
                    privacy=excluded.privacy,
                    schedule_rule=excluded.schedule_rule,
                    is_default=excluded.is_default,
                    updated_at=excluded.updated_at
                """,
                (
                    record["id"],
                    record["name"],
                    record["platform"],
                    record["title_template"],
                    record["description_template"],
                    record["hashtag_template"],
                    record["tag_template"],
                    record["thumbnail_rule"],
                    record["category"],
                    record["privacy"],
                    record["schedule_rule"],
                    record["is_default"],
                    record["created_at"],
                    record["updated_at"],
                ),
            )
        return template.id

    def list_metadata_templates(self, platform: str = "") -> list[dict[str, Any]]:
        query = "SELECT * FROM metadata_templates"
        params: list[Any] = []
        if platform:
            query += " WHERE platform IN ('all', ?)"
            params.append(platform)
        query += " ORDER BY is_default DESC, updated_at DESC"
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def delete_metadata_template(self, template_id: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM metadata_templates WHERE id=?", (template_id,))

    def add_uploaded_video_history(
        self,
        *,
        video_hash: str,
        identity_hash: str = "",
        video_path: str,
        platform: str,
        account_id: str,
        remote_id: str = "",
        remote_url: str = "",
        publish_url: str = "",
        campaign_id: str = "",
        job_id: str = "",
        title: str = "",
    ) -> str:
        row_id = f"uploaded_{video_hash[:12]}_{platform}_{account_id}_{int(time.time())}"
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO uploaded_video_history (
                    id, video_hash, identity_hash, video_path, platform, account_id, remote_id,
                    remote_url, publish_url, campaign_id, job_id, title, uploaded_at, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row_id,
                    video_hash,
                    identity_hash,
                    video_path,
                    platform,
                    account_id,
                    remote_id,
                    remote_url or publish_url,
                    publish_url,
                    campaign_id,
                    job_id,
                    title,
                    time.time(),
                    time.time(),
                ),
            )
        return row_id

    def find_uploaded_video_history(
        self,
        *,
        video_hash: str = "",
        identity_hash: str = "",
        platform: str = "",
        account_id: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM uploaded_video_history WHERE 1=1"
        params: list[Any] = []
        if video_hash:
            query += " AND video_hash=?"
            params.append(video_hash)
        if identity_hash:
            query += " AND identity_hash=?"
            params.append(identity_hash)
        if platform:
            query += " AND platform=?"
            params.append(platform)
        if account_id:
            query += " AND account_id=?"
            params.append(account_id)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def add_reup_file_action_history(
        self,
        *,
        video_path: str,
        action: str,
        status: str,
        message: str,
        related_job_ids: list[str] | None = None,
        remote_urls: list[str] | None = None,
    ) -> str:
        row_id = f"file_action_{int(time.time())}_{abs(hash((video_path, action, status))) % 1000000}"
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO reup_file_actions (
                    id, video_path, action, status, message, related_job_ids_json, remote_urls_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row_id,
                    video_path,
                    action,
                    status,
                    message,
                    json.dumps(related_job_ids or [], ensure_ascii=False),
                    json.dumps(remote_urls or [], ensure_ascii=False),
                    time.time(),
                ),
            )
        return row_id

    def list_reup_file_actions(self, video_path: str = "", *, limit: int = 500) -> list[dict[str, Any]]:
        query = "SELECT * FROM reup_file_actions"
        params: list[Any] = []
        if video_path:
            query += " WHERE video_path=?"
            params.append(video_path)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            for key in ("related_job_ids_json", "remote_urls_json"):
                try:
                    item[key.replace("_json", "")] = json.loads(item.get(key) or "[]")
                except Exception:
                    item[key.replace("_json", "")] = []
            result.append(item)
        return result

    def upsert_social_account(self, payload: dict[str, Any]) -> str:
        account_id = str(payload.get("id") or "").strip()
        if not account_id:
            raise ValueError("social account id is required")
        platform = str(payload.get("platform") or "").strip()
        public_account_id = str(payload.get("account_id") or "").strip()
        if not platform:
            raise ValueError("social account platform is required")
        now = time.time()
        with self.connect() as db:
            existing = db.execute("SELECT created_at FROM social_accounts WHERE id=?", (account_id,)).fetchone()
            if int(payload.get("is_default") or 0):
                db.execute("UPDATE social_accounts SET is_default=0 WHERE platform=?", (platform,))
            elif not db.execute(
                "SELECT 1 FROM social_accounts WHERE platform=? AND is_default=1 LIMIT 1",
                (platform,),
            ).fetchone():
                payload["is_default"] = 1
            db.execute(
                """
                INSERT INTO social_accounts (
                    id, platform, display_name, account_id, channel_id, page_id, open_id,
                    avatar_url, group_name, access_token_encrypted, refresh_token_encrypted,
                    token_expires_at, scopes, status, token_status, quota_status,
                    daily_limit, posted_today, is_default, metadata_json,
                    created_at, updated_at, last_checked_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    platform=excluded.platform,
                    display_name=excluded.display_name,
                    account_id=excluded.account_id,
                    channel_id=excluded.channel_id,
                    page_id=excluded.page_id,
                    open_id=excluded.open_id,
                    avatar_url=excluded.avatar_url,
                    group_name=excluded.group_name,
                    access_token_encrypted=excluded.access_token_encrypted,
                    refresh_token_encrypted=excluded.refresh_token_encrypted,
                    token_expires_at=excluded.token_expires_at,
                    scopes=excluded.scopes,
                    status=excluded.status,
                    token_status=excluded.token_status,
                    quota_status=excluded.quota_status,
                    daily_limit=excluded.daily_limit,
                    posted_today=excluded.posted_today,
                    is_default=excluded.is_default,
                    metadata_json=excluded.metadata_json,
                    updated_at=excluded.updated_at,
                    last_checked_at=excluded.last_checked_at
                """,
                (
                    account_id,
                    platform,
                    str(payload.get("display_name") or public_account_id or account_id),
                    public_account_id,
                    str(payload.get("channel_id") or ""),
                    str(payload.get("page_id") or ""),
                    str(payload.get("open_id") or ""),
                    str(payload.get("avatar_url") or ""),
                    str(payload.get("group_name") or (payload.get("metadata") or {}).get("group") or ""),
                    str(payload.get("access_token_encrypted") or ""),
                    str(payload.get("refresh_token_encrypted") or ""),
                    float(payload.get("token_expires_at") or 0),
                    json.dumps(payload.get("scopes") or [], ensure_ascii=False)
                    if not isinstance(payload.get("scopes"), str)
                    else str(payload.get("scopes") or "[]"),
                    str(payload.get("status") or "disconnected"),
                    str(payload.get("token_status") or ""),
                    str(payload.get("quota_status") or ""),
                    int(payload.get("daily_limit") or (payload.get("metadata") or {}).get("daily_limit") or 0),
                    int(payload.get("posted_today") or (payload.get("metadata") or {}).get("posted_today") or 0),
                    1 if payload.get("is_default") else 0,
                    json.dumps(payload.get("metadata") or payload.get("metadata_json") or {}, ensure_ascii=False)
                    if not isinstance(payload.get("metadata_json"), str)
                    else str(payload.get("metadata_json") or "{}"),
                    float(existing["created_at"]) if existing else now,
                    now,
                    float(payload.get("last_checked_at") or 0),
                ),
            )
        return account_id

    def get_social_account(self, account_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM social_accounts WHERE id=?", (account_id,)).fetchone()
        return self._row_to_social_account(row) if row else None

    def list_social_accounts(self, platform: str = "") -> list[dict[str, Any]]:
        query = "SELECT * FROM social_accounts"
        params: list[Any] = []
        if platform:
            query += " WHERE platform=?"
            params.append(platform)
        query += " ORDER BY is_default DESC, updated_at DESC"
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        return [self._row_to_social_account(row) for row in rows]

    def delete_social_account(self, account_id: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM social_accounts WHERE id=?", (account_id,))

    def set_default_social_account(self, platform: str, account_id: str) -> None:
        with self.connect() as db:
            db.execute("UPDATE social_accounts SET is_default=0 WHERE platform=?", (platform,))
            db.execute(
                "UPDATE social_accounts SET is_default=1, updated_at=? WHERE id=? AND platform=?",
                (time.time(), account_id, platform),
            )

    def update_social_account(self, account_id: str, **changes: Any) -> None:
        allowed = {
            "display_name",
            "account_id",
            "channel_id",
            "page_id",
            "open_id",
            "avatar_url",
            "access_token_encrypted",
            "refresh_token_encrypted",
            "token_expires_at",
            "scopes",
            "status",
            "is_default",
            "metadata_json",
            "last_checked_at",
        }
        assignments: list[str] = []
        values: list[Any] = []
        for key, value in changes.items():
            if key not in allowed:
                continue
            assignments.append(f"{key}=?")
            if key == "scopes" and not isinstance(value, str):
                values.append(json.dumps(value or [], ensure_ascii=False))
            elif key == "metadata_json" and not isinstance(value, str):
                values.append(json.dumps(value or {}, ensure_ascii=False))
            elif key == "is_default":
                values.append(1 if value else 0)
            else:
                values.append(value)
        if not assignments:
            return
        values.extend([time.time(), account_id])
        with self.connect() as db:
            db.execute(
                f"UPDATE social_accounts SET {', '.join(assignments)}, updated_at=? WHERE id=?",
                values,
            )

    def save_character(self, payload: dict[str, Any]) -> None:
        now = time.time()
        created_at = float(payload.get("created_at") or now)
        updated_at = float(payload.get("updated_at") or now)
        reference_images = payload.get("reference_images") or []
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO characters (
                    id, name, age, gender, face_description, hair, outfit, accessories,
                    body_type, personality, art_style, negative_traits, reference_images_json,
                    primary_reference_image, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    age=excluded.age,
                    gender=excluded.gender,
                    face_description=excluded.face_description,
                    hair=excluded.hair,
                    outfit=excluded.outfit,
                    accessories=excluded.accessories,
                    body_type=excluded.body_type,
                    personality=excluded.personality,
                    art_style=excluded.art_style,
                    negative_traits=excluded.negative_traits,
                    reference_images_json=excluded.reference_images_json,
                    primary_reference_image=excluded.primary_reference_image,
                    updated_at=excluded.updated_at
                """,
                (
                    str(payload["id"]),
                    str(payload.get("name") or "Character"),
                    str(payload.get("age") or ""),
                    str(payload.get("gender") or ""),
                    str(payload.get("face_description") or ""),
                    str(payload.get("hair") or ""),
                    str(payload.get("outfit") or ""),
                    str(payload.get("accessories") or ""),
                    str(payload.get("body_type") or ""),
                    str(payload.get("personality") or ""),
                    str(payload.get("art_style") or ""),
                    str(payload.get("negative_traits") or ""),
                    json.dumps(reference_images, ensure_ascii=False),
                    str(payload.get("primary_reference_image") or ""),
                    created_at,
                    updated_at,
                ),
            )

    def get_character(self, character_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM characters WHERE id=?", (character_id,)).fetchone()
        return self._row_to_character(row) if row else None

    def list_characters(self) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM characters ORDER BY updated_at DESC").fetchall()
        return [self._row_to_character(row) for row in rows]

    def delete_character(self, character_id: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM characters WHERE id=?", (character_id,))

    def dashboard_stats(self) -> dict[str, int]:
        stats = {"total": 0, "running": 0, "done": 0, "failed": 0}
        with self.connect() as db:
            rows = []
            rows.extend(
                db.execute("SELECT status, COUNT(*) AS count FROM jobs GROUP BY status").fetchall()
            )
            rows.extend(
                db.execute(
                    "SELECT status, COUNT(*) AS count FROM auto_publish_jobs GROUP BY status"
                ).fetchall()
            )
            rows.extend(
                db.execute("SELECT status, COUNT(*) AS count FROM reup_jobs GROUP BY status").fetchall()
            )
        for row in rows:
            count = int(row["count"])
            stats["total"] += count
            bucket = _dashboard_status_bucket(row["status"])
            if bucket in {"running", "done", "failed"}:
                stats[bucket] += count
        return stats

    def list_dashboard_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return recent workflow, auto-publish, and reup jobs for Dashboard."""
        with self.connect() as db:
            rows = db.execute(
                """
                SELECT job_id, source, job_type, status, step, progress, updated_at, 'workflow' AS dashboard_source
                FROM jobs
                UNION ALL
                SELECT
                    id AS job_id,
                    COALESCE(NULLIF(topic, ''), NULLIF(source_value, ''), source_type) AS source,
                    'auto_publish:' || COALESCE(NULLIF(platforms, ''), '[]') AS job_type,
                    status,
                    COALESCE(NULLIF(current_step, ''), status) AS step,
                    progress,
                    updated_at,
                    'auto_publish' AS dashboard_source
                FROM auto_publish_jobs
                UNION ALL
                SELECT
                    id AS job_id,
                    COALESCE(NULLIF(title, ''), video_path) AS source,
                    'reup:' || COALESCE(NULLIF(platform, ''), 'unknown') AS job_type,
                    status,
                    COALESCE(NULLIF(error_message, ''), status) AS step,
                    progress,
                    updated_at,
                    'reup' AS dashboard_source
                FROM reup_jobs
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        jobs: list[dict[str, Any]] = []
        for row in rows:
            data = dict(row)
            data["status_group"] = _dashboard_status_bucket(data.get("status"))
            data["job_type"] = _dashboard_job_type_label(data.get("job_type"))
            jobs.append(data)
        return jobs

    def _row_to_job(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        payload_json = data.get("payload_json") or data.get("settings_json") or "{}"
        data["payload"] = json.loads(payload_json or "{}")
        data["settings"] = json.loads(data.get("settings_json") or payload_json or "{}")
        data["source"] = data.get("source") or data.get("input_path") or ""
        data["job_type"] = data.get("job_type") or data.get("workflow_type") or ""
        data["step"] = data.get("step") or data.get("current_step") or ""
        data["error"] = data.get("error") or data.get("error_message") or ""
        return data

    def _row_with_json(self, row: sqlite3.Row | dict[str, Any], json_key: str, output_key: str) -> dict[str, Any]:
        data = dict(row)
        try:
            data[output_key] = json.loads(data.get(json_key) or "{}")
        except Exception:
            data[output_key] = {} if output_key != "tags" else []
        return data

    def _row_to_character(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["reference_images"] = json.loads(data.pop("reference_images_json") or "[]")
        return data

# Auto Publish Jobs CRUD methods

    def create_auto_publish_job(
        self,
        job_id: str,
        source_type: str,
        source_value: str,
        topic: str = "",
        voice_style: str = "casual",
        duration_sec: int = 30,
        aspect_ratio: str = "9:16",
        platforms: list[str] = None,
        caption: str = "",
        hashtags: str = "",
        scheduled_at: float | None = None,
        auto_publish: bool = False,
    ) -> None:
        """Create a new auto-publish job."""
        import json
        now = time.time()
        with self.connect() as db:
            db.execute(
                """
                INSERT INTO auto_publish_jobs (
                    id, source_type, source_value, topic, voice_style, duration_sec,
                    aspect_ratio, platforms, caption, hashtags, scheduled_at,
                    auto_publish, status, current_step, progress, error_log,
                    output_video_path, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    source_type,
                    source_value,
                    topic,
                    voice_style,
                    duration_sec,
                    aspect_ratio,
                    json.dumps(platforms or [], ensure_ascii=False),
                    caption,
                    hashtags,
                    scheduled_at,
                    1 if auto_publish else 0,
                    "pending",
                    "",
                    0,
                    "",
                    "",
                    now,
                    now,
                ),
            )

    def get_auto_publish_job(self, job_id: str) -> dict[str, Any] | None:
        """Retrieve an auto-publish job by ID."""
        import json
        with self.connect() as db:
            row = db.execute("SELECT * FROM auto_publish_jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                return None
            data = dict(row)
            try:
                data["platforms"] = json.loads(data.get("platforms") or "[]")
            except Exception:
                data["platforms"] = []
            data["auto_publish"] = bool(data.get("auto_publish"))
            return data

    def list_auto_publish_jobs(
        self, status: str | None = None, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        """List auto-publish jobs with optional status filter."""
        import json
        with self.connect() as db:
            if status:
                rows = db.execute(
                    "SELECT * FROM auto_publish_jobs WHERE status=? ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    (status, limit, offset),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM auto_publish_jobs ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
            jobs = []
            for row in rows:
                data = dict(row)
                try:
                    data["platforms"] = json.loads(data.get("platforms") or "[]")
                except Exception:
                    data["platforms"] = []
                data["auto_publish"] = bool(data.get("auto_publish"))
                jobs.append(data)
            return jobs

    def update_auto_publish_job_status(
        self,
        job_id: str,
        status: str,
        current_step: str = "",
        progress: int = 0,
        error_log: str = "",
        output_video_path: str = "",
    ) -> None:
        """Update auto-publish job status and progress."""
        now = time.time()
        with self.connect() as db:
            db.execute(
                """
                UPDATE auto_publish_jobs
                SET status=?, current_step=?, progress=?, error_log=?, output_video_path=?, updated_at=?
                WHERE id=?
                """,
                (status, current_step, progress, error_log, output_video_path, now, job_id),
            )

    def delete_auto_publish_job(self, job_id: str) -> None:
        """Delete an auto-publish job."""
        with self.connect() as db:
            db.execute("DELETE FROM auto_publish_jobs WHERE id=?", (job_id,))
    def _row_to_trend(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        payload = json.loads(data.get("payload_json") or "{}")
        payload.setdefault("trend_id", data.get("trend_id") or f"trend_{data.get('id')}")
        payload.setdefault("title", data.get("title") or "")
        payload.setdefault("niche", data.get("niche") or "")
        payload.setdefault("country", data.get("country") or "")
        payload.setdefault("language", data.get("language") or "")
        payload.setdefault("platform", data.get("platform") or "")
        payload.setdefault("source_url", data.get("source_url") or "")
        payload.setdefault("created_at", data.get("created_at") or 0)
        payload.setdefault("updated_at", data.get("updated_at") or 0)
        payload["row_id"] = data.get("id")
        return payload

    def _row_to_social_account(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        try:
            data["scopes"] = json.loads(data.get("scopes") or "[]")
        except Exception:
            data["scopes"] = []
        try:
            data["metadata"] = json.loads(data.get("metadata_json") or "{}")
        except Exception:
            data["metadata"] = {}
        data["is_default"] = bool(data.get("is_default"))
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        if data.get("group_name"):
            metadata.setdefault("group", data.get("group_name"))
        if data.get("daily_limit"):
            metadata.setdefault("daily_limit", data.get("daily_limit"))
        if data.get("posted_today"):
            metadata.setdefault("posted_today", data.get("posted_today"))
        if data.get("token_status"):
            metadata.setdefault("token_status", data.get("token_status"))
        if data.get("quota_status"):
            metadata.setdefault("quota_status", data.get("quota_status"))
        data["metadata"] = metadata
        return data


def _dashboard_status_bucket(status: Any) -> str:
    """Map queue-specific statuses into Dashboard card buckets."""
    key = str(status or "").strip().lower()
    if key in {
        "success",
        "done",
        "posted",
        "published",
        "completed",
        "complete",
        "ready",
    }:
        return "done"
    if key in {"failed", "error"} or "fail" in key or "error" in key:
        return "failed"
    if key in {
        "created",
        "draft",
        "pending",
        "queued",
        "running",
        "processing",
        "processing_video",
        "preflight_checking",
        "rendering",
        "scraping",
        "analyzing",
        "writing_script",
        "scheduled",
        "waiting_schedule",
        "posting",
        "publishing",
        "uploading",
        "retrying",
        "interrupted",
        "paused",
    }:
        return "running"
    if key in {"cancelled", "canceled", "skipped"}:
        return "cancelled"
    return key or "unknown"


def _dashboard_job_type_label(value: Any) -> str:
    """Return a compact job type label for Dashboard recent rows."""
    text = str(value or "").strip()
    prefix = "auto_publish:"
    if not text.startswith(prefix):
        return text
    raw = text[len(prefix):].strip()
    try:
        platforms = json.loads(raw)
    except Exception:
        platforms = raw
    if isinstance(platforms, list):
        names = [str(item).strip() for item in platforms if str(item).strip()]
        return prefix + (",".join(names) if names else "unknown")
    return prefix + (str(platforms).strip() or "unknown")


def record_from_dict(data: dict[str, Any]) -> JobRecord:
    payload = {key: value for key, value in data.items() if key in JobRecord.__dataclass_fields__}
    return JobRecord(**payload)


def record_to_dict(record: JobRecord) -> dict[str, Any]:
    return asdict(record)
