"""SFTP backend built on Paramiko.

Host keys live in %APPDATA%\\Sitekeeper\\known_hosts. A key that has *changed*
always aborts the connection; a key never seen before is either recorded
silently or handed back as a question, depending on whether there is anybody
there to ask - see ``transfer/hostkeys.py``.

Authentication is whatever the account actually uses: a password, a key file
(with the stored password serving as its passphrase), an SSH agent, or the keys
in ``~/.ssh``. The agent is the one that used to be missing entirely, which
meant anyone who never types a password could not connect at all.

The server need not be reachable directly, either. A connection can go through
a jump host - another stored profile, so its credentials are already in the
vault - or through a ProxyCommand, which is how anything stranger gets in.

SFTP rides on SSH, so this backend can do everything the protocol allows and
then some: permissions, symlinks, timestamps, atomic renames, and running
commands on the server for the archive, search and disk-usage tools.
"""

from __future__ import annotations

import os
import socket
import stat
import time
from dataclasses import dataclass

from mysql_runner.transfer import hostkeys
from mysql_runner.transfer.base import (
    CHUNK,
    Capability,
    ExecResult,
    ProgressCallback,
    RemoteEntry,
    RemoteFS,
    RemoteStat,
    RemoteStream,
    ShellChannel,
    TransferError,
    WriteRefused,
)
from mysql_runner.transfer.sshagent import open_agent


@dataclass(frozen=True)
class JumpHost:
    """A bastion to reach the real server through.

    Plain data rather than a profile, so it crosses threads with the rest of a
    connection spec and so the backends stay clear of the storage layer.
    """

    host: str
    port: int = 22
    username: str = ""
    password: str = ""
    private_key_path: str = ""
    use_agent: bool = True
    label: str = ""


#: Timeout for the TCP/handshake phase, in seconds.
TIMEOUT = 20

#: How long to wait for one read from a streaming command before giving the
#: caller a turn (it may want to stop, or update a UI).
STREAM_POLL = 0.2

#: Seconds allowed for the "can this account run commands at all" probe, and
#: for the "is this session still there" one.
PROBE_TIMEOUT = 6.0

#: How long the SFTP channel may hear *nothing at all* before a read gives
#: up, in seconds. Paramiko sets no read timeout, so a session that stops
#: answering - a dropped link the TCP stack has not noticed, or a channel
#: whose replies went astray - blocks its caller forever. Since that caller
#: is usually the worker thread, and the worker thread is what serves the
#: whole tab, "forever" meant a tab that quietly stopped doing anything at
#: all until it was closed and reopened. A failure is recoverable; a hang is
#: not - alive() then reports the session dead and it is reopened. This is
#: idle time, not total time: a transfer of any size keeps resetting it, so
#: it is generous enough that only a genuinely silent server trips it.
IDLE_TIMEOUT = 120.0

#: SSH channel window for the SFTP session. Paramiko's default (2 MB) caps
#: how much data may be in flight unacknowledged, which throttles transfers
#: badly on anything with real latency - the single biggest reason uploads
#: here used to lose to WinSCP on the same link.
WINDOW_SIZE = 16 * 1024 * 1024

#: Directories listed at once when a whole tree is walked. Each costs the
#: server an open handle, and they are capped somewhere around a thousand.
WALK_BATCH = 32

#: Used whenever an operation arrives with no live session.
NOT_CONNECTED = "Not connected."


class SFTPUnavailable(RuntimeError):
    """Raised when the SSH library is missing from this build."""


def import_paramiko():
    """Import Paramiko lazily so builds without it still start."""
    try:
        import paramiko  # noqa: PLC0415 - deliberately deferred
    except ImportError as exc:  # pragma: no cover - depends on the build
        raise SFTPUnavailable(
            "The SSH library (Paramiko) is not available in this build, so "
            "SFTP connections cannot be opened."
        ) from exc
    return paramiko


def driver_available() -> bool:
    """Whether SFTP connections are possible in this build."""
    try:
        import_paramiko()
    except SFTPUnavailable:
        return False
    return True


#: What SFTP-over-SSH can do beyond plain file transfer.
_CAPABILITIES = frozenset(
    {
        Capability.EXEC,
        Capability.CHMOD,
        Capability.SYMLINK,
        Capability.SET_MTIME,
    }
)


class _ChannelStream(RemoteStream):
    """Output of a running remote command, read as it arrives."""

    def __init__(self, channel, command: str) -> None:
        self._channel = channel
        self._command = command
        channel.settimeout(STREAM_POLL)

    def read_text(self, timeout: float = STREAM_POLL) -> str:
        chunks: list[bytes] = []
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if self._channel.recv_ready():
                chunks.append(self._channel.recv(CHUNK))
            elif self._channel.recv_stderr_ready():
                chunks.append(self._channel.recv_stderr(CHUNK))
            elif chunks or time.monotonic() >= deadline:
                break
            else:
                time.sleep(0.02)
        if not chunks:
            return ""
        return b"".join(chunks).decode("utf-8", errors="replace")

    def active(self) -> bool:
        channel = self._channel
        if channel is None:
            return False
        if channel.recv_ready() or channel.recv_stderr_ready():
            return True
        return not channel.exit_status_ready()

    def close(self) -> None:
        channel, self._channel = self._channel, None
        if channel is None:
            return
        try:
            channel.close()
        except Exception:
            pass


class _ShellStream(_ChannelStream, ShellChannel):
    """An interactive shell channel."""

    def send(self, data: str) -> None:
        channel = self._channel
        if channel is None:
            raise TransferError("The shell has closed.")
        try:
            channel.send(data.encode("utf-8"))
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc

    def resize(self, width: int, height: int) -> None:
        channel = self._channel
        if channel is None:
            return
        try:
            channel.resize_pty(width=max(20, width), height=max(5, height))
        except Exception:
            pass


class SFTPFileSystem(RemoteFS):
    """SFTP-over-SSH remote filesystem."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        *,
        private_key_path: str = "",
        use_agent: bool = True,
        use_default_keys: bool = False,
        host_key_mode: str = hostkeys.AUTO,
        jump: "JumpHost | None" = None,
        proxy_command: str = "",
        require_sftp: bool = True,
    ) -> None:
        self._host = host
        self._port = port or 22
        #: False for an SSH connection: the login is the point, and a server
        #: that gives the account a shell but runs no SFTP subsystem for it -
        #: a router, a switch, a locked-down box - is still a server it can
        #: open. The file operations then fail with NOT_CONNECTED, the way
        #: they would on any session that has none.
        self._require_sftp = require_sftp
        self._username = username
        self._password = password
        self._key_path = private_key_path
        self._use_agent = use_agent
        self._use_default_keys = use_default_keys
        self._host_key_mode = host_key_mode
        self._jump = jump
        self._proxy_command = proxy_command
        self._client = None
        self._sftp = None
        self._jump_client = None   # the bastion, when connecting through one
        self._proxy_sock = None    # a ProxyCommand's process, when there is one
        self._posix_rename = True  # Until a server says otherwise.
        self._caps = _CAPABILITIES  # Narrowed by the probe in connect().
        self._dates_handles = True  # until the server turns one down

    # ----- lifecycle ------------------------------------------------------
    def connect(self) -> str:
        paramiko = import_paramiko()
        sock = self._open_route(paramiko)
        try:
            client = open_ssh_client(
                paramiko,
                host=self._host,
                port=self._port,
                username=self._username,
                password=self._password,
                key_path=self._key_path,
                use_agent=self._use_agent,
                use_default_keys=self._use_default_keys,
                host_key_mode=self._host_key_mode,
                sock=sock,
            )
        except BaseException:
            self._close_route()
            raise

        transport = client.get_transport()
        try:
            if transport is None:
                raise TransferError("The SSH transport closed during login.")
            try:
                self._sftp = paramiko.SFTPClient.from_transport(
                    transport, window_size=WINDOW_SIZE
                )
            except (paramiko.SSHException, OSError, EOFError):
                if self._require_sftp:
                    raise
                self._sftp = None
            if self._sftp is None and self._require_sftp:
                raise TransferError("The server refused to open an SFTP session.")
            if self._sftp is not None:
                channel = self._sftp.get_channel()
                if channel is not None:
                    channel.settimeout(IDLE_TIMEOUT)
        except TransferError:
            client.close()
            raise
        except (paramiko.SSHException, OSError, EOFError) as exc:
            client.close()
            raise TransferError(_describe(exc)) from exc

        self._client = client
        banner = transport.remote_version or ""
        if self._sftp is None:
            # A shell-only login: running commands is all this session does.
            self._caps = (
                frozenset({Capability.EXEC}) if self._shell_works() else frozenset()
            )
            return f"SSH connected to {self._host}:{self._port}. {banner}".strip()
        self._caps = _CAPABILITIES
        if not self._shell_works():
            self._caps = _CAPABILITIES - {Capability.EXEC}
        return f"SFTP connected to {self._host}:{self._port}. {banner}".strip()

    # ----- getting there --------------------------------------------------
    def _open_route(self, paramiko):
        """The socket the SSH session runs over, or None to dial directly."""
        if self._proxy_command:
            command = (
                self._proxy_command
                .replace("%h", self._host)
                .replace("%p", str(self._port))
                .replace("%r", self._username or "")
            )
            try:
                self._proxy_sock = paramiko.ProxyCommand(command)
            except Exception as exc:
                raise TransferError(
                    f"The proxy command could not be started: {_describe(exc)}"
                ) from exc
            return self._proxy_sock
        if self._jump is None:
            return None
        return self._open_jump(paramiko)

    def _open_jump(self, paramiko):
        """Log in to the bastion, then ask it to reach the real server.

        ``direct-tcpip`` is the same thing OpenSSH's ``-J`` does: the bastion
        opens the second connection on our behalf and hands back a channel that
        behaves like a socket, so the SSH session to the real server is end to
        end and the bastion never sees its traffic in the clear.
        """
        jump = self._jump
        try:
            self._jump_client = open_ssh_client(
                paramiko,
                host=jump.host,
                port=jump.port or 22,
                username=jump.username,
                password=jump.password,
                key_path=jump.private_key_path,
                use_agent=jump.use_agent,
                use_default_keys=False,
                host_key_mode=self._host_key_mode,
                sock=None,
            )
        except TransferError as exc:
            where = jump.label or f"{jump.host}:{jump.port or 22}"
            raise TransferError(f"Jump host {where}: {exc}") from exc
        transport = self._jump_client.get_transport()
        if transport is None:
            raise TransferError("The jump host closed its connection.")
        try:
            return transport.open_channel(
                "direct-tcpip", (self._host, self._port), ("127.0.0.1", 0)
            )
        except Exception as exc:
            where = jump.label or jump.host
            raise TransferError(
                f"{where} would not open a connection to {self._host}:"
                f"{self._port}: {_channel_reason(exc)}"
            ) from exc

    def _close_route(self) -> None:
        """Close the bastion or proxy process, if there was one."""
        for attribute in ("_jump_client", "_proxy_sock"):
            handle = getattr(self, attribute, None)
            setattr(self, attribute, None)
            if handle is None:
                continue
            try:
                handle.close()
            except Exception:
                pass

    def _shell_works(self) -> bool:
        """Whether this account may actually run commands.

        Plenty of hosting accounts are SFTP-only: the file transfer works but
        every exec request is refused. One cheap probe at connect time is what
        lets the UI hide the server-side tools instead of offering buttons that
        fail when pressed.
        """
        try:
            return self.exec_command("printf mrok", timeout=PROBE_TIMEOUT).ok
        except TransferError:
            return False
        except Exception:
            return False

    def close(self) -> None:
        if self._sftp is not None:
            try:
                self._sftp.close()
            except Exception:
                pass
            self._sftp = None
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None
        self._close_route()

    def _require(self):
        if self._sftp is None:
            raise TransferError(NOT_CONNECTED)
        return self._sftp

    def _require_client(self):
        if self._client is None:
            raise TransferError(NOT_CONNECTED)
        return self._client

    def alive(self) -> bool:
        """Whether the SSH session still answers.

        The transport flag flips the moment Paramiko's reader thread sees the
        connection die, so the common case costs nothing; the ``realpath``
        round trip catches a session that is up but no longer serving SFTP.
        A shell-only session never had SFTP, so the transport is its answer.
        """
        client, sftp = self._client, self._sftp
        if client is None:
            return False
        if sftp is None and self._require_sftp:
            return False
        transport = client.get_transport()
        if transport is None or not transport.is_active():
            return False
        if sftp is None:
            return True
        # Not the two minutes a transfer may wait: a link that went without a
        # word (a changed network, a closed lid) is what this is asked about,
        # and logging in again costs far less than waiting it out.
        channel = sftp.get_channel()
        usual = channel.gettimeout()
        try:
            channel.settimeout(min(PROBE_TIMEOUT, usual or PROBE_TIMEOUT))
            sftp.normalize(".")
            channel.settimeout(usual)
        except Exception as exc:
            self._failed(exc)
            return False
        return True

    # ----- capabilities ---------------------------------------------------
    def capabilities(self) -> frozenset[Capability]:
        return self._caps

    def supports_resume(self) -> bool:
        """Always: seeking a handle is part of the protocol, not an extension."""
        return True

    def _failed(self, exc: Exception) -> TransferError:
        """What to raise for ``exc`` - and the end of a session that went quiet.

        A wait given up on may have stopped in the middle of a reply, and the
        rest of it would be read as the start of the next one. Closed, the
        session is seen to be dead at once and replaced.
        """
        if isinstance(exc, TimeoutError) and self._sftp is not None:
            try:
                self._sftp.close()
            except Exception:
                pass
        return TransferError(_describe(exc))

    # ----- navigation -----------------------------------------------------
    def home(self) -> str:
        sftp = self._require()
        try:
            return sftp.normalize(".")
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc

    def listdir(self, path: str) -> list[RemoteEntry]:
        listing = self._list_many([path or "/"])[0]
        if isinstance(listing, Exception):
            raise TransferError(_describe(listing)) from listing
        return listing

    def _list_many(self, paths: list[str]) -> list:
        """List directories together: their entries, or why one would not be."""
        from mysql_runner.transfer import sftp_pipe

        sftp = self._require()
        try:
            listings = sftp_pipe.list_dirs(sftp, paths)
            # Resolve symlinks so a link to a directory is navigable, and show
            # where it points - a release symlink is the whole story of a
            # deploy. All of them in one go: a node_modules/.bin has hundreds.
            links = [
                self.join(path, attr.filename)
                for path, attrs in zip(paths, listings)
                if not isinstance(attrs, Exception)
                for attr in attrs
                if stat.S_ISLNK(attr.st_mode or 0)
            ]
            resolved = dict(zip(links, sftp_pipe.read_links(sftp, links)))
        except Exception as exc:
            raise self._failed(exc) from exc
        return [
            attrs
            if isinstance(attrs, Exception)
            else sorted(
                (
                    _entry_from_attr(
                        attr, resolved.get(self.join(path, attr.filename))
                    )
                    for attr in attrs
                ),
                key=lambda e: (not e.is_dir, e.name.lower()),
            )
            for path, attrs in zip(paths, listings)
        ]

    def walk(self, path: str, *, follow_links: bool = False):
        """The base class's walk, listing many directories per round trip.

        Same contract: a directory the caller takes out of ``entries`` is not
        entered, which holds because children are only queued once the caller
        has come back for more.
        """
        stack = [path]
        seen: set[str] = set()
        while stack:
            batch: list[str] = []
            while stack and len(batch) < WALK_BATCH:
                current = stack.pop()
                if current not in seen:
                    seen.add(current)
                    batch.append(current)
            for current, entries in zip(batch, self._list_many(batch)):
                if isinstance(entries, Exception):
                    raise TransferError(
                        f"{current}: {_describe(entries)}"
                    ) from entries
                yield current, entries
                stack.extend(
                    self.join(current, entry.name)
                    for entry in entries
                    if entry.is_dir and (follow_links or not entry.is_link)
                )

    def stat(self, path: str) -> RemoteStat:
        # lstat first, and follow only actual links: one round trip per file
        # instead of two, which the transfer queue pays for every overwrite.
        sftp = self._require()
        try:
            attr = sftp.lstat(path)
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc
        return self._stat_from(path, attr)

    def stat_ahead(self, path: str):
        from mysql_runner.transfer import sftp_pipe

        try:
            answer = sftp_pipe.lstat_ahead(self._require(), path)
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc

        def collect() -> RemoteStat | None:
            try:
                return self._stat_from(path, answer())
            except Exception as exc:
                if isinstance(exc, OSError) and not isinstance(
                    exc, (TimeoutError, ConnectionError)
                ):
                    return None  # the server's own answer: not there
                # No answer is not that one: a file about to be replaced
                # would go without a backup.
                raise self._failed(exc) from exc

        return collect

    def _stat_from(self, path: str, attr) -> RemoteStat:
        is_link = stat.S_ISLNK(attr.st_mode or 0)
        if is_link:
            try:
                attr = self._require().stat(path)
            except Exception:
                pass  # dangling link: report the link itself
        mode = attr.st_mode or 0
        return RemoteStat(
            path=path,
            is_dir=stat.S_ISDIR(mode),
            size=int(attr.st_size or 0),
            modified=float(attr.st_mtime) if attr.st_mtime else None,
            mode=stat.S_IMODE(mode) if mode else None,
            is_link=is_link,
            link_target=self._read_link(path) if is_link else "",
            owner=str(attr.st_uid) if attr.st_uid is not None else "",
            group=str(attr.st_gid) if attr.st_gid is not None else "",
        )

    def _read_link(self, path: str) -> str:
        """Where a link points, or "" - never a reason to fail a stat."""
        try:
            return self._require().readlink(path) or ""
        except Exception:
            return ""

    def read_range(self, remote: str, offset: int = 0, length: int = 0) -> bytes:
        """Seek and read: the end of a log costs what the start would."""
        from mysql_runner.transfer import sftp_pipe

        sftp = self._require()
        buffer = bytearray()
        try:
            sftp_pipe.fetch(
                sftp,
                remote,
                lambda: _Tap(buffer.extend),
                start=max(0, int(offset)),
                length=max(0, int(length or 0)),
            )
        except Exception as exc:
            raise self._failed(exc) from exc
        return bytes(buffer)

    # ----- mutations ------------------------------------------------------
    def mkdir(self, path: str) -> None:
        try:
            self._require().mkdir(path)
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc

    def remove(self, path: str) -> None:
        try:
            self._require().remove(path)
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc

    def rmdir(self, path: str) -> None:
        try:
            self._require().rmdir(path)
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc

    def rename(self, source: str, target: str) -> None:
        try:
            self._require().rename(source, target)
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc

    def replace(self, source: str, target: str) -> None:
        """Rename over an existing file, atomically where the server allows it.

        OpenSSH's ``posix-rename`` extension replaces the target in one step,
        which is what makes an atomic upload atomic. Servers without it fall
        back to unlink-then-rename.
        """
        sftp = self._require()
        if self._posix_rename:
            try:
                sftp.posix_rename(source, target)
                return
            except Exception:
                # Either the extension is missing or this server refused it;
                # do not pay for the attempt again on this connection.
                self._posix_rename = False
        super().replace(source, target)

    def chmod(self, path: str, mode: int) -> None:
        try:
            self._require().chmod(path, mode & 0o7777)
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc

    def readlink(self, path: str) -> str:
        try:
            return self._require().readlink(path) or ""
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc

    def symlink(self, target: str, link_path: str) -> None:
        try:
            self._require().symlink(target, link_path)
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc

    def set_mtime(self, path: str, mtime: float) -> None:
        try:
            self._require().utime(path, (mtime, mtime))
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc

    # ----- transfers ------------------------------------------------------
    def dates_uploads(self) -> bool:
        return self._dates_handles

    def download(
        self,
        remote: str,
        local: str,
        progress: ProgressCallback | None = None,
        *,
        resume_from: int = 0,
        keep_partial: bool = False,
    ) -> None:
        from mysql_runner.transfer import sftp_pipe

        sftp = self._require()
        start = max(0, resume_from)
        try:
            sftp_pipe.fetch(
                sftp,
                remote,
                lambda: _open_at(local, start),
                start=start,
                progress=progress,
            )
        except Exception as exc:
            if not keep_partial:
                try:
                    os.unlink(local)
                except OSError:
                    pass
            raise self._failed(exc) from exc

    def upload(
        self,
        local: str,
        remote: str,
        progress: ProgressCallback | None = None,
        *,
        resume_from: int = 0,
        mtime: float | None = None,
    ) -> None:
        """Send one file. Returns once the server has confirmed all of it.

        Not Paramiko's ``put``, which does not notice a write the server
        turned down - see ``sftp_pipe``. Asking for its size check instead
        would cost a round trip per file, a seventh of the entire deploy on a
        tree of small ones; here the confirmation is in the replies that come
        back anyway. Anyone who wants the file read back and compared has
        *Verify uploads*.
        """
        from mysql_runner.transfer import sftp_pipe

        sftp = self._require()
        start = stored = max(0, resume_from)

        def confirmed(offset: int) -> None:
            nonlocal stored
            stored = offset

        try:
            total = os.path.getsize(local)
            if start and start >= total:
                if mtime is None:
                    return  # everything is already there
                start = total  # except the date, which goes last
            with open(local, "rb") as source:
                source.seek(start)
                dated = sftp_pipe.send(
                    sftp,
                    source,
                    remote,
                    total=total,
                    start=start,
                    mtime=mtime,
                    progress=progress,
                    confirmed=confirmed,
                )
            if not dated:
                self._dates_handles = False  # by name, then: see set_mtime
        except sftp_pipe.Refused as exc:
            error: TransferError = WriteRefused(_refusal(exc))
            error.stored = stored
            raise error from exc
        except Exception as exc:
            error = self._failed(exc)
            error.stored = stored
            raise error from exc

    def stream_download(self, remote: str, sink, progress=None) -> int:
        """Read a remote file straight through, without keeping a copy."""
        from mysql_runner.transfer import sftp_pipe

        sftp = self._require()
        try:
            return sftp_pipe.fetch(sftp, remote, lambda: _Tap(sink), progress=progress)
        except Exception as exc:
            raise self._failed(exc) from exc

    # ----- running commands ----------------------------------------------
    def exec_command(self, command: str, *, timeout: float = 60.0) -> ExecResult:
        client = self._require_client()
        try:
            _stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
            out = stdout.read().decode("utf-8", errors="replace")
            err = stderr.read().decode("utf-8", errors="replace")
            status = stdout.channel.recv_exit_status()
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc
        return ExecResult(command=command, exit_status=status, stdout=out, stderr=err)

    def exec_stream(self, command: str) -> RemoteStream:
        client = self._require_client()
        transport = client.get_transport()
        if transport is None:
            raise TransferError(NOT_CONNECTED)
        try:
            channel = transport.open_session(timeout=TIMEOUT)
            channel.exec_command(command)
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc
        return _ChannelStream(channel, command)

    def open_shell(self, *, width: int = 120, height: int = 32) -> ShellChannel:
        client = self._require_client()
        try:
            channel = client.invoke_shell(term="xterm", width=width, height=height)
        except Exception as exc:
            raise TransferError(_describe(exc)) from exc
        return _ShellStream(channel, "shell")


def open_ssh_client(
    paramiko,
    *,
    host: str,
    port: int,
    username: str,
    password: str,
    key_path: str = "",
    use_agent: bool = True,
    use_default_keys: bool = False,
    host_key_mode: str = hostkeys.AUTO,
    sock=None,
):
    """Log in to one SSH server and return the connected client.

    Shared by the session itself and by its jump host, which needs exactly the
    same treatment - known hosts, agent, key file, password - and used to have
    none of it because there was no jump host.

    Paramiko builds its own ``Agent()`` only when ``client._agent`` is still
    None, so assigning one is how the keys from *every* agent on this machine
    get offered, including the Windows one Paramiko cannot reach by itself.
    """
    client = paramiko.SSHClient()
    try:
        hostkeys.load_into(client.get_host_keys())
    except (OSError, UnicodeDecodeError, paramiko.SSHException):
        # A corrupt known_hosts must not lock somebody out of their own
        # servers; it is written afresh with the next key to go into it.
        pass
    client.set_missing_host_key_policy(hostkeys.policy(host_key_mode))

    agent = open_agent() if use_agent else None
    if agent is not None:
        client._agent = agent  # noqa: SLF001 - Paramiko's own extension point
    if not (key_path or password or agent or use_default_keys):
        # Asked before dialling, because Paramiko's own answer to this is
        # "No authentication methods available", which describes the library's
        # position rather than the user's problem - and it costs a round trip
        # to arrive at.
        raise TransferError(
            f"{username or 'This connection'} has nothing to log in with: no "
            "password, no private key, and no SSH agent running. Set one in "
            "the connection's settings, or start your agent and add the key."
        )

    kwargs: dict[str, object] = {
        "hostname": host,
        "port": port,
        "username": username,
        "timeout": TIMEOUT,
        "allow_agent": bool(use_agent),
        "look_for_keys": bool(use_default_keys),
        "transport_factory": _prompt_transport,
    }
    if sock is not None:
        kwargs["sock"] = sock
    if key_path:
        kwargs["key_filename"] = key_path
        # A passphrase-protected key reuses the stored password field.
        if password:
            kwargs["passphrase"] = password
    elif password:
        # Only when there is one: passing an empty password spends an
        # authentication attempt that cannot succeed, and servers with a low
        # MaxAuthTries then refuse the agent key that would have worked.
        kwargs["password"] = password

    try:
        try:
            client.connect(**kwargs)  # type: ignore[arg-type]
        except BaseException:
            # The session it had begun stays open otherwise, and logged in at
            # the server's end, for as long as Sitekeeper runs.
            client.close()
            raise
    except paramiko.BadHostKeyException as exc:
        _discard_agent(agent)
        raise TransferError(
            f"The host key for {host} does not match the one recorded the "
            "last time you connected. If this server was legitimately "
            "rekeyed, forget its old key in the connection's settings and "
            "connect again; if it was not, do not connect."
        ) from exc
    except hostkeys.HostKeyUnknown:
        _discard_agent(agent)
        raise  # the caller decides whether to trust it
    except paramiko.AuthenticationException as exc:
        _discard_agent(agent)
        raise TransferError(_auth_failure(username, key_path, password, agent, use_default_keys)) from exc
    except paramiko.SSHException as exc:
        _discard_agent(agent)
        if "no authentication methods" in str(exc).lower():
            # The same problem as above, reached by a different road: every
            # credential offered was rejected before it could be tried.
            raise TransferError(
                _auth_failure(username, key_path, password, agent, use_default_keys)
            ) from exc
        raise TransferError(_describe(exc)) from exc
    except (OSError, EOFError) as exc:  # EOFError: hung up on mid-handshake
        _discard_agent(agent)
        raise TransferError(_describe(exc)) from exc
    return client


def _discard_agent(agent) -> None:
    """Close an agent opened for a login that did not happen."""
    if agent is None:
        return
    try:
        agent.close()
    except Exception:
        pass


def _auth_failure(
    username: str, key_path: str, password: str, agent, use_default_keys: bool
) -> str:
    """Say what was actually offered, because "Authentication failed" does not.

    Three different problems used to arrive under one sentence: the wrong
    password, a key the server does not have, and an agent that is not running.
    Naming what was tried turns each of them into something to go and check.
    """
    tried = []
    if key_path:
        tried.append(f"the key file {os.path.basename(key_path)}")
    if agent is not None:
        tried.append(f"keys from your SSH agent - {agent.describe()}")
    if use_default_keys:
        tried.append("the keys in ~/.ssh")
    if password and not key_path:
        tried.append("the stored password")
    if not tried:
        return (
            f"{username or 'This account'} was refused, and there was nothing "
            "to offer: no password, no key file, and no SSH agent running. "
            "Set a password or a private key in the connection's settings, or "
            "start your agent and add the key."
        )
    return (
        f"{username or 'That account'} was refused. Tried "
        + ", ".join(tried)
        + "."
    )


def _prompt_transport(sock, **kwargs):
    """A Transport that sends small packets at once.

    The socket's default is to hold a small packet back until the one before
    it is acknowledged. SFTP is made of small packets that somebody is waiting
    on, so on every file that was a whole round trip of nothing, and several
    more in every login. A jump host or a proxy command is not a socket, and
    has no such setting.
    """
    transport = import_paramiko().Transport(sock, **kwargs)
    if isinstance(transport.sock, socket.socket):
        try:
            transport.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass  # slower, not broken
    return transport


def _entry_from_attr(attr, link: tuple | None) -> RemoteEntry:
    """One listed item; ``link`` is what sftp_pipe.read_links said of it."""
    mode = attr.st_mode or 0
    is_dir = stat.S_ISDIR(mode)
    pointed, target = link or (None, "")
    if link is not None:
        is_dir = pointed is not None and stat.S_ISDIR(pointed.st_mode or 0)
    return RemoteEntry(
        name=attr.filename,
        is_dir=is_dir,
        size=int(attr.st_size or 0),
        modified=float(attr.st_mtime) if attr.st_mtime else None,
        is_link=link is not None,
        mode=stat.S_IMODE(mode) if mode else None,
        link_target=target,
        # Numbers: SFTP carries no name table, so this is uid and gid.
        # Whoever needs "www-data" rather than "33" asks the shell - see
        # remote_exec.named_listing.
        owner=str(attr.st_uid) if attr.st_uid is not None else "",
        group=str(attr.st_gid) if attr.st_gid is not None else "",
    )


class _Tap:
    """A callable dressed as the file ``sftp_pipe.fetch`` writes to."""

    def __init__(self, write) -> None:
        self.write = write

    def __enter__(self) -> "_Tap":
        return self

    def __exit__(self, *_exc) -> None:
        pass


def _open_at(local: str, start: int):
    """Open a local file to write from ``start`` on, or afresh for 0.

    Truncated as well as seeked: a partial file whose tail is garbage from a
    half-written chunk must not survive under the bytes about to be appended.
    """
    if not start:
        return open(local, "wb")
    handle = open(local, "r+b")
    handle.seek(start)
    handle.truncate(start)
    return handle


def _refusal(exc) -> str:
    """Say what a refused write means. SFTP itself mostly says "Failure"."""
    text = _describe(exc.cause)
    if text.lower() == "failure":
        text = "its disk may be full, or the account over its quota"
    return f"The server stopped storing the file after {exc.offset:,} bytes: {text}"


def _describe(exc: Exception) -> str:
    text = str(exc).strip()
    return text or exc.__class__.__name__


def _channel_reason(exc: Exception) -> str:
    """The server's own words when it refuses to open a channel.

    Paramiko's ChannelException stringifies as ``ChannelException(1, '...')``,
    which puts a Python repr in front of somebody whose only problem is that
    their bastion has ``AllowTcpForwarding no``. The text inside it is the
    part that means something.
    """
    text = getattr(exc, "text", "")
    if text:
        return str(text)
    return _describe(exc)
