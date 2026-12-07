"""The server side of a comparison only walks folders the comparison will use.

A site's own ``uploads/`` is written by the web server: folders it creates for
itself (``uploads/tablet``, ``uploads/medical/54``) are often mode 0700 and
owned by ``www-data``, so the account Sitekeeper logs in as cannot list them.
The folder's rules leave ``uploads/`` out of every comparison - but the walk of
the server used to list every folder first and filter afterwards, so the first
unreadable one ended the whole comparison with a bare "[Errno 13] permission
denied", and a first commit deploy (which compares) could never finish.
"""
import pytest

from mysql_runner.transfer.base import RemoteEntry, RemoteFS, TransferError
from mysql_runner.transfer.hashing import snapshot_remote
from mysql_runner.transfer.ignore import IgnoreRules

SITE = "/site"
FILES = [
    "/site/index.php",
    "/site/lang/en.php",
    "/site/uploads/a.pdf",
    "/site/uploads/tablet/x.json",
]
DIRS = ["/site/lang", "/site/uploads", "/site/uploads/tablet"]
DENIED = ["/site/uploads/tablet"]


class TreeFS:
    """A server where some folders refuse to be listed, and who was asked."""

    join = staticmethod(RemoteFS.join)
    walk = RemoteFS.walk  # the real walk: it is what is under test

    def __init__(self, files=FILES, dirs=DIRS, denied=DENIED):
        self.files, self.dirs, self.denied = set(files), set(dirs), set(denied)
        self.listed: list[str] = []

    def supports(self, capability):
        return False

    def listdir(self, path):
        self.listed.append(path)
        if path in self.denied:
            raise TransferError("[Errno 13] permission denied")
        parent = path.rstrip("/")
        out = [
            RemoteEntry(name=f.rsplit("/", 1)[1], is_dir=False, size=1, modified=1.0)
            for f in sorted(self.files)
            if f.rsplit("/", 1)[0] == parent
        ]
        out += [
            RemoteEntry(name=d.rsplit("/", 1)[1], is_dir=True)
            for d in sorted(self.dirs)
            if d.rsplit("/", 1)[0] == parent
        ]
        return out


def test_a_folder_the_rules_ignore_is_never_listed():
    fs = TreeFS()
    snapshot = snapshot_remote(
        fs, SITE, rules=IgnoreRules.from_text("uploads/\n"), with_hashes=False
    )
    assert set(snapshot.files) == {"index.php", "lang/en.php"}
    assert "lang" in snapshot.dirs and "uploads" not in snapshot.dirs
    assert not [path for path in fs.listed if path.startswith("/site/uploads")]


def test_an_ignored_folder_deeper_down_is_not_entered_either():
    fs = TreeFS()
    snapshot_remote(
        fs, SITE, rules=IgnoreRules.from_text("uploads/tablet/\n"), with_hashes=False
    )
    assert "/site/uploads" in fs.listed
    assert "/site/uploads/tablet" not in fs.listed


def test_a_folder_that_cannot_be_listed_and_is_not_ignored_names_itself():
    fs = TreeFS()
    with pytest.raises(TransferError) as caught:
        snapshot_remote(fs, SITE, rules=IgnoreRules.empty(), with_hashes=False)
    message = str(caught.value)
    assert "/site/uploads/tablet" in message
    assert "permission denied" in message


def test_a_snapshot_of_one_folder_lists_only_that_folder():
    # A "files only" rule never looks inside subfolders; the walk used to list
    # one of them anyway, before the snapshot stopped reading.
    fs = TreeFS()
    snapshot = snapshot_remote(
        fs, SITE, rules=IgnoreRules.empty(), with_hashes=False, recursive=False
    )
    assert fs.listed == [SITE]
    assert set(snapshot.files) == {"index.php"}


def test_the_walk_skips_folders_its_caller_removes_from_the_list():
    # snapshot_remote prunes by editing the list the walk yields, as os.walk
    # allows. That is a contract of RemoteFS.walk, and this keeps it one.
    fs = TreeFS(denied=())
    seen = []
    for current, entries in fs.walk(SITE):
        seen.append(current)
        entries[:] = [entry for entry in entries if entry.name != "uploads"]
    assert "/site/lang" in seen
    assert not [path for path in seen if path.startswith("/site/uploads")]
