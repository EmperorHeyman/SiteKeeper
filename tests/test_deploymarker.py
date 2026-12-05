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


# ----- a long deploy keeps its lock alive ------------------------------------------------------
def test_a_stamped_lock_is_not_stale_however_long_ago_it_started():
    long_ago = "2020-01-01T00:00:00Z"
    assert dm.LockInfo(by="x", at=long_ago, session="s").stale()
    assert not dm.LockInfo(by="x", at=long_ago, session="s", seen=dm.now_iso()).stale()


def test_the_stamp_survives_the_owner_file():
    info = dm.LockInfo(by="x", at="2020-01-01T00:00:00Z", session="s", commit=A, seen=dm.now_iso())
    assert dm.LockInfo.from_text(info.to_text()) == info
    # A lock without one reads as before - and so does an older app's.
    plain = dm.LockInfo(by="x", at="2020-01-01T00:00:00Z", session="s", commit=A)
    assert "seen:" not in plain.to_text()
    assert dm.LockInfo.from_text(plain.to_text()) == plain


def test_refresh_stamps_a_lock_that_is_still_ours():
    fs = MemFS()
    dm.open_gate(fs, "/site", dm.my_lock(A, session="s-one"))
    assert dm.refresh_lock(fs, "/site", "s-one") == (True, None)
    holder = dm.peek_lock(fs, "/site")
    assert holder.session == "s-one" and holder.seen and holder.commit == A


def test_refresh_reports_a_lock_somebody_else_took():
    fs = MemFS()
    dm.open_gate(fs, "/site", dm.LockInfo(by="colleague @ pc", at=dm.now_iso(), session="s-other"))
    ours, holder = dm.refresh_lock(fs, "/site", "s-one")
    assert ours is False and holder.by == "colleague @ pc"
    assert "seen:" not in fs.files["/site/.sitekeeper-lock/owner.txt"].decode()  # untouched


def test_refresh_reports_a_lock_that_is_gone():
    assert dm.refresh_lock(MemFS(), "/site", "s-one") == (False, None)


def test_a_stamp_since_the_lock_was_seen_keeps_it_from_being_broken():
    fs = MemFS()
    dm.open_gate(fs, "/site", dm.my_lock(A, session="s-old"))
    seen = dm.peek_lock(fs, "/site")
    dm.refresh_lock(fs, "/site", "s-old")  # it was alive after all
    gate = dm.open_gate(fs, "/site", dm.my_lock(B, session="s-new"), break_lock=True, break_expect=seen)
    assert not gate.locked and gate.holder.session == "s-old"


# ----- finishing after the lock was lost -------------------------------------------------------
def test_close_with_the_lock_taken_over_touches_nothing():
    fs = MemFS()
    fs.files["/site/old.php"] = b"x"
    dm.open_gate(fs, "/site", dm.my_lock(A, session="s-one"))
    # Broken, and taken by a colleague, while the upload ran.
    dm.release_lock(fs, "/site")
    dm.open_gate(fs, "/site", dm.LockInfo(by="colleague @ pc", at=dm.now_iso(), session="s-other"))
    closed = dm.close_gate(
        fs, "/site", marker=marker(), removals=["/site/old.php"], release=True, owner="s-one",
    )
    assert closed.lost and "broken" in closed.error and "colleague" in closed.error
    assert not closed.marker_written and not closed.released
    assert "/site/old.php" in fs.files                      # no removal
    assert dm.read_marker(fs, "/site") is None              # no marker
    assert dm.peek_lock(fs, "/site").session == "s-other"   # their lock stays


def test_close_with_the_lock_simply_gone_does_not_mark():
    fs = MemFS()
    dm.open_gate(fs, "/site", dm.my_lock(A, session="s-one"))
    dm.release_lock(fs, "/site")
    closed = dm.close_gate(fs, "/site", marker=marker(), release=True, owner="s-one")
    assert closed.lost and not closed.marker_written
    assert dm.read_marker(fs, "/site") is None


def test_close_with_its_own_lock_finishes_as_always():
    fs = MemFS()
    dm.open_gate(fs, "/site", dm.my_lock(A, session="s-one"))
    closed = dm.close_gate(fs, "/site", marker=marker(), release=True, owner="s-one")
    assert not closed.lost and closed.marker_written and closed.released


def test_close_with_an_unsigned_lock_takes_it_for_its_own():
    # take_lock carries on when the owner file cannot be written.
    fs = MemFS()
    fs.dirs.add("/site/.sitekeeper-lock")
    closed = dm.close_gate(fs, "/site", marker=marker(), release=True, owner="s-one")
    assert not closed.lost and closed.marker_written and closed.released
