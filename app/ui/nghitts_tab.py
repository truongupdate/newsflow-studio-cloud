from __future__ import annotations

import re
import time
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QTabWidget,
)

from app.core.config import AppConfig
from app.ui.base_tab import BaseTab
from modules.nghitts_adapter import NghiTtsAdapter

try:
    from PySide6.QtWebEngineWidgets import QWebEngineView
except Exception:  # pragma: no cover - optional dependency
    QWebEngineView = None  # type: ignore[assignment]


class NghiTtsTab(BaseTab):
    def __init__(self, config: AppConfig):
        super().__init__(
            "NGHI-TTS / Giọng đọc offline",
            "Tạo WAV offline từ text hoặc SRT, dùng model Piper `.onnx` + `.onnx.json`, và mở web app NGHI-TTS local ngay trong tool.",
        )
        self.config = config
        self._build_controls()
        self._build_webview()
        self._build_output()
        self.reload_models()
        self._update_webview_visibility()
        self._update_model_warning()
        self.update_config_summary()

    def _build_controls(self) -> None:
        _frame, layout = self.panel("Điều khiển NGHI-TTS")
        form = QFormLayout()
        self.enabled = QCheckBox("Bật NGHI-TTS offline")
        self.enabled.setChecked(self.config.nghitts_enabled)
        self.mode = QComboBox()
        self.mode.addItems(["local", "service", "webview"])
        self.mode.setCurrentText(self.config.nghitts_mode)
        self.base_url = QLineEdit(self.config.nghitts_url)
        self.model_dir = QLineEdit(self.config.nghitts_model_dir)
        self.fallback_edge = QCheckBox("Fallback Edge-TTS nếu lỗi")
        self.fallback_edge.setChecked(self.config.nghitts_fallback_edge_tts)
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setMinimumWidth(260)
        self.preview_scope = QComboBox()
        self.preview_scope.addItem("Giọng đang chọn", "current")
        self.preview_scope.addItem("2 giọng Việt gợi ý", "recommended")
        self.preview_scope.addItem("Tất cả model đang tải", "all")
        self.preview_limit = QComboBox()
        for value in (4, 8, 12, 20):
            self.preview_limit.addItem(str(value), value)
        self.preview_limit.setCurrentIndex(self.preview_limit.findData(8))
        self.sample_text = QPlainTextEdit()
        self.sample_text.setPlaceholderText(
            "Nhập text tự do để thử giọng. Nếu muốn test nhiều câu, hãy ngăn các đoạn bằng một dòng trống."
        )
        self.sample_text.setPlainText("Xin chào, đây là bản thử giọng NGHI-TTS.")
        self.sample_text.setMinimumHeight(120)

        form.addRow("Bật module", self.enabled)
        form.addRow("Mode", self.mode)
        form.addRow("NGHI-TTS URL", self.base_url)
        form.addRow("Thư mục model", self.model_dir)
        form.addRow("Fallback", self.fallback_edge)
        form.addRow("Model", self.model)
        form.addRow("Batch giọng", self.preview_scope)
        form.addRow("Giới hạn job", self.preview_limit)
        layout.addLayout(form)

        self.model_warning = QLabel("")
        self.model_warning.setWordWrap(True)
        layout.addWidget(self.model_warning)
        self.preview_hint = QLabel("Mỗi đoạn text cách nhau một dòng trống. Batch sẽ tạo từng WAV để so sánh giọng.")
        self.preview_hint.setWordWrap(True)
        layout.addWidget(self.preview_hint)
        layout.addWidget(self.sample_text)

        row, buttons = self.button_row(
            [
                ("save", "Luu cau hinh"),
                ("check", "Kiem tra NGHI-TTS"),
                ("start", "Khoi dong NGHI-TTS"),
                ("models", "Tai danh sach model"),
                ("preview", "Tao thu giong"),
                ("preview_batch", "Test nhieu giong"),
            ]
        )
        buttons["save"].clicked.connect(self.save_settings)
        buttons["check"].clicked.connect(self.check_connection)
        buttons["start"].clicked.connect(self.start_server)
        buttons["models"].clicked.connect(self.reload_models)
        buttons["preview"].clicked.connect(self.preview_voice)
        buttons["preview_batch"].clicked.connect(self.preview_voice_batch)
        layout.addLayout(row)

        self.mode.currentTextChanged.connect(self._update_webview_visibility)
        self.mode.currentTextChanged.connect(lambda *_args: self.update_config_summary())
        self.enabled.toggled.connect(lambda *_args: self.update_config_summary())
        self.fallback_edge.toggled.connect(lambda *_args: self.update_config_summary())
        self.model.currentTextChanged.connect(self._update_model_warning)
        self.preview_scope.currentTextChanged.connect(lambda *_args: self.update_config_summary())

    def _build_webview(self) -> None:
        _frame, layout = self.panel("WebView NGHI-TTS / ASR")
        self.web_tabs = QTabWidget()
        self.web_tabs.setDocumentMode(True)
        self.web_tabs.setMovable(False)
        self.web_tabs.setTabPosition(QTabWidget.TabPosition.North)
        self.web_tabs.setMinimumHeight(420)
        layout.addWidget(self.web_tabs)

        if QWebEngineView is None:
            label = QLabel("Máy này chưa có Qt WebEngine, nên không nhúng được WebView NGHI-TTS.")
            label.setWordWrap(True)
            layout.addWidget(label)
            self.tts_webview = None
            self.asr_webview = None
            return

        self.tts_webview = QWebEngineView()
        self.asr_webview = QWebEngineView()
        self.web_tabs.addTab(self.tts_webview, "TTS")
        self.web_tabs.addTab(self.asr_webview, "ASR / SRT")

    def _build_output(self) -> None:
        _frame, layout = self.panel("Kết quả / log")
        self.output_label = QLabel("Chưa tạo WAV thử.")
        self.output_label.setWordWrap(True)
        self.output_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.output_label)
        self.log_output = QPlainTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setPlaceholderText("Log NGHI-TTS sẽ hiện ở đây.")
        layout.addWidget(self.log_output)

    def save_settings(self) -> None:
        self._sync_to_config()
        self.config.save()
        self._log("Đã lưu cấu hình NGHI-TTS.")
        self.update_config_summary()

    def check_connection(self) -> None:
        self._sync_to_config()
        try:
            self._log("Đang kiểm tra NGHI-TTS...")
            status = self._adapter().check_connection()
            self._log(
                f"Đã kiểm tra NGHI-TTS: ok={status.get('ok')} mode={status.get('mode')} url={status.get('base_url')}"
            )
        except Exception as exc:
            self._log(f"Lỗi kiểm tra NGHI-TTS: {exc}")

    def start_server(self) -> None:
        self._sync_to_config()
        try:
            self._log("Đang khởi động NGHI-TTS...")
            result = self._adapter().start_server()
            self._log(f"{result.get('message')} | {result.get('base_url')}")
            self._reload_webviews()
        except Exception as exc:
            self._log(f"Lỗi khởi động NGHI-TTS: {exc}")

    def reload_models(self) -> None:
        self._sync_to_config()
        adapter = self._adapter()
        models = adapter.list_models()
        current = self.model.currentText().strip()
        self.model.blockSignals(True)
        self.model.clear()
        for item in models:
            label = str(item.get("name") or "")
            language = str(item.get("language") or "")
            country = str(item.get("country") or "")
            if country or language:
                label = f"{label} ({country or language})"
            if item.get("celebrity"):
                label = f"{label} [celebrity]"
            self.model.addItem(label, str(item.get("id") or item.get("name") or ""))
        if not models:
            self.model.addItem(adapter.get_default_model(), adapter.get_default_model())
        self.model.blockSignals(False)
        if current:
            index = self.model.findData(current)
            if index >= 0:
                self.model.setCurrentIndex(index)
            else:
                self.model.setEditText(current)
        elif self.model.count():
            self.model.setCurrentIndex(0)
        self._log(
            f"Đã tải {len(models)} model NGHI-TTS từ {self.model_dir.text().strip() or self.config.nghitts_model_dir}."
        )
        self._update_model_warning()
        self.update_config_summary()

    def preview_voice(self) -> None:
        self._sync_to_config()
        adapter = self._adapter()
        try:
            blocks = self._preview_text_blocks()
            if not blocks:
                raise RuntimeError("Chưa có text để tạo thử giọng.")
            model = self._selected_model() or adapter.get_default_model()
            output_dir = self._preview_output_dir()
            output_dir.mkdir(parents=True, exist_ok=True)
            output_path = output_dir / "preview.wav"
            self._log("Đang chuẩn hóa văn bản...")
            adapter.synthesize_text(blocks[0], model, 1.0, output_path)
            self.output_label.setText(f"WAV thử: {output_path}\nKích thước: {output_path.stat().st_size} bytes")
            self._log(f"Hoàn tất WAV thử: {output_path}")
        except Exception as exc:
            self._log(f"Lỗi tạo thử giọng: {exc}")

    def preview_voice_batch(self) -> None:
        self._sync_to_config()
        adapter = self._adapter()
        try:
            texts = self._preview_text_blocks()
            if not texts:
                raise RuntimeError("Chưa có text để test nhiều giọng.")
            models = self._preview_models(adapter)
            if not models:
                raise RuntimeError("Chưa có model hợp lệ để test.")
            max_jobs = int(self.preview_limit.currentData() or 8)
            jobs: list[tuple[str, str, int, int]] = []
            for text_index, text in enumerate(texts, start=1):
                for model_index, model in enumerate(models, start=1):
                    jobs.append((model, text, text_index, model_index))
            if len(jobs) > max_jobs:
                self._log(
                    f"Batch preview: giới hạn {max_jobs} job đầu tiên trên tổng {len(jobs)} job để tránh treo UI."
                )
                jobs = jobs[:max_jobs]
            output_dir = self._preview_output_dir() / f"batch_{time.strftime('%Y%m%d_%H%M%S')}"
            output_dir.mkdir(parents=True, exist_ok=True)
            results: list[Path] = []
            for ordinal, (model, text, text_index, model_index) in enumerate(jobs, start=1):
                model_slug = self._preview_slug(model)
                output_path = output_dir / f"t{text_index:02d}_v{model_index:02d}_{model_slug}.wav"
                self._log(f"[{ordinal}/{len(jobs)}] Tạo thử {model} | đoạn {text_index}")
                adapter.synthesize_text(text, model, 1.0, output_path)
                results.append(output_path)
            summary = [f"Đã tạo {len(results)} file WAV thử tại: {output_dir}"]
            for path in results[:4]:
                summary.append(str(path))
            if len(results) > 4:
                summary.append(f"... và {len(results) - 4} file khác")
            self.output_label.setText("\n".join(summary))
            self._log(f"Hoàn tất test nhiều giọng: {output_dir}")
        except Exception as exc:
            self._log(f"Lỗi test nhiều giọng: {exc}")

    def update_config_summary(self) -> None:
        self.set_config_summary(
            [
                "on" if self.enabled.isChecked() else "off",
                self.mode.currentText(),
                self._selected_model() or "chưa chọn model",
                f"batch {self.preview_scope.currentData() or 'current'}",
                "fallback edge" if self.fallback_edge.isChecked() else "không fallback edge",
                self.base_url.text().strip() or self.config.nghitts_url,
            ]
        )

    def _selected_model(self) -> str:
        data = self.model.currentData()
        if isinstance(data, str) and data.strip():
            return data.strip()
        text = self.model.currentText().replace("[celebrity]", "").strip()
        return text

    def _preview_text_blocks(self) -> list[str]:
        raw = self.sample_text.toPlainText().strip()
        if not raw:
            return []
        blocks = [block.strip() for block in re.split(r"\n\s*\n", raw) if block.strip()]
        return blocks or [raw]

    def _preview_models(self, adapter: NghiTtsAdapter) -> list[str]:
        scope = str(self.preview_scope.currentData() or "current")
        selected = self._selected_model() or adapter.get_default_model()
        if scope == "current":
            return [selected]
        models = adapter.list_models()
        if scope == "recommended":
            recommended = [
                str(item.get("id") or item.get("name") or "").strip()
                for item in models
                if item.get("language_family") == "vi" and item.get("recommended")
            ]
            fallback = [
                str(item.get("id") or item.get("name") or "").strip()
                for item in models
                if item.get("language_family") == "vi" and not item.get("celebrity")
            ]
            return self._unique_nonempty((recommended or fallback)[:2])
        return self._unique_nonempty(str(item.get("id") or item.get("name") or "").strip() for item in models)

    def _preview_output_dir(self) -> Path:
        return Path(self.config.temp_dir or ".") / "nghitts_preview"

    def _preview_slug(self, model: str) -> str:
        value = re.sub(r"[^A-Za-z0-9._-]+", "_", str(model or "").replace("/", "_")).strip("._")
        return value or "voice"

    def _unique_nonempty(self, values) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for raw in values:
            value = str(raw or "").strip()
            if not value or value in seen:
                continue
            seen.add(value)
            result.append(value)
        return result

    def _sync_to_config(self) -> None:
        self.config.nghitts_enabled = self.enabled.isChecked()
        self.config.nghitts_mode = self.mode.currentText() or "local"
        self.config.nghitts_url = self.base_url.text().strip() or "http://localhost:5173"
        self.config.nghitts_model_dir = self.model_dir.text().strip() or "third_party/nghitts/public/tts-model/vi"
        self.config.nghitts_fallback_edge_tts = self.fallback_edge.isChecked()

    def _adapter(self) -> NghiTtsAdapter:
        return NghiTtsAdapter(
            enabled=self.enabled.isChecked(),
            mode=self.mode.currentText() or "local",
            base_url=self.base_url.text().strip() or self.config.nghitts_url,
            model_dir=self.model_dir.text().strip() or self.config.nghitts_model_dir,
            fallback_edge_tts=self.fallback_edge.isChecked(),
            ffmpeg_path=self.config.ffmpeg_path,
            ffprobe_path=self.config.ffprobe_path,
            piper_path=self.config.piper_path,
            on_log=self._log,
        )

    def _update_model_warning(self) -> None:
        selected = self._selected_model()
        adapter = self._adapter()
        runtime = adapter.runtime_status()
        if not runtime.get("models_ok"):
            self.model_warning.setText(adapter.runtime_hint())
        elif selected and adapter.is_celebrity_model(selected):
            self.model_warning.setText(
                "Cảnh báo: model này có dấu hiệu là giọng celebrity. Chỉ dùng khi bạn có quyền sử dụng giọng nói đó."
            )
        elif not runtime.get("runtime_ok"):
            self.model_warning.setText(adapter.runtime_hint())
        else:
            self.model_warning.setText(
                "Khuyến nghị dùng model generic như calmwoman3688 hoặc deepman3909 cho tác vụ thương mại."
            )

    def _update_webview_visibility(self) -> None:
        visible = self.mode.currentText() == "webview"
        self.web_tabs.setVisible(visible)
        if visible:
            self._reload_webviews()

    def _reload_webviews(self) -> None:
        if QWebEngineView is None or self.tts_webview is None or self.asr_webview is None:
            return
        base = self.base_url.text().strip() or self.config.nghitts_url
        self.tts_webview.setUrl(QUrl(base))
        self.asr_webview.setUrl(QUrl(f"{base.rstrip('/')}/asr"))

    def _log(self, message: str) -> None:
        self.log_output.appendPlainText(message)
        self.log_requested.emit(message)
