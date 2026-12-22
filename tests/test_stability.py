"""An error nobody planned for costs one file or one click, never the program."""
import os
import socket
import subprocess
import sys
import threading
import time

import paramiko
import pytest

import sftpserver
from conftest import ROOT
from sftpserver import Server
from test_pool import GateFS, item, wait_idle
from mysql_runner import crashguard
from mysql_runner.crashguard import CrashGuard
from mysql_runner.transfer import pool as p
from mysql_runner.transfer import hostkeys, sftp_client
from mysql_runner.transfer.base import TransferError
from mysql_runner.transfer.pool import JobState, PoolEvents, PoolOptions, TransferItem, TransferPool
from mysql_runner.ui import transfer_queue_panel as queue_panel
from mysql_runner.ui.transfer_queue_panel import TransferQueuePanel


# ----- the crash guard ----------------------------------------------------
@pytest.fixture
def guard(tmp_path, qapp):
    made = CrashGuard(tmp_path)
    made.said = []
    made.happened.connect(made.said.append)
    return made


@pytest.fixture
def hooked(guard, monkeypatch):
    """The guard in charge, as it is in the application."""
    monkeypatch.setattr(sys, "excepthook", guard.record)
    return guard


def boom(error):
    try:
        raise error
    except Exception:
        return sys.exc_info()


@pytest.mark.parametrize("guarded", [True, False])
def test_an_error_in_a_slot_ends_the_program_only_without_the_guard(tmp_path, guarded):
    code = (
        "import sys; from pathlib import Path\n"
        "from PyQt6.QtCore import QCoreApplication, QTimer\n"
        "from mysql_runner.crashguard import CrashGuard\n"
        "app = QCoreApplication([])\n"
        + ("guard = CrashGuard(Path(sys.argv[1])).install()\n" if guarded else "")
        + "QTimer.singleShot(0, lambda: 1 / 0)\n"
        "QTimer.singleShot(200, lambda: (print('still here', flush=True), app.exit(7)))\n"
        "sys.exit(app.exec())\n"
    )
    ran = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    assert (ran.returncode == 7, "still here" in ran.stdout) == (guarded, guarded)
    assert (tmp_path / "errors.log").exists() == guarded
    if guarded:
        assert "ZeroDivisionError" in (tmp_path / "errors.log").read_text("utf-8")
        assert "started" in (tmp_path / "crash.log").read_text("utf-8")


def test_the_same_error_over_and_over_is_written_once(guard, monkeypatch):
    for _ in range(50):
        guard.record(*boom(ValueError("odd")))
    guard.record(*boom(KeyError("other")))
    text = guard.log.read_text("utf-8")
    # Both are raised on the same line, but they are not the same error.
    assert text.count("ValueError: odd") == 1 and text.count("KeyError") == 1
    assert len(guard.said) == 2 and "odd" in guard.said[0] and "errors.log" in guard.said[0]
    monkeypatch.setattr(crashguard, "REPEAT_AFTER", 0)
    guard.record(*boom(ValueError("odd")))
    assert "(49 more since the last time)" in guard.log.read_text("utf-8")


def test_a_long_log_is_set_aside(guard, monkeypatch):
    monkeypatch.setattr(crashguard, "MAX_LOG_BYTES", 10)
    guard.record(*boom(ValueError("first")))
    guard.record(*boom(KeyError("second")))
    assert "first" in (guard.log.parent / "errors.old.log").read_text("utf-8")
    assert "first" not in guard.log.read_text("utf-8")


def test_a_log_that_cannot_be_written_is_not_another_error(tmp_path, qapp):
    guard = CrashGuard(tmp_path / "missing" / "folder")
    guard.record(*boom(ValueError("odd")))  # raises nothing


def test_an_error_on_another_thread_is_recorded(guard, monkeypatch):
    monkeypatch.setattr(threading, "excepthook", guard._from_thread)
    thread = threading.Thread(target=lambda: 1 / 0, name="busy")
    thread.start()
    thread.join()
    assert "thread busy" in guard.log.read_text("utf-8")


def test_an_answer_for_a_tab_that_was_closed_is_not_an_error(guard, qapp, monkeypatch):
    from PyQt6 import sip
    from PyQt6.QtCore import QObject, pyqtSignal

    class Tab(QObject):
        ready = pyqtSignal(int)

    tab, raised = Tab(), []

    def answer():
        try:
            tab.ready.emit(1)
        except Exception as exc:
            raised.append(exc)
            raise

    monkeypatch.setattr(threading, "excepthook", guard._from_thread)
    sip.delete(tab)
    thread = threading.Thread(target=answer)
    thread.start()
    thread.join()
    assert raised and not guard.log.exists() and not guard.said


# ----- the way out --------------------------------------------------------
def leave(tail, *threads):
    """Exit code of a program that ends while ``threads`` make Qt objects."""
    code = (
        "import sys, threading, time\n"
        "from PyQt6.QtCore import QCoreApplication, QObject, QSize\n"
        "from mysql_runner.app import _finish\n"
        "app = QCoreApplication([])\n"
        "objects, made = [QObject() for _ in range(4000)], []\n"
        "def always():\n"
        "    while True: made.append(QSize(1, 2))\n"
        "def briefly():\n"
        "    end = time.monotonic() + 0.3\n"
        "    while time.monotonic() < end: made.append(QSize(1, 2))\n"
        "    print('finished', flush=True)\n"
        + "".join(f"threading.Thread(target={name}, daemon=True).start()\n" for name in threads)
        + tail
    )
    ran = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    return ran.returncode, ran.stdout


def test_ending_the_program_with_threads_at_work_does_not_crash():
    """An access violation in sip: twice in the Windows log of a real user."""
    assert leave("_finish(5)\n", "always", "always", "always")[0] == 5


def test_a_thread_that_is_nearly_done_is_waited_for():
    code, said = leave("_finish(5)\n", "briefly")
    assert (code, said.split()) == (5, ["finished"])


# ----- the queue ----------------------------------------------------------
@pytest.mark.parametrize("error", [ValueError("odd"), MemoryError(), KeyError("x")])
def test_an_unexpected_error_costs_one_file(hooked, error):
    """It used to end the worker, and leave the queue running for ever."""
    log = []

    class Odd(GateFS):
        def upload(self, local, remote, progress=None, **_kw):
            if local == "b":
                raise error
            super().upload(local, remote, progress)

    pool = TransferPool(lambda: Odd(log), options=PoolOptions(workers=1, retries=0, linger=0))
    jobs = [item(n) for n in "abc"]
    pool.submit(jobs)
    wait_idle(pool)
    states = [pool._find(job.id) for job in jobs]
    pool.shutdown()
    assert [s.state for s in states] == [JobState.DONE, JobState.FAILED, JobState.DONE]
    assert states[1].error.startswith("Unexpected error") and log == ["a", "c"]
    assert type(error).__name__ in hooked.log.read_text("utf-8")


def test_a_listener_that_fails_does_not_stop_the_queue(hooked):
    log = []

    def bad(*_args):
        raise ValueError("a row that would not draw")

    pool = TransferPool(
        lambda: GateFS(log), options=PoolOptions(workers=2, retries=0, linger=0),
        events=PoolEvents(on_item=bad, on_message=bad, on_idle=bad),
    )
    pool.submit([item(n) for n in "abcd"])
    wait_idle(pool)
    pool.shutdown()
    assert sorted(log) == list("abcd")
    assert "would not draw" in hooked.log.read_text("utf-8")


def test_a_listener_that_is_gone_is_not_worth_a_line(hooked):
    def gone(*_args):
        raise RuntimeError("wrapped C/C++ object of type TransferWorker has been deleted")

    pool = TransferPool(
        lambda: GateFS([]), options=PoolOptions(workers=1, retries=0, linger=0),
        events=PoolEvents(on_item=gone),
    )
    pool.submit([item("a")])
    wait_idle(pool)
    pool.shutdown()
    assert not hooked.log.exists()


def test_an_unexpected_error_while_connecting_is_reported_on_the_files(hooked):
    def factory():
        raise LookupError("no such cipher")

    pool = TransferPool(factory, options=PoolOptions(workers=2, retries=0, linger=0))
    jobs = [item(n) for n in "ab"]
    pool.submit(jobs)
    wait_idle(pool)
    states = [pool._find(job.id) for job in jobs]
    pool.shutdown()
    assert all(s.state == JobState.FAILED and "no such cipher" in s.error for s in states)


# ----- a server that goes away for a moment --------------------------------
class Dropped(GateFS):
    """Loses its session on the second file, as when a router starts over."""

    alive_ = True

    def alive(self):
        return self.alive_

    def upload(self, local, remote, progress=None, **_kw):
        if local == "b" and not self.gate:
            self.alive_ = False
            raise TransferError("Connection reset by peer")
        super().upload(local, remote)


def drop_then(refusals, monkeypatch, retries=3):
    """Queue three files; the new login after the drop meets ``refusals``."""
    monkeypatch.setattr(p, "RETRY_BACKOFF", (0.01, 0.01, 0.01))
    log, logins = [], []
    done = threading.Event()
    done.set()

    def factory():
        logins.append(1)
        if len(logins) > 1 and refusals:
            raise refusals.pop(0)
        return Dropped(log, done if len(logins) > 1 else None)

    pool = TransferPool(factory, options=PoolOptions(workers=1, retries=retries, linger=0))
    jobs = [item(n) for n in "abc"]
    pool.submit(jobs)
    wait_idle(pool)
    states = [pool._find(job.id).state for job in jobs]
    pool.shutdown()
    return states, log, len(logins)


def test_a_new_login_that_fails_at_first_does_not_cost_the_queue(monkeypatch):
    states, log, logins = drop_then([TransferError("reset"), TransferError("reset")], monkeypatch)
    assert states == [JobState.DONE] * 3 and log == ["a", "b", "c"] and logins == 4


def test_a_login_that_was_turned_down_is_not_repeated(monkeypatch):
    def refused():
        error = TransferError("Permission denied")
        error.__cause__ = paramiko.AuthenticationException("no")
        return error

    states, _log, logins = drop_then([refused() for _ in range(9)], monkeypatch)
    assert JobState.FAILED in states
    # The worker's own try at the next file is one more, and then it is over.
    assert logins <= 3


def test_hung_up_on_during_login_is_an_ordinary_failure(tmp_path, monkeypatch):
    """Paramiko says it with a bare EOFError, which nothing expected."""
    root = tmp_path / "server"
    root.mkdir()
    server = Server(root)
    try:
        closed = []

        class Client:
            def get_transport(self): return object()
            def close(self): closed.append(1)

        def cut(*_args, **_kw):
            raise EOFError()

        monkeypatch.setattr(sftp_client, "open_ssh_client", lambda *_a, **_kw: Client())
        monkeypatch.setattr(paramiko.SFTPClient, "from_transport", cut)
        fs = sftp_client.SFTPFileSystem("h", 22, "u", "p")
        with pytest.raises(TransferError):
            fs.connect()
        assert closed == [1]
    finally:
        server.close()


@pytest.mark.parametrize("ask", ["list", "queue"])
def test_a_tab_connects_again_even_when_the_first_new_login_fails(real_tab, ask):
    """One failed login left the tab saying "Not connected." until it was closed."""
    worker, refusals = real_tab._worker, [TransferError("restarting")]

    class Nav(GateFS):
        up = True

        def connect(self):
            if refusals:
                raise refusals.pop()

        def close(self): self.up = False
        def alive(self): return self.up

        def listdir(self, path):
            if not self.up:
                raise TransferError("Not connected.")
            return []

    class Spec:
        def build(self): return Nav([])

    worker._spec, worker._fs = Spec(), Nav([])
    worker._fs.up = False  # cut off while it sat idle
    said, listed = [], []
    worker.op_failed.connect(said.append)
    worker.listing.connect(lambda path, _entries: listed.append(path))
    if ask == "list":
        worker.list_dir("/a")
        assert said == ["restarting"] and not listed
        worker.list_dir("/a")
        assert listed == ["/a"]
    else:
        assert worker._ensure_session() is None and said == ["restarting"]
        assert worker._ensure_session().up


@pytest.mark.parametrize("how", ["run_upload", "upload_quietly", "upload_groups"])
def test_folders_are_made_even_when_the_session_is_cut_just_then(
    real_tab, tmp_path, monkeypatch, how
):
    """Nobody noticed, and every file failed with "No such file"."""
    from mysql_runner.transfer import worker as w

    monkeypatch.setattr(w, "FOLDER_PAUSES", (0.0, 0.0))
    made, cut, refusals = [], [True], [TransferError("restarting")]

    class Nav(GateFS):
        up = True

        def connect(self):
            if refusals:
                raise refusals.pop()

        def close(self): self.up = False
        def alive(self): return self.up

        def makedirs_many(self, paths):
            if cut:
                self.up = bool(cut.clear())
                raise TransferError("Socket is closed")
            made.extend(paths)

    class Spec:
        def build(self): return Nav([])

    worker, log = real_tab._worker, []
    worker._spec, worker._fs = Spec(), Nav([])
    worker._pool = TransferPool(lambda: GateFS(log), options=PoolOptions(workers=1, retries=0, linger=0))
    (tmp_path / "up" / "deep").mkdir(parents=True)
    (tmp_path / "up" / "deep" / "f").write_bytes(b"1")
    source = [(str(tmp_path / "up"), True)]
    if how == "upload_groups":
        worker.upload_groups(([("/r", source)], None, ""), "/r", True)
    else:
        getattr(worker, how)((source, None), "/r")
    wait_idle(worker._pool)
    assert "/r/up/deep" in made and log == ["f"] and not refusals


@pytest.mark.parametrize("alive", [True, False])
def test_a_folder_refused_and_a_folder_nobody_was_asked_for_differ(alive):
    asked = []

    class Fs(GateFS):
        def alive(self): return alive

        def mkdir(self, path):
            asked.append(path)
            raise TransferError("Failure")

    if alive:
        Fs([]).makedirs_many(["/a/b", "/a/c"])
    else:
        with pytest.raises(TransferError):
            Fs([]).makedirs_many(["/a/b", "/a/c"])
    assert asked == ["/a", "/a/b", "/a/c"]


# ----- known hosts ---------------------------------------------------------
@pytest.fixture
def known(tmp_path, monkeypatch):
    monkeypatch.setattr(hostkeys, "known_hosts_path", lambda: tmp_path / "app" / "known_hosts")
    return tmp_path / "app" / "known_hosts"


def test_a_known_server_is_known_to_everyone_logging_in_at_once(known):
    """The file was emptied and written again after every login."""
    keys = [paramiko.ECDSAKey.generate() for _ in range(3)]
    hostkeys.trust("example.com", 22, keys[0])
    wrong, end = [], time.monotonic() + 1.5

    def look():
        while time.monotonic() < end:
            if not hostkeys.is_known("example.com", 22):
                wrong.append("forgotten")

    def write(n):
        turn = 0
        while time.monotonic() < end:
            hostkeys.trust(f"other{n}-{turn % 5}", 2200, keys[n])
            turn += 1

    threads = [threading.Thread(target=look) for _ in range(3)]
    threads += [threading.Thread(target=write, args=(n,)) for n in (1, 2)]
    for thread in threads: thread.start()
    for thread in threads: thread.join()
    assert not wrong
    assert all(hostkeys.is_known(f"other{n}-{t}", 2200) for n in (1, 2) for t in range(5))
    assert [f.name for f in known.parent.iterdir()] == ["known_hosts"]
    assert hostkeys.forget("example.com", 22) and not hostkeys.is_known("example.com", 22)
    assert hostkeys.is_known("other1-0", 2200)


def test_a_login_writes_the_file_only_for_a_new_server(known, tmp_path):
    """And a login that fails leaves no session behind."""
    def login(mode, key=sftpserver.HOST_KEY):
        ours, theirs = socket.socketpair()
        server = paramiko.Transport(theirs)
        server.add_server_key(key)
        server.start_server(
            event=threading.Event(),
            server=sftpserver._Login(str(tmp_path), sftpserver.Quirks()),
        )
        return sftp_client.open_ssh_client(
            paramiko, host="example.com", port=2022, username="u", password="p",
            use_agent=False, host_key_mode=mode, sock=ours,
        )

    def sessions():
        return [t for t in threading.enumerate() if isinstance(t, paramiko.Transport)]

    before = len(sessions())
    with pytest.raises(hostkeys.HostKeyUnknown):
        login(hostkeys.PROMPT)
    assert not known.exists()
    login(hostkeys.AUTO).close()
    assert hostkeys.is_known("example.com", 2022)
    known.write_bytes(known.read_bytes() + b"# mine\n")
    stamp = known.read_bytes()
    login(hostkeys.PROMPT).close()
    # A server that is somebody else is refused in either mode.
    for mode in (hostkeys.AUTO, hostkeys.PROMPT):
        with pytest.raises(TransferError, match="does not match"):
            login(mode, paramiko.ECDSAKey.generate())
    assert known.read_bytes() == stamp
    end = time.monotonic() + 5
    while len(sessions()) > before:
        assert time.monotonic() < end, "a session was left open"
        time.sleep(0.01)


def test_a_deploy_hears_of_an_upload_that_could_not_be_planned(real_tab, monkeypatch):
    """It waits for the answer with the server's lock held."""
    from mysql_runner.transfer import worker as w

    def odd(*_a, **_kw):
        raise ValueError("odd")

    worker, heard = real_tab._worker, []
    worker.deploy_batch_done.connect(lambda token, result: heard.append((token, result["error"])))
    monkeypatch.setattr(w, "expand_local", odd)
    monkeypatch.setattr(worker, "_ensure_session", object)
    monkeypatch.setattr(worker, "_ensure_pool", object)
    with pytest.raises(ValueError):
        worker.deploy_upload("t1", ([("/x", [("a", False)])], None, ""), "/x")
    assert heard == [("t1", "odd")]


# ----- the panel ----------------------------------------------------------
def row(name, state, total=1000):
    job = TransferItem(upload=True, local=name, remote=f"/{name}", size=total)
    job.id, job.state = name, state
    return job


def texts(panel):
    return {
        group.text(0).split("  ·  ")[-1]: [group.child(i).text(0) for i in range(group.childCount())]
        for group in panel._groups()
    }


@pytest.fixture
def panel(qapp):
    made = TransferQueuePanel()
    yield made
    made.deleteLater()


def test_a_long_queue_does_not_hold_the_window(panel, qapp):
    """Each update used to count its whole batch again: ten seconds at a time."""
    names = [f"f{i}" for i in range(3000)]
    panel.start_batch(len(names), "git")
    began, longest = time.perf_counter(), 0.0
    for state in (JobState.QUEUED, JobState.RUNNING, JobState.DONE):
        for name in names:
            panel.update_item(row(name, state))
    while panel._pending or panel._stale:
        before = time.perf_counter()
        qapp.processEvents()
        longest = max(longest, time.perf_counter() - before)
        assert before - began < 60
        time.sleep(0.001)
    group = panel._groups()[0]
    assert group.childCount() == 3000 and group.text(4) == "3000/3000 done"
    assert longest < 1.0


def test_drawing_stops_when_its_time_is_up(panel):
    panel.start_batch(5)
    for name in "abcde":
        panel.update_item(row(name, JobState.DONE))
    for left in (4, 3, 2, 1, 0):
        panel._draw_some(budget=0.0)
        assert len(panel._pending) == left
    assert panel._draw.isActive()  # the count is still to be made


def test_a_batch_is_not_counted_for_every_update(panel, monkeypatch):
    counted = []
    monkeypatch.setattr(panel, "_refresh_batch", counted.append)
    began = time.monotonic()
    for i in range(200):
        panel.update_item(row(f"f{i}", JobState.DONE))
        panel._draw_some()
    assert len(counted) <= 1 + (time.monotonic() - began) / queue_panel.COUNT_EVERY


def test_only_the_latest_state_of_a_file_is_drawn_and_in_its_own_batch(panel):
    panel.start_batch(1, "git")
    panel.update_item(row("a", JobState.QUEUED))
    panel.update_item(row("a", JobState.RUNNING))
    panel._batch_started -= 60  # a later, different run
    panel.start_batch(1, "save")
    panel.update_item(row("b", JobState.QUEUED))
    panel.update_item(row("a", JobState.DONE))  # still belongs to the first
    panel.flush()
    assert texts(panel) == {"save": ["b"], "git sync": ["a"]}
    assert panel._rows["a"].text(4) == "done"
    assert [g.text(4) for g in panel._groups()] == ["0/1 done", "1/1 done"]


def test_clearing_finished_rows_counts_what_is_not_drawn_yet(panel):
    panel.start_batch(3)
    for name in "abc":
        panel.update_item(row(name, JobState.RUNNING))
    panel.flush()
    panel.update_item(row("a", JobState.DONE))  # drawn as running, but done
    panel.update_item(row("d", JobState.DONE))  # never drawn at all
    panel.remove_finished()
    panel.flush()
    assert sorted(panel._rows) == ["b", "c"]
    assert panel._groups()[0].text(4) == "0/2 done"


def test_clearing_everything_forgets_what_was_waiting(panel, qapp):
    panel.start_batch(2)
    panel.update_item(row("a", JobState.RUNNING))
    panel.clear()
    for _ in range(5):
        time.sleep(0.02)
        qapp.processEvents()
    assert not panel._rows and not panel._groups()


# ----- measuring local folders ---------------------------------------------
def test_only_the_latest_measuring_goes_on_and_none_after_closing(real_tab, monkeypatch, tmp_path):
    """Each reload added another walk of the whole folder, for ever."""
    from mysql_runner.ui import file_manager_tab as fmt

    walking, results = [], []

    def endless(path, *, stop):
        walking.append(path)
        while not stop():
            time.sleep(0.002)
        walking.remove(path)

    monkeypatch.setattr(fmt, "local_folder_stats", endless)
    monkeypatch.setattr(real_tab._settings, "folder_stats", True)
    real_tab._local_stats_ready.connect(lambda *a: results.append(a))
    for _ in range(5):
        real_tab._stats_cache.invalidate()  # the tab measured it when it opened
        real_tab._load_local(str(tmp_path / "site"))
    end = time.monotonic() + 10
    while len(walking) != 1:
        assert time.monotonic() < end
        time.sleep(0.005)
    real_tab.cleanup()
    while walking:
        assert time.monotonic() < end
        time.sleep(0.005)
    assert not results


def test_measuring_gives_up_when_told_to(tmp_path):
    from mysql_runner.transfer.treestat import local_folder_stats

    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f").write_bytes(b"123")
    assert local_folder_stats(str(tmp_path)).size == 3
    assert local_folder_stats(str(tmp_path), stop=lambda: True) is None


# ----- closing a tab ------------------------------------------------------
@pytest.mark.parametrize("busy,stuck", [(True, False), (False, False), (True, True)])
def test_a_closed_tab_leaves_no_transfer_thread_and_no_login(real_tab, monkeypatch, busy, stuck):
    """The close it posts to its thread may never run; the queue ends anyway.

    ``stuck``: not even the second try closes anything, as while the thread is
    still waiting for a server that does not answer.
    """
    gate, log, closed = threading.Event(), [], []
    if stuck:
        monkeypatch.setattr(real_tab._worker, "close_connection", lambda: None)

    class Session(GateFS):
        def close(self): closed.append(1)

    pool = TransferPool(
        lambda: Session(log, gate if busy else None),
        options=PoolOptions(workers=2, retries=0, linger=60),
    )
    worker = real_tab._worker
    worker._pool, worker._fs = pool, Session(log)
    pool.submit([item(n) for n in "abcd"])
    end = time.monotonic() + 10
    while len(log) < (2 if busy else 4) or (not busy and not pool.idle()):
        assert time.monotonic() < end
        time.sleep(0.005)
    real_tab.cleanup()
    gate.set()
    while pool._threads or (worker._fs is not None and not stuck):
        assert time.monotonic() < end, "something was left behind"
        time.sleep(0.005)
    assert len(closed) >= 2 and len(log) <= 4
