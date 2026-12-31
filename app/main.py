"""NewsFlow/project14 primary entrypoint.

The ReviewPhim editor code is integrated as a page inside the NewsFlow shell;
this entrypoint intentionally keeps the original project14 desktop app as the
main application.
"""

from __future__ import annotations

from app_newsflow_legacy.main import build_main_window, main

__all__ = ["build_main_window", "main"]


if __name__ == "__main__":  # pragma: no cover - process entry point
    raise SystemExit(main())