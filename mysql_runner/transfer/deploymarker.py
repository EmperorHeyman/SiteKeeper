"""Which commit a server folder is at, and whether someone is deploying to it.

Commit-triggered sync used to deploy "whatever changed between my previous
HEAD and my new one", read from the working tree, with no idea what was
actually on the server. That is fine for one person and wrong for two. Say A
and B both sync the same folder on each commit:

* A deploys X. B pulls X, B's HEAD moves, and B's copy uploads X again. That
  costs time and restore points, and if B has uncommitted edits in those
  files, those go live instead.
* A deploys X. B has not pulled, commits Y on the older code, and Y touches a
  file X also changed. B's upload puts the old version of A's change back.
  The server now matches neither commit, and nobody is told.

So the server keeps two small things in the synced folder:

* ``.sitekeeper-deployed`` - the last commit a commit deploy put there in
  full, who did it and when. Written only after every file has arrived. The
  next deploy compares against it: the same commit is skipped, a newer commit
  sends everything since the marker (not just since your last HEAD), and a
  commit the marker's history is not part of - you are behind, or on another
  branch - is refused unless you say "deploy anyway".
* ``.sitekeeper-lock/`` - a folder that exists only while a deploy runs.
  Creating a folder fails if it is already there, on FTP and SFTP alike, so
  two deploys started in the same second cannot both pass the check. Its
  ``owner.txt`` says who holds it; one older than :data:`STALE_AFTER` is
  offered to be broken, because the app that took it probably crashed.

Both are plain files a person can read, and both are excluded from every
sync, comparison and removal pass (see ``ignore.is_bookkeeping``).

Nothing here imports Qt, so the logic can be tested against a fake server.
"""

from __future__ import annotations

import getpass
import os
import socket
import tempfile
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

from mysql_runner.transfer import gitwatch
from mysql_runner.transfer.base import RemoteFS, TransferError
from mysql_runner.transfer.ignore import DEPLOY_LOCK, DEPLOY_MARKER

MARKER_NAME = DEPLOY_MARKER
LOCK_NAME = DEPLOY_LOCK
LOCK_OWNER = "owner.txt"

#: A lock this old is assumed to belong to a deploy that never finished. Long
#: enough for any ordinary commit to upload; breaking it is always asked.
STALE_AFTER = 10 * 60

#: Neither file is ever anywhere near this; a bigger one is not ours.
MAX_READ = 8 * 1024

#: The session a lock is written under when the caller names none. The app's
#: tabs each pass their own (see LockInfo.held_by), so a lock left by an
#: earlier deploy in the same tab is recognised as that tab's to take back.
SESSION = uuid.uuid4().hex[:12]

# What the tab does with a deploy, given the relation git reported.
DEPLOY = "deploy"   # upload the diff from ``base`` to the new commit
SKIP = "skip"       # already live
BLOCK = "block"     # would roll the server back: refuse, offer "anyway"
FULL = "full"       # git cannot diff it: fall back to a full comparison

#: A deploy whose gate could not be opened - the marker could not be read or
#: the lock could not be taken. It runs as before markers existed, and writes
#: none, because a marker nobody could check is worse than no marker.
UNGATED = "ungated"
#: No marker on the server yet.
FIRST = "first"


def who() -> str:
    """"user @ machine", for the marker and the lock. Never an email address."""
    try:
        user = getpass.getuser()
    except Exception:
        user = ""
    try:
        host = socket.gethostname()
    except Exception:
        host = ""
    if user and host:
        return f"{user} @ {host}"
    return user or host or "someone"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> float | None:
    """Seconds since the epoch for an ``now_iso`` timestamp, or None."""
    try:
        moment = datetime.strptime(text.strip(), "%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, AttributeError):
        return None
    return moment.replace(tzinfo=timezone.utc).timestamp()


def local_time(text: str) -> str:
    """A stored UTC timestamp, shown in this machine's time."""
    stamp = parse_iso(text)
    if stamp is None:
        return text or "an unknown time"
    return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M")


def _fields(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        out[key.strip().lower()] = value.strip()
    return out


@dataclass(frozen=True)
class DeployMarker:
    """The commit a folder on the server is at."""

    commit: str
    branch: str = ""
    by: str = ""
    at: str = ""        # UTC, see now_iso
    app: str = ""
    #: Free text for whoever reads the file, e.g. that the commit was matched
    #: from the server's file sizes rather than known (see deployguess).
    note: str = ""

    @property
    def short(self) -> str:
        return self.commit[:8]

    def describe(self) -> str:
        """"abc12345 (main), deployed by A @ PC on 2026-12-02 14:05"."""
        where = f" ({self.branch})" if self.branch else ""
        by = f" by {self.by}" if self.by else ""
        return f"{self.short}{where}, deployed{by} on {local_time(self.at)}"

    def to_text(self) -> str:
        lines = [
            "# Written by Sitekeeper after a git-commit deploy finished.",
            "# Delete it and the next commit deploys as if for the first time.",
            f"commit: {self.commit}",
            f"branch: {self.branch}",
            f"by: {self.by}",
            f"at: {self.at}",
        ]
        if self.app:
            lines.append(f"app: {self.app}")
        if self.note:
            lines.append(f"note: {self.note}")
        return "\n".join(lines) + "\n"

    @classmethod
    def from_text(cls, text: str) -> "DeployMarker | None":
        values = _fields(text)
        commit = values.get("commit", "").lower()
        if not (len(commit) >= 7 and all(c in "0123456789abcdef" for c in commit)):
            return None
        return cls(
            commit=commit,
            branch=values.get("branch", ""),
            by=values.get("by", ""),
            at=values.get("at", ""),
            app=values.get("app", ""),
            note=values.get("note", ""),
        )


@dataclass(frozen=True)
class LockInfo:
    """Who holds a deploy lock, as written into it."""

    by: str = ""
    at: str = ""
    session: str = ""
    commit: str = ""
    #: When the deploy holding it last said it is still running (see
    #: refresh_lock). A big comparison and upload can take far longer than
    #: STALE_AFTER; without this a live deploy would look abandoned.
    seen: str = ""

    def age(self, now: float | None = None) -> float | None:
        stamp = parse_iso(self.at)
        if stamp is None:
            return None
        return max(0.0, (time.time() if now is None else now) - stamp)

    def idle(self, now: float | None = None) -> float | None:
        """Seconds since the holder last showed signs of life."""
        stamps = [s for s in (parse_iso(self.at), parse_iso(self.seen)) if s is not None]
        if not stamps:
            return None
        return max(0.0, (time.time() if now is None else now) - max(stamps))

    def stale(self, now: float | None = None) -> bool:
        """Old enough to offer breaking. A lock nobody signed counts as stale."""
        idle = self.idle(now)
        return idle is None or idle > STALE_AFTER

    def held_by(self, session: str) -> bool:
        """Whether this lock was taken under ``session``.

        A session is one tab, not one app: the same connection can be open in
        two tabs, each with the folder armed, and a per-app id would have each
        tab take the other's live lock for its own and break it.
        """
        return bool(self.session) and self.session == session

    def describe(self, now: float | None = None) -> str:
        by = self.by or "Someone"
        age = self.age(now)
        if age is None:
            return f"{by} (when is unknown)"
        minutes = int(age // 60)
        ago = "just now" if minutes < 1 else f"{minutes} min ago"
        return f"{by}, started {ago}"

    def to_text(self) -> str:
        return (
            "# A Sitekeeper deploy is running into this folder. It is removed\n"
            "# when the deploy ends; one left behind by a crash can be deleted.\n"
            f"by: {self.by}\nat: {self.at}\nsession: {self.session}\n"
            f"commit: {self.commit}\n"
            + (f"seen: {self.seen}\n" if self.seen else "")
        )

    @classmethod
    def from_text(cls, text: str) -> "LockInfo":
        values = _fields(text)
        return cls(
            by=values.get("by", ""),
            at=values.get("at", ""),
            session=values.get("session", ""),
            commit=values.get("commit", ""),
            seen=values.get("seen", ""),
        )


def my_lock(commit: str = "", *, session: str = SESSION) -> LockInfo:
    """The lock this app writes for a deploy starting now."""
    return LockInfo(by=who(), at=now_iso(), session=session, commit=commit)


@dataclass
class Gate:
    """What the server said before a deploy: its marker and the lock."""

    marker: DeployMarker | None = None
    #: True when this deploy now holds the lock.
    locked: bool = False
    #: Someone else's lock, when ``locked`` is False and there is no error.
    holder: LockInfo | None = None
    #: Why the gate could not be opened.
    error: str = ""
    #: The one error a deploy may carry on through, unchecked: the folder can
    #: be listed and has no marker, but the server will not create the lock -
    #: some FTP servers refuse names that start with a dot. Every other error
    #: (an unreadable marker, a connection that would not open) stops the
    #: deploy, because carrying on unchecked is exactly the rollback the
    #: marker exists to prevent.
    lock_refused: bool = False


@dataclass
class Status:
    """What the server says right now, read without touching anything."""

    marker: DeployMarker | None = None
    #: A deploy lock is there (anyone's - this read never takes one).
    locked: bool = False
    #: Who holds it; ``LockInfo()`` when the lock is there but unsigned.
    holder: LockInfo | None = None
    #: Why the folder could not be read.
    error: str = ""


@dataclass
class Closed:
    """What closing a deploy did on the server."""

    removed: int = 0
    failures: list[str] = field(default_factory=list)
    marker_written: bool = False
    released: bool = False
    error: str = ""
    #: The deploy's own lock was gone - broken by someone - when it came to
    #: finish: nothing was removed, marked or released.
    lost: bool = False


# ----- paths ----------------------------------------------------------------
def marker_path(root: str) -> str:
    return RemoteFS.join(root, MARKER_NAME)


def lock_path(root: str) -> str:
    return RemoteFS.join(root, LOCK_NAME)


def owner_path(root: str) -> str:
    return RemoteFS.join(lock_path(root), LOCK_OWNER)


# ----- small files ----------------------------------------------------------
def read_small(fs: RemoteFS, path: str) -> str | None:
    """A small text file's contents, or None when there is no such file.

    Read directly rather than looked for in a listing: many FTP servers leave
    dotfiles out of a plain LIST, and the marker would then always look
    missing. A read that fails on a file that *does* exist is an error, not
    an absence - treating a dropped connection as "no marker" would let a
    deploy roll the server back and then overwrite the real marker.
    """
    try:
        data = fs.read_range(path, 0, MAX_READ)
    except TransferError as exc:
        try:
            fs.stat(path)
        except TransferError:
            return None
        raise TransferError(f"{path} is there but could not be read: {exc}") from exc
    return data.decode("utf-8", errors="replace")


def write_small(fs: RemoteFS, path: str, text: str) -> None:
    """Write a small file under a scratch name, then rename it into place."""
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", newline="\n", suffix=".txt", delete=False
    )
    try:
        handle.write(text)
        handle.close()
        scratch = f"{path}.tmp-{uuid.uuid4().hex[:8]}"
        try:
            fs.upload(handle.name, scratch)
            fs.replace(scratch, path)
        except TransferError:
            try:
                fs.remove(scratch)
            except TransferError:
                pass
            raise
    finally:
        try:
            os.unlink(handle.name)
        except OSError:
            pass


def read_marker(fs: RemoteFS, root: str) -> DeployMarker | None:
    text = read_small(fs, marker_path(root))
    return DeployMarker.from_text(text) if text is not None else None


def write_marker(fs: RemoteFS, root: str, marker: DeployMarker) -> None:
    write_small(fs, marker_path(root), marker.to_text())


# ----- the lock ---------------------------------------------------------------
def take_lock(fs: RemoteFS, root: str, info: LockInfo) -> tuple[bool, LockInfo | None]:
    """Try to take the lock. (True, None) if taken, (False, holder) if not.

    ``mkdir`` is the atomic step - never ``makedirs``, which accepts a folder
    that is already there and would hand every caller the lock. A failed
    mkdir only counts as "someone holds it" when the lock folder can then be
    seen; a missing parent or a permission problem is an error.
    """
    path = lock_path(root)
    try:
        fs.mkdir(path)
    except TransferError as exc:
        try:
            fs.listdir(path)
        except TransferError:
            raise TransferError(f"Could not create {path}: {exc}") from exc
        try:
            text = read_small(fs, owner_path(root))
        except TransferError:
            text = None
        return False, LockInfo.from_text(text) if text else LockInfo()
    try:
        write_small(fs, owner_path(root), info.to_text())
    except TransferError:
        pass  # the lock is held all the same; it just goes unsigned
    return True, None


def release_lock(fs: RemoteFS, root: str) -> bool:
    """Remove the lock folder and whatever is in it. False if it stays."""
    path = lock_path(root)
    try:
        entries = fs.listdir(path)
    except TransferError:
        return True  # nothing there to release
    for entry in entries:
        if entry.is_dir:
            continue
        try:
            fs.remove(RemoteFS.join(path, entry.name))
        except TransferError:
            pass
    try:
        fs.rmdir(path)
    except TransferError:
        try:
            fs.listdir(path)
        except TransferError:
            return True  # gone after all
        return False
    return True


def peek_lock(fs: RemoteFS, root: str) -> LockInfo | None:
    """Who holds the lock, without taking or changing it. None: no lock there.

    A lock folder whose owner file is missing or unreadable is still a lock;
    it comes back as an empty ``LockInfo`` (which counts as stale).
    """
    try:
        fs.listdir(lock_path(root))
    except TransferError:
        return None
    try:
        text = read_small(fs, owner_path(root))
    except TransferError:
        text = None
    return LockInfo.from_text(text) if text else LockInfo()


def read_status(fs: RemoteFS, root: str) -> Status:
    """The marker and the lock, for showing - never raises, never writes.

    Unlike :func:`open_gate` this creates nothing (not even the folder) and
    takes no lock, so asking is always safe, however often. A marker that is
    there but cannot be read is an error, never "no marker": the caller would
    otherwise offer a first-time deploy over a server that has a record.
    """
    status = Status()
    try:
        status.marker = read_marker(fs, root)
    except (TransferError, OSError) as exc:
        status.error = str(exc) or exc.__class__.__name__
        return status
    try:
        holder = peek_lock(fs, root)
    except (TransferError, OSError):
        holder = None
    if holder is not None:
        status.locked, status.holder = True, holder
    return status


def refresh_lock(fs: RemoteFS, root: str, session: str) -> tuple[bool, LockInfo | None]:
    """Say a deploy is still running: stamp its lock with the time now.

    (True, None) when the lock is still this session's and was stamped.
    (False, holder) when it is not - broken by someone, and possibly taken by
    them since (``holder`` None: no lock there at all). Raises TransferError
    when the server cannot be asked; that says nothing about the lock, and
    the caller simply tries again later.
    """
    current = peek_lock(fs, root)
    if current is None or not current.held_by(session):
        return False, current
    write_small(fs, owner_path(root), replace(current, seen=now_iso()).to_text())
    return True, None


def _lock_lost(fs: RemoteFS, root: str, owner: str) -> tuple[bool, LockInfo | None]:
    """Whether a deploy that took the lock under ``owner`` has lost it since."""
    try:
        holder = peek_lock(fs, root)
    except (TransferError, OSError):
        return False, None  # cannot tell; finish as before
    if holder is None:
        return True, None
    # An unsigned lock is taken to be this deploy's: its owner file may just
    # not have been written (take_lock carries on without it).
    return bool(holder.session) and holder.session != owner, holder


# ----- one deploy, start and end -----------------------------------------------
def _same_lock(left: LockInfo, right: LockInfo) -> bool:
    def key(lock: LockInfo) -> tuple:
        return (lock.by, lock.at, lock.session, lock.seen)

    return key(left) == key(right)


def open_gate(
    fs: RemoteFS,
    root: str,
    info: LockInfo,
    *,
    break_lock: bool = False,
    break_expect: LockInfo | None = None,
) -> Gate:
    """Read the marker and take the lock. Never raises: errors go in the Gate.

    ``break_lock`` removes whatever lock is there first. Given
    ``break_expect`` - the holder somebody looked at when they decided to
    break it - it only does so if that is still the lock on the server: one
    read an hour ago must not break the lock a colleague took since. Then
    the lock is simply not taken, and the gate names whoever holds it now.
    """
    gate = Gate()
    try:
        fs.makedirs(root)  # a first deploy into a folder that is not there yet
    except TransferError:
        pass  # a real problem shows up as the lock failing below
    try:
        gate.marker = read_marker(fs, root)
    except (TransferError, OSError) as exc:
        gate.error = str(exc) or exc.__class__.__name__
        return gate
    try:
        if break_lock:
            current = peek_lock(fs, root) if break_expect is not None else None
            if break_expect is None or current is None or _same_lock(current, break_expect):
                release_lock(fs, root)
        gate.locked, gate.holder = take_lock(fs, root, info)
    except (TransferError, OSError) as exc:
        gate.locked = False
        gate.holder = None
        gate.error = str(exc) or exc.__class__.__name__
        gate.lock_refused = gate.marker is None and _listable(fs, root)
    return gate


def _listable(fs: RemoteFS, path: str) -> bool:
    try:
        fs.listdir(path)
    except TransferError:
        return False
    return True


def close_gate(
    fs: RemoteFS,
    root: str,
    *,
    marker: DeployMarker | None = None,
    removals: list | None = None,
    release: bool = True,
    owner: str = "",
    on_progress=None,
) -> Closed:
    """Finish a deploy: removals, then the marker, then the lock. Never raises.

    The marker is written only when every removal succeeded, so it never
    names a commit the server does not fully match; the next deploy then
    starts again from the marker that is there, and repeats the removals
    (deleting what is already gone is not an error). The lock is released
    whatever happened before it.

    Given ``owner`` (the session that took the lock), a deploy whose lock was
    broken meanwhile does none of that: someone else may be deploying now,
    and removing files, naming a commit or releasing the lock would all land
    on top of their deploy.
    """
    from mysql_runner.transfer.removal import delete_paths

    closed = Closed()
    if release and owner:
        lost, holder = _lock_lost(fs, root, owner)
        if lost:
            closed.lost = True
            closed.error = "the deploy lock was broken while this ran" + (
                f" - {holder.describe()} holds it now" if holder is not None else ""
            )
            return closed
    try:
        if removals:
            closed.removed, closed.failures = delete_paths(
                fs, list(removals), on_progress=on_progress
            )
        if marker is not None and not closed.failures:
            write_marker(fs, root, marker)
            closed.marker_written = True
    except (TransferError, OSError) as exc:
        closed.error = str(exc) or exc.__class__.__name__
    finally:
        if release:
            try:
                closed.released = release_lock(fs, root)
            except (TransferError, OSError) as exc:
                closed.error = closed.error or str(exc)
    return closed


# ----- the decision -------------------------------------------------------------
def relation(repo: str, marker: DeployMarker | None, new: str) -> str:
    """How ``new`` stands against what the server says it has. Calls git."""
    if marker is None:
        return FIRST
    return gitwatch.commit_relation(repo, marker.commit, new)


def decide(
    how: str,
    *,
    marker: DeployMarker | None,
    old: str,
    force: bool = False,
    compare_first: bool = True,
) -> tuple[str, str]:
    """(action, base) for a deploy: what to do, and which commit to diff from.

    ``old`` is the HEAD this copy saw before the commit - the only base there
    was before markers, and still the base for an ungated deploy. A first
    deploy (no marker) has no idea what the server holds, so "my previous HEAD
    to this one" would silently skip whatever an earlier failed deploy never
    sent: it compares the whole folder instead. A deploy with no base to diff
    from does the same.

    ``compare_first=False`` is for a one-off push of one commit into a folder
    nothing is armed to keep in sync: the user asked for that commit, not for
    the folder to be made to match, so it stays a diff from ``old``.
    """
    if how == gitwatch.SAME:
        return SKIP, ""
    if how == gitwatch.FORWARD and marker is not None:
        return DEPLOY, marker.commit
    if how in (gitwatch.BEHIND, gitwatch.DIVERGED) and marker is not None:
        # Forced, the diff is from what is live to what you have, which
        # puts exactly your commit on the server - a rollback, if behind.
        return (DEPLOY, marker.commit) if force else (BLOCK, "")
    if how == gitwatch.UNKNOWN:
        # The live commit is not in this repository, so there is nothing to
        # diff from: forced, the folder is compared with the server instead.
        return (FULL, "") if force else (BLOCK, "")
    if how == FIRST and compare_first:
        return FULL, ""
    # UNGATED, NO_GIT: as before markers.
    return (DEPLOY, old) if old else (FULL, "")


def block_reason(how: str, marker: DeployMarker | None) -> str:
    """Why a deploy was refused, in words to put in front of the user."""
    live = marker.describe() if marker is not None else "another commit"
    if how == gitwatch.BEHIND:
        return (
            f"The server is already at a newer commit, {live}. Deploying "
            "yours would put older files back. Pull first."
        )
    if how == gitwatch.DIVERGED:
        return (
            f"The server is at {live}, and your commit is on a different "
            "line of history - another branch, or work you have not merged. "
            "Deploying it would replace their changes. Pull and merge first."
        )
    return (
        f"The server is at {live}, which is not in your copy of the "
        "repository. Fetch or pull first, so Sitekeeper can check your "
        "commit includes it."
    )
