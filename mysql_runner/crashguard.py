"""What happens to an error nobody planned for: it is written down, not fatal.

PyQt ends the whole process when an exception leaves a slot, unless the
program has an exception hook of its own. Without one, a single unexpected
error - in one row of one list, while forty files were going up - closed the
application without a word, transfers and unsaved work included, and left
nothing to say why. With the hook below the click that failed does nothing,
the traceback goes into ``errors.log`` beside the settings, the status bar
says so, and everything else carries on.

A crash in native code (Qt itself, a driver) cannot be survived. For those
``crash.log`` gets Python's account of where each one happened.
"""

from __future__ import annotations

import faulthandler
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal

from mysql_runner import __version__
from mysql_runner.paths import app_data_dir
from mysql_runner.transfer.pool import listener_gone

#: A log is started afresh past this size; the one before it is kept.
MAX_LOG_BYTES = 1_000_000

#: The same error again within this many seconds is only counted. A widget
#: that fails to paint fails sixty times a second.
REPEAT_AFTER = 30.0


class CrashGuard(QObject):
    """Records unexpected errors from any thread and tells the window."""

    #: One line for the user. Emitted from whichever thread the error was on,
    #: so it reaches the window through Qt's queue.
    happened = pyqtSignal(str)

    def __init__(self, folder: Path | None = None) -> None:
        super().__init__()
        self._folder = folder or app_data_dir()
        self._lock = threading.Lock()
        self._seen: dict[tuple, list] = {}  # where -> [last written, repeats]
        self._native = None

    @property
    def log(self) -> Path:
        return self._folder / "errors.log"

    def install(self) -> "CrashGuard":
        sys.excepthook = self.record
        threading.excepthook = self._from_thread
        try:
            path = self._folder / "crash.log"
            _roll(path)
            self._native = open(path, "a", encoding="utf-8")
            self._native.write(f"--- Sitekeeper {__version__} started {_now()}\n")
            self._native.flush()
            # This thread only: the others are still running while it writes,
            # and Windows also sends it harmless errors the program survives.
            faulthandler.enable(self._native, all_threads=False)
        except (OSError, ValueError, RuntimeError):
            pass  # a diagnosis is worth having, not worth failing to start for
        return self

    def _from_thread(self, args) -> None:
        # A thread with an answer for a tab closed in the meantime is normal.
        if args.exc_type is SystemExit or listener_gone(args.exc_value):
            return
        self.record(args.exc_type, args.exc_value, args.exc_traceback)

    def record(self, kind, error, trace) -> None:
        """Write one error down. Never raises: there is nobody left to catch it."""
        try:
            if issubclass(kind, KeyboardInterrupt):
                sys.__excepthook__(kind, error, trace)
                return
            if not self._note(kind, error, trace):
                return
            what = str(error).strip().splitlines()
            self.happened.emit(
                f"Something went wrong ({what[0][:120] if what else kind.__name__}). "
                f"Sitekeeper carries on; the details are in {self.log}"
            )
        except Exception:
            pass

    def _note(self, kind, error, trace) -> bool:
        """Log it. False when it is only a repeat of one just logged."""
        last = traceback.extract_tb(trace)[-1:] if trace is not None else []
        where = (kind, last[0].filename, last[0].lineno) if last else (kind, str(error))
        now = time.monotonic()
        with self._lock:
            seen = self._seen.get(where)
            if seen is not None and now - seen[0] < REPEAT_AFTER:
                seen[1] += 1
                return False
            repeats = seen[1] if seen is not None else 0
            self._seen[where] = [now, 0]
            text = "".join(traceback.format_exception(kind, error, trace))
            if sys.stderr is not None:
                sys.stderr.write(text)
            _roll(self.log)
            with open(self.log, "a", encoding="utf-8", errors="replace") as handle:
                handle.write(
                    f"--- {_now()}  Sitekeeper {__version__}  "
                    f"thread {threading.current_thread().name}"
                    + (f"  ({repeats} more since the last time)" if repeats else "")
                    + f"\n{text}\n"
                )
        return True


def _now() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def _roll(path: Path) -> None:
    """Set a log aside once it is long. The one set aside before is dropped."""
    try:
        if path.stat().st_size > MAX_LOG_BYTES:
            path.replace(path.with_suffix(".old.log"))
    except OSError:
        pass
