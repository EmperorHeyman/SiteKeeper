"""Which commit is a server folder at, when nothing on it says so?

A commit deploy keeps a ``.sitekeeper-deployed`` marker on the server, and the
next deploy sends only what came after it. The first one has no marker, and the
safe-looking answer - compare every file on the server with every file here -
means *reading* every file on the server. Over SFTP with no shell that is a
download of the whole site, and it is what made a first deploy take minutes (or
die on the first folder the account could not open).

This module takes the cheaper road. A listing of the server gives every file's
path and size and costs one request per folder, nothing is downloaded. Git can
say what size every file had at every recent commit. The server was deployed
from some commit of this history, so the commit whose files are the sizes the
server shows is, in all likelihood, the one it is at.

It is a guess, built so that being wrong costs time and never files:

* Only files some recent commit touched can tell commits apart, so only those
  are scored; a file the server has and git never mentions changes nothing.
* A tie goes to the *older* commit. A deploy from an older base sends more, and
  sending a file again is harmless where skipping one is not.
* A server that matches the oldest commit looked at, or none of them, is not
  guessed about: the answer is "inconclusive" and the caller asks.
* Whatever the guess, every tracked file whose size on the server is not the
  size of the local file goes up as well, so a hot-fix or a half-finished
  upload outside the changes is sent again rather than inherited.

What this cannot see is a file edited without its size changing, on the server
and outside the commits git diffs. That is the one hole, and a full comparison
by content is what closes it, on request.

Line endings are the one thing that makes sizes differ for the same file: a
Windows checkout turns LF into CRLF, a Mac one does not, and what is on the
server is whatever the last uploader had. Git's sizes are the LF ones, so a
text file also counts as matching at its CRLF size.

Nothing here imports Qt.
"""

from __future__ import annotations

import math
import os
import subprocess
from dataclasses import dataclass, field
from typing import Callable, Mapping

#: Windows: never flash a console window for a background git call.
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

#: How many commits back the server may be. The guess is about the *recent*
#: past: a server further behind than this is better compared outright.
WINDOW = 600
#: The window grows in steps, because the cheap look is nearly always enough: a
#: server is usually a few commits behind, and every commit added to the window
#: costs a lookup for every file any of them touched.
STAGES = (40, 160)
#: Most (commit, path) pairs asked of git. The window shrinks to fit: a repo
#: that rewrites thousands of files per commit has no use for 200 of them.
MAX_LOOKUPS = 300_000
#: ...but never below this many commits: fewer cannot tell a server apart.
MIN_WINDOW = 20
#: A text file is read to learn its CRLF size only up to this big, and only this
#: much altogether: the answer is a size, not worth a download of the history.
MAX_EOL_BLOB = 2 * 1024 * 1024
MAX_EOL_TOTAL = 96 * 1024 * 1024
#: How far into a file a NUL byte makes it binary, as git itself decides.
_BINARY_PROBE = 8000

FOUND = "found"
INCONCLUSIVE = "inconclusive"
NO_GIT = "nogit"


@dataclass
class Guess:
    """What the server's file sizes say about its commit."""

    state: str
    #: The commit the server matches (FOUND only), as a full sha.
    base: str = ""
    #: Why there is no answer (otherwise ""), in words for the Activity log.
    why: str = ""
    #: Commits looked at, files that told them apart, and how many of those the
    #: matching commit still disagrees with.
    window: int = 0
    compared: int = 0
    stray: int = 0
    #: Tracked files (repository-relative) whose copy on the server is not the
    #: local file - to send on top of git's diff from ``base``.
    drift: list[str] = field(default_factory=list)

    @property
    def found(self) -> bool:
        return self.state == FOUND


def _git(
    repo: str, args: list[str], *, stdin: bytes | None = None, timeout: float = 60.0
) -> bytes | None:
    """One git command in ``repo``; None whenever git cannot answer."""
    try:
        result = subprocess.run(
            ["git", "-C", repo, *args],
            input=stdin,
            capture_output=True,
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return result.stdout if result.returncode == 0 else None


def _ignored(rules, rel: str) -> bool:
    return rules is not None and rules.is_ignored(rel)


def _prefix(folder: str) -> str | None:
    """Where ``folder`` sits in its repository: "" for the top, else "dir/sub/"."""
    out = _git(folder, ["rev-parse", "--show-prefix"], timeout=15.0)
    return None if out is None else out.decode("utf-8", errors="replace").strip()


def _touched(
    repo: str, prefix: str, new: str, count: int, rules, recursive: bool = True
) -> list[str] | None:
    """Folder-relative paths any of the newest ``count`` commits touched."""
    args = [
        "log", "-m", "--no-renames", "--name-only", "--format=", "-z",
        f"--max-count={count}", new, "--",
    ]
    if prefix:
        args.append(prefix)
    out = _git(repo, args)
    if out is None:
        return None
    seen: set[str] = set()
    for name in out.decode("utf-8", errors="replace").split("\0"):
        if not name or not name.startswith(prefix) or "\n" in name:
            continue
        rel = name[len(prefix):]
        if rel and (recursive or "/" not in rel) and not _ignored(rules, rel):
            seen.add(rel)
    return sorted(seen)


def _blob_sizes(
    repo: str, prefix: str, commits: list[str], paths: list[str]
) -> list[list[tuple[str, int] | None]] | None:
    """For each commit, for each path: (blob sha, size), or None when absent."""
    lines = "".join(f"{sha}:{prefix}{path}\n" for sha in commits for path in paths)
    out = _git(
        repo,
        ["cat-file", "--batch-check=%(objecttype) %(objectname) %(objectsize)"],
        stdin=lines.encode("utf-8"),
        timeout=120.0,
    )
    if out is None:
        return None
    answers = out.decode("utf-8", errors="replace").split("\n")
    if answers and answers[-1] == "":
        answers.pop()
    if len(answers) != len(commits) * len(paths):
        return None
    table: list[list[tuple[str, int] | None]] = []
    width = len(paths)
    for row in range(len(commits)):
        cells: list[tuple[str, int] | None] = []
        for answer in answers[row * width:(row + 1) * width]:
            parts = answer.split(" ")
            if answer.endswith(" missing") or len(parts) != 3 or parts[0] != "blob":
                cells.append(None)  # absent, or a folder/submodule where a file was
                continue
            try:
                cells.append((parts[1], int(parts[2])))
            except ValueError:
                cells.append(None)
        table.append(cells)
    return table


def _crlf_sizes(repo: str, wanted: dict[str, int]) -> dict[str, int]:
    """sha -> size the text blob has with CRLF line ends; binary files are left out.

    ``wanted`` maps each blob to its stored size, which is how the ones too big
    to be worth reading are skipped without reading them.
    """
    chosen: list[str] = []
    budget = MAX_EOL_TOTAL
    for sha, size in wanted.items():
        if size <= MAX_EOL_BLOB and size <= budget:
            chosen.append(sha)
            budget -= size
    if not chosen:
        return {}
    out = _git(
        repo, ["cat-file", "--batch"], stdin=("\n".join(chosen) + "\n").encode(),
        timeout=120.0,
    )
    if out is None:
        return {}
    sizes: dict[str, int] = {}
    at = 0
    while at < len(out):
        end = out.find(b"\n", at)
        if end < 0:
            break
        header = out[at:end].split(b" ")
        at = end + 1
        if len(header) != 3 or header[1] != b"blob":
            continue  # "<sha> missing": there is no body after it
        try:
            length = int(header[2])
        except ValueError:
            break
        body = out[at:at + length]
        at += length + 1  # the body is followed by one newline
        if b"\0" in body[:_BINARY_PROBE] or b"\r" in body:
            continue  # binary, or already holds CRs: its size is what it is
        sizes[header[0].decode("ascii")] = length + body.count(b"\n")
    return sizes


def _local_sizes_allowed(path: str) -> set[int] | None:
    """The sizes this local file may have on the server: as it is, LF, or CRLF."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_EOL_BLOB + 1)
    except OSError:
        return None
    allowed = {len(data)}
    if len(data) > MAX_EOL_BLOB or b"\0" in data[:_BINARY_PROBE]:
        return allowed
    lf = data.replace(b"\r\n", b"\n")
    allowed.add(len(lf))
    allowed.add(len(lf) + lf.count(b"\n"))
    return allowed


def _drift(
    repo: str,
    folder: str,
    prefix: str,
    new: str,
    server: Mapping[str, int],
    local: Mapping[str, int],
    rules,
    recursive: bool = True,
) -> list[str] | None:
    """Tracked files whose copy on the server is not the local file."""
    out = _git(
        repo, ["ls-tree", "-r", "-z", "--name-only", new, "--", *([prefix] if prefix else [])]
    )
    if out is None:
        return None
    found: list[str] = []
    for name in out.decode("utf-8", errors="replace").split("\0"):
        if not name or not name.startswith(prefix):
            continue
        rel = name[len(prefix):]
        have = local.get(rel)
        if have is None or (not recursive and "/" in rel) or _ignored(rules, rel):
            continue  # not on this disk (or not ours to send): nothing to compare
        there = server.get(rel)
        if there is None:
            found.append(name)
        elif there != have:
            allowed = _local_sizes_allowed(os.path.join(folder, *rel.split("/")))
            if allowed is None or there not in allowed:
                found.append(name)
    return found


def guess_base(
    repo: str,
    folder: str,
    new: str,
    server: Mapping[str, int],
    local: Mapping[str, int],
    rules=None,
    *,
    window: int = WINDOW,
    recursive: bool = True,
    on_progress: Callable[[], None] | None = None,
) -> Guess:
    """Which of the newest commits up to ``new`` has the files the server shows.

    ``server`` and ``local`` map a path within the folder to a size - what a
    listing of each side gives, ``rules`` already applied. ``repo`` is the
    work tree's root and ``folder`` the synced folder inside it. Runs git a
    handful of times, so never on the GUI thread; ``on_progress`` is called
    after each one, to say "still going".

    The window of commits grows (STAGES, then ``window``) only while the
    answer is "not in this many".
    """

    def beat() -> None:
        if on_progress is not None:
            on_progress()

    prefix = _prefix(folder)
    beat()
    if prefix is None:
        return Guess(NO_GIT, why="git could not be run in this folder")
    sizes = sorted({min(step, window) for step in (*STAGES, window)})
    result = Guess(NO_GIT, why="git gave no answer")
    for size in sizes:
        result, deeper = _attempt(
            repo, folder, prefix, new, server, local, rules, size, recursive, beat
        )
        if not deeper:
            break
    return result


def _attempt(
    repo: str,
    folder: str,
    prefix: str,
    new: str,
    server: Mapping[str, int],
    local: Mapping[str, int],
    rules,
    window: int,
    recursive: bool,
    beat: Callable[[], None],
) -> tuple[Guess, bool]:
    """One look at the newest ``window`` commits: (the guess, whether a wider look may help)."""
    # Commits that touched this folder: the others left it as the one before.
    scope = ["--", prefix] if prefix else []
    listed = _git(
        repo, ["rev-list", f"--max-count={max(2, window)}", new, *scope], timeout=30.0
    )
    beat()
    commits = (
        [line.strip() for line in listed.decode("ascii", "replace").splitlines() if line.strip()]
        if listed is not None
        else []
    )
    if not commits:
        return Guess(NO_GIT, why="git could not list the commits"), False
    # Fewer than asked for means the history ran out: a wider look finds nothing new.
    wider = len(commits) >= max(2, window)

    paths = _touched(repo, prefix, new, len(commits), rules, recursive)
    beat()
    shrunk = False
    # Fit the work to what git is asked: older commits go first.
    while paths is not None and len(paths) * len(commits) > MAX_LOOKUPS and len(commits) > MIN_WINDOW:
        commits = commits[: len(commits) // 2]
        paths = _touched(repo, prefix, new, len(commits), rules, recursive)
        shrunk = True
        beat()
    if shrunk:
        wider = False  # a wider look would only be cut down to this again
    if paths is None:
        return Guess(NO_GIT, why="git could not say what the commits changed"), False
    if not paths:
        return Guess(
            INCONCLUSIVE, window=len(commits),
            why=f"none of the last {len(commits)} commits changed a file here, "
            "so the server's files cannot say which one it is at",
        ), wider

    table = _blob_sizes(repo, prefix, commits, paths)
    beat()
    if table is None:
        return Guess(NO_GIT, why="git could not read the files of those commits"), False

    # Only a file that differs between commits can tell them apart.
    informative = [
        j for j in range(len(paths))
        if len({(table[i][j][0] if table[i][j] else None) for i in range(len(commits))}) > 1
    ]
    if not informative:
        return Guess(
            INCONCLUSIVE, window=len(commits),
            why=f"the last {len(commits)} commits left every file here as it was",
        ), wider

    # A text file is also "right" at its CRLF size; read only those that need it.
    needed: dict[str, int] = {}
    for j in informative:
        there = server.get(paths[j])
        if there is None:
            continue
        for i in range(len(commits)):
            cell = table[i][j]
            if cell is not None and there > cell[1]:
                needed[cell[0]] = cell[1]
    crlf = _crlf_sizes(repo, needed) if needed else {}
    beat()

    def disagrees(i: int, j: int) -> bool:
        cell, there = table[i][j], server.get(paths[j])
        if cell is None:
            return there is not None
        if there is None:
            return True
        return there != cell[1] and there != crlf.get(cell[0])

    strays = [sum(disagrees(i, j) for j in informative) for i in range(len(commits))]
    best = min(strays)
    chosen = max(i for i, count in enumerate(strays) if count == best)  # the oldest
    result = Guess(
        FOUND, base=commits[chosen], window=len(commits),
        compared=len(informative), stray=best,
    )
    allowed = max(2, math.ceil(0.05 * len(informative)))
    if best > allowed:
        result.state = INCONCLUSIVE
        result.why = (
            f"the server's files match none of the last {len(commits)} commits "
            f"(the nearest still differs in {best} of {len(informative)} files)"
        )
        return result, wider
    if max(strays) == best:
        result.state = INCONCLUSIVE
        result.why = "every recent commit looks the same from the server's side"
        return result, wider
    if chosen == len(commits) - 1 and not _reached_start(repo, prefix, new, len(commits)):
        result.state = INCONCLUSIVE
        result.why = (
            f"the server looks as old as the oldest of the last {len(commits)} "
            "commits, and may be older"
        )
        return result, wider

    drift = _drift(repo, folder, prefix, new, server, local, rules, recursive)
    beat()
    if drift is None:
        return Guess(NO_GIT, why="git could not list the tracked files"), False
    result.drift = drift
    return result, False


def _reached_start(repo: str, prefix: str, new: str, count: int) -> bool:
    """True when no commit is left behind the ``count`` ones that were looked at."""
    shallow = _git(repo, ["rev-parse", "--is-shallow-repository"], timeout=15.0)
    if shallow is None or shallow.strip() != b"false":
        return False  # history that stops here may go on somewhere else
    args = ["rev-list", "--max-count=1", f"--skip={count}", new]
    if prefix:
        args += ["--", prefix]
    older = _git(repo, args, timeout=15.0)
    return older is not None and not older.strip()
