"""A commit deploy that has to compare the whole folder keeps its lock, sends
the difference as the tracked batch, and marks the server only when clean.

FileManagerTab methods run for real against a MagicMock standing in for
``self`` (see fakes.bind); git and the deploy marker are real.
"""
import os
import threading
from unittest.mock import MagicMock

import pytest

from fakes import bind, tab_stub
from mysql_runner.transfer import deploymarker as dm
from mysql_runner.transfer.syncrules import SyncMode, SyncRule
from mysql_runner.ui import file_manager_tab as fmt
from mysql_runner.ui.file_manager_tab import FileManagerTab, _Deploy

TOKEN_NEW = "a" * 40


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "site"
    path.mkdir()
    return str(path)


def make_rule(folder, **kw):
    return SyncRule(
        profile_id="p", local=folder, remote="/site",
        mode=SyncMode.ON_COMMIT, id="r1", **kw,
    )


def make_deploy(**kw):
    values = dict(rule_id="r1", repo="repo", old="", new=TOKEN_NEW,
                  remote="/site", entry=object())
    values.update(kw)
    return _Deploy(**values)


def plan(**kw):
    values = {"action": dm.FULL, "how": dm.FIRST, "dirty": [], "changes": None,
              "subject": "s", "base": ""}
    values.update(kw)
    return values


def plan_stub(deploy, rule):
    stub = tab_stub(_deploys={deploy.token: deploy}, _closing=False)
    stub._rule.return_value = rule
    return bind(stub, FileManagerTab, "_on_deploy_plan")


# ----- planning: the comparison now happens under the lock -------------------------
def test_first_deploy_runs_the_comparison_under_the_lock(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True)
    stub = plan_stub(deploy, rule)
    stub._on_deploy_plan(deploy.token, plan())
    stub._compare_for_deploy.assert_called_once_with(deploy, rule, guess=True)
    stub._finish_deploy.assert_not_called()
    stub._sync_now.assert_not_called()
    assert deploy.markable is True


def test_dirty_tree_withholds_the_marker_but_still_compares(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True)
    stub = plan_stub(deploy, rule)
    stub._on_deploy_plan(deploy.token, plan(dirty=[" M a.php"]))
    assert deploy.markable is False
    assert "uncommitted" in deploy.unmarked
    stub._compare_for_deploy.assert_called_once_with(deploy, rule, guess=True)


def test_git_unable_to_say_withholds_the_marker(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True)
    stub = plan_stub(deploy, rule)
    stub._on_deploy_plan(deploy.token, plan(dirty=None))
    assert deploy.markable is False
    assert "git could not say" in deploy.unmarked
    stub._compare_for_deploy.assert_called_once_with(deploy, rule, guess=True)


def test_a_plan_without_the_dirty_answer_withholds_the_marker(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True)
    stub = plan_stub(deploy, rule)
    answer = plan()
    del answer["dirty"]
    stub._on_deploy_plan(deploy.token, answer)
    assert deploy.markable is False


def test_git_unable_to_list_changes_also_compares_under_the_lock(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True)
    stub = plan_stub(deploy, rule)
    stub._on_deploy_plan(deploy.token, plan(action=dm.DEPLOY, changes=None, base="b" * 40))
    # Git cannot diff from the commit that is trusted, so the server's file
    # sizes say what is missing - never a download of every file.
    stub._compare_for_deploy.assert_called_once_with(deploy, rule, guess=True)
    stub._send_deploy.assert_not_called()


def test_a_diff_deploy_does_not_compare(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True)
    stub = plan_stub(deploy, rule)
    stub._on_deploy_plan(
        deploy.token, plan(action=dm.DEPLOY, changes=[("M", "a.php")], base="b" * 40)
    )
    stub._compare_for_deploy.assert_not_called()
    stub._send_deploy.assert_called_once()


def _plan_thread(repo, deploy, rule):
    """Run the real _plan_deploy; return the plan dict its thread emitted."""
    stub = tab_stub()
    stub._rule.return_value = rule
    done = threading.Event()
    got = {}

    def capture(token, answer):
        got["answer"] = answer
        done.set()

    stub._deploy_plan_ready.emit.side_effect = capture
    bind(stub, FileManagerTab, "_plan_deploy")
    stub._plan_deploy(deploy)
    assert done.wait(30), "the plan thread never answered"
    return got["answer"]


def test_plan_reports_a_dirty_tree_when_a_comparison_is_needed(repo):
    repo.commit({"site/a.php": "1"}, "first")
    repo.write("site/a.php", "edited")
    rule = make_rule(repo.abs("site"))
    deploy = make_deploy(repo=repo.path, new=repo.head(), marker=None, lock_held=True)
    answer = _plan_thread(repo, deploy, rule)
    assert answer["action"] == dm.FULL
    assert answer["dirty"] and "a.php" in answer["dirty"][0]


def test_plan_reports_a_clean_tree_as_empty(repo):
    repo.commit({"site/a.php": "1"}, "first")
    rule = make_rule(repo.abs("site"))
    deploy = make_deploy(repo=repo.path, new=repo.head(), marker=None, lock_held=True)
    assert _plan_thread(repo, deploy, rule)["dirty"] == []


def test_plan_skips_the_dirty_check_when_the_diff_suffices(repo):
    c1 = repo.commit({"site/a.php": "1"}, "first")
    c2 = repo.commit({"site/a.php": "2"}, "second")
    repo.write("site/a.php", "edited after the commit")
    rule = make_rule(repo.abs("site"))
    marker = dm.DeployMarker(commit=c1, by="x", at=dm.now_iso())
    deploy = make_deploy(repo=repo.path, new=c2, marker=marker, lock_held=True)
    answer = _plan_thread(repo, deploy, rule)
    assert answer["action"] == dm.DEPLOY
    assert answer["dirty"] == []


# ----- starting the comparison -------------------------------------------------------
def test_compare_for_deploy_tags_the_scan_with_the_deploy_token(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True)
    stub = bind(tab_stub(_deploy_scans={}), FileManagerTab, "_compare_for_deploy")
    stub._sync_now.return_value = True
    stub._compare_for_deploy(deploy, rule)
    assert deploy.compared is True
    assert stub._deploy_scans == {"r1": deploy.token}
    stub._finish_deploy.assert_not_called()


def test_failure_to_start_the_scan_releases_the_lock(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True)
    stub = bind(tab_stub(_deploy_scans={}), FileManagerTab, "_compare_for_deploy")
    stub._sync_now.return_value = False
    stub._compare_for_deploy(deploy, rule)
    stub._finish_deploy.assert_called_once()
    args, kwargs = stub._finish_deploy.call_args
    assert args[0] is deploy and kwargs["kind"] == "failed"
    assert stub._deploy_scans == {}


def _sync_stub(folder, **attrs):
    values = dict(_closing=False, _connected=True, _sync_running=set(), _capabilities=set())
    values.update(attrs)
    stub = bind(tab_stub(**values), FileManagerTab, "_sync_now")
    stub._sync_with_hashes.return_value = True
    return stub


def test_sync_now_says_whether_it_asked_for_a_scan(folder):
    rule = make_rule(folder)
    stub = _sync_stub(folder)
    assert stub._sync_now(rule) is True
    stub._sync_scan_requested.emit.assert_called_once()
    assert rule.id in stub._sync_running


def test_sync_now_says_no_when_a_scan_is_already_running(folder):
    rule = make_rule(folder)
    stub = _sync_stub(folder, _sync_running={"r1"})
    assert stub._sync_now(rule) is False
    stub._sync_scan_requested.emit.assert_not_called()


def test_sync_now_says_no_when_not_connected_or_folder_gone(folder, tmp_path):
    rule = make_rule(folder)
    assert _sync_stub(folder, _connected=False)._sync_now(rule) is False
    gone = make_rule(str(tmp_path / "missing"))
    assert _sync_stub(folder)._sync_now(gone) is False
    assert _sync_stub(folder)._sync_now(None) is False


# ----- the comparison's result ----------------------------------------------------------
def scan_stub(deploy, **attrs):
    stub = tab_stub(_deploys={deploy.token: deploy} if deploy else {}, _closing=False, **attrs)
    return bind(stub, FileManagerTab, "_on_deploy_scan", "_send_targets", "_withhold_marker")


def test_scan_report_with_files_goes_out_as_the_tracked_batch(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True, compared=True)
    stub = scan_stub(deploy)
    stub._report_targets.return_value = ([os.path.join(folder, "a.php")], [])
    stub._confirm_production.return_value = True
    stub._on_deploy_scan(deploy.token, rule, object())
    stub._deploy_upload_requested.emit.assert_called_once()
    assert stub._deploy_upload_requested.emit.call_args[0][0] == deploy.token
    assert deploy.uploads == 1
    stub._finish_deploy.assert_not_called()


def test_a_comparison_always_asks_before_removing_server_only_files(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True, compared=True)
    stub = scan_stub(deploy)
    stub._report_targets.return_value = ([], ["/site/uploads/cache.dat"])
    stub._confirm_production.return_value = True
    stub._confirm_removals.return_value = False
    stub._on_deploy_scan(deploy.token, rule, object())
    stub._confirm_removals.assert_called_once()
    # Kept on the server - and still marked: server-only files (uploads,
    # caches) are not a gap in the commit, and holding the marker back for
    # them re-compared the whole folder on every commit, asking each time.
    assert deploy.removals == [] and deploy.complete is True
    args, kwargs = stub._finish_deploy.call_args
    assert kwargs.get("removals") == [] and kwargs.get("mark") is True


def test_kept_git_deletions_still_hold_the_marker_back(folder):
    # A commit diff is different: what it would remove, git deleted. Keeping
    # those leaves the server short of the commit, so it is not marked.
    rule, deploy = make_rule(folder), make_deploy(lock_held=True)
    stub = scan_stub(deploy)
    removals = [f"/site/old{i}.php" for i in range(fmt._BULK_REMOVAL + 1)]
    stub._confirm_production.return_value = True
    stub._confirm_removals.return_value = False
    stub._send_targets(deploy, rule, [], removals)
    assert deploy.complete is False
    assert stub._finish_deploy.call_args[1]["mark"] is False


def test_accepted_removals_are_sent_with_the_finish(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True, compared=True)
    stub = scan_stub(deploy)
    stub._report_targets.return_value = ([], ["/site/old.php"])
    stub._confirm_production.return_value = True
    stub._confirm_removals.return_value = True
    stub._on_deploy_scan(deploy.token, rule, object())
    args, kwargs = stub._finish_deploy.call_args
    assert kwargs["removals"] == ["/site/old.php"] and kwargs["mark"] is True


def test_nothing_to_send_after_a_comparison_marks_when_clean(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True, compared=True)
    stub = bind(tab_stub(), FileManagerTab, "_send_targets")
    stub._send_targets(deploy, rule, [], [])
    stub._finish_deploy.assert_called_once()
    args, kwargs = stub._finish_deploy.call_args
    # Nothing fixed yet: the last look at git may still withhold the marker,
    # so what happened is said once the server has answered.
    assert args[1] is None
    assert kwargs["mark"] is True


def test_in_step_and_marked_says_both():
    deploy = make_deploy(lock_held=True, compared=True)
    stub = finished_stub(deploy)
    stub._on_deploy_finished(deploy.token, dm.Closed(released=True, marker_written=True))
    args, kwargs = stub._close_deploy.call_args
    assert "already in step with the server" in args[1]
    assert "the server is now at" in args[1] and kwargs["kind"] == "done"


def test_in_step_but_withheld_by_the_recheck_does_not_claim_a_mark():
    deploy = make_deploy(lock_held=True, compared=True, markable=False,
                         unmarked="the folder was edited while it was being deployed")
    stub = finished_stub(deploy)
    stub._on_deploy_finished(deploy.token, dm.Closed(released=True))
    args, kwargs = stub._close_deploy.call_args
    assert "already in step with the server" in args[1]
    assert "not marked: the folder was edited" in args[1]


def test_an_ungated_comparison_in_step_still_says_so(folder):
    rule, deploy = make_rule(folder), make_deploy(compared=True)  # no lock held
    stub = bind(tab_stub(), FileManagerTab, "_send_targets")
    stub._send_targets(deploy, rule, [], [])
    assert "already in step" in stub._finish_deploy.call_args[0][1]


def test_nothing_to_send_for_a_commit_diff_keeps_its_wording(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True)
    stub = bind(tab_stub(), FileManagerTab, "_send_targets")
    stub._send_targets(deploy, rule, [], [])
    assert "nothing in the commit touches this folder" in stub._finish_deploy.call_args[0][1]


def test_a_report_that_never_came_releases_the_lock(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True, compared=True)
    stub = scan_stub(deploy)
    stub._on_deploy_scan(deploy.token, rule, None)
    args, kwargs = stub._finish_deploy.call_args
    assert args[0] is deploy and kwargs["kind"] == "failed"


def test_a_rule_removed_during_the_comparison_releases_the_lock(folder):
    deploy = make_deploy(lock_held=True, compared=True)
    stub = scan_stub(deploy)
    stub._on_deploy_scan(deploy.token, None, object())
    assert stub._finish_deploy.call_args[0][0] is deploy


def test_late_scan_for_an_abandoned_deploy_is_ignored(folder):
    rule = make_rule(folder)
    stub = tab_stub(_deploys={}, _closing=False)
    bind(stub, FileManagerTab, "_on_deploy_scan")
    stub._on_deploy_scan("gone", rule, object())
    stub._send_targets.assert_not_called()
    stub._finish_deploy.assert_not_called()
    stub._deploy_upload_requested.emit.assert_not_called()


# ----- finishing: the marker --------------------------------------------------------------
def finish_payload(deploy):
    stub = tab_stub(_connected=True)
    bind(stub, FileManagerTab, "_finish_deploy")
    stub._finish_deploy(deploy, None, mark=True)
    return stub._deploy_finish_requested.emit.call_args[0][1]


def test_marker_is_withheld_when_the_deploy_is_not_markable():
    deploy = make_deploy(markable=False, lock_held=True, remote="/site")
    payload = finish_payload(deploy)
    assert payload["marker"] is None
    assert payload["release"] is True


def test_marker_is_written_when_the_deploy_is_markable():
    deploy = make_deploy(markable=True, lock_held=True, remote="/site")
    payload = finish_payload(deploy)
    assert payload["marker"] is not None and payload["marker"].commit == TOKEN_NEW


def finished_stub(deploy):
    stub = tab_stub(_deploys={deploy.token: deploy})
    stub._rule.return_value = make_rule(os.getcwd())
    return bind(stub, FileManagerTab, "_on_deploy_finished")


def test_a_withheld_marker_is_explained_in_the_outcome():
    deploy = make_deploy(
        lock_held=True, markable=False, uploads=3, compared=True,
        unmarked="there are uncommitted changes in C:/site; commit or stash them and deploy again",
    )
    stub = finished_stub(deploy)
    stub._on_deploy_finished(deploy.token, dm.Closed(released=True))
    args, kwargs = stub._close_deploy.call_args
    assert "all 3 uploaded - not marked: there are uncommitted changes" in args[1]
    assert kwargs["kind"] == "info"


def test_a_written_marker_is_reported_as_done_even_with_a_reason_set():
    deploy = make_deploy(lock_held=True, uploads=3, unmarked="stale reason")
    stub = finished_stub(deploy)
    stub._on_deploy_finished(deploy.token, dm.Closed(released=True, marker_written=True))
    args, kwargs = stub._close_deploy.call_args
    assert "the server is now at" in args[1] and kwargs["kind"] == "done"


# ----- failures and loose ends ------------------------------------------------------------
def failure_stub(deploy, rule_id="r1"):
    stub = tab_stub(
        _sync_running={rule_id}, _sync_retries={}, _closing=False,
        _deploy_scans={rule_id: deploy.token}, _deploys={deploy.token: deploy},
        _activity_events={},
    )
    return bind(
        stub, FileManagerTab, "_on_sync_scan_failed", "_on_sync_scan_error",
        "_fail_deploy_scan", "_scan_not_for_deploy",
    )


def test_scan_failure_releases_the_deploy_lock():
    deploy = make_deploy(lock_held=True, compared=True)
    stub = failure_stub(deploy)
    stub._on_sync_scan_failed("boom")
    args, kwargs = stub._finish_deploy.call_args
    assert args[0] is deploy and kwargs["kind"] == "failed"
    assert "boom" in args[1]
    assert stub._deploy_scans == {}


def test_a_busy_scan_failure_keeps_the_deploy_waiting(monkeypatch):
    monkeypatch.setattr(fmt, "QTimer", MagicMock())
    deploy = make_deploy(lock_held=True, compared=True)
    stub = failure_stub(deploy)
    stub._on_sync_scan_failed("The tool channel is busy")
    assert stub._deploy_scans == {"r1": deploy.token}
    stub._finish_deploy.assert_not_called()
    assert stub._sync_retries == {"r1": 1}


def test_a_retry_that_cannot_restart_the_scan_releases_the_lock():
    deploy = make_deploy(lock_held=True, compared=True)
    stub = bind(
        tab_stub(_sync_running=set(), _deploy_scans={"r1": deploy.token},
                 _deploys={deploy.token: deploy}, _sync_retries={"r1": 1}),
        FileManagerTab, "_retry_sync", "_fail_deploy_scan",
    )
    stub._sync_now.return_value = False
    stub._retry_sync("r1")
    args, kwargs = stub._finish_deploy.call_args
    assert args[0] is deploy and kwargs["kind"] == "failed"
    assert stub._deploy_scans == {}


def test_a_retry_that_finds_a_scan_already_running_waits_for_it():
    deploy = make_deploy(lock_held=True, compared=True)
    stub = bind(
        tab_stub(_sync_running={"r1"}, _deploy_scans={"r1": deploy.token},
                 _deploys={deploy.token: deploy}, _sync_retries={"r1": 1}),
        FileManagerTab, "_retry_sync",
    )
    stub._sync_now.return_value = False
    stub._retry_sync("r1")
    stub._finish_deploy.assert_not_called()
    assert stub._deploy_scans == {"r1": deploy.token}


def test_scan_result_for_a_deploy_goes_to_the_deploy(folder):
    rule, report = make_rule(folder), object()
    stub = bind(
        tab_stub(_sync_running={"r1"}, _sync_retries={}, _deploy_scans={"r1": "tok"},
                 _deploys={"tok": make_deploy()}),
        FileManagerTab, "_on_sync_scan", "_scan_not_for_deploy",
    )
    stub._rule.return_value = rule
    stub._on_sync_scan({"rule_id": "r1", "report": report})
    stub._on_deploy_scan.assert_called_once_with("tok", rule, report)
    assert stub._deploy_scans == {}
    stub._upload_tree.assert_not_called()
    stub._activity().log_event.assert_not_called()


def test_closing_a_deploy_keeps_a_scan_that_is_still_coming():
    # Its report is still on the way; dropping the entry now would let that
    # report be treated as a plain Sync now (untracked upload, removals asked).
    deploy = make_deploy(lock_held=True, compared=True)
    stub = bind(
        tab_stub(
            _deploys={deploy.token: deploy}, _deploy_roots={"/site": deploy.token},
            _deploy_waiting={}, _closing=False,
            _deploy_scans={"r1": deploy.token, "r2": "other"},
        ),
        FileManagerTab, "_close_deploy",
    )
    stub._close_deploy(deploy, "done")
    assert stub._deploy_scans == {"r1": deploy.token, "r2": "other"}


def test_a_late_report_for_a_closed_deploy_is_dropped_not_synced_plainly(folder):
    rule = make_rule(folder)
    stub = bind(
        tab_stub(_sync_running={"r1"}, _sync_retries={}, _deploy_scans={"r1": "gone"},
                 _deploys={}, _closing=False, _activity_events={}),
        FileManagerTab, "_on_sync_scan", "_on_deploy_scan", "_scan_not_for_deploy",
    )
    stub._rule.return_value = rule
    stub._on_sync_scan({"rule_id": "r1", "report": object()})
    stub._upload_tree.assert_not_called()
    stub._send_targets.assert_not_called()
    stub._activity().log_event.assert_not_called()
    assert stub._deploy_scans == {}


def test_a_scan_already_running_is_waited_for_not_failed(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True)
    stub = bind(
        tab_stub(_deploy_scans={"r1": "old"}, _sync_running={"r1"}),
        FileManagerTab, "_compare_for_deploy",
    )
    stub._compare_for_deploy(deploy, rule)
    assert stub._deploy_scans == {"r1": deploy.token}
    assert stub._deploy_rescan == {"r1"}
    stub._sync_now.assert_not_called()
    stub._finish_deploy.assert_not_called()


def test_a_comparison_that_cannot_start_fails_the_deploy(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True)
    stub = bind(
        tab_stub(_deploy_scans={}, _sync_running=set()),
        FileManagerTab, "_compare_for_deploy",
    )
    stub._sync_now.return_value = False
    stub._compare_for_deploy(deploy, rule)
    assert stub._deploy_scans == {}
    assert stub._finish_deploy.call_args[1]["kind"] == "failed"


def rescan_stub(folder, deploy, **attrs):
    values = dict(
        _sync_running={"r1"}, _sync_retries={}, _closing=False, _activity_events={},
        _deploy_scans={"r1": deploy.token}, _deploys={deploy.token: deploy},
        _deploy_rescan={"r1"},
    )
    values.update(attrs)
    stub = bind(
        tab_stub(**values), FileManagerTab,
        "_on_sync_scan", "_on_sync_scan_error", "_scan_not_for_deploy", "_fail_deploy_scan",
    )
    stub._rule.return_value = make_rule(folder)
    return stub


def test_the_scan_that_was_running_is_dropped_and_a_fresh_one_runs(folder):
    deploy = make_deploy(lock_held=True, compared=True)
    plain = object()
    stub = rescan_stub(folder, deploy, _activity_events={"r1": plain})
    stub._sync_now.return_value = True
    stub._on_sync_scan({"rule_id": "r1", "report": object()})
    stub._on_deploy_scan.assert_not_called()   # not this deploy's to use
    stub._upload_tree.assert_not_called()      # nor a plain sync's any more
    stub._sync_now.assert_called_once()        # the deploy's own comparison
    assert stub._deploy_scans == {"r1": deploy.token}
    assert stub._deploy_rescan == set()
    assert stub._activity_events == {}         # the plain sync's entry is closed


def test_the_fresh_scan_then_reaches_the_deploy(folder):
    deploy = make_deploy(lock_held=True, compared=True)
    stub = rescan_stub(folder, deploy, _deploy_rescan=set())
    report = object()
    stub._on_sync_scan({"rule_id": "r1", "report": report})
    stub._on_deploy_scan.assert_called_once_with(deploy.token, stub._rule.return_value, report)


def test_a_failed_scan_that_was_running_still_starts_the_deploys(folder):
    deploy = make_deploy(lock_held=True, compared=True)
    stub = rescan_stub(folder, deploy)
    stub._sync_now.return_value = True
    stub._on_sync_scan({"rule_id": "r1", "error": "server dropped"})
    stub._finish_deploy.assert_not_called()
    stub._sync_now.assert_called_once()


def test_a_fresh_scan_that_cannot_start_releases_the_lock(folder):
    deploy = make_deploy(lock_held=True, compared=True)
    stub = rescan_stub(folder, deploy)
    stub._sync_now.return_value = False
    stub._on_sync_scan({"rule_id": "r1", "report": object()})
    args, kwargs = stub._finish_deploy.call_args
    assert args[0] is deploy and kwargs["kind"] == "failed"
    assert stub._deploy_scans == {}


def test_abandoning_deploys_clears_pending_scans():
    stub = bind(
        tab_stub(_deploys={}, _deploy_roots={}, _deploy_waiting={}, _deploy_offline={},
                 _deploy_scans={"r1": "tok"}, _sync_running=set(), _sync_retries={"r1": 3}),
        FileManagerTab, "_abandon_deploys",
    )
    stub._abandon_deploys()
    assert stub._deploy_scans == {}
    assert stub._sync_retries == {}  # the pending retry is called off


def test_abandoning_keeps_a_scan_in_flight_so_its_result_is_dropped(folder):
    deploy = make_deploy(lock_held=True, compared=True)
    stub = bind(
        tab_stub(_deploys={deploy.token: deploy}, _deploy_roots={"/site": deploy.token},
                 _deploy_waiting={}, _deploy_offline={}, _activity_events={},
                 _deploy_scans={"r1": deploy.token}, _sync_running={"r1"},
                 _sync_retries={}, _closing=False),
        FileManagerTab, "_abandon_deploys", "_on_sync_scan", "_scan_not_for_deploy",
    )
    stub._rule.return_value = make_rule(folder)
    stub._abandon_deploys()
    requeued = stub._deploy_offline["r1"]
    assert requeued.token != deploy.token and requeued.break_lock is False
    # The report of the abandoned deploy's comparison lands after all:
    stub._on_sync_scan({"rule_id": "r1", "report": object()})
    stub._upload_tree.assert_not_called()       # not a plain, ungated sync
    stub._on_deploy_scan.assert_not_called()
    assert stub._deploy_scans == {} and stub._sync_running == set()


def test_a_called_off_retry_starts_nothing():
    stub = bind(tab_stub(_sync_retries={}, _sync_running=set()), FileManagerTab, "_retry_sync")
    stub._retry_sync("r1")
    stub._sync_now.assert_not_called()
    stub._fail_deploy_scan.assert_not_called()


def test_again_resets_the_comparison_state():
    deploy = make_deploy(markable=False, unmarked="why", compared=True)
    fresh = deploy.again()
    assert fresh.markable is True and fresh.unmarked == "" and fresh.compared is False


# ----- a comparison that did not see everything cannot mark ---------------------------------
from mysql_runner.transfer import hashing  # noqa: E402


def shot(files, *, truncated=False):
    snapshot = hashing.TreeSnapshot(root="r")
    for rel in files:
        snapshot.files[rel] = hashing.FileInfo(rel=rel, size=1, modified=1.0, digest="d")
    snapshot.truncated = truncated
    return snapshot


def test_an_incomplete_comparison_withholds_the_marker(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True, compared=True)
    stub = scan_stub(deploy)
    stub._report_targets.return_value = ([], [])
    report = hashing.compare(shot(["a.php"], truncated=True), shot(["a.php"]))
    stub._on_deploy_scan(deploy.token, rule, report)
    assert deploy.markable is False
    assert "more files" in deploy.unmarked


def test_a_gap_is_added_to_a_dirty_tree_reason_not_replacing_it(folder):
    rule = make_rule(folder)
    deploy = make_deploy(lock_held=True, compared=True, markable=False,
                         unmarked="there are uncommitted changes in x")
    stub = scan_stub(deploy)
    stub._report_targets.return_value = ([], [])
    report = hashing.compare(shot(["a.php"], truncated=True), shot(["a.php"]))
    stub._on_deploy_scan(deploy.token, rule, report)
    assert "uncommitted" in deploy.unmarked and "more files" in deploy.unmarked


def test_a_complete_comparison_keeps_the_deploy_markable(folder):
    rule, deploy = make_rule(folder), make_deploy(lock_held=True, compared=True)
    stub = scan_stub(deploy)
    stub._report_targets.return_value = ([], [])
    stub._on_deploy_scan(deploy.token, rule, hashing.compare(shot(["a.php"]), shot(["a.php"])))
    assert deploy.markable is True and deploy.unmarked == ""


def test_nothing_is_offered_for_removal_when_the_local_side_was_cut_short(folder):
    # a local file past the walk's limit looks "only on the server"
    rule = make_rule(folder)
    stub = bind(tab_stub(), FileManagerTab, "_report_targets", "_removal_paths")
    cut = hashing.compare(shot([], truncated=True), shot(["late.php"]))
    assert stub._report_targets(rule, cut)[1] == []
    whole = hashing.compare(shot([]), shot(["late.php"]))
    assert stub._report_targets(rule, whole)[1] == ["/site/late.php"]


def test_nothing_to_send_with_a_withheld_marker_says_why():
    deploy = make_deploy(lock_held=True, compared=True, markable=False,
                         unmarked="there are uncommitted changes in x; commit or stash them")
    stub = finished_stub(deploy)
    stub._on_deploy_finished(deploy.token, dm.Closed(released=True))
    outcome = stub._close_deploy.call_args[0][1]
    assert "already in step" in outcome and "not marked: there are uncommitted changes" in outcome


# ----- checking again before the marker is written -------------------------------------------
def test_a_compared_deploy_rechecks_before_it_marks(repo):
    repo.commit({"site/a.php": "1"}, "first")
    deploy = make_deploy(repo=repo.path, new=repo.head(), lock_held=True, compared=True)
    stub = tab_stub(_connected=True)
    stub._rule.return_value = make_rule(repo.abs("site"))
    bind(stub, FileManagerTab, "_finish_deploy", "_recheck_then_finish")
    done = threading.Event()
    seen = {}

    def capture(token, answer):
        seen.update(answer)
        done.set()

    stub._deploy_recheck_ready.emit.side_effect = capture
    stub._finish_deploy(deploy, None, mark=True)
    stub._deploy_finish_requested.emit.assert_not_called()  # not yet: it is checking
    assert done.wait(30)
    assert seen["head"] == repo.head() and seen["dirty"] == []


def test_a_recheck_that_finds_nothing_changed_lets_the_marker_through():
    deploy = make_deploy(lock_held=True, compared=True)
    stub = tab_stub(_deploys={deploy.token: deploy})
    bind(stub, FileManagerTab, "_on_deploy_recheck")
    stub._on_deploy_recheck(deploy.token, {
        "head": deploy.new, "dirty": [], "outcome": None, "kind": "", "removals": []})
    assert deploy.rechecked is True and deploy.markable is True
    args, kwargs = stub._finish_deploy.call_args
    assert args[0] is deploy and kwargs["mark"] is True


@pytest.mark.parametrize("answer,word", [
    ({"head": "b" * 40, "dirty": []}, "HEAD moved"),
    ({"head": "", "dirty": []}, "could not say"),
    ({"head": TOKEN_NEW, "dirty": [" M a.php"]}, "edited"),
    ({"head": TOKEN_NEW, "dirty": None}, "could not say"),
])
def test_a_recheck_that_finds_a_change_withholds_the_marker(answer, word):
    deploy = make_deploy(lock_held=True, compared=True)
    stub = tab_stub(_deploys={deploy.token: deploy})
    bind(stub, FileManagerTab, "_on_deploy_recheck", "_withhold_marker")
    stub._on_deploy_recheck(deploy.token, {**answer, "outcome": None, "kind": "", "removals": []})
    assert deploy.markable is False and word in deploy.unmarked
    assert stub._finish_deploy.call_args[1]["mark"] is True  # still finishes: releases the lock


def test_a_recheck_for_an_abandoned_deploy_does_nothing():
    stub = tab_stub(_deploys={})
    bind(stub, FileManagerTab, "_on_deploy_recheck")
    stub._on_deploy_recheck("gone", {"head": "x", "dirty": [], "outcome": None, "kind": "", "removals": []})
    stub._finish_deploy.assert_not_called()


def test_a_deploy_that_was_rechecked_marks_without_checking_again():
    deploy = make_deploy(markable=True, lock_held=True, compared=True, rechecked=True, remote="/site")
    assert finish_payload(deploy)["marker"] is not None


def test_a_commit_diff_deploy_does_not_recheck():
    deploy = make_deploy(markable=True, lock_held=True, compared=False, remote="/site")
    assert finish_payload(deploy)["marker"] is not None


def test_again_resets_the_recheck_and_the_break_expectation():
    seen = dm.LockInfo(by="x", at="2020-01-01T00:00:00Z", session="s")
    deploy = make_deploy(rechecked=True, break_expect=seen)
    fresh = deploy.again()
    assert fresh.rechecked is False and fresh.break_expect is None


def test_again_never_carries_a_lock_break_over():
    # "Try again" after "Break the lock" - or a re-run after reconnecting -
    # must not break whoever holds the lock by then.
    seen = dm.LockInfo(by="x", at="2020-01-01T00:00:00Z", session="s")
    deploy = make_deploy(break_lock=True, break_expect=seen, lock_lost=True)
    fresh = deploy.again()
    assert fresh.break_lock is False and fresh.break_expect is None
    assert fresh.lock_lost is False
    asked = deploy.again(break_lock=True, break_expect=seen)
    assert asked.break_lock is True and asked.break_expect is seen


# ----- scan errors belong to the rule that asked --------------------------------------------
def two_rule_stub(**attrs):
    d1 = make_deploy(rule_id="r1", lock_held=True, compared=True, remote="/one")
    d2 = make_deploy(rule_id="r2", lock_held=True, compared=True, remote="/two")
    values = dict(
        _sync_running={"r1", "r2"}, _sync_retries={}, _closing=False, _activity_events={},
        _deploy_scans={"r1": d1.token, "r2": d2.token}, _deploys={d1.token: d1, d2.token: d2},
    )
    values.update(attrs)
    stub = bind(
        tab_stub(**values), FileManagerTab,
        "_on_sync_scan", "_on_sync_scan_error", "_fail_deploy_scan", "_scan_not_for_deploy",
    )
    return stub, d1, d2


def test_a_busy_refusal_only_retries_the_rule_that_was_refused(monkeypatch):
    monkeypatch.setattr(fmt, "QTimer", MagicMock())
    stub, d1, d2 = two_rule_stub()
    stub._on_sync_scan({"rule_id": "r2", "error": "Still busy with the previous sync_scan job.", "busy": True})
    assert stub._sync_running == {"r1"}
    assert stub._sync_retries == {"r2": 1}
    assert stub._deploy_scans == {"r1": d1.token, "r2": d2.token}
    stub._finish_deploy.assert_not_called()


def test_a_scan_error_fails_only_its_own_deploy():
    stub, d1, d2 = two_rule_stub()
    stub._on_sync_scan({"rule_id": "r1", "error": "server dropped"})
    args, kwargs = stub._finish_deploy.call_args
    assert args[0] is d1 and kwargs["kind"] == "failed" and "server dropped" in args[1]
    assert stub._deploy_scans == {"r2": d2.token}
    assert stub._sync_running == {"r2"}


def test_a_deploys_scan_is_retried_longer_than_a_plain_one(monkeypatch):
    monkeypatch.setattr(fmt, "QTimer", MagicMock())
    stub, d1, d2 = two_rule_stub(_sync_retries={"r1": 20, "r2": 20})
    stub._deploy_scans = {"r1": d1.token}  # r2 is a plain sync
    stub._on_sync_scan({"rule_id": "r1", "error": "busy", "busy": True})
    stub._on_sync_scan({"rule_id": "r2", "error": "busy", "busy": True})
    assert stub._sync_retries == {"r1": 21}  # r1 kept waiting, r2 gave up (and cleared its count)
    stub._finish_deploy.assert_not_called()
