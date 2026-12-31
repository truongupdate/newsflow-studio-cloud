"""Ad-hoc verification: run_command cancels a real child process promptly,
kills the whole tree, raises OperationCancelledError, and cleans partial output.

The child writes a "partial output" file (passed as the LAST arg, like an ffmpeg
output) then sleeps silently with NO stderr output, to exercise the watchdog path
(the stderr-read loop would otherwise block and never observe cancel_event).
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

from app.core.models.errors import OperationCancelledError
from app.core.services.ffmpeg_service import FfmpegService


def main() -> None:
    tmp = Path(__file__).parent / "_tmp_cancel_out.bin"
    if tmp.exists():
        tmp.unlink()
    # Child: write the "partial output" (sys.argv[1]) then sleep silently.
    child_code = "import sys, time; open(sys.argv[1], 'wb').write(b'partial'); time.sleep(60)"
    # Last arg = output path (ffmpeg convention) so cleanup can target it.
    args = [sys.executable, "-c", child_code, str(tmp)]

    svc = FfmpegService()
    cancel = threading.Event()

    def _fire():
        time.sleep(1.0)
        cancel.set()

    threading.Thread(target=_fire, daemon=True).start()

    start = time.monotonic()
    raised = None
    try:
        svc.run_command(args, cancel_event=cancel)
    except OperationCancelledError as exc:
        raised = exc
    elapsed = time.monotonic() - start

    print("RAISED_CANCELLED:", isinstance(raised, OperationCancelledError))
    print("ELAPSED_SECONDS:", round(elapsed, 2))
    print("PARTIAL_OUTPUT_REMOVED:", not tmp.exists())
    print("PROMPT_CANCEL:", elapsed < 12)
    if tmp.exists():
        tmp.unlink()


if __name__ == "__main__":
    main()
