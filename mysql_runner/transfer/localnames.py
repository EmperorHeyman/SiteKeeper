"""Whether a name on a server can be a file's name on this machine.

A download makes a local path by joining the server's name onto a folder here,
and the server decides what that name is. A Linux server may hold a file called
``..\\..\\evil.bat`` or ``C:\\Windows\\x`` - to it, one ordinary name - and on
Windows the join walks straight out of the folder somebody chose. A server that
has been broken into can put such a name there on purpose.

The harmless cases go wrong more quietly. ``what?.txt`` cannot be created,
``a.`` loses its dot and lands on top of ``a``, ``nul`` swallows the bytes and
reports success, and ``Logo.png`` beside ``logo.png`` leaves whichever came
down last. ``IMPORT~1.PHP`` is the short name Windows gives, unasked, to
``important-config.php`` - and writes to that.
"""

from __future__ import annotations

import os
import sys
import unicodedata

WINDOWS = os.name == "nt"

#: Whether two names differing only in case are one file here.
FOLDS_CASE = WINDOWS or sys.platform == "darwin"


class LeftOut(str):
    """A path a download left behind, and why.

    A ``str`` so it can travel among the paths the ignore rules held back,
    which is all most callers want to know.
    """

    reason: str

    def __new__(cls, path: str, reason: str) -> "LeftOut":
        self = super().__new__(cls, path)
        self.reason = reason
        return self


def problem(name: str, folder: str = "") -> str:
    """Why ``name`` cannot be used here, in ``folder``. "" when it can."""
    if name in ("", ".", "..") or "/" in name or "\0" in name:
        return "that is not the name of one file"
    if not WINDOWS:
        return ""
    if "\\" in name or ":" in name:
        return "Windows would read that name as a path"
    if any(char in '<>"|?*' or ord(char) < 32 for char in name):
        return "Windows does not allow that name"
    # Windows' own answer covers the rest - device names, which differ between
    # versions, and the trailing dots and spaces it drops: if the name does not
    # come back as it went in, it would not be stored as it is either.
    if os.path.abspath("C:\\x\\" + name) != "C:\\x\\" + name:
        return "Windows reserves that name or would change it"
    other = alias(os.path.join(folder, name)) if folder else ""
    return f"it is Windows' short name for {other} here" if other else ""


def alias(path: str) -> str:
    """The name of what is at ``path``, if it really has another one.

    "" when nothing is there, or it goes by the name it was asked for.
    """
    asked = os.path.basename(path)
    if not WINDOWS or "~" not in asked:
        return ""  # a short name always has one
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    if not ctypes.windll.kernel32.GetLongPathNameW(path, buffer, len(buffer)):
        return ""
    real = os.path.basename(buffer.value)
    return "" if _folded(real) == _folded(asked) else real


def _folded(path: str) -> str:
    """The same for every spelling this machine takes for one file."""
    if WINDOWS:
        return os.path.normcase(path)  # by Windows' own table, not Python's
    if FOLDS_CASE:
        return unicodedata.normalize("NFC", path).lower()
    return path


class Landing:
    """Which local paths a download is about to write, and from what."""

    def __init__(self) -> None:
        self._taken: dict[str, str] = {}

    def clash(self, local: str, remote: str) -> str:
        """Claim ``local`` for ``remote``. Says why not when it is taken."""
        holder = self._taken.setdefault(_folded(local), remote)
        if holder == remote:
            return ""
        return f"it would land on top of {holder.rsplit('/', 1)[-1]}"
