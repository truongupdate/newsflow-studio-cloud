from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.social_manager.auth import ApiKeyAuth
from app.social_manager.client import PostizHttpClient, PostizResponse
from app.social_manager.scheduler import SchedulerService


def test_to_utc_iso_from_named_timezone():
    dt = datetime(2024, 12, 14, 17, 0, 0)  # naive
    assert SchedulerService.to_utc_iso(dt, "Asia/Ho_Chi_Minh") == "2024-12-14T10:00:00.000Z"


def test_to_utc_iso_aware_datetime():
    dt = datetime(2024, 12, 14, 10, 0, 0, tzinfo=ZoneInfo("Europe/London"))
    assert SchedulerService.to_utc_iso(dt) == "2024-12-14T10:00:00.000Z"


def test_plan_now_ignores_when():
    plan = SchedulerService().plan(mode="now")
    assert plan.post_type == "now"
    assert plan.date_utc_iso.endswith("Z")
    assert plan.is_in_past is False


def test_plan_draft():
    plan = SchedulerService().plan(mode="draft")
    assert plan.post_type == "draft"


def test_plan_schedule_future():
    future = datetime.now(UTC) + timedelta(days=1)
    plan = SchedulerService().plan(mode="schedule", when=future)
    assert plan.post_type == "schedule"
    assert plan.is_in_past is False
    assert not plan.warning


def test_plan_schedule_in_past_warns():
    past = datetime.now(UTC) - timedelta(hours=2)
    plan = SchedulerService().plan(mode="schedule", when=past)
    assert plan.is_in_past is True
    assert "quá khứ" in plan.warning


def test_plan_schedule_requires_when():
    with pytest.raises(ValueError):
        SchedulerService().plan(mode="schedule")


def test_find_slot_parses_date():
    class FakeTransport:
        def request(self, method, url, *, headers, timeout, json=None, data=None, files=None, params=None):
            assert "/find-slot/int-1" in url
            return PostizResponse(200, {"date": "2025-01-15T10:00:00.000Z"}, "", {})

    client = PostizHttpClient("https://api.postiz.com/public/v1", ApiKeyAuth("k"), transport=FakeTransport())
    slot = SchedulerService(client).find_slot("int-1")
    assert slot.year == 2025 and slot.month == 1 and slot.day == 15
