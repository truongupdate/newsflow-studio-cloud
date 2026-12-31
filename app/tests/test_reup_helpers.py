"""Unit tests for the pure helper modules extracted from ``reup_tab.py``.

These cover ``reup_utils``, ``reup_folder`` and ``reup_preflight`` directly,
without constructing the heavy Qt widget tree, so the refactor's behaviour is
locked in by fast, isolated tests.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.ui import reup_folder, reup_preflight, reup_utils


# --------------------------------------------------------------------------- #
# reup_utils
# --------------------------------------------------------------------------- #
class TestFormatHelpers:
    def test_platform_label_known_and_unknown(self):
        assert reup_utils._platform_label("youtube") == "YouTube"
        assert reup_utils._platform_label("tiktok") == "TikTok"
        assert reup_utils._platform_label("facebook-reels") == "Facebook Reels"
        # Unknown platforms fall through to the raw value.
        assert reup_utils._platform_label("vimeo") == "vimeo"

    def test_format_duration_with_and_without_hours(self):
        assert reup_utils._format_duration(0) == "00:00"
        assert reup_utils._format_duration(65) == "01:05"
        assert reup_utils._format_duration(3661) == "01:01:01"
        # Negative / None coerced to zero.
        assert reup_utils._format_duration(-10) == "00:00"
        assert reup_utils._format_duration(None) == "00:00"

    def test_format_size_units(self):
        assert reup_utils._format_size(0) == "0 B"
        assert reup_utils._format_size(512) == "512 B"
        assert reup_utils._format_size(1536) == "1.5 KB"
        assert reup_utils._format_size(5 * 1024 * 1024) == "5.0 MB"

    def test_format_time_zero_is_empty(self):
        assert reup_utils._format_time(0) == ""
        assert reup_utils._format_time(None) == ""
        # Non-zero produces a parseable timestamp string.
        text = reup_utils._format_time(1_700_000_000)
        assert len(text) == len("2023-11-14 22:13:20")

    def test_sanitize_filename_text(self):
        assert reup_utils._sanitize_filename_text("Hello, World!") == "Hello World"
        assert reup_utils._sanitize_filename_text("a__b--c") == "a b c"
        # Empty input falls back to a safe default.
        assert reup_utils._sanitize_filename_text("") == "video"
        assert reup_utils._sanitize_filename_text("***") == "video"

    def test_folder_display_title(self):
        assert reup_utils._folder_display_title("/tmp/My Video.mp4") == "My Video"
        assert reup_utils._folder_display_title("/tmp/My, Video!.mp4", sanitize=True) == "My Video"

    def test_format_account_info(self):
        assert reup_utils._format_account_info({}) == "chưa kiểm tra"
        info = reup_utils._format_account_info({"display_name": "Kênh A", "channel_id": "UC123"})
        assert "Kênh A" in info
        assert "channel: UC123" in info

    def test_format_command_list_and_str(self):
        assert reup_utils._format_command(["ffmpeg", "-i", "in.mp4"]) == "ffmpeg -i in.mp4"
        assert reup_utils._format_command("already a string") == "already a string"
        assert reup_utils._format_command(None) == ""


class TestParseCommand:
    def test_empty_returns_empty_list(self):
        assert reup_utils._parse_command("") == []
        assert reup_utils._parse_command("   ") == []

    def test_shell_split(self):
        assert reup_utils._parse_command('ffmpeg -i "a b.mp4"') == ["ffmpeg", "-i", '"a b.mp4"']

    def test_json_list(self):
        assert reup_utils._parse_command('["ffmpeg", "-i", "in.mp4"]') == ["ffmpeg", "-i", "in.mp4"]

    def test_non_bracket_input_is_shell_split_not_json(self):
        # Only values starting with "[" are treated as JSON; everything else
        # goes through shlex, so a JSON object is just split as shell tokens.
        assert reup_utils._parse_command('{"a": 1}') == ['{"a":', "1}"]

    def test_json_list_with_non_strings_raises(self):
        with pytest.raises(ValueError):
            reup_utils._parse_command("[1, 2, 3]")


# --------------------------------------------------------------------------- #
# reup_folder
# --------------------------------------------------------------------------- #
class TestIterFolderVideos:
    def test_filters_by_extension(self, tmp_path: Path):
        (tmp_path / "a.mp4").write_bytes(b"0")
        (tmp_path / "b.webm").write_bytes(b"0")
        (tmp_path / "c.txt").write_bytes(b"0")
        result = reup_folder.iter_folder_videos(tmp_path, ["mp4", "webm"], recursive=False)
        names = [p.name for p in result]
        assert names == ["a.mp4", "b.webm"]

    def test_extension_normalisation_and_case(self, tmp_path: Path):
        (tmp_path / "UPPER.MP4").write_bytes(b"0")
        # Leading dots and casing on the requested extensions are tolerated.
        result = reup_folder.iter_folder_videos(tmp_path, [".MP4"], recursive=False)
        assert [p.name for p in result] == ["UPPER.MP4"]

    def test_recursive_toggle(self, tmp_path: Path):
        nested = tmp_path / "sub"
        nested.mkdir()
        (tmp_path / "top.mp4").write_bytes(b"0")
        (nested / "deep.mp4").write_bytes(b"0")
        flat = reup_folder.iter_folder_videos(tmp_path, ["mp4"], recursive=False)
        assert [p.name for p in flat] == ["top.mp4"]
        deep = reup_folder.iter_folder_videos(tmp_path, ["mp4"], recursive=True)
        assert {p.name for p in deep} == {"top.mp4", "deep.mp4"}

    def test_skips_temporary_render_files(self, tmp_path: Path):
        (tmp_path / "final_20260618_004206.mp4").write_bytes(b"0")
        (tmp_path / "video_123_1080x1920.tmp.abc123.mp4").write_bytes(b"0")
        (tmp_path / "video_123_1080x1920TEMP_MPY_wvf_snd.mp4").write_bytes(b"0")
        (tmp_path / "download.mp4.part").write_bytes(b"0")

        result = reup_folder.iter_folder_videos(tmp_path, ["mp4"], recursive=False)

        assert [p.name for p in result] == ["final_20260618_004206.mp4"]


class TestIsFileStable:
    def test_old_file_is_stable_on_first_sight(self, tmp_path: Path):
        path = tmp_path / "old.mp4"
        path.write_bytes(b"0" * 10)
        old = (path.stat().st_atime - 60, path.stat().st_mtime - 60)
        os.utime(path, old)
        cache: dict[str, tuple[int, float]] = {}
        assert reup_folder.is_file_stable(path, cache) is True

    def test_fresh_file_not_stable_on_first_sight(self, tmp_path: Path):
        path = tmp_path / "fresh.mp4"
        path.write_bytes(b"0" * 10)
        cache: dict[str, tuple[int, float]] = {}
        # Just-created file is younger than the stability window.
        assert reup_folder.is_file_stable(path, cache) is False

    def test_missing_file_returns_false(self, tmp_path: Path):
        cache: dict[str, tuple[int, float]] = {}
        assert reup_folder.is_file_stable(tmp_path / "nope.mp4", cache) is False


class TestActiveJobStatusByPath:
    def test_published_wins_over_active(self):
        jobs = [
            {"video_path": "/v/a.mp4", "status": "uploading"},
            {"video_path": "/v/a.mp4", "status": "published"},
        ]
        assert reup_folder.active_job_status_by_path(jobs) == {"/v/a.mp4": "đã đăng"}

    def test_active_statuses_marked_uploading(self):
        for status in ("pending", "ready", "waiting_schedule", "processing", "uploading", "retrying"):
            result = reup_folder.active_job_status_by_path([{"video_path": "/v/x.mp4", "status": status}])
            assert result == {"/v/x.mp4": "đang đăng"}

    def test_failed_only_when_nothing_better(self):
        jobs = [{"video_path": "/v/f.mp4", "status": "failed"}]
        assert reup_folder.active_job_status_by_path(jobs) == {"/v/f.mp4": "failed"}
        jobs2 = [
            {"video_path": "/v/f.mp4", "status": "failed"},
            {"video_path": "/v/f.mp4", "status": "uploading"},
        ]
        assert reup_folder.active_job_status_by_path(jobs2) == {"/v/f.mp4": "đang đăng"}

    def test_blank_paths_ignored(self):
        jobs = [{"video_path": "", "status": "published"}, {"video_path": None, "status": "failed"}]
        assert reup_folder.active_job_status_by_path(jobs) == {}


# --------------------------------------------------------------------------- #
# reup_preflight
# --------------------------------------------------------------------------- #
class TestParseScheduleDatetime:
    def test_empty_returns_none(self):
        assert reup_preflight.parse_schedule_datetime("") is None
        assert reup_preflight.parse_schedule_datetime("   ") is None

    def test_naive_assumed_in_timezone(self):
        parsed = reup_preflight.parse_schedule_datetime("2030-01-01T08:00:00", timezone_name="Asia/Ho_Chi_Minh")
        assert parsed is not None
        assert parsed.utcoffset() == timedelta(hours=7)
        assert (parsed.year, parsed.month, parsed.day, parsed.hour) == (2030, 1, 1, 8)

    def test_aware_converted_into_timezone(self):
        # 08:00 UTC becomes 15:00 in Asia/Ho_Chi_Minh (+07:00).
        parsed = reup_preflight.parse_schedule_datetime("2030-01-01T08:00:00+00:00", timezone_name="Asia/Ho_Chi_Minh")
        assert parsed is not None
        assert parsed.hour == 15
        assert parsed.utcoffset() == timedelta(hours=7)

    def test_z_suffix_supported(self):
        parsed = reup_preflight.parse_schedule_datetime("2030-01-01T08:00:00Z", timezone_name="UTC")
        assert parsed is not None
        assert parsed.utcoffset() == timedelta(0)

    def test_invalid_raises(self):
        with pytest.raises(ValueError):
            reup_preflight.parse_schedule_datetime("not-a-date")


class _FakeAccount:
    def __init__(self, account_id, status="connected", metadata=None):
        self.id = account_id
        self.status = status
        self.metadata = metadata or {}


class _FakeAccountManager:
    def __init__(self, accounts):
        self._accounts = accounts

    def list_accounts(self, platform):
        return list(self._accounts)


class _FakeVault:
    def __init__(self, payloads=None):
        self._payloads = payloads or {}

    def load_account(self, platform, account_id):
        return self._payloads.get(account_id, {})


class TestVerifyYoutubeAccount:
    def test_connected_social_account_ok(self):
        mgr = _FakeAccountManager([_FakeAccount("c1", status="connected")])
        # Should not raise.
        reup_preflight.verify_youtube_account(mgr, _FakeVault(), "c1")

    def test_unverified_social_account_raises(self):
        mgr = _FakeAccountManager([_FakeAccount("c1", status="disconnected")])
        with pytest.raises(ValueError, match="chưa xác thực"):
            reup_preflight.verify_youtube_account(mgr, _FakeVault(), "c1")

    def test_missing_scopes_raises(self):
        mgr = _FakeAccountManager([_FakeAccount("c1", metadata={"missing_scopes": ["youtube.upload"]})])
        with pytest.raises(ValueError, match="thiếu quyền"):
            reup_preflight.verify_youtube_account(mgr, _FakeVault(), "c1")

    def test_legacy_vault_token_ok(self):
        mgr = _FakeAccountManager([])
        vault = _FakeVault({"c1": {"refresh_token": "tok"}})
        reup_preflight.verify_youtube_account(mgr, vault, "c1")

    def test_legacy_without_token_raises(self):
        mgr = _FakeAccountManager([])
        vault = _FakeVault({"c1": {}})
        with pytest.raises(ValueError, match="chưa có OAuth token"):
            reup_preflight.verify_youtube_account(mgr, vault, "c1")


class _FakeDatabase:
    def __init__(self, jobs):
        self._jobs = jobs

    def list_reup_jobs(self, limit=5000):
        return list(self._jobs)


class TestComputeDueScheduledJobIds:
    def test_returns_due_waiting_jobs(self):
        past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        db = _FakeDatabase(
            [
                {"id": "due", "status": "waiting_schedule", "schedule_time": past},
                {"id": "later", "status": "waiting_schedule", "schedule_time": future},
                {"id": "other", "status": "pending", "schedule_time": past},
            ]
        )
        assert reup_preflight.compute_due_scheduled_job_ids(db) == ["due"]

    def test_no_schedule_time_skipped(self):
        db = _FakeDatabase([{"id": "x", "status": "waiting_schedule", "schedule_time": ""}])
        assert reup_preflight.compute_due_scheduled_job_ids(db) == []


# --------------------------------------------------------------------------- #
# reup_distribution
# --------------------------------------------------------------------------- #
from app.ui import reup_distribution  # noqa: E402


class TestDistributionPairs:
    def test_manual_returns_empty(self):
        assert reup_distribution.distribution_pairs("manual", ["a.mp4"], ["c1"]) == []

    def test_empty_inputs_return_empty(self):
        assert reup_distribution.distribution_pairs("all_channels", [], ["c1"]) == []
        assert reup_distribution.distribution_pairs("all_channels", ["a.mp4"], []) == []

    def test_all_channels_is_cross_product(self):
        pairs = reup_distribution.distribution_pairs("all_channels", ["a.mp4", "b.mp4"], ["c1", "c2"])
        assert pairs == [
            ("a.mp4", "c1"),
            ("a.mp4", "c2"),
            ("b.mp4", "c1"),
            ("b.mp4", "c2"),
        ]

    def test_unknown_mode_defaults_to_cross_product(self):
        pairs = reup_distribution.distribution_pairs("đã?", ["a.mp4"], ["c1", "c2"])
        assert pairs == [("a.mp4", "c1"), ("a.mp4", "c2")]

    def test_round_robin_cycles_channels(self):
        pairs = reup_distribution.distribution_pairs(
            "round_robin", ["a.mp4", "b.mp4", "c.mp4"], ["c1", "c2"]
        )
        assert pairs == [("a.mp4", "c1"), ("b.mp4", "c2"), ("c.mp4", "c1")]

    def test_random_is_deterministic_with_seeded_rng(self):
        import random as _r

        rng = _r.Random(1234)
        pairs = reup_distribution.distribution_pairs(
            "random", ["a.mp4", "b.mp4", "c.mp4"], ["c1", "c2"], rng=rng
        )
        # One pair per channel, each video drawn from the provided list.
        assert len(pairs) == 2
        assert [channel for _video, channel in pairs] == ["c1", "c2"]
        assert all(video in {"a.mp4", "b.mp4", "c.mp4"} for video, _channel in pairs)

    def test_folder_per_channel_matches_parent_folder(self):
        videos = ["/root/news/clip1.mp4", "/root/music/clip2.mp4"]
        channels = ["chan_news", "chan_music"]
        pairs = reup_distribution.distribution_pairs(
            "folder_per_channel", videos, channels, label_for=lambda cid: cid
        )
        assert ("/root/news/clip1.mp4", "chan_news") in pairs
        assert ("/root/music/clip2.mp4", "chan_music") in pairs
        # No cross matches.
        assert ("/root/news/clip1.mp4", "chan_music") not in pairs

    def test_folder_per_channel_uses_label_for(self):
        videos = ["/root/gaming/clip.mp4"]
        channels = ["c1"]
        # The channel id has no relation to the folder, but its label does.
        pairs = reup_distribution.distribution_pairs(
            "folder_per_channel", videos, channels, label_for=lambda cid: "My Gaming Channel"
        )
        assert pairs == [("/root/gaming/clip.mp4", "c1")]


# --------------------------------------------------------------------------- #
# reup_csv
# --------------------------------------------------------------------------- #
from app.ui import reup_csv  # noqa: E402


class TestParseMappingCsvRow:
    def test_minimal_row(self):
        parsed = reup_csv.parse_mapping_csv_row({"video_path": "/v/a.mp4", "account_id": "c1"})
        assert parsed is not None
        assert parsed["video_path"] == "/v/a.mp4"
        assert parsed["account_id"] == "c1"
        # Title defaults to the file stem.
        assert parsed["title"] == "a"
        assert parsed["privacy"] == "private"
        assert parsed["status"] == "Chưa tạo job"

    def test_missing_required_fields_returns_none(self):
        assert reup_csv.parse_mapping_csv_row({"video_path": "", "account_id": "c1"}) is None
        assert reup_csv.parse_mapping_csv_row({"video_path": "/v/a.mp4", "account_id": ""}) is None
        assert reup_csv.parse_mapping_csv_row({}) is None

    def test_legacy_aliases(self):
        parsed = reup_csv.parse_mapping_csv_row(
            {
                "video": "/v/b.mp4",
                "channel": "c2",
                "hashtag": "#tag",
                "thumbnail": "/t/b.jpg",
                "schedule": "2030-01-01T08:00:00+07:00",
            }
        )
        assert parsed is not None
        assert parsed["video_path"] == "/v/b.mp4"
        assert parsed["account_id"] == "c2"
        assert parsed["tags"] == "#tag"
        assert parsed["thumbnail"] == "/t/b.jpg"
        assert parsed["schedule"] == "2030-01-01T08:00:00+07:00"

    def test_explicit_values_override_defaults(self):
        parsed = reup_csv.parse_mapping_csv_row(
            {
                "video_path": "/v/c.mp4",
                "account_id": "c3",
                "title": "Custom Title",
                "privacy": "public",
                "status": "pending",
            }
        )
        assert parsed["title"] == "Custom Title"
        assert parsed["privacy"] == "public"
        assert parsed["status"] == "pending"

    def test_headers_shape(self):
        assert reup_csv.MAPPING_CSV_HEADERS[0] == "video_path"
        assert reup_csv.MAPPING_CSV_HEADERS[1] == "account_id"
        assert len(reup_csv.MAPPING_CSV_HEADERS) == 13


# --------------------------------------------------------------------------- #
# reup_mapping_filter
# --------------------------------------------------------------------------- #
from app.ui import reup_mapping_filter as rmf  # noqa: E402


def _row(**kw):
    base = {"haystack": "", "status_text": "", "channel_value": "", "video_value": "", "schedule_text": ""}
    base.update(kw)
    return rmf.MappingRowValues(**base)


class TestMappingRowVisible:
    def test_no_criteria_always_visible(self):
        assert rmf.mapping_row_visible(rmf.MappingFilterCriteria(), _row()) is True

    def test_search_substring(self):
        crit = rmf.MappingFilterCriteria(search="alpha")
        assert rmf.mapping_row_visible(crit, _row(haystack="some alpha clip")) is True
        assert rmf.mapping_row_visible(crit, _row(haystack="beta clip")) is False

    def test_status_substring(self):
        crit = rmf.MappingFilterCriteria(status="fail")
        assert rmf.mapping_row_visible(crit, _row(status_text="failed")) is True
        assert rmf.mapping_row_visible(crit, _row(status_text="pending")) is False

    def test_channel_exact_match(self):
        crit = rmf.MappingFilterCriteria(channel="c1")
        assert rmf.mapping_row_visible(crit, _row(channel_value="c1")) is True
        # Exact match required, not substring.
        assert rmf.mapping_row_visible(crit, _row(channel_value="c1_extra")) is False

    def test_video_exact_match(self):
        crit = rmf.MappingFilterCriteria(video="/v/a.mp4")
        assert rmf.mapping_row_visible(crit, _row(video_value="/v/a.mp4")) is True
        assert rmf.mapping_row_visible(crit, _row(video_value="/v/b.mp4")) is False

    def test_date_prefix_match(self):
        crit = rmf.MappingFilterCriteria(date="2030-01-01")
        assert rmf.mapping_row_visible(crit, _row(schedule_text="2030-01-01T08:00:00+07:00")) is True
        assert rmf.mapping_row_visible(crit, _row(schedule_text="2030-01-02T08:00:00+07:00")) is False

    def test_all_criteria_combined_and(self):
        crit = rmf.MappingFilterCriteria(search="clip", channel="c1", date="2030-01-01")
        assert rmf.mapping_row_visible(
            crit,
            _row(haystack="my clip", channel_value="c1", schedule_text="2030-01-01T08:00:00+07:00"),
        ) is True
        # Fails on channel even though search and date match.
        assert rmf.mapping_row_visible(
            crit,
            _row(haystack="my clip", channel_value="c2", schedule_text="2030-01-01T08:00:00+07:00"),
        ) is False


# --------------------------------------------------------------------------- #
# reup_platform
# --------------------------------------------------------------------------- #
from app.ui import reup_platform  # noqa: E402


class TestUploadPlatform:
    def test_facebook_reels_aliased(self):
        assert reup_platform.upload_platform("facebook-reels") == "facebook"

    def test_others_unchanged(self):
        assert reup_platform.upload_platform("youtube") == "youtube"
        assert reup_platform.upload_platform("tiktok") == "tiktok"


class TestUploadPrivacy:
    def test_canonical_values_passthrough(self):
        assert reup_platform.upload_privacy("public") == "public"
        assert reup_platform.upload_privacy("private") == "private"
        assert reup_platform.upload_privacy("unlisted") == "unlisted"

    def test_case_and_whitespace_normalised(self):
        assert reup_platform.upload_privacy("  PUBLIC ") == "public"

    def test_platform_aliases(self):
        assert reup_platform.upload_privacy("publish") == "public"
        assert reup_platform.upload_privacy("public_to_everyone") == "public"
        assert reup_platform.upload_privacy("self_only") == "private"
        assert reup_platform.upload_privacy("mutual_follow_friends") == "private"
        assert reup_platform.upload_privacy("follower_of_creator") == "private"

    def test_unknown_and_empty_fall_back_to_private(self):
        assert reup_platform.upload_privacy("something_weird") == "private"
        assert reup_platform.upload_privacy("") == "private"
        assert reup_platform.upload_privacy(None) == "private"
