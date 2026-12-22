"""SFTP requests sent without waiting for each answer - and every answer read.

SFTP numbers its requests, so a client may send many and collect the replies
as they come. On a link with any latency that is the whole difference between
a fast client and a slow one: the wait is per *exchange*, not per request.

Paramiko does this inside ``put`` and ``get``, but not in a way this app can
use as it stands:

* **It loses write errors.** A pipelined ``SFTPFile`` files its requests under
  no owner, so when the handle is closed the replies still outstanding are
  read and thrown away. Everything under about 3 MB never has a single write
  checked. On a full disk, or an account over its quota, ``put`` returned
  success with half a file on the server - and an atomic upload then renamed
  that half over the live one. (``confirm=True`` papers over it with a stat,
  a round trip per file.)
* **It waits more than it has to.** A small download is a stat, an open, a
  read, a read to be told there is no more, and a close, one after the other;
  a small upload sets its timestamp by path afterwards. Here the stat and the
  first reads leave together, and the timestamp goes on the open handle along
  with the close.
* **It asks for a whole file at once.** Cancelling a large download left the
  server still sending all the rest of it down the same connection.

Everything runs on the calling thread. Nothing else may use the same
``SFTPClient`` meanwhile, which has always been the rule for these sessions.
"""

from __future__ import annotations

from collections import deque
from typing import Callable

from paramiko.sftp import (
    CMD_ATTRS,
    CMD_CLOSE,
    CMD_DATA,
    CMD_FSETSTAT,
    CMD_FSTAT,
    CMD_HANDLE,
    CMD_LSTAT,
    CMD_NAME,
    CMD_OPEN,
    CMD_OPENDIR,
    CMD_READ,
    CMD_READDIR,
    CMD_READLINK,
    CMD_STAT,
    CMD_STATUS,
    CMD_WRITE,
    SFTP_FLAG_CREATE,
    SFTP_FLAG_READ,
    SFTP_FLAG_TRUNC,
    SFTP_FLAG_WRITE,
    SFTPError,
    int64,
)
from paramiko.sftp_attr import SFTPAttributes

#: Bytes per read or write request. 32 KB is the size every server accepts.
REQUEST = 32 * 1024

#: Requests in flight when a transfer starts, and how far reads may grow from
#: there: one more for each answer, which doubles the window every round trip.
#: 512 reads are 16 MB, the size of the channel window they arrive through.
START_WINDOW = 64
READ_WINDOW = 512

#: Writes in flight. OpenSSH takes 2 MB unacknowledged, so more than twice
#: that would only be queued on this side.
WRITE_WINDOW = 128

#: Reads sent along with the question of how big the file is.
FIRST_READS = 8

#: Reads in flight for a file whose size the server does not know (/proc).
UNSIZED_WINDOW = 4

#: Symlinks looked up at once.
LINK_BATCH = 64


class Refused(Exception):
    """The server would not store part of a file."""

    def __init__(self, offset: int, cause: Exception) -> None:
        super().__init__(str(cause))
        self.offset = offset
        self.cause = cause


class Pipe:
    """Requests in flight on one session, and the answers so far.

    Paramiko hands each reply to the object its request was registered with,
    through ``_async_response``; that is the hook its own prefetch uses.
    """

    def __init__(self, sftp) -> None:
        self._sftp = sftp
        self._tags: dict[int, object] = {}
        self._replies: deque = deque()
        self._abandoned = False

    def __len__(self) -> int:
        """Answers still to be taken with :meth:`next`."""
        return len(self._tags) + len(self._replies)

    def send(self, tag: object, command: int, *args) -> None:
        number = self._sftp._async_request(self, command, *args)
        self._tags[number] = tag

    def ready(self) -> bool:
        """Whether :meth:`next` would have something without waiting."""
        return bool(self._replies) or self._sftp.sock.recv_ready()

    def next(self) -> tuple:
        """The next answer as (tag, kind, message), in order of arrival."""
        while not self._replies:
            self._sftp._read_response()
        return self._replies.popleft()

    def abandon(self) -> None:
        """Let go of what is still to come; the next request reads past it."""
        self._abandoned = True
        self._replies.clear()

    # ----- called by paramiko ---------------------------------------------
    def _async_response(self, kind, message, number) -> None:
        tag = self._tags.pop(number, None)
        if not self._abandoned:
            self._replies.append((tag, kind, message))

    def _check_exception(self) -> None:
        pass


def failure(sftp, kind: int, message) -> Exception | None:
    """The error a reply carries. None when it is a plain "done"."""
    if kind != CMD_STATUS:
        return SFTPError("The server sent an answer that does not fit the request.")
    try:
        sftp._convert_status(message)
    except Exception as exc:  # EOFError for end of file, IOError for the rest
        return exc
    return None


def _open(sftp, path: str, flags: int) -> bytes:
    kind, message = sftp._request(
        CMD_OPEN, sftp._adjust_cwd(path), flags, SFTPAttributes()
    )
    if kind != CMD_HANDLE:
        raise SFTPError("The server did not open the file.")
    return message.get_binary()


def _close_unasked(sftp, handle: bytes) -> None:
    """Close a handle without waiting to hear about it."""
    try:
        if not sftp.sock.closed:
            sftp._async_request(type(None), CMD_CLOSE, handle)
    except Exception:
        pass  # the session is gone, and the handle with it


# ----- sending ------------------------------------------------------------
def send(
    sftp,
    source,
    remote: str,
    *,
    total: int,
    start: int = 0,
    mtime: float | None = None,
    progress: Callable[[int, int], None] | None = None,
    confirmed: Callable[[int], None] | None = None,
) -> bool:
    """Write ``source`` (a binary file, positioned at ``start``) to ``remote``.

    Returns once the server has confirmed every write and the close. Raises
    :class:`Refused` if it turned any of them down, in which case whatever is
    on the server is not to be trusted, nor its size used to carry on from.

    That size is no guide after a lost connection either: with many writes in
    flight, one may have been refused and the ones behind it stored, and the
    refusal lost with the session. ``confirmed`` is told how much is known to
    be there in one piece, as that grows.

    ``mtime`` is set on the open handle, the way OpenSSH's own client does it.
    Returns False when the server would not: the date is not worth the file.
    """
    flags = SFTP_FLAG_WRITE | (
        SFTP_FLAG_READ if start else SFTP_FLAG_CREATE | SFTP_FLAG_TRUNC
    )
    handle = _open(sftp, remote, flags)
    pipe = Pipe(sftp)
    refused: list[Refused] = []
    stored: dict[int, int] = {}  # confirmed ahead of the bytes before it
    whole = start
    dated = True

    def collect() -> None:
        nonlocal whole, dated
        tag, kind, message = pipe.next()
        error = failure(sftp, kind, message)
        if tag is None:
            dated = error is None
            return
        offset, end = tag
        if error is not None:
            refused.append(Refused(offset, error))
        elif end > offset:
            stored[offset] = end
            while whole in stored:
                whole = stored.pop(whole)
            if confirmed is not None:
                confirmed(whole)

    closed = False
    sent = start
    try:
        if start:
            attributes = SFTPAttributes()
            attributes.st_size = start
            pipe.send((start, start), CMD_FSETSTAT, handle, attributes)
        while not refused:
            chunk = source.read(REQUEST)
            if not chunk:
                break
            after = sent + len(chunk)
            pipe.send((sent, after), CMD_WRITE, handle, int64(sent), chunk)
            sent = after
            while len(pipe) >= WRITE_WINDOW or (len(pipe) and pipe.ready()):
                collect()
            if progress is not None:
                progress(sent, total)
        if mtime is not None and 0 <= mtime < 2**32:
            attributes = SFTPAttributes()
            attributes.st_atime = attributes.st_mtime = int(mtime)
            pipe.send(None, CMD_FSETSTAT, handle, attributes)
        closed = True
        pipe.send((sent, sent), CMD_CLOSE, handle)
        while len(pipe):
            collect()
    except BaseException as exc:
        pipe.abandon()
        # Not after a timeout: the channel is full, and one more packet would
        # sit out the same wait again.
        if not closed and not isinstance(exc, TimeoutError):
            _close_unasked(sftp, handle)
        raise
    if refused:
        raise min(refused, key=lambda item: item.offset)
    return dated


# ----- fetching -----------------------------------------------------------
def fetch(
    sftp,
    remote: str,
    open_sink: Callable[[], object],
    *,
    start: int = 0,
    length: int = 0,
    progress: Callable[[int, int], None] | None = None,
) -> int:
    """Read ``remote`` from ``start``, for ``length`` bytes or to its end.

    ``open_sink`` returns a context manager with a ``write``; it is called
    once the server has opened the file, so a file that is not there leaves
    nothing behind here. Bytes are written strictly in order, which is what
    lets a partial copy's size say how much of it is good. Returns how many
    were written.
    """
    handle = _open(sftp, remote, SFTP_FLAG_READ)
    pipe = Pipe(sftp)
    try:
        with open_sink() as sink:
            return _fetch(sftp, handle, pipe, sink.write, start, length, progress)
    except TimeoutError:
        handle = b""
        raise
    finally:
        pipe.abandon()
        if handle:
            _close_unasked(sftp, handle)


def _fetch(sftp, handle, pipe, write, start, length, progress) -> int:
    size: int | None = None  # None until the server says; 0 when it cannot
    end_of_file: int | None = None
    position = asked = start
    window = START_WINDOW
    early: dict[int, bytes] = {}  # arrived ahead of its turn

    def ask(offset: int, count: int) -> None:
        pipe.send((offset, count), CMD_READ, handle, int64(offset), count)

    pipe.send(None, CMD_FSTAT, handle)
    while True:
        goals = [goal for goal in (size, end_of_file) if goal is not None]
        if size == 0 and end_of_file is None:
            goals = []  # a size of nought is also what /proc says: read on
        elif size == 0:
            goals = [end_of_file]
        if length:
            goals.append(start + length)
        if goals and position >= min(goals):
            return position - start

        if size is None:
            stop = start + FIRST_READS * REQUEST
        elif size == 0:
            stop = asked + REQUEST
            window = UNSIZED_WINDOW
        else:
            stop = size
        if length:
            stop = min(stop, start + length)
        while end_of_file is None and asked < stop and len(pipe) < window:
            count = min(REQUEST, stop - asked)
            ask(asked, count)
            asked += count
            if size == 0:
                stop = asked + REQUEST
                if length:
                    stop = min(stop, start + length)
        if not len(pipe):
            raise SFTPError("The file changed on the server while it was read.")

        tag, kind, message = pipe.next()
        if tag is None:
            attributes = (
                SFTPAttributes._from_msg(message) if kind == CMD_ATTRS else None
            )
            size = int((attributes and attributes.st_size) or 0)
            continue
        offset, count = tag
        data = message.get_string() if kind == CMD_DATA else b""
        if not data:
            error = failure(sftp, kind, message) if kind != CMD_DATA else EOFError()
            if not isinstance(error, EOFError):
                raise error or SFTPError("The server answered a read with nothing.")
            end_of_file = min(offset, end_of_file if end_of_file is not None else offset)
            continue
        early[offset] = data
        window = min(READ_WINDOW, window + 1)
        after = offset + len(data)
        if len(data) < count and (not size or after < size):
            ask(after, count - len(data))  # a short read is not the end
        while position in early:
            chunk = early.pop(position)
            write(chunk)
            position += len(chunk)
            if progress is not None:
                progress(position, size or 0)


# ----- asking about paths -------------------------------------------------
def lstat_ahead(sftp, path: str) -> Callable[[], object]:
    """Ask about ``path`` now; the returned call waits for the answer."""
    pipe = Pipe(sftp)
    pipe.send(None, CMD_LSTAT, sftp._adjust_cwd(path))

    def answer():
        _tag, kind, message = pipe.next()
        if kind != CMD_ATTRS:
            raise failure(sftp, kind, message) or SFTPError("Expected attributes.")
        return SFTPAttributes._from_msg(message)

    return answer


def list_dirs(sftp, paths: list[str]) -> list:
    """List several directories at once.

    One result per path, in order: its attributes (as ``listdir_attr`` gives
    them), or the exception that directory earned.
    """
    found = _list_together(sftp, paths)
    if len(paths) > 1:
        for index, result in enumerate(found):
            # No errno: neither "not there" nor "not allowed", so perhaps only
            # more folders than the server will hold open. On its own, then.
            if isinstance(result, OSError) and result.errno is None:
                found[index] = _list_together(sftp, [paths[index]])[0]
    return found


def _list_together(sftp, paths: list[str]) -> list:
    found: list = [[] for _path in paths]
    handles: dict[int, bytes] = {}
    waiting = [0] * len(paths)
    ended: set[int] = set()
    pipe = Pipe(sftp)

    def ask(index: int) -> None:
        waiting[index] += 1
        pipe.send((index, False), CMD_READDIR, handles[index])

    for index, path in enumerate(paths):
        pipe.send((index, True), CMD_OPENDIR, sftp._adjust_cwd(path))
    try:
        while len(pipe):
            (index, opening), kind, message = pipe.next()
            if opening:
                if kind != CMD_HANDLE:
                    found[index] = failure(sftp, kind, message) or SFTPError("No handle.")
                    continue
                handles[index] = message.get_binary()
                # Two: the names, and the "no more" that nearly always follows.
                ask(index)
                ask(index)
                continue
            waiting[index] -= 1
            error: Exception | None = None
            if kind == CMD_NAME:
                try:
                    names = _names(message)
                except Exception as exc:  # a name that is not UTF-8, above all
                    error = exc
                else:
                    if not isinstance(found[index], Exception):
                        found[index].extend(names)
            else:
                error = failure(sftp, kind, message)
            if error is None and index not in ended:
                ask(index)
                continue
            if error is not None:
                ended.add(index)
                if not isinstance(error, EOFError):
                    found[index] = error
            # Replies may overtake each other: "no more" is only the end once
            # every other question about this folder has been answered.
            if not waiting[index]:
                _close_unasked(sftp, handles.pop(index))
    except BaseException:
        pipe.abandon()
        raise
    return found


def _names(message) -> list:
    """The entries in one page of a listing."""
    names = []
    for _name in range(message.get_int()):
        name, long_name = message.get_text(), message.get_text()
        attributes = SFTPAttributes._from_msg(message, name, long_name)
        if name not in (".", ".."):
            names.append(attributes)
    return names


def read_links(sftp, paths: list[str]) -> list[tuple]:
    """(attributes of what it points to or None, target) for each symlink."""
    found: list[list] = [[None, ""] for _path in paths]
    for first in range(0, len(paths), LINK_BATCH):
        pipe = Pipe(sftp)
        for index in range(first, min(first + LINK_BATCH, len(paths))):
            path = sftp._adjust_cwd(paths[index])
            pipe.send(index, CMD_STAT, path)
            pipe.send(index, CMD_READLINK, path)
        while len(pipe):
            index, kind, message = pipe.next()
            if kind == CMD_ATTRS:
                found[index][0] = SFTPAttributes._from_msg(message)
            elif kind == CMD_NAME and message.get_int() == 1:
                found[index][1] = message.get_string().decode("utf-8", "replace")
    return [tuple(item) for item in found]
