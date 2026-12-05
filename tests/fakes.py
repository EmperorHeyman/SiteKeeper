"""Test doubles: an in-memory server, a recording upload pool, tab stubs."""
import functools
import posixpath
from unittest.mock import MagicMock

from mysql_runner.transfer.base import RemoteFS, TransferError


class Entry:
    def __init__(self, name, is_dir):
        self.name, self.is_dir = name, is_dir


class MemFS:
    """Just enough of a server for the deploy bookkeeping."""

    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.dirs: set[str] = {"/", "/site"}

    join = staticmethod(RemoteFS.join)
    replace = RemoteFS.replace  # the real base-class fallback, non-atomic

    def supports(self, capability):
        return False

    def makedirs(self, path):
        self.dirs.add(path)

    def makedirs_many(self, paths):
        pass

    def mkdir(self, path):
        if path in self.dirs:
            raise TransferError("exists")
        self.dirs.add(path)

    def listdir(self, path):
        if path not in self.dirs:
            raise TransferError("no such directory")
        out = [Entry(posixpath.basename(f), False)
               for f in self.files if posixpath.dirname(f) == path]
        out += [Entry(posixpath.basename(d), True)
                for d in self.dirs if d != path and posixpath.dirname(d) == path]
        return out

    def stat(self, path):
        if path in self.files or path in self.dirs:
            return object()
        raise TransferError("no such file")

    def read_range(self, path, offset=0, length=0):
        if path not in self.files:
            raise TransferError("no such file")
        data = self.files[path]
        return data[offset:offset + length] if length else data[offset:]

    def upload(self, local, remote, *a, **k):
        with open(local, "rb") as handle:
            self.files[remote] = handle.read()

    def remove(self, path):
        if path not in self.files:
            raise TransferError("no such file")
        del self.files[path]

    def rmdir(self, path):
        if any(posixpath.dirname(f) == path for f in self.files):
            raise TransferError("not empty")
        self.dirs.discard(path)

    def rename(self, source, target):
        if target in self.files:
            raise TransferError("target exists")
        self.files[target] = self.files.pop(source)


class FakePool:
    def __init__(self):
        self.submitted = []

    def clear_finished(self, keep_failed=False):
        pass

    def submit(self, jobs):
        self.submitted.extend(jobs)

    def stats(self):
        return {}


def tab_stub(**attrs) -> MagicMock:
    """A MagicMock standing in for ``self`` of a Qt widget method."""
    from mysql_runner.transfer.ignore import IgnoreRules

    stub = MagicMock()
    # Real values where a MagicMock would quietly change the answer: a mock's
    # is_ignored() is truthy, so every path would count as ignored.
    stub._rule_ignores.return_value = IgnoreRules.empty()
    stub._deploy_rescan = set()
    stub._ungated_rules = set()
    for name, value in attrs.items():
        setattr(stub, name, value)
    return stub


def bind(stub, cls, *names):
    """Make ``stub.<name>`` the real ``cls.<name>`` running against ``stub``."""
    for name in names:
        setattr(stub, name, functools.partial(getattr(cls, name), stub))
    return stub
