"""Logging configuration.

File: app/core/logging.py
Purpose: Configure application logging with a per-launch file handler, a console
    handler, optional structured JSON output, and a run-id correlation field
    propagated via contextvars. Each app launch writes a brand-new file named
    ``newsflow_<YYYY-MM-DD_HHMMSS>_pid<pid>.log`` under the configured log
    directory; every component (root + all submodules) writes into that one
    file so the user has a single timeline per launch instead of several
    parallel files.
Author: NewsFlow AI Team
Date: 2026-05-31
"""

from __future__ import annotations

import logging
import os
import re
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path

try:
    # python-json-logger >= 3.1 exposes the formatter from the ``json`` submodule.
    from pythonjsonlogger.json import JsonFormatter
except ImportError:  # pragma: no cover - fallback for python-json-logger < 3.1
    # Older releases (e.g. 2.x) expose it from ``jsonlogger`` instead.
    from pythonjsonlogger.jsonlogger import (  # type: ignore[attr-defined]
        JsonFormatter,
    )

# Correlation id for a single pipeline run, injected into every log record.
_run_id_var: ContextVar[str] = ContextVar("run_id", default="-")

_PLAIN_FORMAT = "%(asctime)s [%(levelname)s] %(name)s (run=%(run_id)s): %(message)s"
_JSON_FIELDS = "%(asctime)s %(levelname)s %(name)s %(run_id)s %(message)s"

_MAX_REDACTED_TEXT_LENGTH = 500

_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(authorization\s*[:=]\s*)(?:bearer\s+)?[^\s,;]+"
)
_BEARER_RE = re.compile(r"(?i)\b(bearer\s+)[^\s,;]+")
_SECRET_KV_RE = re.compile(
    r"(?i)\b(api[_-]?key|token|secret|password|cookie|sessionid)\b"
    r"\s*[:=]\s*([\"']?)[^\"'\s,;{}]+"
)
_OPENAI_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9][A-Za-z0-9_-]{6,}\b")

def redact_sensitive_text(value: object, *, max_length: int = _MAX_REDACTED_TEXT_LENGTH) -> str:
    """Return log-safe text with common credential shapes masked."""
    text = " ".join(str(value).split())
    text = _AUTH_HEADER_RE.sub(r"\1[redacted]", text)
    text = _BEARER_RE.sub(r"\1[redacted]", text)
    text = _SECRET_KV_RE.sub(r"\1=[redacted]", text)
    text = _OPENAI_KEY_RE.sub("[redacted]", text)
    if max_length > 0 and len(text) > max_length:
        return f"{text[: max_length - 3]}..."
    return text


def set_run_id(run_id: str) -> None:
    """Set the correlation id for the current execution context.

    Args:
        run_id: Identifier shared by all logs emitted during one pipeline run.
    """
    _run_id_var.set(run_id)


def get_run_id() -> str:
    """Return the current correlation id (``-`` if unset)."""
    return _run_id_var.get()


class _RunIdFilter(logging.Filter):
    """Inject the current run id into every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Attach ``run_id`` to the record and always allow it through."""
        record.run_id = get_run_id()
        return True


# Loggers we want to make sure flow into the launch file. Most code paths use
# ``logging.getLogger(__name__)`` and propagate to the root, so adding a single
# handler on root is enough — but we still strip any leftover per-component
# handlers from previous configurations so a re-init doesn't double-write into
# old log files.
_LEGACY_DEDICATED_LOGGERS = (
    "app.services.auto_publish",
    "app_newsflow_legacy.ui.pages.auto_video_publisher",
    "app.ui._auto_publish_backend",
)


def _strip_legacy_handlers() -> None:
    """Remove any previously-attached per-component handlers.

    Earlier versions wrote Auto Publish lines into a separate ``auto_publish.log``
    via a handler tagged ``_auto_publish_handler``. The new behaviour is "one
    file per launch, everything in it" so any old handler still hanging on a
    submodule logger would keep writing to the old file. We clear them here so
    only the root file/console handlers receive records.
    """
    for name in _LEGACY_DEDICATED_LOGGERS:
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            if getattr(handler, "_auto_publish_handler", False):
                logger.removeHandler(handler)
                try:
                    handler.close()
                except Exception:
                    pass


def _build_launch_log_path(directory: Path) -> Path:
    """Return ``<directory>/newsflow_<timestamp>_pid<pid>.log`` for this launch.

    Using a timestamp + pid keeps filenames unique even when two instances are
    started within the same second, and makes it trivial to find "the log of the
    last run" by sorting the directory by mtime.
    """
    timestamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    return directory / f"newsflow_{timestamp}_pid{os.getpid()}.log"


_NOISY_LOGGERS = (
    # Qt/Pyside has nothing useful at DEBUG and floods the file with paint /
    # event-loop chatter; keep it at INFO even when the app is in DEBUG.
    "PySide6",
    "qt",
    # SQLAlchemy at DEBUG dumps every query *and* result row.
    "sqlalchemy",
    "sqlalchemy.engine",
    "sqlalchemy.pool",
    # urllib3 / requests are too verbose at DEBUG (one line per byte sometimes).
    "urllib3",
    "requests",
    "httpcore",
    "httpx",
    # PIL spams "STREAM: ... skipped" for every image decode.
    "PIL",
    # MoviePy / matplotlib chatter on render path.
    "matplotlib",
    "moviepy",
)


def configure_logging(
    log_dir: Path | str,
    *,
    level: str = "DEBUG",
    json_output: bool = False,
    log_file: str | None = None,
) -> logging.Logger:
    """Configure the root logger with a per-launch file handler + console.

    Calling this more than once replaces previously installed handlers so tests
    and re-initialization remain deterministic. Every component logs through
    propagation into the same file — no per-tab or per-module split. Default
    level is ``DEBUG`` so the launch file captures everything app code emits;
    a curated list of noisy third-party loggers (Qt / SQLAlchemy / urllib3 /
    PIL / MoviePy) is pinned to ``INFO`` so the file stays readable.

    Args:
        log_dir: Directory where the launch log file is written. Created if absent.
        level: Logging level name (e.g. ``"INFO"``, ``"DEBUG"``).
        json_output: If True, emit structured JSON log lines.
        log_file: Optional explicit file name. When omitted (the default), a
            new file is generated for each launch using
            ``newsflow_<YYYY-MM-DD_HHMMSS>_pid<pid>.log`` so each app start
            produces its own file.

    Returns:
        The configured root logger.
    """
    directory = Path(log_dir)
    directory.mkdir(parents=True, exist_ok=True)

    if log_file:
        log_path = directory / log_file
    else:
        log_path = _build_launch_log_path(directory)

    numeric_level = logging.getLevelNamesMapping().get(level.upper(), logging.INFO)

    formatter: logging.Formatter
    formatter = JsonFormatter(_JSON_FIELDS) if json_output else logging.Formatter(_PLAIN_FORMAT)

    run_id_filter = _RunIdFilter()

    # Plain FileHandler (not Rotating) so the per-launch file is written start-
    # to-finish and never gets split mid-session. If a single launch grows huge,
    # the next launch starts a fresh file anyway.
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    file_handler.addFilter(run_id_filter)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.addFilter(run_id_filter)

    root = logging.getLogger()
    root.setLevel(numeric_level)

    # Remove any previously installed handlers so re-init doesn't double-write
    # into the old launch file or duplicate console output.
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    root.addHandler(file_handler)
    root.addHandler(console_handler)

    # Strip the legacy per-component "auto_publish.log" handler so all Auto
    # Publish lines land in this launch's single file via root propagation.
    _strip_legacy_handlers()

    # Pin known-noisy third-party loggers to INFO even when the root is DEBUG.
    # Without this clamp the launch file fills with Qt paint events, SQLAlchemy
    # queries, urllib3 byte streams, etc., and the useful app lines are buried.
    noisy_floor = max(numeric_level, logging.INFO)
    for noisy in _NOISY_LOGGERS:
        logging.getLogger(noisy).setLevel(noisy_floor)

    root.info("Logging initialised — writing to %s", log_path)
    return root


def get_logger(name: str) -> logging.Logger:
    """Return a named logger.

    Args:
        name: Logger name, conventionally the module ``__name__``.

    Returns:
        A standard library logger.
    """
    return logging.getLogger(name)
