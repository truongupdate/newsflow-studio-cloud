"""Scheduling helpers: timezone → UTC ISO, find-slot, schedule planning."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.social_manager.client import PostizHttpClient
from app.social_manager.models import PostType, SlotResponse, to_utc_iso


@dataclass(slots=True)
class SchedulePlan:
    post_type: PostType
    date_utc_iso: str
    is_in_past: bool = False
    warning: str = ""


class SchedulerService:
    def __init__(self, client: PostizHttpClient | None = None) -> None:
        self.client = client

    @staticmethod
    def to_utc_iso(dt: datetime, tz: str | None = None) -> str:
        """Convert a (possibly naive) local datetime in ``tz`` to UTC ISO-8601.

        If ``dt`` is naive and ``tz`` is given, interpret it in that timezone;
        otherwise treat naive as UTC. Aware datetimes are converted directly.
        """
        if dt.tzinfo is None and tz:
            dt = dt.replace(tzinfo=ZoneInfo(tz))
        return to_utc_iso(dt)

    def plan(
        self,
        *,
        mode: str,
        when: datetime | None = None,
        tz: str | None = None,
    ) -> SchedulePlan:
        """Build a schedule plan for the create-post payload.

        ``mode`` ∈ {"now", "schedule", "draft"}.
        """
        post_type: PostType = mode if mode in ("now", "schedule", "draft") else "now"
        if post_type == "schedule" and when is None:
            raise ValueError("Chế độ 'schedule' cần thời điểm đăng.")

        target = when or datetime.now(UTC)
        if target.tzinfo is None and tz:
            target = target.replace(tzinfo=ZoneInfo(tz))
        target_utc = target.astimezone(UTC) if target.tzinfo else target.replace(tzinfo=UTC)

        is_past = post_type == "schedule" and target_utc < datetime.now(UTC)
        warning = "Thời điểm hẹn nằm trong quá khứ." if is_past else ""
        return SchedulePlan(
            post_type=post_type,
            date_utc_iso=to_utc_iso(target_utc),
            is_in_past=is_past,
            warning=warning,
        )

    def find_slot(self, integration_id: str) -> datetime:
        """Get Postiz's next free slot for a channel (R10.6)."""
        if self.client is None:
            raise RuntimeError("SchedulerService cần PostizHttpClient để gọi find-slot.")
        response = self.client.get(f"/find-slot/{integration_id}")
        slot = SlotResponse.model_validate(response.json_body or {})
        return slot.date
