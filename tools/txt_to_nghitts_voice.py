from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PySide6.QtCore import QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from modules.nghitts_adapter import NghiTtsAdapter, NghiTtsError
from tools.txt_to_nghitts_voice_core import synthesize_txt_to_wav


class DropLineEdit(QLineEdit):
    fileDropped = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptDrops(True)
        self.setPlaceholderText("Keo file TXT vao day hoac bam Choose TXT")

    def dragEnterEvent(self, event: Any) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: Any) -> None:
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if path.lower().endswith(".txt"):
                self.setText(path)
                self.fileDropped.emit(path)
                return


class SynthesisWorker(QThread):
    progress = Signal(int, int, str)
    log = Signal(str)
    finishedOk = Signal(str)
    failed = Signal(str)

    def __init__(self, txt_path: Path, model: str, speed: float, output_dir: Path) -> None:
        super().__init__()
        self.txt_path = txt_path
        self.model = model
        self.speed = speed
        self.output_dir = output_dir

    def run(self) -> None:
        try:
            adapter = NghiTtsAdapter(enabled=True, python_executable=sys.executable, on_log=self.log.emit)
            result = synthesize_txt_to_wav(
                self.txt_path,
                adapter=adapter,
                model=self.model,
                speed=self.speed,
                output_dir=self.output_dir,
                progress=self.progress.emit,
            )
            self.finishedOk.emit(str(result.output_path))
        except (NghiTtsError, OSError, UnicodeError, ValueError) as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(f"Unexpected error: {exc}")


class TxtToNghiTtsWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("TXT to NGHI-TTS Voice")
        self.resize(780, 540)
        self.worker: SynthesisWorker | None = None
        self.models: list[dict[str, Any]] = []
        self.last_output: Path | None = None
        self.adapter = NghiTtsAdapter(enabled=True, python_executable=sys.executable, on_log=self._append_log)
        self._build_ui()
        self._load_models()

    def _build_ui(self) -> None:
        root = QWidget()
        layout = QVBoxLayout(root)

        self.file_edit = DropLineEdit()
        self.file_edit.fileDropped.connect(lambda path: self._append_log(f"Selected TXT: {path}"))
        choose_file = QPushButton("Choose TXT")
        choose_file.clicked.connect(self._choose_file)
        row_file = QHBoxLayout()
        row_file.addWidget(QLabel("TXT file"))
        row_file.addWidget(self.file_edit, 1)
        row_file.addWidget(choose_file)
        layout.addLayout(row_file)

        self.voice_combo = QComboBox()
        reload_button = QPushButton("Reload voices")
        reload_button.clicked.connect(self._load_models)
        row_voice = QHBoxLayout()
        row_voice.addWidget(QLabel("Voice"))
        row_voice.addWidget(self.voice_combo, 1)
        row_voice.addWidget(reload_button)
        layout.addLayout(row_voice)

        self.speed_spin = QSpinBox()
        self.speed_spin.setRange(50, 200)
        self.speed_spin.setSingleStep(5)
        self.speed_spin.setValue(100)
        self.speed_spin.setSuffix("%")
        self.output_edit = QLineEdit(str(PROJECT_ROOT / "output" / "tts_txt"))
        choose_output = QPushButton("Output folder")
        choose_output.clicked.connect(self._choose_output_dir)
        row_options = QHBoxLayout()
        row_options.addWidget(QLabel("Speed"))
        row_options.addWidget(self.speed_spin)
        row_options.addWidget(QLabel("Output"))
        row_options.addWidget(self.output_edit, 1)
        row_options.addWidget(choose_output)
        layout.addLayout(row_options)

        self.generate_button = QPushButton("Tao voice")
        self.generate_button.clicked.connect(self._start_generation)
        self.open_button = QPushButton("Open folder")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self._open_output_folder)
        row_actions = QHBoxLayout()
        row_actions.addWidget(self.generate_button)
        row_actions.addWidget(self.open_button)
        layout.addLayout(row_actions)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        layout.addWidget(self.progress)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        layout.addWidget(self.log_view, 1)
        self.setCentralWidget(root)

    def _load_models(self) -> None:
        self.voice_combo.clear()
        try:
            self.models = self.adapter.list_models()
        except Exception as exc:
            self.models = []
            self._append_log(f"Cannot load NGHI-TTS voices: {exc}")
            return

        for item in self.models:
            self.voice_combo.addItem(self._voice_label(item), item.get("id") or item.get("name"))
        if self.models:
            self._append_log(f"Loaded {len(self.models)} NGHI-TTS voices.")
        else:
            self._append_log("No NGHI-TTS voices found. Check third_party/nghitts/public/tts-model/vi.")

    def _voice_label(self, item: dict[str, Any]) -> str:
        name = str(item.get("name") or item.get("id") or "voice")
        language = str(item.get("language") or "")
        gender = str(item.get("gender") or "")
        recommended = " recommended" if item.get("recommended") else ""
        details = ", ".join(part for part in (language, gender) if part)
        return f"{name}{recommended}" + (f" ({details})" if details else "")

    def _choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose TXT file", str(PROJECT_ROOT), "Text files (*.txt)")
        if path:
            self.file_edit.setText(path)
            self._append_log(f"Selected TXT: {path}")

    def _choose_output_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Choose output folder", self.output_edit.text())
        if path:
            self.output_edit.setText(path)

    def _start_generation(self) -> None:
        txt_path = Path(self.file_edit.text().strip())
        output_dir = Path(self.output_edit.text().strip())
        model = str(self.voice_combo.currentData() or "")

        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "Running", "Voice generation is already running.")
            return
        if not txt_path.exists() or txt_path.suffix.lower() != ".txt":
            QMessageBox.warning(self, "Missing TXT", "Choose a valid .txt file first.")
            return
        if not model:
            QMessageBox.warning(self, "Missing voice", "No NGHI-TTS voice is selected.")
            return

        self.generate_button.setEnabled(False)
        self.open_button.setEnabled(False)
        self.progress.setValue(0)
        self._append_log("Starting voice generation...")

        self.worker = SynthesisWorker(txt_path, model, self.speed_spin.value() / 100.0, output_dir)
        self.worker.progress.connect(self._on_progress)
        self.worker.log.connect(self._append_log)
        self.worker.finishedOk.connect(self._on_finished)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def _on_progress(self, current: int, total: int, message: str) -> None:
        percent = int((current / max(total, 1)) * 100)
        self.progress.setValue(min(percent, 100))
        self._append_log(message)

    def _on_finished(self, output_path: str) -> None:
        self.last_output = Path(output_path)
        self.progress.setValue(100)
        self.generate_button.setEnabled(True)
        self.open_button.setEnabled(True)
        self._append_log(f"Done: {output_path}")
        QMessageBox.information(self, "Done", f"Created audio:\n{output_path}")

    def _on_failed(self, message: str) -> None:
        self.generate_button.setEnabled(True)
        self.progress.setValue(0)
        self._append_log(f"Error: {message}")
        QMessageBox.critical(self, "Error", message)

    def _open_output_folder(self) -> None:
        folder = self.last_output.parent if self.last_output else Path(self.output_edit.text())
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _append_log(self, message: str) -> None:
        self.log_view.appendPlainText(str(message))


def main() -> int:
    os.environ.setdefault("PYTHONUTF8", "1")
    app = QApplication(sys.argv)
    window = TxtToNghiTtsWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
