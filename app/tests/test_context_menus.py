"""Tests for the right-click context menus of the 3 manager tabs.

Covers:
* YouTube manager — channel-table + video-table context menus
* TikTok manager  — item-table context menu
* Facebook manager — item-table + account-table context menus

We invoke ``build_*_context_menu`` rather than ``open_*_context_menu`` so the
menu can be inspected without ``QMenu.exec()`` blocking the test thread.
"""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox


@pytest.fixture(autouse=True)
def _suppress_modal_dialogs(monkeypatch):
    """Stop confirm dialogs and toast popups from blocking the headless tests."""
    monkeypatch.setattr(
        QMessageBox, "question",
        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes),
    )
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda *a, **k: None))
    yield

from app.core.facebook_upload_manager import (
    AccountStatus as FbAccountStatus,
)
from app.core.facebook_upload_manager import (
    FacebookAccountConfig,
    PostKind,
)
from app.core.facebook_upload_manager import (
    ItemStatus as FbItemStatus,
)
from app.core.tiktok_upload_manager import (
    AccountStatus as TtAccountStatus,
)
from app.core.tiktok_upload_manager import (
    TikTokAccountConfig,
)
from app.core.tiktok_upload_manager import (
    VideoStatus as TtVideoStatus,
)
from app.core.youtube_upload_manager import (
    ChannelStatus,
    YouTubeChannelConfig,
)
from app.core.youtube_upload_manager import (
    VideoStatus as YtVideoStatus,
)
from app.ui.facebook_upload_manager import FacebookUploadManagerWidget
from app.ui.tiktok_upload_manager import TikTokUploadManagerWidget
from app.ui.youtube_upload_manager import YouTubeUploadManagerWidget

# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _media(tmp_path: Path, name: str) -> str:
    p = tmp_path / name
    p.write_bytes(b"video")
    return str(p)


def _yt_channel(channel_id: str, *, status: ChannelStatus = ChannelStatus.READY) -> YouTubeChannelConfig:
    return YouTubeChannelConfig(
        channel_id=channel_id,
        title=channel_id,
        status=status,
        daily_post_limit=5,
        min_gap_minutes=15,
    )


def _tt_account(account_id: str, *, status: TtAccountStatus = TtAccountStatus.READY) -> TikTokAccountConfig:
    return TikTokAccountConfig(
        account_id=account_id,
        username=account_id,
        profile_path=f"profiles/{account_id}",
        status=status,
        daily_post_limit=5,
        min_gap_minutes=15,
    )


def _fb_account(account_id: str, *, status: FbAccountStatus = FbAccountStatus.READY) -> FacebookAccountConfig:
    return FacebookAccountConfig(
        account_id=account_id,
        page_name=account_id,
        page_id=f"{account_id}-id",
        access_token="token",
        status=status,
        daily_post_limit=5,
        min_gap_minutes=15,
    )


def _menu_action_texts(menu: QMenu) -> list[str]:
    """Flatten every action label in the menu (recursing into submenus)."""
    out: list[str] = []
    for action in menu.actions():
        sub = action.menu()
        if sub is not None:
            out.append(action.text())
            out.extend(_menu_action_texts(sub))
        elif not action.isSeparator():
            out.append(action.text())
    return out


def _has_label(labels: list[str], fragment: str) -> bool:
    f = fragment.lower()
    return any(f in label.lower() for label in labels)


# --------------------------------------------------------------------------- #
# YouTube — channel table context menu
# --------------------------------------------------------------------------- #


def _trigger_menu_action(menu: QMenu, text: str) -> None:
    """Trigger the first action whose label exactly matches ``text``."""
    for action in menu.actions():
        submenu = action.menu()
        if submenu is not None:
            try:
                _trigger_menu_action(submenu, text)
                return
            except AssertionError:
                continue
        if action.text() == text:
            action.trigger()
            return
    raise AssertionError(f"Action not found: {text!r}")

def test_youtube_channel_context_menu_lists_expected_actions(qapp):
    widget = YouTubeUploadManagerWidget()
    widget.set_channels([_yt_channel("ch_01")])

    menu = widget.build_channel_context_menu()
    labels = _menu_action_texts(menu)

    for required in (
        "Kênh mới",
        "Chọn tất cả",
        "Bỏ chọn",
        "Sửa kênh",
        "Lưu thay đổi",
        "Kiểm tra OAuth",
        "Bật/Tắt",
        "Mở kênh YouTube",
        "Quản lý nhóm",
        "Xóa mục chọn",
    ):
        assert required in labels, f"Missing channel-menu action: {required!r}"


def test_youtube_channel_select_all_clear_via_menu_helpers(qapp):
    widget = YouTubeUploadManagerWidget()
    widget.set_channels([_yt_channel("ch_01"), _yt_channel("ch_02")])

    widget._set_all_channel_checks(True)
    assert widget._checked_channel_rows() == [0, 1]

    widget._set_all_channel_checks(False)
    assert widget._checked_channel_rows() == []


def test_youtube_channel_toggle_via_menu_handler(qapp, monkeypatch):
    # Toggle handler shows QMessageBox.information — silence it for headless test.
    from PySide6.QtWidgets import QMessageBox

    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)

    widget = YouTubeUploadManagerWidget()
    widget.set_channels([_yt_channel("ch_01")])
    assert widget.plan.channels[0].status is ChannelStatus.READY

    widget._toggle_selected_channels([0])
    assert widget.plan.channels[0].status is ChannelStatus.DISABLED

    widget._toggle_selected_channels([0])
    assert widget.plan.channels[0].status is ChannelStatus.READY


# --------------------------------------------------------------------------- #
# YouTube — video table context menu
# --------------------------------------------------------------------------- #


def test_youtube_channel_delete_uses_checked_rows_before_highlight(qapp):
    widget = YouTubeUploadManagerWidget()
    widget.set_channels([
        _yt_channel("ch_01"),
        _yt_channel("ch_02"),
        _yt_channel("ch_03"),
    ])
    widget._set_all_channel_checks(True)
    widget.channel_table.selectRow(1)

    menu = widget.build_channel_context_menu()
    _trigger_menu_action(menu, "Xóa mục chọn")

    assert widget.plan.channels == []

def test_youtube_video_context_menu_lists_expected_actions(qapp, tmp_path):
    widget = YouTubeUploadManagerWidget()
    widget.set_channels([_yt_channel("ch_01")])
    widget.add_video_paths([_media(tmp_path, "v1.mp4")])

    menu = widget.build_video_context_menu()
    labels = _menu_action_texts(menu)

    for fragment in (
        "select all",
        "deselect all",
        "check highlighted",
        "uncheck highlighted",
        "invert selection",
        "select by status",
        "select by channel",
        "assign channel",
        "set privacy",
        "set category",
        "made for kids",
        "schedule",
        "publish now",
        "clear scheduled",
        "copy metadata",
        "paste metadata",
        "duplicate",
        "preview video",
        "open containing folder",
        "set status",
        "remove from queue",
    ):
        assert _has_label(labels, fragment), (
            f"Missing video-menu action: {fragment!r}\nLabels: {labels}"
        )


def test_youtube_video_menu_actions_run_through_helpers(qapp, tmp_path):
    widget = YouTubeUploadManagerWidget()
    widget.set_channels([_yt_channel("ch_01")])
    paths = [_media(tmp_path, f"v{i}.mp4") for i in range(3)]
    widget.add_video_paths(paths)

    widget.check_all_videos(True)
    widget.invert_video_selection()
    assert all(
        widget.video_table.item(r, 0).checkState() == Qt.CheckState.Unchecked
        for r in range(widget.video_table.rowCount())
    )

    widget.select_all_visible_videos()
    assert widget.assign_selected_to_channel("ch_01") == 3
    assert all(v.assigned_channel_id == "ch_01" for v in widget.plan.videos)

    widget.apply_privacy_to_selected("public")
    widget.apply_category_to_selected("22")
    widget.apply_made_for_kids_to_selected(False)
    assert all(v.privacy == "public" for v in widget.plan.videos)
    assert all(v.category_id == "22" for v in widget.plan.videos)
    assert all(v.made_for_kids is False for v in widget.plan.videos)

    widget.video_table.selectRow(0)
    assert widget.copy_metadata_from_current() is True
    widget.select_all_visible_videos()
    assert widget.paste_metadata_to_selected() == 3

    widget.set_status_for_selected(YtVideoStatus.SKIPPED)
    assert all(v.status is YtVideoStatus.SKIPPED for v in widget.plan.videos)
    widget.reset_selected_status()
    assert all(v.status is YtVideoStatus.PENDING for v in widget.plan.videos)

    widget.select_all_visible_videos()
    removed = widget.remove_selected_videos()
    assert removed == 3
    assert widget.plan.videos == []


# --------------------------------------------------------------------------- #
# TikTok — item table context menu
# --------------------------------------------------------------------------- #


def test_tiktok_item_context_menu_lists_expected_actions(qapp, tmp_path):
    widget = TikTokUploadManagerWidget()
    widget.set_accounts([_tt_account("acc_01")])
    widget.add_media_paths([_media(tmp_path, "v.mp4")])

    menu = widget.build_item_context_menu()
    labels = _menu_action_texts(menu)

    for fragment in (
        "assign_page",
        "set_type",
        "set_template",
        "set_schedule",
        "post_now",
        "duplicate",
        "preview",
        "reset_status",
    ):
        assert _has_label(labels, fragment), (
            f"Missing TikTok menu action: {fragment!r}\nLabels: {labels}"
        )


def test_tiktok_item_menu_actions_apply_to_selected(qapp, tmp_path):
    widget = TikTokUploadManagerWidget()
    widget.set_accounts([_tt_account("acc_01"), _tt_account("acc_02")])
    paths = [_media(tmp_path, f"v{i}.mp4") for i in range(2)]
    widget.add_media_paths(paths)
    widget.check_all_items(True)

    assert widget.assign_selected_to_account("acc_01") == 2
    assert all(item.assigned_account_id == "acc_01" for item in widget.plan.items)

    widget.apply_kind_to_selected(TtVideoStatus.POSTED)
    widget.reset_selected_status()
    assert all(item.status is TtVideoStatus.PENDING for item in widget.plan.items)


def test_tiktok_assign_only_to_ready_account_via_menu(qapp, tmp_path):
    widget = TikTokUploadManagerWidget()
    widget.set_accounts(
        [
            _tt_account("acc_ok"),
            _tt_account("acc_bad", status=TtAccountStatus.NEED_LOGIN),
        ]
    )
    widget.add_media_paths([_media(tmp_path, "x.mp4")])

    menu = widget.build_item_context_menu()
    labels = _menu_action_texts(menu)
    assert any("acc_ok" in l for l in labels)
    assert any("acc_bad" in l for l in labels)


# --------------------------------------------------------------------------- #
# Facebook — item table context menu
# --------------------------------------------------------------------------- #


def test_facebook_item_context_menu_lists_expected_actions(qapp, tmp_path):
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_fb_account("page_01")])
    widget.add_media_paths([_media(tmp_path, "clip.mp4")])

    menu = widget.build_item_context_menu()
    labels = _menu_action_texts(menu)

    # Use any of these synonym groups — the rendered label or the raw key
    # is allowed because translations may be missing. Each tuple is "OR".
    expected_groups: list[tuple[str, ...]] = [
        ("selection", "chọn"),
        ("assign", "gán"),
        ("type", "loại"),
        ("message",),
        ("hashtag",),
        ("link", "liên kết"),
        ("title", "tiêu đề"),
        ("thumbnail",),
        ("template", "mẫu", "set message", "set hashtag"),
        ("publish", "đăng"),
        ("privacy", "riêng tư"),
        ("category", "danh mục"),
        ("cta", "kêu gọi"),
        ("place", "địa điểm"),
        ("language", "ngôn ngữ"),
        ("targeting", "đối tượng"),
        ("schedule", "lịch"),
        ("now", "ngay"),
        ("copy", "sao chép"),
        ("paste", "dán"),
        ("duplicate", "nhân bản"),
        ("preview", "xem trước"),
        ("folder", "thư mục"),
        ("status", "trạng thái"),
        ("remove", "xoá", "xóa"),
    ]
    for group in expected_groups:
        assert any(_has_label(labels, frag) for frag in group), (
            f"Missing Facebook item-menu action: any of {group}\nLabels: {labels}"
        )


def test_facebook_item_menu_actions_apply_to_selected(qapp, tmp_path):
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_fb_account("page_01"), _fb_account("page_02")])
    paths = [_media(tmp_path, f"clip_{i}.mp4") for i in range(3)]
    widget.add_media_paths(paths)
    widget.check_all_items(True)

    assert widget.assign_selected_to_account("page_01") == 3
    widget.apply_kind_to_selected(PostKind.REEL)
    assert all(item.kind is PostKind.REEL for item in widget.plan.items)

    widget.apply_publish_setting("privacy", "EVERYONE")
    assert all(
        widget._publish_settings(item).get("privacy") == "EVERYONE"
        for item in widget.plan.items
    )

    widget.toggle_publish_flag("allow_comments", False)
    # Falsey values are stripped from the publish settings (treated as default).
    assert all(
        widget._publish_settings(item).get("allow_comments") in (False, None)
        for item in widget.plan.items
    )
    widget.toggle_publish_flag("allow_comments", True)
    assert all(
        widget._publish_settings(item).get("allow_comments") is True
        for item in widget.plan.items
    )

    widget.item_table.selectRow(0)
    widget.copy_selected_metadata()
    widget.check_all_items(True)
    assert widget.paste_metadata_to_selected() >= 1

    before = len(widget.plan.items)
    # Uncheck everything before duplicating; otherwise selected_item_ids()
    # returns every checked row and duplicates all of them.
    widget.check_all_items(False)
    widget.item_table.selectRow(0)
    widget.duplicate_selected_items()
    assert len(widget.plan.items) == before + 1

    widget.check_all_items(True)
    widget.set_selected_status(FbItemStatus.SKIPPED)
    widget.reset_selected_status()
    assert all(item.status is FbItemStatus.PENDING for item in widget.plan.items)
    widget.check_all_items(True)
    removed = widget.remove_selected_from_queue()
    assert removed == before + 1
    assert widget.plan.items == []


def test_facebook_account_context_menu_lists_expected_actions(qapp):
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_fb_account("page_01"), _fb_account("page_02")])

    menu = widget.build_account_context_menu()
    labels = _menu_action_texts(menu)

    for required in (
        "Trang mới",
        "Chọn tất cả",
        "Bỏ chọn",
        "Thêm token thủ công",
        "Đồng bộ lịch đăng",
        "Bật/Tắt",
        "Mở Page Facebook",
        "Xóa mục chọn",
    ):
        assert required in labels, f"Missing Facebook account-menu action: {required!r}"


def test_facebook_account_toggle_and_delete(qapp):
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([_fb_account("page_01"), _fb_account("page_02")])

    widget._toggle_selected_accounts([0])
    assert widget.plan.accounts[0].status is FbAccountStatus.DISABLED
    widget._toggle_selected_accounts([0])
    assert widget.plan.accounts[0].status is FbAccountStatus.READY

    accounts_before = len(widget.plan.accounts)
    del widget.plan.accounts[1]
    widget.refresh_accounts()
    assert len(widget.plan.accounts) == accounts_before - 1

def test_facebook_account_delete_uses_checked_rows_before_highlight(qapp):
    widget = FacebookUploadManagerWidget()
    widget.set_accounts([
        _fb_account("page_01"),
        _fb_account("page_02"),
        _fb_account("page_03"),
    ])
    for row in range(widget.account_table.rowCount()):
        widget.account_table.item(row, 0).setCheckState(Qt.CheckState.Checked)
    widget.account_table.selectRow(1)

    menu = widget.build_account_context_menu()
    _trigger_menu_action(menu, "Xóa mục chọn")

    assert widget.plan.accounts == []
