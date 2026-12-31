"""Tiện ích hủy/kết thúc tiến trình con (ffmpeg) an toàn trên Windows lẫn POSIX.

Mục tiêu:
- Hủy ffmpeg NGAY khi người dùng bấm Dừng: terminate trước, chờ tối đa N giây,
  rồi kill CỨNG cả cây tiến trình con (Windows: taskkill /T /F; POSIX: killpg)
  để không còn ffmpeg "mồ côi" chạy ngầm.
- Dọn file output dở dang (partial) để lần chạy sau không nhận nhầm là kết quả hợp lệ.

Lưu ý về pause: ffmpeg không hỗ trợ "tạm dừng" một lần encode đang chạy giữa chừng
một cách di động. pause_event vì vậy chỉ có tác dụng GIỮA các bước (không đẩy thêm
công việc mới), còn tiến trình ffmpeg đang chạy sẽ chạy đến hết bước hiện tại rồi
mới dừng. Đây là giới hạn cố ý, được tài liệu hóa tại đây và ở các nơi gọi.
"""

from __future__ import annotations

import contextlib
import logging
import os
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

# Các "đầu ra" đặc biệt không bao giờ được xóa khi dọn partial output.
_SPECIAL_SINKS = {"nul", "/dev/null", "-", "pipe:", "pipe:0", "pipe:1", "pipe:2"}
_NON_FILE_PREFIXES = ("pipe:", "http://", "https://", "rtmp://", "rtmps://", "tcp://", "udp://", "rtp://")

# Thời gian chờ tối đa (giây) cho tiến trình tự thoát sau khi terminate trước khi kill cứng.
DEFAULT_GRACE_SECONDS = 5
MEDIA_PROCESS_NAMES = {
    "ffmpeg",
    "ffmpeg.exe",
    "ffprobe",
    "ffprobe.exe",
    "omnivoice-infer",
    "omnivoice-infer.exe",
}
MEDIA_PROCESS_COMMAND_MARKERS = ("omnivoice-infer",)


def new_process_group_popen_kwargs() -> dict[str, object]:
    """Tham số Popen để tách ffmpeg ra một nhóm tiến trình riêng.

    - Windows: CREATE_NEW_PROCESS_GROUP để Ctrl+C của tiến trình cha không vô tình
      lan sang ffmpeg, đồng thời tạo nhóm riêng để có thể kill cả cây bằng taskkill /T.
    - POSIX: start_new_session=True để ffmpeg là leader của một process group mới,
      cho phép os.killpg() hạ cả cây tiến trình con.
    """
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def terminate_process_tree(
    process: subprocess.Popen | None,
    *,
    grace_seconds: int = DEFAULT_GRACE_SECONDS,
) -> None:
    """Kết thúc một tiến trình và TOÀN BỘ tiến trình con của nó.

    Quy trình: yêu cầu dừng "mềm" cho CẢ nhóm tiến trình -> chờ tối đa
    ``grace_seconds`` -> kill CỨNG cả cây nếu chưa thoát.

    Quan trọng (Windows): KHÔNG dùng ``Popen.terminate()`` ở bước mềm vì nó chỉ
    TerminateProcess tiến trình cha, để lại tiến trình con "mồ côi". Thay vào đó
    gửi CTRL_BREAK cho nhóm tiến trình riêng (đã tạo bằng CREATE_NEW_PROCESS_GROUP)
    để ffmpeg và mọi tiến trình con cùng nhận tín hiệu dừng; nếu vẫn sống thì
    taskkill /T /F hạ cả cây. An toàn khi process None/đã thoát. Không raise.
    """
    if process is None:
        return
    # Đọc pid vào biến cục bộ: worker thread có thể clear tham chiếu song song.
    try:
        if process.poll() is not None:
            return
        pid = process.pid
    except (ValueError, OSError):
        return

    # Bước 1: yêu cầu dừng "mềm" cho cả nhóm tiến trình.
    _graceful_stop(process, pid)
    try:
        process.wait(timeout=grace_seconds)
        return
    except subprocess.TimeoutExpired:
        logger.warning("Tiến trình pid=%s chưa thoát sau %ss; kill cứng cả cây.", pid, grace_seconds)
    except (ValueError, OSError):
        return

    # Bước 2: kill CỨNG cả cây tiến trình con.
    _hard_kill_tree(process, pid)
    with contextlib.suppress(subprocess.TimeoutExpired, ValueError, OSError):
        process.wait(timeout=grace_seconds)


def _graceful_stop(process: subprocess.Popen, pid: int) -> None:
    if os.name == "nt":
        import signal

        # CTRL_BREAK tới nhóm tiến trình riêng của ffmpeg (không ảnh hưởng tiến
        # trình cha vì ffmpeg đã được tách nhóm bằng CREATE_NEW_PROCESS_GROUP).
        try:
            process.send_signal(signal.CTRL_BREAK_EVENT)
            return
        except (OSError, ValueError):
            with contextlib.suppress(ProcessLookupError, OSError, ValueError):
                process.terminate()
        return
    # POSIX: SIGTERM cả process group (ffmpeg spawn với start_new_session=True).
    import signal

    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except (ProcessLookupError, OSError):
        with contextlib.suppress(ProcessLookupError, OSError, ValueError):
            process.terminate()


def _hard_kill_tree(process: subprocess.Popen, pid: int) -> None:
    if os.name == "nt":
        # taskkill /T hạ luôn các tiến trình con; /F là kill cứng.
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                check=False,
            )
            return
        except (OSError, FileNotFoundError):
            logger.warning("taskkill không khả dụng; fallback process.kill() cho pid=%s.", pid)
            with contextlib.suppress(Exception):
                process.kill()
        return
    # POSIX: hạ cả process group (ffmpeg được spawn với start_new_session=True).
    import signal

    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
        return
    except (ProcessLookupError, OSError):
        with contextlib.suppress(Exception):
            process.kill()


def output_path_from_args(args: list[str]) -> Path | None:
    """Suy ra file output của một lệnh ffmpeg (theo quy ước là tham số CUỐI cùng).

    Trả về None nếu tham số cuối là cờ, sink đặc biệt (NUL//dev/null), stream URL,
    hoặc trùng với một file input (đứng sau ``-i``) — để tránh xóa nhầm input.
    """
    if not args:
        return None
    last = str(args[-1]).strip()
    if not last or last.startswith("-"):
        return None
    lowered = last.lower()
    if lowered in _SPECIAL_SINKS or lowered.startswith(_NON_FILE_PREFIXES):
        return None
    inputs = {str(args[index + 1]) for index, token in enumerate(args[:-1]) if token == "-i"}
    if last in inputs:
        return None
    return Path(last)


def cleanup_partial_output(args: list[str]) -> None:
    """Xóa file output dở dang của một lệnh ffmpeg đã bị hủy (best-effort)."""
    candidate = output_path_from_args(args)
    if candidate is None:
        return
    cleanup_partial_file(candidate)


def cleanup_partial_file(path: str | Path | None) -> None:
    """Xóa một file output dở dang nếu tồn tại (best-effort, không raise)."""
    if not path:
        return
    target = Path(path)
    with contextlib.suppress(OSError):
        if target.exists() and target.is_file():
            target.unlink()
            logger.info("Đã xóa output dở dang sau khi hủy: %s", target)

def kill_owned_media_processes(
    *,
    names: set[str] | None = None,
    grace_seconds: int = DEFAULT_GRACE_SECONDS,
) -> int:
    """Terminate media/TTS subprocesses spawned under this Python process.

    MoviePy starts ffmpeg internally, so the app does not always hold a
    ``subprocess.Popen`` object. This helper is used when the user presses
    Stop Pipeline: kill only media children that belong to the current app
    process, leaving unrelated system ffmpeg sessions alone.

    Returns the number of owned media processes that were signalled.
    """
    target_names = {name.lower() for name in (names or MEDIA_PROCESS_NAMES)}
    try:
        import psutil  # type: ignore[import-not-found]
    except Exception:
        logger.warning("psutil unavailable; cannot scan owned ffmpeg/ffprobe children")
        return 0

    killed = 0
    try:
        current = psutil.Process(os.getpid())
        children = current.children(recursive=True)
    except Exception:
        logger.exception("Could not enumerate child processes for media cleanup")
        return 0

    media_children = [
        child for child in children if _matches_owned_media_process(child, target_names)
    ]
    for child in media_children:
        try:
            _terminate_psutil_process_tree(child)
            killed += 1
            logger.info(
                "Requested stop for owned media process tree pid=%s name=%s",
                child.pid,
                _safe_process_name(child),
            )
        except Exception:
            logger.debug("Failed to terminate media child pid=%s", getattr(child, "pid", "?"), exc_info=True)

    deadline = max(0, float(grace_seconds))
    if media_children:
        gone, alive = psutil.wait_procs(media_children, timeout=deadline)
        del gone
        for child in alive:
            try:
                _kill_psutil_process_tree(child)
                logger.warning("Killed stubborn owned media process pid=%s", child.pid)
            except Exception:
                logger.debug("Failed to kill media child pid=%s", getattr(child, "pid", "?"), exc_info=True)
    return killed


def _matches_owned_media_process(process: object, target_names: set[str]) -> bool:
    name = _safe_process_name(process)
    if name in target_names:
        return True
    if name.startswith(("ffmpeg", "ffprobe")):
        return True
    try:
        cmdline = " ".join(str(part) for part in process.cmdline()).lower()  # type: ignore[attr-defined]
    except Exception:
        return False
    return any(marker in cmdline for marker in MEDIA_PROCESS_COMMAND_MARKERS)


def _safe_process_name(process: object) -> str:
    try:
        return str(process.name() or "").lower()  # type: ignore[attr-defined]
    except Exception:
        return ""


def _terminate_psutil_process_tree(process: object) -> None:
    for child in _safe_children(process):
        with contextlib.suppress(Exception):
            child.terminate()
    process.terminate()  # type: ignore[attr-defined]


def _kill_psutil_process_tree(process: object) -> None:
    for child in _safe_children(process):
        with contextlib.suppress(Exception):
            child.kill()
    process.kill()  # type: ignore[attr-defined]


def _safe_children(process: object) -> list[object]:
    try:
        return list(process.children(recursive=True))  # type: ignore[attr-defined]
    except Exception:
        return []
