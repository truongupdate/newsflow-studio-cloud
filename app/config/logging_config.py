from __future__ import annotations

import logging
from datetime import datetime
from logging import Formatter, Handler, Logger, StreamHandler, getLogger

from app.config.paths import LOGS_DIR, ensure_runtime_dirs

LOG_FORMAT = "%(asctime)s | %(levelname)s | %(name)s | %(message)s"


class UiLogHandler(Handler):
    """Logging handler that forwards formatted lines to the UI."""

    def __init__(self, callback):
        super().__init__()
        self.callback = callback
        self.setFormatter(Formatter(LOG_FORMAT))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.callback(self.format(record))
        except Exception:
            self.handleError(record)


def setup_logging(ui_callback=None) -> Logger:
    ensure_runtime_dirs()
    log_path = LOGS_DIR / f"reviewphim_{datetime.now():%Y-%m-%d}.log"
    root = getLogger()
    root.setLevel(logging.INFO)

    formatter = Formatter(LOG_FORMAT)
    if not any(getattr(handler, "_reviewphim_file", False) for handler in root.handlers):
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setFormatter(formatter)
        file_handler._reviewphim_file = True  # type: ignore[attr-defined]
        root.addHandler(file_handler)

    if not any(
        isinstance(handler, StreamHandler) and getattr(handler, "_reviewphim_console", False)
        for handler in root.handlers
    ):
        console = StreamHandler()
        console.setFormatter(formatter)
        console._reviewphim_console = True  # type: ignore[attr-defined]
        root.addHandler(console)

    if ui_callback and not any(isinstance(handler, UiLogHandler) for handler in root.handlers):
        root.addHandler(UiLogHandler(ui_callback))

    return logging.getLogger("reviewphim")
