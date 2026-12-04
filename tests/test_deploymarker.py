from fakes import MemFS
from mysql_runner.transfer import deploymarker as dm
from mysql_runner.transfer.base import TransferError

A, B, C = "a" * 40, "b" * 40, "c" * 40


def marker(commit=A):
    return dm.DeployMarker(commit=commit, branch="main", by=dm.who(), at=dm.now_iso(), app="test")


def fs_with_marker(commit=A):
    fs = MemFS()
    dm.write_marker(fs, "/site", marker(commit))
    return fs


# ----- the whole life of a gate (regression of the earlier scratch repro) -----
def test_gate_then_close_writes_the_marker_and_releases_the_lock():
    fs = MemFS()
    gate = dm.open_gate(fs, "/site", dm.my_lock(A, session="s-one"))
    assert gate.marker is None and gate.locked and not gate.error
    assert "/site/.sitekeeper-lock" in fs.dirs
    assert "/site/.sitekeeper-lock/owner.txt" in fs.files
    closed = dm.close_gate(fs, "/site", marker=marker(), removals=[], release=True)
    assert closed.marker_written and closed.released and not closed.error
    assert dm.read_marker(fs, "/site").commit == A
    assert "/site/.sitekeeper-lock" not in fs.dirs
    assert not any(f.startswith("/site/.sitekeeper-lock") for f in fs.files)


def test_a_second_deploy_is_refused_while_the_first_holds_the_lock():
    fs = MemFS()
    dm.open_gate(fs, "/site", dm.my_lock(A, session="s-one"))
    second = dm.open_gate(fs, "/site", dm.my_lock(B, session="s-two"))
    assert not second.locked
    assert second.holder is not None
    assert second.holder.session == "s-one" and second.holder.by == dm.who()


def test_the_next_marker_replaces_the_old_one_through_the_base_replace():
    fs = fs_with_marker(A)
    gate = dm.open_gate(fs, "/site", dm.my_lock(C, session="s-one"))
    assert gate.marker.commit == A and gate.locked
    closed = dm.close_gate(fs, "/site", marker=marker(C), release=True)
    assert closed.marker_written
    assert dm.read_marker(fs, "/site").commit == C
    assert not any(".tmp-" in f for f in fs.files)


# ----- reading without taking anything -------------------------------------------
def test_read_status_reports_the_marker_and_no_lock():
    status = dm.read_status(fs_with_marker(A), "/site")
    assert status.marker.commit == A
    assert not status.locked and status.holder is None and status.error == ""


def test_read_status_with_no_marker_and_no_lock_is_empty():
    status = dm.read_status(MemFS(), "/site")
    assert status == dm.Status()


def test_read_status_reports_a_held_lock_and_its_holder():
    fs = fs_with_marker(A)
    lock = dm.my_lock(B, session="s-one")
    dm.open_gate(fs, "/site", lock)
    status = dm.read_status(fs, "/site")
    assert status.locked
    assert status.holder == lock
    assert status.marker.commit == A


def test_read_status_with_unsigned_lock_gives_an_empty_holder():
    fs = MemFS()
    fs.dirs.add("/site/.sitekeeper-lock")
    status = dm.read_status(fs, "/site")
    assert status.locked and status.holder == dm.LockInfo()


def test_read_status_reports_an_unreadable_marker_as_error():
    class Flaky(MemFS):
        def read_range(self, path, offset=0, length=0):
            raise TransferError("connection reset")

    fs = Flaky()
    fs.files["/site/.sitekeeper-deployed"] = b"commit: " + A.encode()
    status = dm.read_status(fs, "/site")
    assert "could not be read" in status.error
    assert status.marker is None and not status.locked


def test_read_status_never_takes_the_lock():
    fs = fs_with_marker(A)
    before = dict(fs.files), set(fs.dirs)
    dm.read_status(fs, "/site")
    assert "/site/.sitekeeper-lock" not in fs.dirs
    assert (dict(fs.files), set(fs.dirs)) == before


def test_read_status_of_a_folder_that_is_not_there_creates_nothing():
    fs = MemFS()
    status = dm.read_status(fs, "/nowhere")
    assert status == dm.Status()
    assert "/nowhere" not in fs.dirs


# ----- the decision -----------------------------------------------------------------
def test_decide_first_deploy_compares_everything():
    assert dm.decide(dm.FIRST, marker=None, old="abc1234") == (dm.FULL, "")


def test_decide_ungated_keeps_the_diff_from_old():
    assert dm.decide(dm.UNGATED, marker=None, old="abc1234") == (dm.DEPLOY, "abc1234")
    assert dm.decide(dm.UNGATED, marker=None, old="") == (dm.FULL, "")


# ----- a one-off push is not a first deploy ----------------------------------------------
def test_decide_first_deploy_can_keep_the_diff_from_old():
    # A commit pushed from the offer strip into a folder nothing is syncing:
    # that one commit, not a whole-folder comparison.
    assert dm.decide(dm.FIRST, marker=None, old="abc1234", compare_first=False) == (dm.DEPLOY, "abc1234")
    assert dm.decide(dm.FIRST, marker=None, old="", compare_first=False) == (dm.FULL, "")


# ----- breaking a lock only if it is still the one that was seen ----------------------------
def test_break_lock_with_the_expected_holder_breaks_it():
    fs = MemFS()
    seen = dm.my_lock(A, session="s-old")
    dm.open_gate(fs, "/site", seen)
    gate = dm.open_gate(fs, "/site", dm.my_lock(B, session="s-new"), break_lock=True, break_expect=seen)
    assert gate.locked and not gate.error


def test_break_lock_refuses_to_break_a_lock_somebody_else_took_since():
    fs = MemFS()
    seen = dm.my_lock(A, session="s-old")
    newer = dm.LockInfo(by="colleague @ pc", at=dm.now_iso(), session="s-other", commit=C)
    dm.open_gate(fs, "/site", newer)  # the lock now belongs to a different deploy
    gate = dm.open_gate(fs, "/site", dm.my_lock(B, session="s-new"), break_lock=True, break_expect=seen)
    assert not gate.locked
    assert gate.holder is not None and gate.holder.by == "colleague @ pc"
    assert "/site/.sitekeeper-lock" in fs.dirs  # theirs, untouched


def test_break_lock_without_an_expected_holder_still_breaks_unconditionally():
    fs = MemFS()
    dm.open_gate(fs, "/site", dm.LockInfo(by="x @ y", at=dm.now_iso(), session="s", commit=A))
    gate = dm.open_gate(fs, "/site", dm.my_lock(B, session="s-new"), break_lock=True)
    assert gate.locked


def test_break_lock_when_the_lock_is_already_gone_just_takes_it():
    fs = MemFS()
    seen = dm.my_lock(A, session="s-old")
    gate = dm.open_gate(fs, "/site", dm.my_lock(B, session="s-new"), break_lock=True, break_expect=seen)
    assert gate.locked
