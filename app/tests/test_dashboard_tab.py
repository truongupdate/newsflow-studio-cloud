from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from app.core.database import AppDatabase
from app.core.reup.models import ReupJob, ReupStatus
from app.ui.dashboard_tab import DashboardTab
from app.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def db(tmp_path):
    return AppDatabase(tmp_path / "dashboard_test.sqlite")


@pytest.fixture
def tab(qapp, db):
    widget = DashboardTab(db)
    yield widget
    widget.deleteLater()
    qapp.processEvents()


def test_run_button_emits_run_all_requested(tab):
    received: list[bool] = []
    tab.run_all_requested.connect(lambda: received.append(True))

    tab.run_button.click()

    assert received == [True]


def test_stop_button_emits_stop_all_requested(tab):
    received: list[bool] = []
    tab.stop_all_requested.connect(lambda: received.append(True))

    # Nút dừng chỉ bật khi đang chạy.
    tab.set_running(True)
    tab.stop_button.click()

    assert received == [True]


def test_set_running_toggles_button_state(tab):
    # Mặc định: chưa chạy nên nút chạy bật, nút dừng tắt.
    assert tab.run_button.isEnabled() is True
    assert tab.stop_button.isEnabled() is False

    tab.set_running(True)
    assert tab.run_button.isEnabled() is False
    assert tab.stop_button.isEnabled() is True

    tab.set_running(False)
    assert tab.run_button.isEnabled() is True
    assert tab.stop_button.isEnabled() is False

def test_dashboard_stats_include_workflow_auto_publish_and_reup_jobs(db):
    db.upsert_job(
        _job_record("batch_running", status="running", source="source.mp4", job_type="batch:render")
    )
    db.upsert_job(
        _job_record("batch_done", status="done", source="done.mp4", job_type="batch:render")
    )
    db.create_auto_publish_job(
        "auto_render",
        "rss",
        "https://example.test/rss",
        topic="Tin auto",
        platforms=["youtube"],
    )
    db.update_auto_publish_job_status("auto_render", "rendering", "render", 80)
    db.create_auto_publish_job(
        "auto_posted",
        "rss",
        "https://example.test/rss",
        topic="Tin posted",
        platforms=["facebook"],
    )
    db.update_auto_publish_job_status("auto_posted", "posted", "publish", 100)
    db.upsert_reup_job(
        ReupJob(
            id="reup_failed",
            platform="youtube",
            account_id="yt_1",
            video_path="video.mp4",
            title="Upload loi",
            status=ReupStatus.FAILED.value,
        )
    )

    stats = db.dashboard_stats()

    assert stats == {"total": 5, "running": 2, "done": 2, "failed": 1}

def test_dashboard_recent_jobs_are_merged_and_sorted(qapp, db):
    db.upsert_job(
        _job_record("batch_old", status="done", source="old.mp4", job_type="batch:render")
    )
    db.create_auto_publish_job(
        "auto_new",
        "rss",
        "https://example.test/rss",
        topic="Tin moi",
        platforms=["youtube"],
    )
    db.update_auto_publish_job_status("auto_new", "rendering", "render", 70)
    db.upsert_reup_job(
        ReupJob(
            id="reup_mid",
            platform="facebook",
            account_id="page_1",
            video_path="fb.mp4",
            title="FB video",
            status=ReupStatus.PUBLISHED.value,
        )
    )
    with db.connect() as conn:
        conn.execute("UPDATE jobs SET updated_at=? WHERE job_id=?", (1.0, "batch_old"))
        conn.execute("UPDATE auto_publish_jobs SET updated_at=? WHERE id=?", (2.0, "auto_new"))
        conn.execute("UPDATE reup_jobs SET updated_at=? WHERE id=?", (3.0, "reup_mid"))

    widget = DashboardTab(db)
    try:
        rows = [
            [
                widget.table.item(row, col).text()
                if widget.table.item(row, col) is not None
                else ""
                for col in (0, 1, 2, 4)
            ]
            for row in range(widget.table.rowCount())
        ]
    finally:
        widget.deleteLater()
        qapp.processEvents()

    assert [row[0] for row in rows] == ["reup_mid", "auto_new", "batch_old"]
    assert rows[0][2] == "reup:facebook-reels"
    assert rows[1][2] == "auto_publish:youtube"
    assert rows[2][2] == "batch:render"


# --- Integration: DashboardTab wired into MainWindow -------------------------


@pytest.fixture
def window(qapp):
    ui = MainWindow()
    yield ui
    ui.close()
    qapp.processEvents()


def test_dashboard_run_button_invokes_run_dashboard_workflow(window, monkeypatch):
    calls: list[bool] = []
    monkeypatch.setattr(window, "run_batch_all", lambda: calls.append(True))

    window.dashboard_tab.run_button.click()

    assert calls == [True]


def test_dashboard_stop_button_invokes_stop_all_running_tasks(window, monkeypatch):
    calls: list[bool] = []
    monkeypatch.setattr(window, "stop_all_running_tasks", lambda: calls.append(True))

    # Nút dừng chỉ bật khi đang chạy.
    window.dashboard_tab.set_running(True)
    window.dashboard_tab.stop_button.click()

    assert calls == [True]


def test_run_dashboard_workflow_without_jobs_keeps_buttons_idle(window):
    # Không có job batch nào -> không khởi chạy, nút giữ trạng thái rảnh.
    window.run_dashboard_workflow()

    assert window._batch_running is False
    assert window.dashboard_tab.run_button.isEnabled() is True
    assert window.dashboard_tab.stop_button.isEnabled() is False


def test_batch_lifecycle_syncs_dashboard_buttons(window):
    # Mô phỏng vòng đời batch và kiểm tra nút dashboard đồng bộ trạng thái.
    window.dashboard_tab.set_running(True)
    assert window.dashboard_tab.run_button.isEnabled() is False
    assert window.dashboard_tab.stop_button.isEnabled() is True

    window._on_batch_finished({"job_ids": []}, _FakeWorker())
    assert window.dashboard_tab.run_button.isEnabled() is True
    assert window.dashboard_tab.stop_button.isEnabled() is False


class _FakeWorker:
    """Worker giả để gọi _on_batch_finished/_on_batch_error mà không cần thread."""

    def __init__(self):
        self.signals = SimpleNamespace()

def _job_record(job_id: str, *, status: str, source: str, job_type: str):
    from app.core.database import JobRecord

    return JobRecord(
        job_id=job_id,
        source=source,
        job_type=job_type,
        status=status,
        step=status,
        progress=100 if status in {"done", "success"} else 0,
    )


# --- Integration: ImportTab workflow wired into MainWindow -------------------


def test_run_import_workflow_jobs_starts_queued_jobs(window, monkeypatch):
    started: list[list[str]] = []
    monkeypatch.setattr(window, "_start_batch_jobs", lambda job_ids: started.append(job_ids))

    jobs = [SimpleNamespace(job_id="import_a"), SimpleNamespace(job_id="import_b")]
    window.run_import_workflow_jobs(jobs)

    assert started == [["import_a", "import_b"]]


def test_run_import_workflow_jobs_without_jobs_skips(window, monkeypatch):
    started: list[list[str]] = []
    monkeypatch.setattr(window, "_start_batch_jobs", lambda job_ids: started.append(job_ids))

    window.run_import_workflow_jobs([])

    assert started == []


def test_import_tab_workflow_signal_triggers_handler(window, monkeypatch):
    received: list[list[str]] = []
    monkeypatch.setattr(window, "_start_batch_jobs", lambda job_ids: received.append(job_ids))

    jobs = [SimpleNamespace(job_id="import_signal")]
    window.import_tab.workflow_requested.emit(jobs)

    assert received == [["import_signal"]]
