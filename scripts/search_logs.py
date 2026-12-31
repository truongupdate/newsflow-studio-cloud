"""Log search utility.

File: scripts/search_logs.py
Purpose: Search and filter application log files quickly from the terminal.
    Supports filtering by keyword, log level, module name, time range, and
    run-id. Outputs colored results for readability.

Usage:
    python scripts/search_logs.py "error"
    python scripts/search_logs.py --level ERROR
    python scripts/search_logs.py --level ERROR --module render_service
    python scripts/search_logs.py --after "2026-06-08 20:00" --before "2026-06-08 21:00"
    python scripts/search_logs.py "pipeline" --level WARNING --last 50
    python scripts/search_logs.py --run-id abc123
    python scripts/search_logs.py --tail 20

Author: NewsFlow AI Team
Date: 2026-06-08
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime
from pathlib import Path

# Default log directory (matches configure_logging default).
_DEFAULT_LOG_DIR = Path.home() / ".newsflow_ai" / "logs"
_LOG_FILE = "newsflow.log"

# ANSI color codes for terminal output.
_COLORS = {
    "CRITICAL": "\033[1;35m",  # bold magenta
    "ERROR": "\033[1;31m",     # bold red
    "WARNING": "\033[33m",     # yellow
    "INFO": "\033[36m",        # cyan
    "DEBUG": "\033[90m",       # gray
    "RESET": "\033[0m",
    "MATCH": "\033[1;32m",     # bold green (keyword highlight)
    "TIME": "\033[37m",        # white
}

# Regex to parse a standard log line:
# 2026-06-08 20:01:07,334 [INFO] app_newsflow_legacy.services.render_service (run=-): message
_LOG_LINE_RE = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}[,.]?\d*)\s+"
    r"\[(?P<level>\w+)\]\s+"
    r"(?P<module>\S+)\s+"
    r"(?:\(run=(?P<run_id>[^)]*)\))?:?\s*"
    r"(?P<message>.*)"
)

# Also handle the httpx/primp format: "timestamp | LEVEL | module | message"
_ALT_LINE_RE = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}[,.]?\d*)\s*\|\s*"
    r"(?P<level>\w+)\s*\|\s*"
    r"(?P<module>\S+)\s*\|\s*"
    r"(?P<message>.*)"
)


def _parse_line(line: str) -> dict[str, str] | None:
    """Parse a log line into components. Returns None if unparseable."""
    m = _LOG_LINE_RE.match(line)
    if m:
        return m.groupdict()
    m = _ALT_LINE_RE.match(line)
    if m:
        d = m.groupdict()
        d.setdefault("run_id", "-")
        return d
    return None


def _parse_timestamp(ts: str) -> datetime | None:
    """Best-effort parse of a log timestamp."""
    for fmt in (
        "%Y-%m-%d %H:%M:%S,%f",
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
    ):
        try:
            return datetime.strptime(ts, fmt)
        except ValueError:
            continue
    return None


def _colorize(level: str) -> str:
    return _COLORS.get(level.upper(), "")


def _highlight_keyword(text: str, keyword: str) -> str:
    """Highlight keyword in text with green bold."""
    if not keyword:
        return text
    pattern = re.compile(re.escape(keyword), re.IGNORECASE)
    return pattern.sub(f"{_COLORS['MATCH']}\\g<0>{_COLORS['RESET']}", text)


def _collect_log_files(log_dir: Path) -> list[Path]:
    """Collect main log + rotated backups, ordered oldest first."""
    main = log_dir / _LOG_FILE
    files: list[Path] = []
    # Rotated files: newsflow.log.1, newsflow.log.2, ...
    for i in range(5, 0, -1):
        candidate = log_dir / f"{_LOG_FILE}.{i}"
        if candidate.exists():
            files.append(candidate)
    if main.exists():
        files.append(main)
    return files


def search_logs(
    *,
    keyword: str | None = None,
    level: str | None = None,
    module: str | None = None,
    after: datetime | None = None,
    before: datetime | None = None,
    run_id: str | None = None,
    last_n: int | None = None,
    tail: int | None = None,
    log_dir: Path | None = None,
    no_color: bool = False,
) -> list[str]:
    """Search log files and return matching lines.

    Args:
        keyword: Text to search for (case-insensitive).
        level: Filter by log level (e.g. ERROR, WARNING).
        module: Filter by module name (substring match).
        after: Only show entries after this timestamp.
        before: Only show entries before this timestamp.
        run_id: Filter by pipeline run-id.
        last_n: Only show the last N matching results.
        tail: Show the last N lines regardless of filters.
        log_dir: Log directory (defaults to ~/.newsflow_ai/logs).
        no_color: Disable ANSI color output.

    Returns:
        List of formatted matching lines.
    """
    directory = log_dir or _DEFAULT_LOG_DIR
    files = _collect_log_files(directory)

    if not files:
        return [f"No log files found in {directory}"]

    # Tail mode: just show last N lines from the newest log file.
    if tail:
        lines = files[-1].read_text(encoding="utf-8", errors="replace").splitlines()
        return lines[-tail:]

    results: list[str] = []

    for log_file in files:
        for line in log_file.read_text(encoding="utf-8", errors="replace").splitlines():
            parsed = _parse_line(line)

            if parsed is None:
                # Continuation line (traceback etc.) — include if previous matched.
                if results and keyword and keyword.lower() in line.lower():
                    if no_color:
                        results.append(f"  {line}")
                    else:
                        results.append(f"  {_highlight_keyword(line, keyword)}")
                elif results and not keyword:
                    # Include traceback continuation with previous error.
                    if line.startswith(("  ", "Traceback", "    ")):
                        results.append(f"  {line}")
                continue

            # Level filter
            if level and parsed["level"].upper() != level.upper():
                continue

            # Module filter
            if module and module.lower() not in parsed["module"].lower():
                continue

            # Run-id filter
            if run_id and parsed.get("run_id", "-") != run_id:
                continue

            # Time filter
            if after or before:
                ts = _parse_timestamp(parsed["timestamp"])
                if ts:
                    if after and ts < after:
                        continue
                    if before and ts > before:
                        continue

            # Keyword filter
            if keyword and keyword.lower() not in line.lower():
                continue

            # Format the output
            if no_color:
                results.append(line)
            else:
                lvl = parsed["level"].upper()
                color = _colorize(lvl)
                formatted = (
                    f"{_COLORS['TIME']}{parsed['timestamp']}{_COLORS['RESET']} "
                    f"{color}[{lvl}]{_COLORS['RESET']} "
                    f"{parsed['module']}: "
                    f"{_highlight_keyword(parsed['message'], keyword or '')}"
                )
                results.append(formatted)

    if last_n and len(results) > last_n:
        results = results[-last_n:]

    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Search NewsFlow AI log files",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python scripts/search_logs.py "render"           # Search for "render" keyword
  python scripts/search_logs.py --level ERROR      # Show all errors
  python scripts/search_logs.py --level ERROR --module render_service
  python scripts/search_logs.py --after "2026-06-08 20:00"
  python scripts/search_logs.py "pipeline" --last 20
  python scripts/search_logs.py --tail 50          # Last 50 lines
  python scripts/search_logs.py --run-id abc123    # Filter by run-id
  python scripts/search_logs.py --stats            # Show log level statistics
""",
    )
    parser.add_argument("keyword", nargs="?", default=None, help="Text to search for")
    parser.add_argument("--level", "-l", help="Filter by level (ERROR, WARNING, INFO, DEBUG)")
    parser.add_argument("--module", "-m", help="Filter by module name (substring)")
    parser.add_argument("--after", "-a", help="Show entries after (YYYY-MM-DD HH:MM)")
    parser.add_argument("--before", "-b", help="Show entries before (YYYY-MM-DD HH:MM)")
    parser.add_argument("--run-id", "-r", help="Filter by pipeline run-id")
    parser.add_argument("--last", "-n", type=int, help="Show only last N matches")
    parser.add_argument("--tail", "-t", type=int, help="Show last N lines (no filtering)")
    parser.add_argument("--log-dir", "-d", type=Path, help="Log directory path")
    parser.add_argument("--no-color", action="store_true", help="Disable colored output")
    parser.add_argument("--stats", "-s", action="store_true", help="Show log level statistics")
    parser.add_argument("--export", "-e", type=Path, help="Export results to file")

    args = parser.parse_args()

    # Disable color if not a terminal or piping to file
    no_color = args.no_color or not sys.stdout.isatty()

    # Parse time arguments
    after = None
    before = None
    if args.after:
        try:
            after = datetime.strptime(args.after, "%Y-%m-%d %H:%M")
        except ValueError:
            after = datetime.strptime(args.after, "%Y-%m-%d %H:%M:%S")
    if args.before:
        try:
            before = datetime.strptime(args.before, "%Y-%m-%d %H:%M")
        except ValueError:
            before = datetime.strptime(args.before, "%Y-%m-%d %H:%M:%S")

    log_dir = args.log_dir or _DEFAULT_LOG_DIR

    # Stats mode
    if args.stats:
        _print_stats(log_dir)
        return 0

    results = search_logs(
        keyword=args.keyword,
        level=args.level,
        module=args.module,
        after=after,
        before=before,
        run_id=args.run_id,
        last_n=args.last,
        tail=args.tail,
        log_dir=log_dir,
        no_color=no_color,
    )

    if not results:
        print("No matching log entries found.")
        return 0

    output = "\n".join(results)

    if args.export:
        # Strip ANSI codes for file export
        ansi_escape = re.compile(r"\033\[[0-9;]*m")
        clean_output = ansi_escape.sub("", output)
        args.export.write_text(clean_output, encoding="utf-8")
        print(f"Exported {len(results)} entries to {args.export}")
    else:
        print(output)

    print(f"\n--- {len(results)} entries found ---")
    return 0


def _print_stats(log_dir: Path) -> None:
    """Print a summary of log levels across all log files."""
    files = _collect_log_files(log_dir)
    if not files:
        print(f"No log files found in {log_dir}")
        return

    counts: dict[str, int] = {}
    total = 0
    first_ts: str | None = None
    last_ts: str | None = None

    for log_file in files:
        for line in log_file.read_text(encoding="utf-8", errors="replace").splitlines():
            parsed = _parse_line(line)
            if parsed is None:
                continue
            total += 1
            level = parsed["level"].upper()
            counts[level] = counts.get(level, 0) + 1
            if first_ts is None:
                first_ts = parsed["timestamp"]
            last_ts = parsed["timestamp"]

    print(f"Log directory: {log_dir}")
    print(f"Log files: {len(files)}")
    print(f"Total entries: {total}")
    if first_ts and last_ts:
        print(f"Time range: {first_ts} → {last_ts}")
    print()
    print("Level breakdown:")
    for level in ("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"):
        count = counts.get(level, 0)
        bar = "█" * min(count, 50)
        color = _colorize(level) if sys.stdout.isatty() else ""
        reset = _COLORS["RESET"] if sys.stdout.isatty() else ""
        print(f"  {color}{level:10s}{reset} {count:>6d}  {bar}")


if __name__ == "__main__":
    raise SystemExit(main())
