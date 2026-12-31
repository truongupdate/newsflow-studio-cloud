from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QMenu

from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.ui.pages.tiktok_manager import TikTokManagerPage


@pytest.fixture(scope='module')
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def page(qapp):
    widget = TikTokManagerPage()
    yield widget
    widget.deleteLater()
    qapp.processEvents()


def _video(tmp_path: Path, name: str) -> str:
    path = tmp_path / name
    path.write_bytes(b'video')
    return str(path)


def _table_pos_for_row(page: TikTokManagerPage, row: int) -> QPoint:
    table = page.upload_manager_table
    return QPoint(4, table.rowViewportPosition(row) + max(1, table.rowHeight(row) // 2))


def _trigger_action(menu: QMenu, text: str) -> None:
    for action in menu.actions():
        if action.text() == text:
            action.trigger()
            return
    raise AssertionError(f'Missing menu action: {text}')


def test_context_paths_prioritize_checked_rows_over_highlighted_row(page, tmp_path: Path) -> None:
    paths = [_video(tmp_path, f'video_{index}.mp4') for index in range(3)]
    page._add_upload_video_paths(paths)
    page._set_upload_manager_rows_checked(False)

    page.upload_manager_table.item(1, 0).setCheckState(Qt.CheckState.Checked)
    page.upload_manager_table.item(2, 0).setCheckState(Qt.CheckState.Checked)
    page.upload_manager_table.selectRow(0)

    assert page._upload_manager_context_paths(_table_pos_for_row(page, 0)) == paths[1:]


def test_context_menu_set_actions_open_input_dialog_helpers(page, tmp_path: Path, monkeypatch) -> None:
    paths = [_video(tmp_path, 'one.mp4'), _video(tmp_path, 'two.mp4')]
    page._add_upload_video_paths(paths)
    called: dict[str, list[str]] = {}

    monkeypatch.setattr(
        page,
        '_open_upload_manager_caption_dialog',
        lambda selected: called.setdefault('caption', list(selected)),
        raising=False,
    )
    monkeypatch.setattr(
        page,
        '_open_upload_manager_hashtag_dialog',
        lambda selected: called.setdefault('hashtag', list(selected)),
        raising=False,
    )
    monkeypatch.setattr(
        page,
        '_open_upload_manager_privacy_dialog',
        lambda selected: called.setdefault('privacy', list(selected)),
        raising=False,
    )

    menu = page._build_upload_manager_context_menu(paths)
    _trigger_action(menu, tr('tiktok_manager.context_set_caption'))
    _trigger_action(menu, tr('tiktok_manager.context_set_hashtag'))
    _trigger_action(menu, tr('tiktok_manager.context_set_privacy'))

    assert called == {
        'caption': paths,
        'hashtag': paths,
        'privacy': paths,
    }


def test_bulk_update_logs_and_refreshes_metadata(page, tmp_path: Path) -> None:
    paths = [_video(tmp_path, 'one.mp4'), _video(tmp_path, 'two.mp4')]
    page._add_upload_video_paths(paths)

    page._bulk_update_upload_paths({'caption': 'Caption moi'}, paths=paths)

    assert [page._upload_manager_video_metadata[path]['caption'] for path in paths] == [
        'Caption moi',
        'Caption moi',
    ]
    assert page.upload_manager_table.item(0, 7).text() == ''
    assert page.upload_manager_table.item(0, 8).text() == 'Caption moi'
    assert 'Updated 2 selected video' in page.upload_manager_log.toPlainText()

def test_missing_posting_fields_render_blank_cells(page, tmp_path: Path) -> None:
    path = _video(tmp_path, 'blank.mp4')
    page._add_upload_video_paths([path])

    assert page.upload_manager_table.item(0, 5).text() == ''
    assert page.upload_manager_table.item(0, 6).text() == ''
    assert page.upload_manager_table.item(0, 7).text() == ''
    assert page.upload_manager_table.item(0, 8).text() == ''


def test_preview_video_opens_file_with_desktop_player(page, tmp_path: Path, monkeypatch) -> None:
    path = _video(tmp_path, 'preview.mp4')
    page._add_upload_video_paths([path])
    opened: list[str] = []

    def fake_open_url(url):
        opened.append(url.toLocalFile())
        return True

    monkeypatch.setattr(QDesktopServices, 'openUrl', fake_open_url)

    page._preview_upload_manager_path(path)

    assert [Path(value) for value in opened] == [Path(path)]
    assert 'Opened video preview' in page.upload_manager_log.toPlainText()

def test_dangerous_remove_requires_confirmation(page, tmp_path: Path, monkeypatch) -> None:
    path = _video(tmp_path, 'keep.mp4')
    page._add_upload_video_paths([path])
    monkeypatch.setattr(page, '_confirm_upload_manager_danger', lambda *_args, **_kwargs: False, raising=False)

    page._remove_upload_manager_paths([path])

    assert path in page._upload_video_paths


def test_bulk_update_can_be_undone(page, tmp_path: Path) -> None:
    path = _video(tmp_path, 'undo.mp4')
    page._add_upload_video_paths([path])
    page._upload_manager_video_metadata[path] = {'caption': 'old'}

    page._bulk_update_upload_paths({'caption': 'new'}, paths=[path])
    page._undo_last_upload_manager_action()

    assert page._upload_manager_video_metadata[path]['caption'] == 'old'


def test_validation_reports_missing_account_and_missing_file(page, tmp_path: Path) -> None:
    missing = str(tmp_path / 'missing.mp4')
    page._add_upload_video_paths([missing])

    result = page._validate_upload_manager_selection([missing], [])

    assert any(issue['level'] == 'error' and 'File' in issue['reason'] for issue in result['issues'])
    assert any(issue['level'] == 'error' and 'account' in issue['reason'].lower() for issue in result['issues'])


def test_copy_and_paste_caption_to_selected_paths(page, tmp_path: Path) -> None:
    source = _video(tmp_path, 'source.mp4')
    target = _video(tmp_path, 'target.mp4')
    page._add_upload_video_paths([source, target])
    page._upload_manager_video_metadata[source] = {'caption': 'copy me'}

    page._copy_upload_manager_posting_info(source, ['caption'])
    page._paste_upload_manager_posting_info([target])

    assert page._upload_manager_video_metadata[target]['caption'] == 'copy me'


def test_bulk_schedule_same_time_mode() -> None:
    start = datetime(2026, 6, 10, 20, 0)
    slots = TikTokManagerPage._generate_even_schedule(start, start, 3)

    assert slots == [start, start, start]
