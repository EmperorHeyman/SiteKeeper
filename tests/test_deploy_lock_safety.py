"""Who may break a deploy lock, and what a deploy does once it has lost one.

The heartbeat that keeps a long deploy's lock from looking abandoned, the
"Break the lock" paths that only ever break the lock somebody looked at, and
the Sync button's count leaving out what is not news. FileManagerTab methods
run for real against a MagicMock standing in for ``self`` (see fakes.bind).
"""
from unittest.mock import MagicMock

from fakes import MemFS, bind, tab_stub
from mysql_runner.transfer import deploymarker as dm
from mysql_runner.transfer import deploystatus as ds
from mysql_runner.transfer import worker as w
from mysql_runner.ui import file_manager_tab as fmt
from mysql_runner.ui.file_manager_tab import FileManagerTab, _Deploy

A = "a" * 40
HOLDER = dm.LockInfo(by="colleague @ pc", at="2020-01-01T00:00:00Z", session="s-other")


def make_deploy(**kw):
    values = dict(rule_id="r1", repo="repo", old="", new=A, remote="/site", entry=object())
    values.update(kw)
    return _Deploy(**values)


def result(rid, state, **kw):
    return ds.RuleStatus(rule_id=rid, name=rid, local="C:/x", remote="/x", state=state, **kw)


# ----- the heartbeat ------------------------------------------------------------------------------
def test_the_heartbeat_is_well_inside_the_stale_limit():
    assert fmt._LOCK_REFRESH_MS * 3 <= dm.STALE_AFTER * 1000


def test_the_heartbeat_stamps_only_locks_this_tab_holds():
    held = make_deploy(lock_held=True)
    ungated = make_deploy(rule_id="r2", remote="/two")
    lost = make_deploy(rule_id="r3", remote="/three", lock_held=True, lock_lost=True)
    stub = bind(
        tab_stub(_connected=True, _closing=False, _deploy_session="me",
                 _deploys={d.token: d for d in (held, ungated, lost)},
                 _deploy_progress_at=0.0, _deploy_beat_at=0.0),
        FileManagerTab, "_refresh_deploy_locks", "_note_deploy_progress",
    )
    stub._note_deploy_progress("a.php", 10, 100)
    stub._refresh_deploy_locks()
    stub._deploy_refresh_requested.emit.assert_called_once_with(
        held.token, {"root": "/site", "session": "me"}
    )


def test_a_deploy_that_is_not_moving_stops_stamping_its_lock():
    # Stuck on a question left open over lunch, or on a stalled connection:
    # its lock must be able to go stale, or nothing could ever break it.
    held = make_deploy(lock_held=True)
    stub = bind(
        tab_stub(_connected=True, _closing=False, _deploy_session="me",
                 _deploys={held.token: held}, _deploy_progress_at=0.0, _deploy_beat_at=0.0),
        FileManagerTab, "_refresh_deploy_locks", "_note_deploy_progress",
    )
    stub._refresh_deploy_locks()
    stub._deploy_refresh_requested.emit.assert_not_called()
    stub._note_deploy_progress()
    stub._refresh_deploy_locks()
    assert stub._deploy_refresh_requested.emit.call_count == 1
    stub._refresh_deploy_locks()  # nothing moved since that beat
    assert stub._deploy_refresh_requested.emit.call_count == 1


def test_no_heartbeat_while_disconnected():
    held = make_deploy(lock_held=True)
    stub = bind(
        tab_stub(_connected=False, _closing=False, _deploys={held.token: held},
                 _deploy_progress_at=5.0, _deploy_beat_at=0.0),
        FileManagerTab, "_refresh_deploy_locks",
    )
    stub._refresh_deploy_locks()
    stub._deploy_refresh_requested.emit.assert_not_called()


def refreshed_stub(deploy):
    return bind(
        tab_stub(_deploys={deploy.token: deploy}),
        FileManagerTab, "_on_deploy_lock_refreshed", "_withhold_marker",
    )


def test_a_lock_still_ours_changes_nothing():
    deploy = make_deploy(lock_held=True)
    stub = refreshed_stub(deploy)
    stub._on_deploy_lock_refreshed(deploy.token, {"ours": True, "holder": None})
    assert deploy.markable and not deploy.lock_lost


def test_a_server_that_could_not_be_asked_changes_nothing():
    deploy = make_deploy(lock_held=True)
    stub = refreshed_stub(deploy)
    stub._on_deploy_lock_refreshed(deploy.token, {"error": "timed out"})
    assert deploy.markable and not deploy.lock_lost


def test_a_lock_taken_from_the_deploy_withholds_its_marker_and_says_who():
    deploy = make_deploy(lock_held=True)
    stub = refreshed_stub(deploy)
    stub._on_deploy_lock_refreshed(deploy.token, {"ours": False, "holder": HOLDER})
    assert deploy.lock_lost and not deploy.markable
    assert "broken" in deploy.unmarked
    # Still "held" as far as the finish goes: the server is asked again there
    # and refuses removals, the marker and the release (close_gate's owner).
    assert deploy.lock_held
    notes, kwargs = stub._activity().add_notes.call_args
    assert "colleague @ pc" in notes[1][0]
    # Said once, not on every later beat.
    stub._on_deploy_lock_refreshed(deploy.token, {"ours": False, "holder": None})
    assert stub._activity().add_notes.call_count == 1


def test_the_finish_names_the_owner_so_the_server_can_check():
    deploy = make_deploy(lock_held=True)
    stub = bind(
        tab_stub(_connected=True, _deploy_session="me"), FileManagerTab, "_finish_deploy"
    )
    stub._finish_deploy(deploy, "done")
    request = stub._deploy_finish_requested.emit.call_args[0][1]
    assert request["owner"] == "me" and request["release"] is True


def test_a_lost_lock_is_not_reported_as_one_that_would_not_go():
    deploy = make_deploy(lock_held=True, uploads=2)
    stub = bind(tab_stub(_deploys={deploy.token: deploy}), FileManagerTab, "_on_deploy_finished")
    stub._on_deploy_finished(
        deploy.token, dm.Closed(lost=True, error="the deploy lock was broken while this ran")
    )
    stub._activity().add_notes.assert_not_called()
    args, kwargs = stub._close_deploy.call_args
    assert "broken" in args[1] and kwargs["kind"] == "failed"


# ----- the worker side of the heartbeat -----------------------------------------------------------
def test_the_refresh_slot_stamps_the_lock_and_answers(qapp):
    worker = w.TransferWorker()
    fs = MemFS()
    dm.open_gate(fs, "/site", dm.my_lock(A, session="me"))
    worker._spec = object()
    worker._run_ops = lambda label, job, **kw: job(fs)
    got = []
    worker.deploy_lock_refreshed.connect(lambda token, answer: got.append((token, answer)))
    worker.deploy_refresh("tok", {"root": "/site", "session": "me"})
    assert got == [("tok", {"ours": True, "holder": None})]
    assert dm.peek_lock(fs, "/site").seen


def test_the_refresh_slot_always_answers(qapp):
    worker = w.TransferWorker()
    worker._spec = object()
    worker._run_ops = lambda label, job, **kw: kw["on_error"]("connection reset")
    got = []
    worker.deploy_lock_refreshed.connect(lambda token, answer: got.append(answer))
    worker.deploy_refresh("tok", {"root": "/site", "session": "me"})
    assert got == [{"error": "connection reset"}]


def test_the_finish_slot_passes_the_owner_on(qapp, monkeypatch):
    worker = w.TransferWorker()
    fs = MemFS()
    worker._spec = object()
    worker._run_ops = lambda label, job, **kw: job(fs)
    seen = {}

    def close_gate(remote, root, **kw):
        seen.update(kw)
        return dm.Closed(released=True)

    monkeypatch.setattr(w.deploymarker, "close_gate", close_gate)
    worker.deploy_finish("tok", {"root": "/site", "release": True, "owner": "me"})
    assert seen["owner"] == "me"


# ----- breaking only the lock that was seen ---------------------------------------------------------
def gate_stub(deploy, rule):
    stub = tab_stub(_deploys={deploy.token: deploy}, _closing=False, _deploy_session="me")
    stub._rule.return_value = rule
    return bind(stub, FileManagerTab, "_on_deploy_gate")


def test_taking_back_this_sessions_own_lock_breaks_only_that_lock():
    deploy = make_deploy()
    mine = dm.LockInfo(by="me @ pc", at=dm.now_iso(), session="me")
    stub = gate_stub(deploy, MagicMock(id="r1"))
    stub._on_deploy_gate(deploy.token, dm.Gate(locked=False, holder=mine))
    again = stub._begin_deploy.call_args[0][0]
    assert again.break_lock is True and again.break_expect is mine


def test_break_and_deploy_from_the_notice_names_the_holder(monkeypatch):
    deploy = make_deploy()
    rule = MagicMock(id="r1")
    rule.name = "Site"
    stub = bind(tab_stub(), FileManagerTab, "_deploy_contended")
    stub._deploy_contended(deploy, rule, HOLDER)  # stale: started in 2020
    text, actions = stub._notice.show_notice.call_args[0]
    labels = dict(actions)
    labels["Break the lock and deploy"]()
    broken = stub._begin_deploy.call_args[0][0]
    assert broken.break_lock is True and broken.break_expect is HOLDER
    labels["Try again"]()
    retried = stub._begin_deploy.call_args[0][0]
    assert retried.break_lock is False and retried.break_expect is None


def test_a_retry_after_break_and_deploy_does_not_break_again():
    # The bug this guards: "Try again" inherited break_lock=True with no
    # expected holder, and so broke a colleague's live lock unconditionally.
    deploy = make_deploy(break_lock=True, break_expect=HOLDER)
    rule = MagicMock(id="r1")
    rule.name = "Site"
    stub = bind(tab_stub(), FileManagerTab, "_deploy_contended")
    fresh = dm.LockInfo(by="colleague @ pc", at=dm.now_iso(), session="s-new")
    stub._deploy_contended(deploy, rule, fresh)
    labels = dict(stub._notice.show_notice.call_args[0][1])
    assert "Break the lock and deploy" not in labels  # theirs is live and not ours
    labels["Try again"]()
    assert stub._begin_deploy.call_args[0][0].break_lock is False


def test_a_server_that_takes_the_lock_again_is_no_longer_ungated():
    deploy = make_deploy()
    stub = gate_stub(deploy, MagicMock(id="r1"))
    stub._ungated_rules = {"r1"}
    stub._on_deploy_gate(deploy.token, dm.Gate(locked=True))
    assert stub._ungated_rules == set()


def test_a_server_that_refuses_the_lock_is_remembered_as_ungated():
    deploy = make_deploy()
    stub = gate_stub(deploy, MagicMock(id="r1"))
    stub._on_deploy_gate(
        deploy.token, dm.Gate(locked=False, error="550 refused", lock_refused=True)
    )
    assert stub._ungated_rules == {"r1"}


# ----- the Sync button's count --------------------------------------------------------------------
def counted(results, **attrs):
    values = dict(
        _status_gen=1, _status_rules=[r.rule_id for r in results],
        _status_results={r.rule_id: r for r in results},
        _behind=0, _dialogs={}, _deploys={}, _deploy_waiting={},
    )
    values.update(attrs)
    stub = bind(tab_stub(**values), FileManagerTab, "_status_progress", "_status_window")
    stub._status_progress()
    return stub._behind


def test_a_folder_this_tab_is_deploying_is_not_counted_as_behind():
    running = make_deploy(rule_id="r1")
    results = [
        result("r1", ds.LOCKED, breakable=True),     # this tab's own lock
        result("r2", ds.BEHIND),
    ]
    assert counted(results) == 2
    assert counted(results, _deploys={running.token: running}) == 1
    waiting = make_deploy(rule_id="r2")
    assert counted(results, _deploys={running.token: running},
                   _deploy_waiting={("/x", "r2"): waiting}) == 0


def test_a_server_that_never_takes_the_lock_is_not_counted_for_having_no_record():
    results = [result("r1", ds.NOT_RECORDED), result("r2", ds.NOT_RECORDED)]
    assert counted(results, _ungated_rules={"r1"}) == 1
    # Once it has a marker and falls behind, it counts like any other.
    assert counted([result("r1", ds.BEHIND)], _ungated_rules={"r1"}) == 1


# ----- the plan says which gitignored files a comparison sends ----------------------------------------
def test_gitignored_files_that_will_go_up_are_noted(tmp_path):
    from mysql_runner.transfer.syncrules import SyncMode, SyncRule

    rule = SyncRule(profile_id="p", local=str(tmp_path), remote="/site",
                    mode=SyncMode.ON_COMMIT, id="r1")
    deploy = make_deploy(lock_held=True, first_mode="compare")
    stub = bind(tab_stub(_deploys={deploy.token: deploy}, _closing=False),
                FileManagerTab, "_on_deploy_plan")
    stub._rule.return_value = rule
    stub._on_deploy_plan(deploy.token, {
        "action": dm.FULL, "how": dm.FIRST, "dirty": [], "changes": None,
        "subject": "s", "base": "", "gitignored": ["build/", "debug.log"],
    })
    assert deploy.markable  # not a reason to withhold the marker
    notes, kwargs = stub._activity().add_notes.call_args
    assert notes[1] == ["build/", "debug.log"] and "git ignores" in kwargs["outcome"]
    stub._compare_for_deploy.assert_called_once()
