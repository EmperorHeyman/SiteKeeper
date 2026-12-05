import time
from datetime import datetime, timezone

from mysql_runner.transfer import deploymarker as dm
from mysql_runner.transfer import deploystatus as ds


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def marker(commit):
    return dm.DeployMarker(commit=commit, branch="main", by="a @ pc", at=dm.now_iso())


def compute(repo, read, folder="site", repo_path=None):
    local = repo.abs(folder) if folder else repo.path
    return ds.compute_status(
        rule_id="r1", name="Site", local=local, remote="/site",
        repo=repo.path if repo_path is None else repo_path, read=read,
    )


# ----- marker versus HEAD -----------------------------------------------------------
def test_no_marker_is_not_recorded_and_deployable(repo):
    repo.commit({"site/a.txt": "1"}, "first")
    status = compute(repo, dm.Status())
    assert status.state == ds.NOT_RECORDED
    assert status.head == repo.head()
    assert status.can_deploy


def test_marker_at_head_is_up_to_date(repo):
    c1 = repo.commit({"site/a.txt": "1"}, "first")
    status = compute(repo, dm.Status(marker=marker(c1)))
    assert status.state == ds.UP_TO_DATE
    assert not status.can_deploy and status.commits == ()


def test_marker_behind_head_lists_the_commits_newest_first(repo):
    c1 = repo.commit({"site/a.txt": "1"}, "first")
    repo.commit({"site/a.txt": "2"}, "second")
    repo.commit({"site/a.txt": "3"}, "third")
    status = compute(repo, dm.Status(marker=marker(c1)))
    assert status.state == ds.BEHIND
    assert [c.subject for c in status.commits] == ["third", "second"]
    assert status.can_deploy


def test_commits_elsewhere_in_the_repo_do_not_count(repo):
    c1 = repo.commit({"site/a.txt": "1", "other/b.txt": "1"}, "first")
    repo.commit({"other/b.txt": "2"}, "only other")
    repo.commit({"other/b.txt": "3"}, "only other again")
    status = compute(repo, dm.Status(marker=marker(c1)))
    assert status.state == ds.UP_TO_DATE
    assert "nothing under this folder" in status.reason.lower()
    assert not status.can_deploy


def test_commits_in_the_folder_count_but_not_those_outside(repo):
    c1 = repo.commit({"site/a.txt": "1", "other/b.txt": "1"}, "first")
    repo.commit({"site/a.txt": "2"}, "site change")
    repo.commit({"other/b.txt": "2"}, "other change")
    status = compute(repo, dm.Status(marker=marker(c1)))
    assert status.state == ds.BEHIND
    assert [c.subject for c in status.commits] == ["site change"]


def test_czech_subject_and_spaces_in_the_folder_path(repo):
    c1 = repo.commit({"my site/a.txt": "1"}, "first")
    repo.commit({"my site/a.txt": "2"}, "Rezervace 1.1.2: PDF lístky")
    status = compute(repo, dm.Status(marker=marker(c1)), folder="my site")
    assert status.state == ds.BEHIND
    assert [c.subject for c in status.commits] == ["Rezervace 1.1.2: PDF lístky"]


# ----- refusals -------------------------------------------------------------------------
def test_server_ahead_of_this_copy_is_blocked(repo):
    c1 = repo.commit({"site/a.txt": "1"}, "first")
    c2 = repo.commit({"site/a.txt": "2"}, "second")
    repo.git("reset", "--hard", c1)
    status = compute(repo, dm.Status(marker=marker(c2)))
    assert status.state == ds.BLOCKED
    assert status.reason.startswith("The server is already at a newer commit")
    assert not status.can_deploy


def test_marker_unknown_to_this_repo_is_blocked(repo):
    repo.commit({"site/a.txt": "1"}, "first")
    status = compute(repo, dm.Status(marker=marker("f" * 40)))
    assert status.state == ds.BLOCKED
    assert "not in your copy" in status.reason
    assert not status.can_deploy


# ----- the lock ---------------------------------------------------------------------------
def locked(by="other @ pc", age=30.0, session="s"):
    return dm.Status(
        locked=True,
        holder=dm.LockInfo(by=by, at=iso(time.time() - age), session=session),
    )


def test_fresh_foreign_lock_is_locked_and_not_breakable(repo):
    repo.commit({"site/a.txt": "1"}, "first")
    status = compute(repo, locked())
    assert status.state == ds.LOCKED
    assert not status.breakable and not status.can_deploy
    assert "other @ pc" in status.reason


def test_stale_lock_is_breakable(repo):
    repo.commit({"site/a.txt": "1"}, "first")
    status = compute(repo, locked(age=dm.STALE_AFTER + 60))
    assert status.state == ds.LOCKED and status.breakable and status.can_deploy


def test_lock_taken_on_this_machine_is_breakable(repo):
    repo.commit({"site/a.txt": "1"}, "first")
    status = compute(repo, locked(by=dm.who(), age=5))
    assert status.state == ds.LOCKED and status.breakable and status.can_deploy


def test_unsigned_lock_is_breakable(repo):
    repo.commit({"site/a.txt": "1"}, "first")
    status = compute(repo, dm.Status(locked=True, holder=dm.LockInfo()))
    assert status.state == ds.LOCKED and status.breakable and status.can_deploy


# ----- things that go wrong -----------------------------------------------------------------
def test_read_error_is_an_error(repo):
    repo.commit({"site/a.txt": "1"}, "first")
    status = compute(repo, dm.Status(error="connection reset"))
    assert status.state == ds.ERROR and status.reason == "connection reset"
    assert not status.can_deploy


def test_no_repository_is_an_error(repo, tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    status = ds.compute_status(
        rule_id="r1", name="Site", local=str(folder), remote="/site",
        repo="", read=dm.Status(),
    )
    assert status.state == ds.ERROR and "git repository" in status.reason
    assert not status.can_deploy


def test_repository_without_commits_is_an_error(repo):
    status = compute(repo, dm.Status(), folder=None)
    assert status.state == ds.ERROR and "no commits" in status.reason
    assert not status.can_deploy


# ----- a comparison that did not see everything must not be trusted ----------------------
from mysql_runner.transfer import hashing  # noqa: E402


def snap(files, *, truncated=False, errors=()):
    shot = hashing.TreeSnapshot(root="r")
    for rel, (size, modified, digest) in files.items():
        shot.files[rel] = hashing.FileInfo(rel=rel, size=size, modified=modified, digest=digest)
    shot.truncated = truncated
    shot.errors = list(errors)
    return shot


def test_a_complete_comparison_has_no_gaps():
    local = snap({"a.php": (1, 1.0, "x")})
    remote = snap({"a.php": (1, 1.0, "x")})
    assert ds.comparison_gaps(hashing.compare(local, remote)) == ""


def test_a_truncated_snapshot_is_a_gap_on_either_side():
    full = snap({"a.php": (1, 1.0, "x")})
    cut = snap({"a.php": (1, 1.0, "x")}, truncated=True)
    assert "more files" in ds.comparison_gaps(hashing.compare(cut, full))
    assert "more files" in ds.comparison_gaps(hashing.compare(full, cut))


def test_paths_that_could_not_be_read_are_a_gap():
    local = snap({"a.php": (1, 1.0, "x")})
    remote = snap({"a.php": (1, 1.0, "x")}, errors=["b.php: permission denied"])
    assert "could not be read" in ds.comparison_gaps(hashing.compare(local, remote))


def test_files_that_could_not_be_compared_are_a_gap():
    # same size, no timestamps, no digests: the comparison cannot say
    local = snap({"a.php": (1, None, "")})
    remote = snap({"a.php": (1, None, "")})
    report = hashing.compare(local, remote)
    assert report.statuses["a.php"] == hashing.DiffStatus.UNKNOWN
    assert "could not be compared" in ds.comparison_gaps(report)


def test_a_report_without_snapshots_has_no_gaps():
    assert ds.comparison_gaps(hashing.DiffReport()) == ""


def test_a_locked_status_carries_the_holder_and_whether_it_is_stale(repo):
    repo.commit({"site/a.txt": "1"}, "first")
    fresh = compute(repo, locked(age=30))
    assert fresh.holder is not None and fresh.holder.by == "other @ pc" and not fresh.stale
    old = compute(repo, locked(age=dm.STALE_AFTER + 60))
    assert old.stale and old.holder is not None


def test_a_list_cut_at_its_limit_says_there_are_more(repo, monkeypatch):
    monkeypatch.setattr(ds, "LIST_LIMIT", 3)
    c0 = repo.commit({"site/a.txt": "0"}, "base")
    for i in range(1, 5):
        repo.commit({"site/a.txt": str(i)}, f"change {i}")
    status = compute(repo, dm.Status(marker=marker(c0)))
    assert status.state == ds.BEHIND
    assert len(status.commits) == 3 and status.more
    assert status.commits[0].subject == "change 4"


def test_a_list_within_its_limit_has_no_more(repo, monkeypatch):
    monkeypatch.setattr(ds, "LIST_LIMIT", 3)
    c0 = repo.commit({"site/a.txt": "0"}, "base")
    for i in range(1, 4):
        repo.commit({"site/a.txt": str(i)}, f"change {i}")
    status = compute(repo, dm.Status(marker=marker(c0)))
    assert len(status.commits) == 3 and not status.more


def test_a_stamped_lock_is_not_offered_as_stale(repo):
    repo.commit({"site/a.txt": "1"}, "first")
    holder = dm.LockInfo(by="colleague @ pc", at="2020-01-01T00:00:00Z", session="s", seen=dm.now_iso())
    status = compute(repo, dm.Status(locked=True, holder=holder))
    assert status.state == ds.LOCKED and not status.stale and not status.breakable
