"""An SFTP server on a socket pair, able to misbehave in the ways real ones do."""
import errno
import os
import socket
import threading

import paramiko
from paramiko.sftp import SFTP_EOF, SFTP_FAILURE, SFTP_OK, SFTP_PERMISSION_DENIED

HOST_KEY = paramiko.ECDSAKey.generate()


class Quirks:
    """What this server gets wrong, and a record of what it was asked."""

    def __init__(self):
        self.fail_write_at = None   # refuse the write covering this offset
        self.short_reads = 0        # never return more than this per read
        self.no_size = False        # say 0 for every size, as /proc does
        self.refuse_dates = False   # on an open file; by name it will
        self.silent = False         # answer nothing more
        self.drop_at = None         # go silent at a refused write, and hang up
        self.drop = None            # ... at this offset, by calling this
        self.late = None            # hold answers of this kind back ...
        self.late_by = 1            # ... until this many others have gone
        self.most_folders = None    # how many may be open at once
        self.denied = set()         # folders that may not be listed
        self.extra_names = {}       # folder -> names a hostile server adds
        self.calls = []

    def count(self, name):
        return sum(1 for call in self.calls if call[0] == name)


class _Handle(paramiko.SFTPHandle):
    def __init__(self, server, path, flags):
        super().__init__(flags)
        self.quirks, self.path = server.quirks, path
        self.fd = os.open(path, flags | getattr(os, "O_BINARY", 0), 0o644)

    def stat(self):
        self.quirks.calls.append(("fstat", self.path))
        found = paramiko.SFTPAttributes.from_stat(os.fstat(self.fd))
        if self.quirks.no_size:
            found.st_size = 0
        return found

    def chattr(self, attr):
        if attr.st_size is not None:
            os.ftruncate(self.fd, attr.st_size)
        if attr.st_mtime is not None:
            self.quirks.calls.append(("date", self.path))
            if self.quirks.refuse_dates:
                return SFTP_PERMISSION_DENIED
            os.utime(self.path, (attr.st_atime, attr.st_mtime))
            self.dated = attr.st_mtime
        return SFTP_OK

    def read(self, offset, length):
        self.quirks.calls.append(("read", offset))
        os.lseek(self.fd, offset, os.SEEK_SET)
        data = os.read(self.fd, min(length, self.quirks.short_reads or length))
        return data or SFTP_EOF

    def write(self, offset, data):
        self.quirks.calls.append(("write", offset))
        bad = self.quirks.fail_write_at
        if bad is not None and offset <= bad < offset + len(data):
            self.quirks.silent = self.quirks.drop_at is not None
            return SFTP_FAILURE
        os.lseek(self.fd, offset, os.SEEK_SET)
        os.write(self.fd, data)
        if self.quirks.drop_at is not None and offset >= self.quirks.drop_at:
            self.quirks.drop_at = self.quirks.fail_write_at = None
            threading.Thread(target=self.quirks.drop).start()
        return SFTP_OK

    def close(self):
        if self.fd is None:
            return
        os.close(self.fd)
        self.fd = None
        self.quirks.calls.append(("close", self.path))
        # Windows dates a file again when the last write is flushed on close.
        if getattr(self, "dated", None) is not None:
            os.utime(self.path, (self.dated, self.dated))


class _Files(paramiko.SFTPServerInterface):
    def __init__(self, server, *args, **kwargs):
        super().__init__(server, *args, **kwargs)
        self.root, self.quirks = server.root, server.quirks

    def _real(self, path):
        return os.path.join(self.root, self.canonicalize(path).lstrip("/"))

    def _try(self, action, *args):
        try:
            action(*args)
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno or errno.EIO)
        return SFTP_OK

    def list_folder(self, path):
        self.quirks.calls.append(("list", path))
        if path in self.quirks.denied:
            return SFTP_PERMISSION_DENIED
        found = []
        try:
            for name in sorted(os.listdir(self._real(path))):
                full = os.path.join(self._real(path), name)
                found.append(paramiko.SFTPAttributes.from_stat(os.lstat(full), name))
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)
        for name in self.quirks.extra_names.get(path, ()):
            attr = paramiko.SFTPAttributes()
            attr.filename, attr.st_size, attr.st_mode = name, 3, 0o100644
            found.append(attr)
        return found

    def lstat(self, path):
        self.quirks.calls.append(("lstat", path))
        try:
            return paramiko.SFTPAttributes.from_stat(os.lstat(self._real(path)))
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    stat = lstat

    def open(self, path, flags, attr):
        self.quirks.calls.append(("open", path))
        try:
            return _Handle(self, self._real(path), flags)
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def remove(self, path):
        return self._try(os.unlink, self._real(path))

    def posix_rename(self, old, new):
        self.quirks.calls.append(("rename", new))
        return self._try(os.replace, self._real(old), self._real(new))

    def chattr(self, path, attr):
        self.quirks.calls.append(("date by name", path))
        return self._try(os.utime, self._real(path), (attr.st_atime, attr.st_mtime))

    def mkdir(self, path, attr):
        return self._try(os.mkdir, self._real(path))

    def rmdir(self, path):
        return self._try(os.rmdir, self._real(path))


class _Wire(paramiko.SFTPServer):
    """The protocol itself, for faults below the level of files."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.held, self.passed = [], 0

    def _open_folder(self, number, path):
        most = self.server.quirks.most_folders
        if most is not None and len(self.folder_table) >= most:
            self._send_status(number, SFTP_FAILURE, "too many open handles")
        else:
            super()._open_folder(number, path)

    def _send_packet(self, kind, packet):
        quirks = self.server.quirks
        if quirks.silent:
            return
        if kind == quirks.late:
            self.held.append(packet)
            return
        super()._send_packet(kind, packet)
        self.passed += bool(self.held)
        if self.held and self.passed >= quirks.late_by:
            self.passed = 0
            while self.held:
                super()._send_packet(quirks.late, self.held.pop(0))


class _Login(paramiko.ServerInterface):
    def __init__(self, root, quirks):
        self.root, self.quirks = root, quirks

    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED


class Server:
    """``connect()`` gives SFTPFileSystem sessions onto the folder ``root``."""

    def __init__(self, root):
        self.root, self.quirks = str(root), Quirks()
        self.quirks.drop = self.drop_everyone
        self.logins = 0
        self._open = []

    def connect(self):
        from mysql_runner.transfer.sftp_client import (
            IDLE_TIMEOUT, WINDOW_SIZE, SFTPFileSystem, _CAPABILITIES,
        )
        from mysql_runner.transfer.base import Capability

        self.quirks.silent = False
        ours, theirs = socket.socketpair()
        server = paramiko.Transport(theirs)
        server.add_server_key(HOST_KEY)
        server.set_subsystem_handler("sftp", _Wire, _Files)
        server.start_server(event=threading.Event(), server=_Login(self.root, self.quirks))
        client = paramiko.Transport(ours)
        client.connect(username="u", password="p")
        fs = SFTPFileSystem("test", 22, "u", "p")
        fs._sftp = paramiko.SFTPClient.from_transport(client, window_size=WINDOW_SIZE)
        fs._sftp.get_channel().settimeout(min(20, IDLE_TIMEOUT))
        fs._client = _Client(client)
        fs._caps = _CAPABILITIES - {Capability.EXEC}
        self.logins += 1
        self._open += [client, server]
        return fs

    def drop_everyone(self):
        # Taken off the list first: a client may be back before this is through.
        doomed, self._open = self._open, []
        for transport in doomed:
            transport.close()

    close = drop_everyone


class _Client:
    """As much of an SSHClient as a file session needs."""

    def __init__(self, transport):
        self._transport = transport

    def get_transport(self):
        return self._transport

    def close(self):
        self._transport.close()
