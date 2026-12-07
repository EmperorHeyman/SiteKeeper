"""The window's plumbing: the worker's lock-free read, the tab's refresh
bookkeeping, the Deploy button and the Sync button's count."""
import threading
from unittest.mock import MagicMock

import pytest

from fakes import MemFS, bind, tab_stub
from mysql_runner.transfer import deploymarker as dm
from mysql_runner.transfer import deploystatus as ds
from mysql_runner.transfer import worker as w
from mysql_runner.transfer.gitwatch import CommitEvent
from mysql_runner.transfer.syncrules import SyncMode, SyncRule
from mysql_runner.ui import file_manager_tab as fmt
from mysql_runner.ui.deploy_status_dialog import DeployStatusDialog
from mysql_runner.ui.file_manager_tab import FileManagerTab, _Deploy

A = "a" * 40


def rule(local, rid="r1", mode=SyncMode.ON_COMMIT, remote="/site"):
    return SyncRule(profile_id="p", local=local, remote=remote, mode=mode, id=rid)


def result(rid, state, **kw):
    return ds.RuleStatus(rule_id=rid, name=rid, local="C:/x", remote="/x", state=state, **kw)


# ----- the worker: read, never lock ---------------------------------------------------------
def test_deploy_status_slot_emits_the_status_and_takes_no_lock(qapp):
    worker = w.TransferWorker()
    fs = MemFS()
    dm.write_marker(fs, "/site", dm.DeployMarker(commit=A, by="x", at=dm.now_iso()))
    worker._spec = object()
    worker._run_ops = lambda label, job, **kw: job(fs)
    got = []
    worker.deploy_status_ready.connect(lambda token, status: got.append((token, status)))
    before = dict(fs.files), set(fs.dirs)
    worker.deploy_status("7:r1", {"root": "/site"})
    assert got[0][0] == "7:r1"
    assert isinstance(got[0][1], dm.Status) and got[0][1].marker.commit == A
    assert (dict(fs.files), set(fs.dirs)) == before
    assert "/site/.sitekeeper-lock" not in fs.dirs


def test_deploy_status_without_a_connection_reports_not_connected(qapp):
    worker = w.TransferWorker()
    worker._spec = None
    got = []
    worker.deploy_status_ready.connect(lambda token, status: got.append(status))
    worker.deploy_status("1:r1", {"root": "/site"})
    assert got[0].error == w.NOT_CONNECTED


def test_deploy_status_reports_a_failed_job_as_an_error(qapp):
    worker = w.TransferWorker()
    worker._spec = object()
    worker._run_ops = lambda label, job, **kw: kw["on_error"]("connection reset")
    got = []
    worker.deploy_status_ready.connect(lambda token, status: got.append((token, status)))
    worker.deploy_status("1:r1", {"root": "/site"})
    assert got[0][0] == "1:r1" and got[0][1].error == "connection reset"


# ----- the Sync button ------------------------------------------------------------------------
def test_sync_button_text():
    text = lambda live, behind: FileManagerTab._sync_button_text(None, live, behind)
    assert text(0, 0) == "Sync  ▾"
    assert text(3, 0) == "Sync (3)  ▾"
    assert text(3, 2) == "Sync (3) · 2 to deploy  ▾"
    assert text(0, 1) == "Sync · 1 to deploy  ▾"


def test_the_sync_button_shows_the_count_of_folders_to_deploy():
    stub = bind(
        tab_stub(_behind=2), FileManagerTab, "_apply_sync_marks", "_sync_button_text"
    )
    stub._sync_rules.return_value = []
    stub._local.path = ""
    stub._armed_rules.return_value = {"a", "b", "c"}
    stub._sync_store.find.return_value = None
    stub._apply_sync_marks()
    stub._sync_btn.setText.assert_called_with("Sync (3) · 2 to deploy  ▾")


# ----- reading the servers ----------------------------------------------------------------------
def refresh_stub(rules, **attrs):
    values = dict(_connected=True, _closing=False, _status_gen=0, _status_rules=[],
                  _status_results={}, _behind=5, _dialogs={})
    values.update(attrs)
    stub = bind(
        tab_stub(**values), FileManagerTab,
        "_refresh_deploy_status", "_status_window", "_on_commit_rules", "_on_commit_signature",
    )
    stub._sync_rules.return_value = rules
    return stub


def test_refresh_reads_only_on_commit_folders(tmp_path):
    rules = [rule(str(tmp_path), "r1"), rule(str(tmp_path), "r2", mode=SyncMode.ON_SAVE)]
    stub = refresh_stub(rules)
    stub._refresh_deploy_status()
    assert stub._status_gen == 1 and stub._status_rules == ["r1"]
    stub._deploy_status_requested.emit.assert_called_once_with("1:r1", {"root": "/site"})


def test_refresh_with_no_on_commit_folder_clears_the_count_and_the_window():
    window = MagicMock(spec=DeployStatusDialog)
    stub = refresh_stub([], _dialogs={"deploy_status": window})
    stub._refresh_deploy_status()
    assert stub._behind == 0
    window.set_statuses.assert_called_once_with([])
    stub._apply_sync_marks.assert_called()
    stub._deploy_status_requested.emit.assert_not_called()


def test_refresh_asks_nothing_when_not_connected(tmp_path):
    stub = refresh_stub([rule(str(tmp_path))], _connected=False, _behind=2)
    stub._refresh_deploy_status()
    stub._deploy_status_requested.emit.assert_not_called()
    # A new generation, so answers to a refresh asked while still connected
    # are dropped, and no folder counts as behind while nobody can tell.
    assert stub._status_gen == 1
    assert stub._behind == 0
    stub._apply_sync_marks.assert_called()


def test_refresh_puts_the_open_window_into_loading(tmp_path):
    window = MagicMock(spec=DeployStatusDialog)
    stub = refresh_stub([rule(str(tmp_path))], _dialogs={"deploy_status": window})
    stub._refresh_deploy_status()
    window.set_loading.assert_called_once()


def test_requests_are_debounced_through_one_timer():
    stub = bind(tab_stub(), FileManagerTab, "_request_deploy_status")
    stub._request_deploy_status()
    stub._request_deploy_status()
    assert stub._status_timer.start.call_count == 2  # start() restarts a running timer


def read_stub(tmp_path, gen=2):
    stub = bind(
        tab_stub(_status_gen=gen), FileManagerTab, "_on_deploy_status_read"
    )
    stub._rule.return_value = rule(str(tmp_path))
    return stub


def test_a_stale_generation_is_ignored(tmp_path, monkeypatch):
    started = MagicMock()
    monkeypatch.setattr(fmt.threading, "Thread", started)
    stub = read_stub(tmp_path, gen=2)
    stub._on_deploy_status_read("1:r1", dm.Status())
    started.assert_not_called()
    stub._deploy_status_computed.emit.assert_not_called()


@pytest.mark.parametrize("token", ["garbage", "x:r1"])
def test_answers_nobody_can_attribute_are_ignored(tmp_path, monkeypatch, token):
    started = MagicMock()
    monkeypatch.setattr(fmt.threading, "Thread", started)
    stub = read_stub(tmp_path)
    stub._on_deploy_status_read(token, dm.Status())
    started.assert_not_called()
    stub._deploy_status_computed.emit.assert_not_called()


def test_an_answer_that_is_not_a_status_is_recorded_as_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(fmt, "find_repo", lambda path: None)
    stub = read_stub(tmp_path)
    done, got = _computed(stub)
    stub._on_deploy_status_read("2:r1", "not a status")
    assert done.wait(30)
    outcome = got["result"]
    assert got["gen"] == 2 and outcome.rule_id == "r1" and outcome.state == ds.ERROR
    assert "did not answer" in outcome.reason and not outcome.can_deploy


def test_an_answer_for_a_rule_that_is_gone_stops_the_window_waiting_for_it(tmp_path, monkeypatch):
    started = MagicMock()
    monkeypatch.setattr(fmt.threading, "Thread", started)
    window = MagicMock(spec=DeployStatusDialog)
    stub = bind(
        tab_stub(_status_gen=2, _status_rules=["r1", "r2"], _behind=0,
                 _status_results={"r2": result("r2", ds.UP_TO_DATE)},
                 _dialogs={"deploy_status": window}, _deploys={}, _deploy_waiting={}),
        FileManagerTab, "_on_deploy_status_read", "_status_progress", "_status_window",
    )
    stub._rule.return_value = None
    stub._on_deploy_status_read("2:r1", dm.Status())
    started.assert_not_called()
    assert stub._status_rules == ["r2"]
    window.set_statuses.assert_called_once_with([stub._status_results["r2"]])


def _computed(stub):
    done = threading.Event()
    got = {}

    def capture(gen, outcome):
        got["gen"], got["result"] = gen, outcome
        done.set()

    stub._deploy_status_computed.emit.side_effect = capture
    return done, got


def test_a_current_answer_is_worked_out_off_the_gui_thread(tmp_path, monkeypatch):
    monkeypatch.setattr(fmt, "find_repo", lambda path: None)
    stub = read_stub(tmp_path)
    done, got = _computed(stub)
    stub._on_deploy_status_read("2:r1", dm.Status())
    assert done.wait(30)
    assert got["gen"] == 2 and got["result"].rule_id == "r1"
    assert got["result"].state == ds.ERROR  # no repository there


def test_a_crash_while_working_it_out_still_answers(tmp_path, monkeypatch):
    def boom(**kw):
        raise RuntimeError("kaput")

    monkeypatch.setattr(fmt.deploystatus, "compute_status", boom)
    stub = read_stub(tmp_path)
    done, got = _computed(stub)
    stub._on_deploy_status_read("2:r1", dm.Status())
    assert done.wait(30)
    assert got["result"].state == ds.ERROR and "kaput" in got["result"].reason


def computed_stub(**attrs):
    values = dict(_status_gen=1, _status_rules=["r1", "r2"], _status_results={},
                  _behind=0, _dialogs={}, _deploys={}, _deploy_waiting={})
    values.update(attrs)
    return bind(
        tab_stub(**values), FileManagerTab,
        "_on_deploy_status_computed", "_status_progress", "_status_window",
    )


def test_a_stale_result_changes_nothing():
    stub = computed_stub(_status_gen=2)
    stub._on_deploy_status_computed(1, result("r1", ds.NOT_RECORDED))
    assert stub._status_results == {}


def test_the_window_updates_once_every_rule_has_answered():
    window = MagicMock(spec=DeployStatusDialog)
    stub = computed_stub(_dialogs={"deploy_status": window})
    second, first = result("r2", ds.UP_TO_DATE), result("r1", ds.NOT_RECORDED)
    stub._on_deploy_status_computed(1, second)
    window.set_statuses.assert_not_called()
    stub._on_deploy_status_computed(1, first)
    window.set_statuses.assert_called_once_with([first, second])
    assert stub._behind == 1
    stub._apply_sync_marks.assert_called()


def test_a_folder_being_deployed_is_marked_so_in_the_window():
    window = MagicMock(spec=DeployStatusDialog)
    running = _Deploy(rule_id="r1", repo="x", old="", new=A)
    stub = computed_stub(_dialogs={"deploy_status": window}, _status_rules=["r1"],
                         _deploys={running.token: running})
    stub._on_deploy_status_computed(1, result("r1", ds.LOCKED, breakable=True))
    window.set_deploying.assert_called_once_with({"r1"})


def test_the_count_is_kept_without_an_open_window():
    stub = computed_stub(_status_rules=["r1"])
    stub._on_deploy_status_computed(1, result("r1", ds.BEHIND))
    assert stub._behind == 1


# ----- the Deploy button ---------------------------------------------------------------------------
def deploy_stub(repo, connected=True):
    stub = bind(tab_stub(_dialogs={}), FileManagerTab, "_deploy_from_status", "_status_window")
    stub._require_connection.return_value = connected
    stub._rule.return_value = rule(repo.abs("site"))
    return stub


def test_deploy_from_status_begins_a_deploy_for_head(repo):
    repo.commit({"site/a.php": "1"}, "first")
    stub = deploy_stub(repo)
    stub._deploy_from_status("r1", False)
    stub._begin_deploy.assert_called_once()
    deploy = stub._begin_deploy.call_args[0][0]
    assert isinstance(deploy, _Deploy)
    assert deploy.new == repo.head() and deploy.old == ""
    assert deploy.rule_id == "r1" and deploy.break_lock is False
    assert deploy.branch == "main" and deploy.repo == repo.path


def test_deploy_from_status_passes_break_lock_through(repo, monkeypatch):
    repo.commit({"site/a.php": "1"}, "first")
    monkeypatch.setattr(
        fmt.QMessageBox, "question",
        MagicMock(return_value=fmt.QMessageBox.StandardButton.Yes),
    )
    stub = deploy_stub(repo)
    stub._deploy_from_status("r1", True)
    assert stub._begin_deploy.call_args[0][0].break_lock is True


def test_deploy_from_status_marks_the_row_as_deploying(repo):
    repo.commit({"site/a.php": "1"}, "first")
    window = MagicMock(spec=DeployStatusDialog)
    stub = deploy_stub(repo)
    stub._dialogs = {"deploy_status": window}
    stub._deploy_from_status("r1", False)
    window.set_deploying.assert_called_once_with({"r1"})


def test_deploy_from_status_without_a_connection_does_nothing(repo):
    repo.commit({"site/a.php": "1"}, "first")
    stub = deploy_stub(repo, connected=False)
    stub._deploy_from_status("r1", False)
    stub._begin_deploy.assert_not_called()


def test_deploy_from_status_without_commits_says_so(repo):
    stub = deploy_stub(repo)
    stub._deploy_from_status("r1", False)
    stub._begin_deploy.assert_not_called()
    assert "no commits" in stub._set_status.call_args[0][0]


def test_deploy_from_status_for_a_vanished_rule_says_so(repo):
    stub = deploy_stub(repo)
    stub._rule.return_value = None
    stub._deploy_from_status("r1", False)
    stub._begin_deploy.assert_not_called()
    stub._set_status.assert_called_once()


# ----- opening the window ------------------------------------------------------------------------------
class Unparented(DeployStatusDialog):
    """The real window; the stub standing in for the tab cannot be a Qt parent."""

    def __init__(self, dark=False, parent=None):
        super().__init__(dark=dark)


def test_the_window_is_opened_once_wired_and_refreshed(qapp, monkeypatch):
    monkeypatch.setattr(fmt, "DeployStatusDialog", Unparented)
    stub = bind(tab_stub(_dialogs={}), FileManagerTab, "_open_deploy_status")
    stub._open_deploy_status()
    window = stub._dialogs["deploy_status"]
    assert isinstance(window, Unparented)
    stub._present.assert_called_once_with(window)
    stub._refresh_deploy_status.assert_called_once()
    window.deploy_requested.emit("r1", True)
    stub._deploy_from_status.assert_called_once_with("r1", True)
    window.refresh_requested.emit()
    assert stub._refresh_deploy_status.call_count == 2
    stub._open_deploy_status()
    assert stub._dialogs["deploy_status"] is window  # reused, not rebuilt
    window.close()


# ----- when the window refreshes -------------------------------------------------------------------------
def test_a_finished_deploy_refreshes_the_status():
    deploy = _Deploy(rule_id="r1", repo="x", old="", new=A, remote="/site")
    stub = bind(
        tab_stub(_deploys={deploy.token: deploy}, _deploy_roots={"/site": deploy.token},
                 _deploy_waiting={}, _deploy_scans={}, _closing=False),
        FileManagerTab, "_close_deploy",
    )
    stub._close_deploy(deploy, "done")
    stub._request_deploy_status.assert_called_once()


def test_a_connection_refreshes_the_status():
    stub = bind(tab_stub(), FileManagerTab, "_on_connected")
    stub._on_connected("banner")
    stub._request_deploy_status.assert_called_once()


def test_a_commit_refreshes_the_status(tmp_path):
    stub = bind(tab_stub(), FileManagerTab, "_on_sync_commit")
    stub._rule.return_value = rule(str(tmp_path))
    stub._on_sync_commit("r1", CommitEvent(old="b" * 40, new=A, ref="refs/heads/main"))
    stub._begin_deploy.assert_called_once()
    stub._request_deploy_status.assert_called_once()


def test_the_sync_menu_has_a_deploy_status_entry_after_git_history(monkeypatch, tmp_path):
    monkeypatch.setattr(fmt, "find_repo", lambda path: None)
    actions = {}
    menu = MagicMock()

    def add(label, *args):
        actions[label] = MagicMock()
        return actions[label]

    menu.addAction.side_effect = add
    stub = bind(tab_stub(_last_commit=None), FileManagerTab, "_fill_sync_menu")
    stub._selected_local_dir.return_value = ""
    stub._sync_rules.return_value = [rule(str(tmp_path))]
    stub._fill_sync_menu(menu)
    labels = list(actions)
    assert labels.index("Deploy status…") == labels.index("Git history…") + 1
    actions["Deploy status…"].setEnabled.assert_called_with(True)


def test_the_deploy_status_entry_is_off_without_an_on_commit_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(fmt, "find_repo", lambda path: None)
    actions = {}
    menu = MagicMock()
    menu.addAction.side_effect = lambda label, *a: actions.setdefault(label, MagicMock())
    stub = bind(tab_stub(_last_commit=None), FileManagerTab, "_fill_sync_menu")
    stub._selected_local_dir.return_value = ""
    stub._sync_rules.return_value = [rule(str(tmp_path), mode=SyncMode.ON_SAVE)]
    stub._fill_sync_menu(menu)
    actions["Deploy status…"].setEnabled.assert_called_with(False)


# ----- the window when there is nothing to read -----------------------------------------------
def test_refresh_when_not_connected_shows_the_error_in_the_open_window(tmp_path):
    window = MagicMock(spec=DeployStatusDialog)
    stub = refresh_stub([rule(str(tmp_path))], _connected=False, _dialogs={"deploy_status": window})
    stub._refresh_deploy_status()
    (rows,), _ = window.set_statuses.call_args
    assert [row.rule_id for row in rows] == ["r1"]
    assert rows[0].state == ds.ERROR and "Not connected" in rows[0].reason
    assert not rows[0].can_deploy
    stub._deploy_status_requested.emit.assert_not_called()


# ----- noticing that the rules themselves changed ---------------------------------------------
def marks_stub(rules, sig):
    stub = bind(
        tab_stub(_behind=0, _status_sig=sig), FileManagerTab,
        "_apply_sync_marks", "_sync_button_text", "_on_commit_signature",
    )
    stub._sync_rules.return_value = rules
    stub._local.path = ""
    stub._armed_rules.return_value = set()
    stub._sync_store.find.return_value = None
    return stub


def test_a_changed_set_of_on_commit_folders_requests_a_refresh(tmp_path):
    stub = marks_stub([rule(str(tmp_path))], sig=())
    stub._apply_sync_marks()
    stub._request_deploy_status.assert_called_once()


def test_an_unchanged_set_of_folders_does_not_(tmp_path):
    one = rule(str(tmp_path))
    stub = marks_stub([one], sig=FileManagerTab._on_commit_signature(None, [one]))
    stub._apply_sync_marks()
    stub._request_deploy_status.assert_not_called()


def test_a_folder_that_is_not_on_commit_is_not_part_of_the_picture(tmp_path):
    save_only = rule(str(tmp_path), mode=SyncMode.ON_SAVE)
    stub = marks_stub([save_only], sig=())
    stub._apply_sync_marks()
    stub._request_deploy_status.assert_not_called()


# ----- breaking a lock from the window --------------------------------------------------------
HOLDER = dm.LockInfo(by="me @ pc", at="2020-01-01T00:00:00Z", session="s-old")


def break_stub(repo, *, stale, results=True):
    stub = deploy_stub(repo)
    stub._status_results = (
        {"r1": result("r1", ds.LOCKED, breakable=True, stale=stale, holder=HOLDER)}
        if results else {}
    )
    return stub


def test_break_lock_passes_the_holder_that_was_seen(repo, monkeypatch):
    repo.commit({"site/a.php": "1"}, "first")
    monkeypatch.setattr(
        fmt.QMessageBox, "question",
        MagicMock(return_value=fmt.QMessageBox.StandardButton.Yes),
    )
    stub = break_stub(repo, stale=True)
    stub._deploy_from_status("r1", True)
    assert stub._begin_deploy.call_args[0][0].break_expect is HOLDER


@pytest.mark.parametrize("answer,begins", [("Yes", True), ("No", False)])
def test_breaking_a_stale_lock_asks_too(repo, monkeypatch, answer, begins):
    # Quiet for ten minutes most likely means crashed - but a deploy on a
    # stalled connection is quiet as well, so the question is always asked.
    repo.commit({"site/a.php": "1"}, "first")
    button = getattr(fmt.QMessageBox.StandardButton, answer)
    ask = MagicMock(return_value=button)
    monkeypatch.setattr(fmt.QMessageBox, "question", ask)
    stub = break_stub(repo, stale=True)
    stub._deploy_from_status("r1", True)
    ask.assert_called_once()
    assert "has not shown any sign of life" in ask.call_args[0][2]
    assert stub._begin_deploy.called is begins


@pytest.mark.parametrize("answer,begins", [("Yes", True), ("No", False)])
def test_breaking_a_fresh_lock_asks_first(repo, monkeypatch, answer, begins):
    repo.commit({"site/a.php": "1"}, "first")
    button = getattr(fmt.QMessageBox.StandardButton, answer)
    ask = MagicMock(return_value=button)
    monkeypatch.setattr(fmt.QMessageBox, "question", ask)
    stub = break_stub(repo, stale=False)
    stub._deploy_from_status("r1", True)
    ask.assert_called_once()
    assert stub._begin_deploy.called is begins


def test_breaking_a_lock_nobody_read_asks_first(repo, monkeypatch):
    repo.commit({"site/a.php": "1"}, "first")
    ask = MagicMock(return_value=fmt.QMessageBox.StandardButton.No)
    monkeypatch.setattr(fmt.QMessageBox, "question", ask)
    stub = break_stub(repo, stale=True, results=False)
    stub._deploy_from_status("r1", True)
    ask.assert_called_once()
    stub._begin_deploy.assert_not_called()


def test_a_plain_deploy_never_asks_and_expects_no_holder(repo, monkeypatch):
    repo.commit({"site/a.php": "1"}, "first")
    ask = MagicMock()
    monkeypatch.setattr(fmt.QMessageBox, "question", ask)
    stub = break_stub(repo, stale=False)
    stub._deploy_from_status("r1", False)
    ask.assert_not_called()
    assert stub._begin_deploy.call_args[0][0].break_expect is None


def test_the_gate_request_carries_the_expected_holder(tmp_path):
    deploy = _Deploy(rule_id="r1", repo="x", old="", new=A, break_lock=True,
                     break_expect=HOLDER, entry=object())
    stub = bind(
        tab_stub(_deploys={}, _deploy_roots={}, _deploy_waiting={}, _deploy_offline={},
                 _connected=True, _closing=False, _deploy_session="s"),
        FileManagerTab, "_begin_deploy",
    )
    stub._rule.return_value = rule(str(tmp_path))
    stub._begin_deploy(deploy)
    request = stub._deploy_gate_requested.emit.call_args[0][1]
    assert request["break_lock"] is True and request["break_expect"] is HOLDER


# ----- a one-off push stays a one-commit push ---------------------------------------------------
def _plan_answer(repo, mode, marker=None, first_mode=""):
    c1 = repo.commit({"site/a.php": "1"}, "first")
    c2 = repo.commit({"site/a.php": "2"}, "second")
    stub = tab_stub()
    stub._rule.return_value = rule(repo.abs("site"), mode=mode)
    done = threading.Event()
    got = {}
    stub._deploy_plan_ready.emit.side_effect = lambda token, answer: (got.update(answer), done.set())
    bind(stub, FileManagerTab, "_plan_deploy")
    deploy = _Deploy(rule_id="r1", repo=repo.path, old=c1, new=c2, marker=marker,
                     lock_held=True, entry=object(), first_mode=first_mode)
    stub._plan_deploy(deploy)
    assert done.wait(30)
    got["previous_head"] = c1
    return got


def test_an_armed_folder_with_no_marker_trusts_the_server_up_to_the_old_head(repo):
    answer = _plan_answer(repo, SyncMode.ON_COMMIT)
    assert answer["action"] == dm.DEPLOY
    assert answer["base"] == answer["previous_head"]
    assert answer["changes"] == [("M", "site/a.php")]


def test_an_armed_folder_with_no_marker_compares_the_whole_folder_when_asked_to(repo):
    assert _plan_answer(repo, SyncMode.ON_COMMIT, first_mode="compare")["action"] == dm.FULL


def test_a_one_off_push_with_no_marker_stays_a_diff_from_the_old_head(repo):
    answer = _plan_answer(repo, SyncMode.OFF)
    assert answer["action"] == dm.DEPLOY
    assert answer["changes"] == [("M", "site/a.php")]
