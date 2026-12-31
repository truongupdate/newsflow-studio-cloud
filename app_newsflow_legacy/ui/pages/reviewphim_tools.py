"""Host the local ReviewPhim editor tools inside the NewsFlow shell."""

from __future__ import annotations

import traceback
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QVBoxLayout, QWidget

from app_newsflow_legacy.core.i18n import tr
from app_newsflow_legacy.core.logging import get_logger
from app_newsflow_legacy.ui.pages.base_page import BasePage
from app_newsflow_legacy.ui.theme.controller import current_palette

logger = get_logger(__name__)


class ReviewPhimEditorPage(BasePage):
    status_message = Signal(str)
    error_message = Signal(str)

    """A NewsFlow page that mounts the locally copied editor workspace.

    ReviewPhim modules live inside this repository under the public ``app``
    package. The page keeps editor mounting behind :meth:`load_editor` so the
    startup controller can preload it, while bare shells can still load it on
    first tab visit.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._editor_controller: QWidget | None = None
        self._editor_widget: QWidget | None = None
        self._editor_loaded = False
        self._editor_loading = False

        self._title = QLabel(tr("reviewphim_tools.title"))
        title_font = self._title.font()
        title_font.setPointSize(title_font.pointSize() + 5)
        title_font.setBold(True)
        self._title.setFont(title_font)
        self.content_layout.addWidget(self._title)

        self._subtitle = QLabel(tr("reviewphim_tools.subtitle"))
        self._subtitle.setObjectName("Muted")
        self._subtitle.setWordWrap(True)
        self.content_layout.addWidget(self._subtitle)

        self._status = QLabel(tr("reviewphim_tools.loading"))
        self._status.setObjectName("Muted")
        self._status.setWordWrap(True)
        self.content_layout.addWidget(self._status)

        self._retry_button = QPushButton(tr("reviewphim_tools.retry"))
        self._retry_button.clicked.connect(self.load_editor)
        self.content_layout.addWidget(self._retry_button, 0, Qt.AlignmentFlag.AlignLeft)

        self._host = QWidget()
        self._host.setObjectName("ReviewPhimEditorHost")
        self._host_layout = QVBoxLayout(self._host)
        self._host_layout.setContentsMargins(0, 0, 0, 0)
        self._host_layout.setSpacing(0)
        self.content_layout.addWidget(self._host, 1)

    def on_first_show(self) -> None:
        """Load the copied ReviewPhim editor if startup did not preload it."""
        QTimer.singleShot(0, self.load_editor)

    def load_editor(self) -> None:
        """Instantiate the local ReviewPhim editor tools inside this page."""
        if self._editor_loaded or self._editor_loading:
            return
        self._editor_loading = True
        self._retry_button.setEnabled(False)
        self._status.setText(tr("reviewphim_tools.loading"))
        app = QApplication.instance()
        if app is not None:
            self._status.repaint()
            self._host.repaint()
            app.processEvents()
        try:
            controller = _build_reviewphim_editor_controller()
            controller.hide()
            controller.setParent(self)
            controller.setStyleSheet("")

            editor_tools = getattr(controller, "editor_tools_tab", None)
            if editor_tools is None:
                raise RuntimeError("ReviewPhim editor_tools_tab is missing")

            stack = getattr(controller, "stack", None)
            if stack is not None:
                stack.removeWidget(editor_tools)
            editor_tools.setParent(self._host)

            self._host_layout.addWidget(editor_tools)
            editor_tools.setVisible(True)
            editor_tools.show()
            editor_tools.updateGeometry()
            self._editor_controller = controller
            self._editor_widget = editor_tools
            self._editor_loaded = True
            self.refresh_theme()
            self._status.setText(tr("reviewphim_tools.ready"))
            self.status_message.emit(tr("reviewphim_tools.ready"))
            logger.info("ReviewPhim editor tools mounted inside NewsFlow.")
        except Exception as exc:  # pragma: no cover - environment dependent
            detail = f"{exc}\n\n{traceback.format_exc()}"
            self._status.setText(tr("reviewphim_tools.failed", message=str(exc)))
            self._status.setToolTip(detail)
            self._retry_button.setEnabled(True)
            self.error_message.emit(str(exc))
            logger.exception("Failed to mount ReviewPhim editor tools: %s", exc)
        finally:
            self._editor_loading = False

    def refresh_theme(self) -> None:
        """Apply the active NewsFlow palette to the mounted editor workspace."""
        stylesheet = _editor_tools_stylesheet()
        self._host.setStyleSheet(stylesheet)
        if self._editor_widget is not None:
            self._editor_widget.setStyleSheet(stylesheet)

    def retranslate_ui(self) -> None:
        self._title.setText(tr("reviewphim_tools.title"))
        self._subtitle.setText(tr("reviewphim_tools.subtitle"))
        self._retry_button.setText(tr("reviewphim_tools.retry"))
        if self._editor_loaded:
            self._status.setText(tr("reviewphim_tools.ready"))

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        controller = self._editor_controller
        if controller is not None:
            try:
                controller.close()
            except Exception:
                pass
        super().closeEvent(event)


def _editor_tools_stylesheet() -> str:
    palette = current_palette()
    values = palette.as_dict()
    return f"""
    QWidget#ReviewPhimEditorHost,
    QWidget#editorTools,
    QScrollArea#nestedTabScroll,
    QScrollArea#nestedTabScroll > QWidget > QWidget {{
        background-color: {values['bg']};
        color: {values['text']};
    }}
    QLabel#pageTitle {{
        color: {values['text']};
        font-size: 18px;
        font-weight: 700;
    }}
    QLabel#pageSubtitle {{ color: {values['text_muted']}; }}
    QLabel#panelTitle {{
        color: {values['text']};
        font-size: 14px;
        font-weight: 700;
    }}
    QLabel#summaryChip {{
        background-color: {values['surface_alt']};
        color: {values['text_muted']};
        border: 1px solid {values['border']};
        border-radius: 10px;
        padding: 2px 8px;
    }}
    QFrame#panel {{
        background-color: {values['surface']};
        border: 1px solid {values['border']};
        border-radius: 10px;
    }}
    QPushButton#secondaryButton {{
        background-color: {values['surface_alt']};
        color: {values['text']};
        border: 1px solid {values['border']};
        border-radius: 10px;
        padding: 7px 12px;
    }}
    QPushButton#secondaryButton:hover {{
        background-color: {values['surface']};
        border-color: {values['primary_soft']};
    }}
    QPushButton#primaryButton {{
        background-color: {values['primary']};
        color: #ffffff;
        border: none;
        border-radius: 10px;
        padding: 7px 12px;
        font-weight: 600;
    }}
    QTabWidget#editorSubTabs::pane,
    QTabWidget#configSubTabs::pane {{
        background-color: {values['surface']};
        border: 1px solid {values['border']};
        border-radius: 10px;
        top: -1px;
    }}
    QTabWidget#editorSubTabs QTabBar::tab,
    QTabWidget#configSubTabs QTabBar::tab {{
        background-color: transparent;
        color: {values['text_muted']};
        border: 1px solid transparent;
        border-bottom: none;
        border-top-left-radius: 9px;
        border-top-right-radius: 9px;
        padding: 8px 14px;
        margin-right: 4px;
    }}
    QTabWidget#editorSubTabs QTabBar::tab:selected,
    QTabWidget#configSubTabs QTabBar::tab:selected {{
        background-color: {values['surface']};
        color: {values['text']};
        border-color: {values['border']};
        font-weight: 600;
    }}
    QTabWidget#editorSubTabs QTabBar::tab:hover,
    QTabWidget#configSubTabs QTabBar::tab:hover {{
        background-color: {values['surface_alt']};
        color: {values['text']};
    }}
    QDialog#configDrawer {{
        background-color: {values['bg']};
        color: {values['text']};
    }}
    """


def _build_reviewphim_editor_controller() -> QWidget:
    """Build only the ReviewPhim editor workspace, not the full old shell."""
    from app.ui import main_window as review

    class _NoOpProgressPanel:
        def append_log(self, _message: str) -> None:
            return None

        def set_status(self, _message: str) -> None:
            return None

        def set_progress(self, _value: int, _label: str = "") -> None:
            return None

        def set_task_controls_active(self, _active: bool) -> None:
            return None

    class _NoOpNumber:
        def value(self) -> int:
            return 1

    class _NoOpBatchTab(QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.parallel = _NoOpNumber()

        def refresh(self) -> None:
            return None

        def all_runnable_job_ids(self) -> list[str]:
            return []

        def set_running(self, _running: bool, _message: str = "") -> None:
            return None

        def handle_batch_event(self, _event: object) -> None:
            return None

    class _NoOpDashboardTab(QWidget):
        def refresh(self) -> None:
            return None

        def set_running(self, _running: bool) -> None:
            return None

    class _NoOpRenderTab(QWidget):
        current_video_path = ""
        subtitle_path = ""
        voice_path = ""

        def set_source_video(self, path: str) -> None:
            self.current_video_path = path or ""

        def set_voice_path(self, path: str) -> None:
            self.voice_path = path or ""

        def set_subtitle_path(self, path: str) -> None:
            self.subtitle_path = path or ""

    class _NoOpRecapTab(QWidget):
        def clear_video_dependent_state(self) -> None:
            return None

        def set_current_video(self, _path: str, _info: object = None) -> None:
            return None

    class _NoOpReupTab(QWidget):
        def set_current_video(self, _path: str) -> None:
            return None

        def shutdown(self) -> None:
            return None

    class _NoOpSidebar:
        def currentRow(self) -> int:  # noqa: N802 - Qt-compatible shim
            return -1

        def setCurrentRow(self, _row: int) -> None:  # noqa: N802 - Qt-compatible shim
            return None

    class _EditorOnlyController(review.MainWindow):
        # Class-level default so Qt's inherited ``closeEvent`` (which iterates
        # ``self._pages``) never raises if construction failed partway through
        # (e.g. a headless/test environment missing optional services).
        _pages: dict[Any, Any] = {}  # noqa: RUF012 - shared empty read-only default

        def __init__(self) -> None:
            review.QMainWindow.__init__(self)
            self.config = review.AppConfig.load()
            self.database = review.AppDatabase()
            self.logger = review.setup_app_logging()
            self.batch_queue = review.BatchQueue(self.database, max_parallel=self.config.max_parallel_jobs)
            self.batch_runner = review.WorkflowRunner(self.config)
            self.media_probe = review.MediaProbe(self.config.ffprobe_path)
            self.video_analyzer = review.VideoAnalyzer(
                ffmpeg_path=self.config.ffmpeg_path,
                ffprobe_path=self.config.ffprobe_path,
                tesseract_path=getattr(self.config, "tesseract_path", "tesseract"),
            )
            self.thread_pool = review.QThreadPool.globalInstance()
            self._active_workers: list[review.FunctionWorker] = []
            self._stt_running = False
            self._translation_running = False
            self._tts_running = False
            self._subtitle_render_running = False
            self._subtitle_style_running = False
            self._recap_running = False
            self._final_render_running = False
            self._final_render_cancel_event = None
            self._final_renderer = None
            self._batch_running = False
            self._batch_auto_running = False
            self._batch_auto_runner = None
            self._merge_running = False
            self._merge_cancel_event = None
            self._video_merger = None
            self._ai_video_running = False
            self.ai_video_registry = review.AiVideoProviderRegistry()
            self._global_pause_event = review.Event()
            self._global_stop_event = review.Event()
            self.current_video_path = ""
            self._storytelling_last_output_path = ""
            self.selected_video_paths: list[str] = []
            self.batch_subtitle_overrides: dict[str, str] = {}
            self.video_selectors: list[review.VideoSelectorWidget] = []
            self._syncing_video_selectors = False
            self._startup_workers: list[review.FunctionWorker] = []
            self._startup_service_bootstrap_scheduled = False
            self._build_ui()

        def _build_ui(self) -> None:
            self.subtitle_tab = review.SubtitleTab()
            self.translate_tab = review.TranslateTab()
            self.tts_tab = review.TtsTab()
            self.nghitts_tab = review.NghiTtsTab(self.config)
            self.auto_workflow_tab = review.AddSubtitleTab(self.config)
            self.overlay_subtitle_tab = review.OverlaySubtitleTab()
            self.import_tab = review.ImportTab(self.media_probe, self.config.output_dir, batch_queue=self.batch_queue)
            self.editor_tools_tab = review.EditorToolsTab(
                [
                    ("Làm tự động", self.auto_workflow_tab),
                    ("Vietsub / SRT", self.subtitle_tab),
                    ("Dịch / Viết lại", self.translate_tab),
                    ("Lồng tiếng", self.tts_tab),
                    ("NGHI-TTS", self.nghitts_tab),
                    ("Đè phụ đề", self.overlay_subtitle_tab),
                ]
            )

            self.log_panel = _NoOpProgressPanel()
            self.dashboard_tab = _NoOpDashboardTab()
            self.batch_tab = _NoOpBatchTab()
            self.render_tab = _NoOpRenderTab()
            self.recap_tab = _NoOpRecapTab()
            self.reup_tab = _NoOpReupTab()
            self.settings_tab = QWidget()
            self.sidebar = _NoOpSidebar()
            self.tabs = [("Công cụ chỉnh sửa", self.editor_tools_tab)]
            self._stack_index_by_tab = {self.editor_tools_tab: 0}
            self._configurable_tabs = [
                self.auto_workflow_tab,
                self.subtitle_tab,
                self.translate_tab,
                self.tts_tab,
                self.nghitts_tab,
                self.overlay_subtitle_tab,
            ]
            self._restore_tab_configurations()
            self._attach_video_selectors(
                [
                    self.auto_workflow_tab,
                    self.subtitle_tab,
                    self.translate_tab,
                    self.tts_tab,
                    self.overlay_subtitle_tab,
                ]
            )
            self._connect_tab_config_buttons()
            self._connect_editor_signals()

        def _connect_editor_signals(self) -> None:
            self.editor_tools_tab.log_requested.connect(self.log)
            self.editor_tools_tab.save_current_config_requested.connect(self.save_current_editor_tab_configuration)
            self.subtitle_tab.create_srt_requested.connect(self.create_srt_for_current_video)
            self.subtitle_tab.document_changed.connect(self.translate_tab.set_source_document)
            self.subtitle_tab.batch_subtitles_matched.connect(self._on_batch_subtitles_matched)
            self.subtitle_tab.document_changed.connect(self.tts_tab.set_source_document)
            self.subtitle_tab.document_changed.connect(lambda _document, _path: self._clear_generated_voice_assets())
            self.subtitle_tab.document_changed.connect(lambda _document, path: self.auto_workflow_tab.set_subtitle_path(path))
            self.subtitle_tab.document_changed.connect(lambda _document, path: self.overlay_subtitle_tab.set_subtitle_path(path))
            self.translate_tab.translate_requested.connect(
                lambda language, mode, length: self.translate_current_subtitle(language, mode, length, rewrite=False)
            )
            self.translate_tab.rewrite_requested.connect(
                lambda language, mode, length: self.translate_current_subtitle(language, mode, length, rewrite=True)
            )
            self.translate_tab.save_requested.connect(self.save_translation_result)
            self.tts_tab.preview_requested.connect(self.preview_tts_voice)
            self.tts_tab.line_audio_requested.connect(self.create_tts_line_audio)
            self.tts_tab.full_audio_requested.connect(self.create_tts_full_audio)
            self.tts_tab.mix_audio_requested.connect(self.mix_tts_audio)
            self.overlay_subtitle_tab.render_requested.connect(self.render_added_subtitle)
            self.import_tab.workflow_requested.connect(self.run_import_workflow_jobs)
            self.auto_workflow_tab.auto_workflow_requested.connect(self.run_auto_subtitle_workflow)
            self.auto_workflow_tab.selected_batch_requested.connect(self.run_selected_batch_auto_workflow)
            self.auto_workflow_tab.selected_batch_pause_requested.connect(self.pause_batch_auto_workflow)
            self.auto_workflow_tab.selected_batch_resume_requested.connect(self.resume_batch_auto_workflow)
            self.auto_workflow_tab.selected_batch_stop_requested.connect(self.stop_batch_auto_workflow)
            batch_auto_panel = getattr(self.auto_workflow_tab, "batch_auto_panel", None)
            if batch_auto_panel is not None:
                batch_auto_panel.start_requested.connect(self.run_batch_auto_workflow)
                batch_auto_panel.pause_requested.connect(self.pause_batch_auto_workflow)
                batch_auto_panel.resume_requested.connect(self.resume_batch_auto_workflow)
                batch_auto_panel.stop_requested.connect(self.stop_batch_auto_workflow)

        def log(self, message: str) -> None:
            self.logger.info(message)
            self.log_panel.append_log(message)
            self.log_panel.set_status(message)

        def _set_current_video(self, source: str) -> None:
            if self._syncing_video_selectors:
                return
            source = (source or "").strip()
            if not source and self.selected_video_paths:
                source = self.selected_video_paths[0]
            previous = self.current_video_path
            source_changed = not review._same_file_reference(source, previous)
            self.current_video_path = source
            if source_changed:
                self._clear_video_dependent_state()
            if source and source not in self.selected_video_paths:
                self.selected_video_paths.append(source)
            self._sync_video_selectors(source)
            self.subtitle_tab.set_current_video(source)
            self.subtitle_tab.set_batch_videos(self.selected_video_paths)
            self.tts_tab.set_current_video(source)
            self.auto_workflow_tab.set_current_video(source)
            self.overlay_subtitle_tab.set_current_video(source)
            if source and source_changed:
                self.log(f"Video đang chọn: {source}")
            elif not source and previous:
                self.log("Chưa chọn video")

        def _clear_video_dependent_state(self) -> None:
            self.subtitle_tab.clear_document(emit=True)
            self.translate_tab.clear_documents()
            self.tts_tab.clear_for_new_video()
            self.auto_workflow_tab.clear_video_assets()
            self.overlay_subtitle_tab.clear_video_assets()

        def _clear_generated_voice_assets(self) -> None:
            self.tts_tab.clear_audio_result()
            self.auto_workflow_tab.set_voice_path("")
            self.overlay_subtitle_tab.set_voice_path("")

        def _sidebar_row_for_tab(self, _tab: QWidget) -> int:
            return -1

        def _schedule_startup_local_service_bootstrap(self) -> None:
            return None

    return _EditorOnlyController()


__all__ = ["ReviewPhimEditorPage"]
