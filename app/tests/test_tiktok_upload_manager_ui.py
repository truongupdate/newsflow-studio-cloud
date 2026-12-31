from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QScrollArea

from app.core.config import AppConfig
from app.core.database import AppDatabase
from app.core.tiktok_upload_manager import AccountStatus, TikTokAccountConfig
from app.ui.reup_tab import ReupTab
from app.ui.tiktok_upload_manager import TikTokUploadManagerWidget


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _video(tmp_path: Path, name: str) -> str:
    path = tmp_path / name
    path.write_bytes(b"video")
    return str(path)


def _account(account_id: str, *, status: AccountStatus = AccountStatus.READY) -> TikTokAccountConfig:
    return TikTokAccountConfig(
        account_id=account_id,
        username=account_id,
        profile_path=f"profiles/{account_id}",
        status=status,
        daily_post_limit=5,
        min_gap_minutes=15,
    )


def test_widget_constructs_required_controls(qapp) -> None:
    widget = TikTokUploadManagerWidget()

    for object_name in [
        "choose_folder_button",
        "add_videos_button",
        "reload_folder_button",
        "add_account_button",
        "set_account_button",
        "set_schedule_button",
        "build_queue_button",
        "dry_run_button",
        "start_button",
        "pause_button",
        "stop_button",
        "export_log_button",
    ]:
        assert widget.findChild(type(widget.choose_folder_button), object_name) is not None

    assert [widget.tabs.tabText(index) for index in range(widget.tabs.count())] == [
        "Video Queue",
        "Accounts",
        "Schedule",
        "Logs",
        "Settings",
    ]
    assert widget.video_table.columnCount() == 15
    assert widget.video_table.horizontalHeaderItem(7).text() == "Assigned account"

def test_detail_panel_layout_stays_scrollable_in_narrow_view(qapp) -> None:
    widget = TikTokUploadManagerWidget()
    widget.resize(680, 520)
    qapp.processEvents()

    scroll_area = widget.findChild(QScrollArea, "tiktok_detail_scroll_area")

    assert scroll_area is not None
    assert scroll_area.widgetResizable()
    assert widget.preview_label.maximumHeight() <= 150
    assert widget.detail_caption_edit.minimumHeight() >= 90
    assert widget.detail_video_log.minimumHeight() >= 90
    assert widget.detail_file_label.wordWrap()


def test_add_paths_and_assign_ready_account_to_many_rows(qapp, tmp_path: Path) -> None:
    widget = TikTokUploadManagerWidget()
    widget.set_accounts([_account("acc_01"), _account("acc_bad", status=AccountStatus.NEED_LOGIN)])
    paths = [_video(tmp_path, "one.mp4"), _video(tmp_path, "two.mp4")]

    added = widget.add_video_paths(paths)
    for row in range(widget.video_table.rowCount()):
        widget.video_table.item(row, 0).setCheckState(Qt.CheckState.Checked)

    changed = widget.assign_selected_to_account("acc_01")

    assert len(added) == 2
    assert changed == 2
    assert widget.video_table.rowCount() == 2
    assert [video.assigned_account_id for video in widget.plan.videos] == ["acc_01", "acc_01"]
    assert widget.video_table.item(0, 7).text() == "acc_01"


def test_widget_bulk_assignment_schedule_and_build_queue(qapp, tmp_path: Path) -> None:
    widget = TikTokUploadManagerWidget()
    widget.set_accounts([_account("acc_01"), _account("acc_02")])
    paths = [_video(tmp_path, f"video_{index}.mp4") for index in range(4)]
    widget.add_video_paths(paths)
    widget.check_all_videos(True)

    changed = widget.bulk_assign_selected("round_robin", ["acc_01", "acc_02"])
    start_time = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d 20:00")
    scheduled = widget.apply_fixed_gap_schedule_to_selected(start_time, 10)
    jobs = widget.build_queue()
    dry_run = widget.dry_run()

    assert changed == 4
    assert scheduled == 4
    assert len(jobs) == 4
    assert dry_run.ok
    assert [job.account_id for job in jobs] == ["acc_01", "acc_02", "acc_01", "acc_02"]


def test_duplicate_item_rows_can_target_three_accounts(qapp, tmp_path: Path) -> None:
    widget = TikTokUploadManagerWidget()
    widget.set_accounts([_account("acc_01"), _account("acc_02"), _account("acc_03")])
    path = _video(tmp_path, "same-video.mp4")
    widget.add_media_paths([path])
    widget.item_table.selectRow(0)

    assert widget.duplicate_selected_items() == 1
    assert widget.duplicate_selected_items() == 1

    widget.check_all_items(True)
    assert widget.bulk_assign_selected("round_robin", ["acc_01", "acc_02", "acc_03"]) == 3
    jobs = widget.build_queue()

    assert len(jobs) == 3
    assert [job.account_id for job in jobs] == ["acc_01", "acc_02", "acc_03"]
    by_id = widget.plan.video_by_id
    assert [by_id[job.video_id].file_path for job in jobs] == [path, path, path]


def test_checked_accounts_fanout_single_video_when_building_queue(qapp, tmp_path: Path) -> None:
    widget = TikTokUploadManagerWidget()
    widget.set_accounts([_account("acc_01"), _account("acc_02"), _account("acc_03")])
    path = _video(tmp_path, "same-video.mp4")
    widget.add_media_paths([path])
    widget.check_all_items(True)
    for row in range(widget.account_table.rowCount()):
        widget.account_table.item(row, 0).setCheckState(Qt.CheckState.Checked)

    jobs = widget.build_queue()

    assert len(jobs) == 3
    assert [job.account_id for job in jobs] == ["acc_01", "acc_02", "acc_03"]
    by_id = widget.plan.video_by_id
    assert [by_id[job.video_id].file_path for job in jobs] == [path, path, path]


def test_start_queue_rebuilds_after_accounts_are_checked(qapp, tmp_path: Path) -> None:
    widget = TikTokUploadManagerWidget()
    widget.set_accounts([_account("acc_01"), _account("acc_02"), _account("acc_03")])
    path = _video(tmp_path, "same-video.mp4")
    widget.add_media_paths([path])
    widget.check_all_items(True)
    widget.assign_selected_to_account("acc_01")
    widget.build_queue()

    for row in range(widget.account_table.rowCount()):
        widget.account_table.item(row, 0).setCheckState(Qt.CheckState.Checked)
    widget.start_queue(publish=False)

    assert [job.account_id for job in widget.plan.jobs] == ["acc_01", "acc_02", "acc_03"]


def test_reup_tiktok_page_routes_to_unified_manager(qapp, tmp_path: Path) -> None:
    tab = ReupTab(AppDatabase(tmp_path / "reup.sqlite"), AppConfig())

    tab.select_platform("tiktok")

    assert isinstance(tab.page_by_key["tiktok"], TikTokUploadManagerWidget)
    assert isinstance(tab.tabs.currentWidget(), TikTokUploadManagerWidget)
    tab.shutdown()
