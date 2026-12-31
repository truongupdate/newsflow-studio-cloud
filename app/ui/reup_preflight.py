"""Pre-upload validation helpers for the Reup UI.

These are the lightweight "preflight" checks that used to live inline in
``reup_tab.py`` (the heavyweight :class:`ReupPreflightService` lives in
``app.core.reup.preflight`` and is used by the bulk campaign page). Keeping
them here as pure functions makes them reusable and unit-testable without
constructing the whole ``ReupTab`` widget tree.
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.core.database import AppDatabase
from app.core.reup.models import ReupStatus, parse_schedule_time

DEFAULT_TIMEZONE = "Asia/Ho_Chi_Minh"


def compute_due_scheduled_job_ids(database: AppDatabase, *, now: datetime | None = None) -> list[str]:
    """Return ids of ``WAITING_SCHEDULE`` jobs whose scheduled time has arrived.

    Args:
        database: Reup database to scan.
        now: Reference time (defaults to current UTC time). Mostly useful for tests.
    """
    reference = now or datetime.now(UTC)
    due_ids: list[str] = []
    for row in database.list_reup_jobs(limit=5000):
        if row.get("status") != ReupStatus.WAITING_SCHEDULE.value:
            continue
        scheduled = parse_schedule_time(str(row.get("schedule_time") or ""))
        if scheduled and scheduled <= reference:
            due_ids.append(str(row["id"]))
    return due_ids


def verify_youtube_account(account_manager, vault, account_id: str) -> None:
    """Raise ``ValueError`` if a YouTube account is not ready to upload.

    Accepts either an OAuth-connected social account or a legacy vault token.
    """
    social = next(
        (account for account in account_manager.list_accounts("youtube") if account.id == account_id),
        None,
    )
    if social:
        if social.status != "connected":
            raise ValueError(f"Kênh YouTube chưa xác thực OAuth: {account_id}")
        missing = social.metadata.get("missing_scopes") or []
        if missing:
            raise ValueError(
                f"Kênh YouTube thiếu quyền upload: {account_id} ({', '.join(str(item) for item in missing)})"
            )
        return
    payload = vault.load_account("youtube", account_id)
    if not (payload.get("access_token") or payload.get("refresh_token")):
        raise ValueError(f"Kênh YouTube chưa có OAuth token hợp lệ: {account_id}")


def parse_schedule_datetime(value: str, *, timezone_name: str = DEFAULT_TIMEZONE) -> datetime | None:
    """Parse a user-entered ISO schedule string into a tz-aware datetime.

    Returns ``None`` for empty input and raises ``ValueError`` for malformed
    input. Naive datetimes are assumed to be in ``timezone_name``; aware
    datetimes are converted into it.
    """
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Lich dang phai co dinh dang ISO, vi du 2026-05-03T08:00:00+07:00.") from exc
    zone = ZoneInfo(timezone_name or DEFAULT_TIMEZONE)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=zone)
    return parsed.astimezone(zone)
