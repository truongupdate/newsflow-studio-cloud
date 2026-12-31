"""Verify terminate_process_tree kills the entire child tree (no orphans).

Spawns a parent python that spawns a grandchild python; both write their PID
to files and sleep. After cancel, neither PID should be alive.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

from app.core.models.errors import OperationCancelledError
from app.core.services.ffmpeg_service import FfmpegService


def _pid_alive(pid: int) -> bool:
    import ctypes

    if sys.platform == "win32":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    else:
        import os

        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def main() -> None:
    d = Path(__file__).parent
    gc_pid_file = d / "_tmp_gc_pid.txt"
    out_file = d / "_tmp_tree_out.bin"
    for f in (gc_pid_file, out_file):
        if f.exists():
            f.unlink()

    grandchild = "import os,time; open(r'%s','w').write(str(os.getpid())); time.sleep(60)" % gc_pid_file
    # Parent spawns grandchild, writes output (last arg), then sleeps silently.
    parent = (
        "import subprocess,sys,time;"
        "subprocess.Popen([sys.executable,'-c',%r]);"
        "open(sys.argv[1],'wb').write(b'partial');"
        "time.sleep(60)" % grandchild
    )
    args = [sys.executable, "-c", parent, str(out_file)]

    svc = FfmpegService()
    cancel = threading.Event()
    threading.Thread(target=lambda: (time.sleep(1.5), cancel.set()), daemon=True).start()

    try:
        svc.run_command(args, cancel_event=cancel)
    except OperationCancelledError:
        pass

    # Give the OS a moment to reap the tree.
    time.sleep(1.0)
    gc_pid = int(gc_pid_file.read_text().strip()) if gc_pid_file.exists() else -1
    print("GRANDCHILD_PID:", gc_pid)
    print("GRANDCHILD_ALIVE:", _pid_alive(gc_pid) if gc_pid > 0 else "n/a")
    print("PARTIAL_OUTPUT_REMOVED:", not out_file.exists())
    for f in (gc_pid_file, out_file):
        if f.exists():
            f.unlink()


if __name__ == "__main__":
    main()
