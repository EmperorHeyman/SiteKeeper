"""The transfer queue: what goes next, what is kept, and what is never lost."""
import os
import threading
import time

import pytest

from sftpserver import Server
from mysql_runner.transfer import localnames, pool as p
from mysql_runner.transfer.base import RemoteFS, TransferError
from mysql_runner.transfer.history import HistoryStore
from mysql_runner.transfer.ignore import IgnoreRules
from mysql_runner.transfer.pool import (
    JobState, PoolEvents, PoolOptions, TransferItem, TransferPool, expand_local, expand_remote,
)


class GateFS(RemoteFS):
    """Carries nothing; records the order, and can hold the first file."""

    def __init__(self, log, gate=None):
        self.log, self.gate = log, gate

    def connect(self): return ""
    def close(self): pass
    def home(self): return "/"
    def alive(self): return True
    def listdir(self, path): return []
    def mkdir(self, path): pass
    def remove(self, path): pass
    def rmdir(self, path): pass
    def rename(self, source, target): pass
    def download(self, remote, local, progress=None, **_kw): raise TransferError("no")
    def stat(self, path): raise TransferError("no such file")

    def upload(self, local, remote, progress=None, **_kw):
        self.log.append(os.path.basename(local))
        if self.gate is not None:
            self.gate.wait(10)


def wait_idle(pool, timeout=20):
    end = time.monotonic() + timeout
    while not pool.idle():
        assert time.monotonic() < end, "the queue never finished"
        time.sleep(0.005)


def item(name, size=0, **kw):
    return TransferItem(upload=True, local=name, remote=f"/{name}", size=size, **kw)


@pytest.fixture
def held():
    """A one-worker pool stopped on its first file, with more queued behind."""
    log, gate = [], threading.Event()
    pool = TransferPool(
        lambda: GateFS(log, gate), options=PoolOptions(workers=1, retries=0, linger=0)
    )
    first = item("first")
    pool.submit([first])
    while not log:
        time.sleep(0.005)

    def finish():
        gate.set()
        wait_idle(pool)
        assert pool._queued == 0
        return log[1:]

    yield pool, finish
    gate.set()
    pool.shutdown()


# ----- order --------------------------------------------------------------
def test_files_go_in_the_order_they_came(held):
    pool, finish = held
    pool.submit([item(n) for n in "abcd"])
    pool.submit([item("e")])
    assert finish() == list("abcde")


def test_transfer_next_jumps_the_queue_and_the_latest_wins(held):
    pool, finish = held
    items = [item(n) for n in "abcde"]
    pool.submit(items)
    pool.prioritize(items[3].id)
    pool.prioritize(items[2].id)
    assert finish() == ["c", "d", "a", "b", "e"]


def test_dragged_rows_go_in_the_order_they_were_left(held):
    pool, finish = held
    items = [item(n) for n in "abcd"]
    pool.submit(items)
    pool.prioritize(items[0].id)
    pool.reorder([items[i].id for i in (3, 1, 0, 2)])
    pool.cancel(items[1].id)
    assert finish() == ["d", "a", "c"]


def test_a_cancelled_file_put_back_goes_once_and_last(held):
    pool, finish = held
    items = [item(n) for n in "abc"]
    pool.submit(items)
    pool.cancel(items[0].id)
    assert pool.retry(items[0].id) and not pool.retry(items[1].id)
    assert finish() == ["b", "c", "a"]


def test_cancel_all_leaves_nothing_waiting(held):
    pool, finish = held
    pool.submit([item(n) for n in "abc"])
    assert pool.cancel_all() == 3
    assert finish() == []


def test_big_files_start_first_and_the_rest_keep_their_order(held):
    pool, finish = held
    big = p.BIG_FILE
    ids = pool.submit([item("a"), item("big", big), item("b", big - 1), item("bigger", big + 1)])
    assert [pool._find(i).name for i in ids] == ["a", "big", "b", "bigger"]
    assert finish() == ["bigger", "big", "a", "b"]


def test_a_long_queue_is_not_searched_for_each_file():
    log = []
    pool = TransferPool(lambda: GateFS(log), options=PoolOptions(workers=4, linger=0))
    pool.submit([item(f"f{n}") for n in range(5000)])
    looked = [0]

    class Counting(list):
        def __iter__(self):
            looked[0] += 1
            return super().__iter__()

    pool._items = Counting(pool._items)
    wait_idle(pool, 60)
    pool.shutdown()
    assert len(log) == 5000 and looked[0] < 50


# ----- over a real SFTP session -------------------------------------------
@pytest.fixture
def server(tmp_path):
    root = tmp_path / "server"
    root.mkdir()
    server = Server(root)
    yield server
    server.close()


@pytest.fixture
def make_pool(server, tmp_path, monkeypatch):
    monkeypatch.setattr(p, "RETRY_BACKOFF", (0.01, 0.01, 0.01))
    made = []

    def make(**options):
        messages = []
        pool = TransferPool(
            server.connect,
            options=PoolOptions(**{"workers": 1, "linger": 30, **options}),
            history=HistoryStore(tmp_path / "history"),
            events=PoolEvents(on_message=messages.append),
        )
        pool.messages = messages
        made.append(pool)
        return pool

    yield make
    for pool in made:
        pool.shutdown()


def send(pool, local, remote):
    job = TransferItem(upload=True, local=str(local), remote=remote, size=os.path.getsize(local))
    pool.submit([job])
    wait_idle(pool)
    return pool._find(job.id)


def live(server, name):
    with open(os.path.join(server.root, name), "rb") as handle:
        return handle.read()


def test_a_refused_upload_never_reaches_the_live_file(server, make_pool, tmp_path):
    (tmp_path / "server" / "index.php").write_bytes(b"the good one")
    (tmp_path / "new.php").write_bytes(os.urandom(200_000))
    server.quirks.fail_write_at = 150_000
    pool = make_pool(retries=1)
    done = send(pool, tmp_path / "new.php", "/index.php")
    assert done.state == JobState.FAILED and "disk may be full" in done.error
    assert live(server, "index.php") == b"the good one"
    assert os.listdir(server.root) == ["index.php"]  # no scratch left either
    assert not pool._history.load()  # and no undo for a thing that did not happen


def test_what_is_replaced_is_kept_once_even_when_the_first_try_fails(server, make_pool, tmp_path):
    (tmp_path / "server" / "a").write_bytes(b"old")
    (tmp_path / "a").write_bytes(b"new and longer")
    pool = make_pool(retries=2)
    failures = iter([True, False])
    connect = pool._factory

    def flaky():
        fs = connect()
        replace = fs.replace

        def once(source, target):
            if next(failures, False):
                raise TransferError("try later")
            replace(source, target)

        fs.replace = once
        return fs

    pool._factory = flaky
    done = send(pool, tmp_path / "a", "/a")
    assert done.state == JobState.DONE and done.attempts == 2 and done.replaced
    assert live(server, "a") == b"new and longer"
    entries = pool._history.load()
    assert len(entries) == 1 and open(entries[0].backup, "rb").read() == b"old"


def test_a_backup_is_still_made_when_only_the_second_try_gets_that_far(server, make_pool, tmp_path):
    (tmp_path / "server" / "a").write_bytes(b"old")
    (tmp_path / "a").write_bytes(b"new and longer")
    server.quirks.fail_write_at = 0
    pool = make_pool(retries=2)
    connect = pool._factory

    def factory():
        fs = connect()
        upload = fs.upload

        def heal(*args, **kw):
            try:
                upload(*args, **kw)
            finally:
                server.quirks.fail_write_at = None

        fs.upload = heal
        return fs

    pool._factory = factory
    done = send(pool, tmp_path / "a", "/a")
    assert done.state == JobState.DONE and done.attempts == 2
    assert [open(e.backup, "rb").read() for e in pool._history.load()] == [b"old"]


def test_sending_the_same_file_again_fetches_no_backup(server, make_pool, tmp_path):
    (tmp_path / "a").write_bytes(b"same")
    os.utime(tmp_path / "a", (1_600_000_000, 1_600_000_000))
    pool = make_pool()
    send(pool, tmp_path / "a", "/a")
    send(pool, tmp_path / "a", "/a")
    assert not server.quirks.count("read") and not pool._history.load()


def test_the_next_save_uses_the_same_login(server, make_pool, tmp_path):
    (tmp_path / "a").write_bytes(b"1")
    pool = make_pool(workers=4)
    for _save in range(4):
        assert send(pool, tmp_path / "a", "/a").state == JobState.DONE
        time.sleep(0.02)
    assert server.logins == 1


def test_only_one_connection_stays_behind(server, make_pool, tmp_path):
    for n in range(12):
        (tmp_path / f"f{n}").write_bytes(b"x" * 1000)
    pool = make_pool(workers=4)
    pool.submit([
        TransferItem(upload=True, local=str(tmp_path / f"f{n}"), remote=f"/f{n}") for n in range(12)
    ])
    wait_idle(pool)
    end = time.monotonic() + 5
    while len(pool._connections) != 1 and time.monotonic() < end:
        time.sleep(0.01)
    assert len(pool._connections) == len(pool._threads) == 1


def test_it_leaves_in_the_end_and_a_later_file_still_goes(server, make_pool, tmp_path):
    (tmp_path / "a").write_bytes(b"1")
    pool = make_pool(linger=0.05)
    send(pool, tmp_path / "a", "/a")
    end = time.monotonic() + 5
    while pool._connections and time.monotonic() < end:
        time.sleep(0.01)
    assert not pool._connections and not pool._threads
    assert send(pool, tmp_path / "a", "/b").state == JobState.DONE


def test_a_connection_that_died_while_waiting_is_replaced(server, make_pool, tmp_path):
    (tmp_path / "a").write_bytes(b"1")
    pool = make_pool()
    send(pool, tmp_path / "a", "/a")
    server.drop_everyone()
    done = send(pool, tmp_path / "a", "/b")
    assert done.state == JobState.DONE and live(server, "b") == b"1" and server.logins == 2


def test_closing_does_not_wait_out_the_idle_minute(server, make_pool, tmp_path):
    (tmp_path / "a").write_bytes(b"1")
    pool = make_pool(linger=60)
    send(pool, tmp_path / "a", "/a")
    started = time.monotonic()
    pool.shutdown()
    assert time.monotonic() - started < 2


@pytest.mark.parametrize("keep", [True, False])
def test_a_download_has_the_date_of_the_original(server, make_pool, tmp_path, keep):
    (tmp_path / "server" / "a").write_bytes(b"dated")
    os.utime(tmp_path / "server" / "a", (1_600_000_000, 1_600_000_000))
    pool = make_pool(preserve_times=keep)
    items, _dirs, _skipped = expand_remote(server.connect(), [("/a", False)], str(tmp_path / "in"))
    pool.submit(items)
    wait_idle(pool)
    assert (tmp_path / "in" / "a").read_bytes() == b"dated"
    assert (os.path.getmtime(tmp_path / "in" / "a") == 1_600_000_000) is keep


# ----- planning -----------------------------------------------------------
windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows names")


@windows_only
@pytest.mark.parametrize("name", [
    r"..\..\evil.bat", r"C:\Windows\x", "C:x", "file:stream", r"\\host\share", "what?.txt",
    "nul", "a.", "a ", "tab\there", "..", "",
])
def test_names_windows_would_read_otherwise_are_refused(name):
    assert localnames.problem(name)


@pytest.mark.parametrize("name", [
    "index.php", ".htaccess", "a b", "...php", "ünï.txt", "console.log", "null.txt", "com10", "a'b;c&d",
])
def test_ordinary_names_are_not(name):
    assert localnames.problem(name) == ""


@windows_only
def test_a_hostile_listing_cannot_leave_the_folder(server, tmp_path):
    os.makedirs(tmp_path / "server" / "site" / "ok")
    (tmp_path / "server" / "site" / "ok" / "Logo.png").write_bytes(b"1")
    server.quirks.extra_names = {
        "/site": [r"..\..\evil.bat", "C:evil"], "/site/ok": ["logo.png"],
    }
    base = str(tmp_path / "in")
    items, directories, skipped = expand_remote(server.connect(), [("/site", True)], base)
    assert [i.remote for i in items] == ["/site/ok/Logo.png"]
    assert all(os.path.abspath(path).startswith(base) for path in directories)
    assert sorted(skipped) == [r"/site/..\..\evil.bat", "/site/C:evil", "/site/ok/logo.png"]
    assert all(isinstance(path, localnames.LeftOut) and path.reason for path in skipped)


def test_an_ignored_folder_is_not_walked_on_the_way_down(server, tmp_path):
    os.makedirs(tmp_path / "server" / "site" / "node_modules" / "deep")
    (tmp_path / "server" / "site" / "a").write_bytes(b"1")
    items, _dirs, skipped = expand_remote(
        server.connect(), [("/site", True)], str(tmp_path / "in"),
        rules=IgnoreRules.from_text("node_modules/\n"),
    )
    assert [i.remote for i in items] == ["/site/a"] and skipped == ["/site/node_modules"]
    assert not [c for c in server.quirks.calls if c[0] == "list" and "node_modules" in c[1]]


def test_what_was_left_out_is_said_with_its_reason():
    from mysql_runner.transfer.worker import _skip_reason

    text = _skip_reason([localnames.LeftOut("/s/a?", "no such name"), "/s/.env"])
    assert "Not downloaded: /s/a? (no such name)." in text
    assert "Not sent: .env - it matches the ignore rules." in text


def test_a_local_tree_is_planned_whole_and_in_order(tmp_path):
    for name in ("b/z", "b/a", "b/c/x", "a/one", "top", "skip/x"):
        path = tmp_path / "t" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * len(name))
    (tmp_path / "t" / "empty").mkdir()
    items, directories, skipped = expand_local(
        GateFS([]), [(str(tmp_path / "t"), True)], "/r", rules=IgnoreRules.from_text("skip/\n")
    )
    assert [(i.remote, i.size) for i in items] == [
        ("/r/t/top", 3), ("/r/t/a/one", 5), ("/r/t/b/a", 3), ("/r/t/b/z", 3), ("/r/t/b/c/x", 5),
    ]
    assert directories == ["/r/t", "/r/t/a", "/r/t/b", "/r/t/empty", "/r/t/b/c"]
    assert skipped == [str(tmp_path / "t" / "skip")]


def test_an_empty_file_is_sent_over_ftp_too(tmp_path):
    from mysql_runner.transfer.ftp_client import FTPFileSystem

    class Wire:
        sent = []

        def storbinary(self, command, handle, **kw):
            self.sent.append((command, handle.read(), kw["rest"]))

    fs = FTPFileSystem("host", 21, "u", "p")
    fs._ftp, fs._has_rest = Wire(), True
    (tmp_path / "empty").write_bytes(b"")
    (tmp_path / "whole").write_bytes(b"abc")
    fs.upload(str(tmp_path / "empty"), "/empty")
    fs.upload(str(tmp_path / "whole"), "/whole", resume_from=3)
    assert Wire.sent == [("STOR /empty", b"", None)]


# ----- what goes wrong halfway --------------------------------------------
def wrapped(pool, change):
    """Have ``change(fs, nth)`` alter every connection the pool opens."""
    connect, count = pool._factory, iter(range(99))

    def factory():
        fs = connect()
        change(fs, next(count))
        return fs

    pool._factory = factory


def kept(pool):
    return [open(e.backup, "rb").read() for e in reversed(pool._history.load()) if e.backup]


def test_retry_keeps_what_is_there_by_then(server, make_pool, tmp_path):
    (tmp_path / "server" / "a").write_bytes(b"old")
    (tmp_path / "a").write_bytes(b"new and longer")
    pool = make_pool(retries=0)
    broken = [True]

    def change(fs, _nth):
        replace = fs.replace

        def maybe(source, target):
            if broken:
                raise TransferError("busy")
            replace(source, target)

        fs.replace = maybe

    wrapped(pool, change)
    failed = send(pool, tmp_path / "a", "/a")
    assert failed.state == JobState.FAILED
    broken.clear()
    (tmp_path / "server" / "a").write_bytes(b"changed since")
    assert pool.retry(failed.id)
    wait_idle(pool)
    assert failed.state == JobState.DONE and b"changed since" in kept(pool)


def test_a_connection_lost_during_the_backup_does_not_cost_the_backup(server, make_pool, tmp_path):
    (tmp_path / "server" / "a").write_bytes(b"old")
    (tmp_path / "a").write_bytes(b"new and longer")
    pool = make_pool(retries=2)

    def change(fs, nth):
        if nth == 0:
            def drop(*_args, **_kw):
                fs.close()
                raise TransferError("connection lost")

            fs.download = drop

    wrapped(pool, change)
    done = send(pool, tmp_path / "a", "/a")
    assert done.state == JobState.DONE and done.attempts == 2
    assert live(server, "a") == b"new and longer" and kept(pool) == [b"old"]
    assert len(pool._history.load()) == 1


def test_a_local_error_leaves_no_scratch_on_the_server(server, make_pool, tmp_path, monkeypatch):
    (tmp_path / "server" / "a").write_bytes(b"old")
    (tmp_path / "a").write_bytes(b"new and longer")
    pool = make_pool()

    def full(*_args, **_kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(pool._history, "keep_remote_copy", full)
    done = send(pool, tmp_path / "a", "/a")
    assert done.state == JobState.FAILED and "No space" in done.error
    assert os.listdir(server.root) == ["a"] and live(server, "a") == b"old"


@pytest.mark.parametrize("upload", [True, False])
def test_half_a_new_file_is_not_a_previous_version(server, make_pool, tmp_path, upload):
    source = tmp_path / ("a" if upload else "server/a")
    source.write_bytes(b"the whole of it")
    pool = make_pool(retries=2, atomic=False)

    def change(fs, nth):
        real = fs.upload if upload else fs.download

        def half(source, target, *args, **kw):
            if not change.failed:
                change.failed = True
                place = tmp_path / "server" / "a" if upload else target
                with open(place, "wb") as handle:
                    handle.write(b"the wh")
                raise TransferError("interrupted")
            real(source, target, *args, **kw)

        setattr(fs, "upload" if upload else "download", half)

    change.failed = False
    wrapped(pool, change)
    target = tmp_path / ("server/a" if upload else "got")
    job = TransferItem(
        upload=upload, local=str(source if upload else target), remote="/a", size=15
    )
    pool.submit([job])
    wait_idle(pool)
    assert job.state == JobState.DONE and job.attempts == 2
    assert target.read_bytes() == b"the whole of it" and not pool._history.load()


# ----- how many connections -----------------------------------------------
def until(condition, timeout=5):
    end = time.monotonic() + timeout
    while not condition() and time.monotonic() < end:
        time.sleep(0.005)
    return condition()


def test_a_file_saved_during_a_long_upload_does_not_wait_for_it():
    log, gate = [], threading.Event()
    pool = TransferPool(lambda: GateFS(log, gate), options=PoolOptions(workers=6, linger=0))
    try:
        pool.submit([item("huge", p.BIG_FILE)])
        assert until(lambda: log == ["huge"])
        pool.submit([item("save")])
        assert until(lambda: log == ["huge", "save"])
    finally:
        gate.set()
        pool.shutdown()


def test_a_paused_queue_with_nothing_in_it_lets_its_connections_go(held):
    pool, _finish = held
    pool.pause()
    pool.set_workers(4)
    pool.submit([item(n) for n in "abcd"])
    assert until(lambda: len(pool._connections) == 4)
    pool.cancel_all()
    assert until(lambda: len(pool._connections) == 1)  # the one still carrying


def test_a_refusal_is_not_held_against_the_next_run():
    log, open_now, allowed, lock = [], [0], [2], threading.Lock()

    class Counted(GateFS):
        def upload(self, *args, **kw):
            super().upload(*args, **kw)
            time.sleep(0.02)

        def close(self):
            with lock:
                open_now[0] -= 1

    def connect():
        with lock:
            if open_now[0] >= allowed[0]:
                raise TransferError("too many connections")
            open_now[0] += 1
        return Counted(log)

    messages = []
    pool = TransferPool(
        connect, options=PoolOptions(workers=6, linger=30),
        events=PoolEvents(on_message=messages.append),
    )
    try:
        for _run in range(2):
            pool.submit([item(f"f{n}") for n in range(30)])
            wait_idle(pool)
        said = [m for m in messages if "at once" in m]
        assert len(said) <= 1 and all("allows 2 " in m for m in said)
        allowed[0] = 6
        assert until(lambda: len(pool._connections) == 1)
        pool.submit([item(f"g{n}") for n in range(60)])
        assert until(lambda: len(pool._connections) == 6)
        wait_idle(pool)
        assert all(i.state == JobState.DONE for i in pool.items())
    finally:
        pool.shutdown()


# ----- what the reviews turned up -----------------------------------------
def test_a_resumed_upload_has_no_hole_in_it(server, make_pool, tmp_path):
    data = os.urandom(3 << 20)
    (tmp_path / "a").write_bytes(data)
    (tmp_path / "server" / "a").write_bytes(b"the good one")
    server.quirks.fail_write_at, server.quirks.drop_at = 500_000, 1_500_000
    pool = make_pool(retries=2)
    done = send(pool, tmp_path / "a", "/a")
    assert done.state == JobState.DONE and done.attempts == 2
    assert live(server, "a") == data


def test_a_date_refused_on_the_file_is_set_by_name(server, make_pool, tmp_path):
    server.quirks.refuse_dates = True
    pool = make_pool()
    for name in "ab":
        (tmp_path / name).write_bytes(b"x")
        os.utime(tmp_path / name, (1_600_000_000, 1_600_000_000))
        send(pool, tmp_path / name, f"/{name}")
        assert os.path.getmtime(tmp_path / "server" / name) == 1_600_000_000
    assert server.quirks.count("date by name") == 2


def short_name(path):
    import ctypes

    buffer = ctypes.create_unicode_buffer(1000)
    ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, 1000)
    name = os.path.basename(buffer.value)
    if "~" not in name:
        pytest.skip("this disk gives no short names")
    return name


@windows_only
@pytest.mark.parametrize("atomic", [True, False])
def test_a_short_name_does_not_replace_the_file_it_stands_for(server, make_pool, tmp_path, atomic):
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "important-config.php").write_bytes(b"mine")
    name = short_name(folder / "important-config.php")
    (tmp_path / "server" / name).write_bytes(b"theirs")
    _items, _dirs, skipped = expand_remote(server.connect(), [(f"/{name}", False)], str(folder))
    assert "important-config.php" in skipped[0].reason
    pool = make_pool(atomic=atomic)  # and when it only turns up later
    job = TransferItem(upload=False, local=str(folder / name), remote=f"/{name}", size=6)
    pool.submit([job])
    wait_idle(pool)
    assert job.state == JobState.FAILED and job.attempts == 1
    assert os.listdir(folder) == ["important-config.php"]
    assert (folder / "important-config.php").read_bytes() == b"mine"


def test_a_tilde_is_an_ordinary_character(tmp_path):
    (tmp_path / "index~1.php").write_bytes(b"")
    assert localnames.problem("index~1.php", str(tmp_path)) == ""
    assert localnames.problem("backup~2.php", str(tmp_path)) == ""


@windows_only
@pytest.mark.parametrize("one, other", [("ΑΣ", "ασ"), ("Logo", "logo"), ("ΑΣ", "ας"), ("ß", "ẞ"), ("K", "k")])
def test_two_names_clash_exactly_when_the_disk_says_so(tmp_path, one, other):
    (tmp_path / one).write_bytes(b"")
    same = (tmp_path / other).exists()
    landing = localnames.Landing()
    assert not landing.clash(str(tmp_path / one), "/one")
    assert bool(landing.clash(str(tmp_path / other), "/other")) is same


@windows_only
def test_folders_fetched_together_do_not_land_on_each_other(server, tmp_path):
    os.makedirs(tmp_path / "server" / "A")
    (tmp_path / "server" / "A" / "x").write_bytes(b"1")
    landing, base = localnames.Landing(), str(tmp_path / "in")
    fs = server.connect()
    first = expand_remote(fs, [("/A/x", False)], os.path.join(base, "A"), landing=landing)
    second = expand_remote(fs, [("/a/x", False)], os.path.join(base, "a"), landing=landing)
    assert len(first[0]) == 1 and not second[0] and "on top of x" in second[2][0].reason


@pytest.mark.parametrize("before", [b"old", None])
@pytest.mark.parametrize("upload", [True, False])
def test_retry_does_not_take_our_own_half_for_a_previous_version(
    server, make_pool, tmp_path, upload, before
):
    data = b"the whole of it"
    source = tmp_path / ("a" if upload else "server/a")
    target = tmp_path / ("server/a" if upload else "got")
    source.write_bytes(data)
    if before:
        target.write_bytes(before)
    pool = make_pool(retries=0, atomic=False)

    def change(fs, _nth):
        real = fs.upload if upload else fs.download

        def half(*args, **kw):
            if not change.failed:
                change.failed = True
                target.write_bytes(data[:6])
                raise TransferError("interrupted")
            real(*args, **kw)

        setattr(fs, "upload" if upload else "download", half)

    change.failed = False
    wrapped(pool, change)
    job = TransferItem(upload=upload, local=str(source if upload else target), remote="/a", size=15)
    pool.submit([job])
    wait_idle(pool)
    assert job.state == JobState.FAILED and pool.retry(job.id)
    wait_idle(pool)
    assert job.state == JobState.DONE and target.read_bytes() == data
    assert kept(pool) == ([before] if before else []) and job.replaced is bool(before)
    copies = [f for _d, _s, files in os.walk(tmp_path / "history") for f in files]
    assert len([f for f in copies if not f.endswith(".json")]) == len(kept(pool))


@pytest.mark.parametrize("upload", [True, False])
def test_retry_keeps_what_somebody_else_put_there_meanwhile(server, make_pool, tmp_path, upload):
    source = tmp_path / ("a" if upload else "server/a")
    target = tmp_path / ("server/a" if upload else "got")
    source.write_bytes(b"the whole of it")
    pool = make_pool(retries=0, atomic=False)
    broken = [True]

    def change(fs, _nth):
        real = fs.upload if upload else fs.download

        def maybe(*args, **kw):
            if broken:
                target.write_bytes(b"the wh")
                raise TransferError("interrupted")
            real(*args, **kw)

        setattr(fs, "upload" if upload else "download", maybe)

    wrapped(pool, change)
    job = TransferItem(upload=upload, local=str(source if upload else target), remote="/a", size=15)
    pool.submit([job])
    wait_idle(pool)
    broken.clear()
    target.write_bytes(b"theirs")
    os.utime(target, (1_600_000_000, 1_600_000_000))
    pool.retry(job.id)
    wait_idle(pool)
    assert job.state == JobState.DONE and kept(pool) == [b"theirs"]


@pytest.mark.parametrize("atomic", [True, False])
def test_a_file_that_only_grew_is_still_backed_up(server, make_pool, tmp_path, atomic):
    (tmp_path / "server" / "log").write_bytes(b"one\n")
    (tmp_path / "log").write_bytes(b"one\ntwo\n")
    pool = make_pool(atomic=atomic)
    assert send(pool, tmp_path / "log", "/log").state == JobState.DONE
    assert kept(pool) == [b"one\n"]


def test_a_save_after_the_link_went_quiet_does_not_wait_it_out(server, make_pool, tmp_path, monkeypatch):
    from mysql_runner.transfer import sftp_client

    monkeypatch.setattr(sftp_client, "PROBE_TIMEOUT", 0.3)
    monkeypatch.setattr(p, "PROBE_AFTER", 0.05)
    (tmp_path / "a").write_bytes(b"1")
    pool = make_pool(retries=0)
    send(pool, tmp_path / "a", "/a")
    time.sleep(0.1)
    server.quirks.silent = True
    started = time.monotonic()
    assert send(pool, tmp_path / "a", "/b").state == JobState.DONE
    assert time.monotonic() - started < 3 and server.logins == 2


@windows_only
@pytest.mark.parametrize("name", [r"..\..\x", "C:x", "a:b", "nul", "", "what?.txt"])
def test_a_saved_copy_stays_in_the_cache_whatever_its_name(tmp_path, name):
    store = HistoryStore(tmp_path / "cache")
    slot = os.path.abspath(store.backup_slot(name))
    assert os.path.basename(slot) == "file"
    assert os.path.dirname(os.path.dirname(slot)) == str(tmp_path / "cache")
    assert os.path.basename(store.backup_slot("index.php")) == "index.php"
