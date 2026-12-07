"""A first deploy reads the server's file sizes and guesses its commit.

The tab's methods run for real against a stub standing in for ``self`` (see
fakes.bind); git is real, the server is a pair of snapshots.
"""
import os
import threading
from types import SimpleNamespace

from fakes import bind, tab_stub
from mysql_runner.transfer import deploymarker as dm
from mysql_runner.transfer import deployguess
from mysql_runner.transfer.hashing import FileInfo, TreeSnapshot
from mysql_runner.ui.file_manager_tab import FileManagerTab

from test_deploy_compare import (
    TOKEN_NEW, _plan_thread, finish_payload, make_deploy, make_rule, plan, plan_stub,
)


def snapshot(sizes):
    shot = TreeSnapshot(root="/site")
    for rel, size in sizes.items():
        shot.files[rel] = FileInfo(rel=rel, size=size)
    return shot


def write(repo, rel, data):
    path = repo.abs(rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


def commit(repo, files, message):
    repo.git("config", "core.autocrlf", "false")
    for rel, data in files.items():
        write(repo, rel, data)
    repo.git("add", "-A")
    repo.git("commit", "-q", "-m", message)
    return repo.head()


# ----- planning ----------------------------------------------------------------
def test_a_first_deploy_is_told_to_guess(tmp_path):
    rule, deploy = make_rule(str(tmp_path)), make_deploy(lock_held=True)
    stub = plan_stub(deploy, rule)
    stub._on_deploy_plan(deploy.token, plan())
    stub._compare_for_deploy.assert_called_once_with(deploy, rule, guess=True)


def test_choosing_to_compare_everything_reads_every_file(tmp_path):
    rule = make_rule(str(tmp_path))
    deploy = make_deploy(lock_held=True, first_mode="compare")
    stub = plan_stub(deploy, rule)
    stub._on_deploy_plan(deploy.token, plan())
    stub._compare_for_deploy.assert_called_once_with(deploy, rule, guess=False)


def test_a_git_ignored_note_is_for_a_comparison_not_a_guess(tmp_path):
    rule, deploy = make_rule(str(tmp_path)), make_deploy(lock_held=True)
    stub = plan_stub(deploy, rule)
    stub._on_deploy_plan(deploy.token, plan(gitignored=["scratch.txt"]))
    stub._activity.return_value.add_notes.assert_not_called()


def test_assuming_the_server_is_at_the_old_head_is_a_diff_from_it(repo):
    first = commit(repo, {"site/a.php": b"1"}, "first")
    second = commit(repo, {"site/a.php": b"22"}, "second")
    rule = make_rule(repo.abs("site"))
    deploy = make_deploy(
        repo=repo.path, old=first, new=second, marker=None, lock_held=True,
        first_mode="assume",
    )
    answer = _plan_thread(repo, deploy, rule)
    assert answer["action"] == dm.DEPLOY and answer["base"] == first


# ----- asking for the sizes ----------------------------------------------------
def test_a_guessing_compare_is_marked_and_does_not_claim_a_comparison(tmp_path):
    rule, deploy = make_rule(str(tmp_path)), make_deploy(lock_held=True)
    stub = bind(tab_stub(_deploy_scans={}), FileManagerTab, "_compare_for_deploy")
    stub._sync_now.return_value = True
    stub._compare_for_deploy(deploy, rule, guess=True)
    assert deploy.guessing is True and deploy.compared is False
    assert stub._deploy_scans == {"r1": deploy.token}


def test_the_scan_of_a_guessing_deploy_hashes_nothing(tmp_path):
    rule = make_rule(str(tmp_path))
    deploy = make_deploy(lock_held=True, guessing=True)
    stub = tab_stub(
        _closing=False, _connected=True, _sync_running=set(), _capabilities=set(),
        _deploys={deploy.token: deploy}, _deploy_scans={"r1": deploy.token},
    )
    bind(stub, FileManagerTab, "_sync_now", "_guessing_deploy")
    stub._sync_with_hashes.return_value = True
    assert stub._sync_now(rule) is True
    assert stub._sync_scan_requested.emit.call_args[0][2] is False


def test_an_ordinary_sync_still_hashes(tmp_path):
    rule = make_rule(str(tmp_path))
    stub = tab_stub(
        _closing=False, _connected=True, _sync_running=set(), _capabilities=set(),
        _deploys={}, _deploy_scans={},
    )
    bind(stub, FileManagerTab, "_sync_now", "_guessing_deploy")
    stub._sync_with_hashes.return_value = True
    stub._sync_now(rule)
    assert stub._sync_scan_requested.emit.call_args[0][2] is True


def test_the_sizes_of_a_guessing_deploy_go_to_the_guess_not_to_a_batch(tmp_path):
    rule, deploy = make_rule(str(tmp_path)), make_deploy(lock_held=True, guessing=True)
    stub = tab_stub(_deploys={deploy.token: deploy}, _closing=False)
    bind(stub, FileManagerTab, "_on_deploy_scan")
    report = object()
    stub._on_deploy_scan(deploy.token, rule, report)
    stub._guess_deploy_base.assert_called_once_with(deploy, rule, report)
    stub._send_targets.assert_not_called()
    assert deploy.guessing is False


# ----- the guess ---------------------------------------------------------------
def guess_payload(repo, deploy, rule, server, local):
    stub = tab_stub()
    stub._rule.return_value = rule
    done, got = threading.Event(), {}

    def capture(token, payload):
        got["payload"] = payload
        done.set()

    stub._deploy_guess_ready.emit.side_effect = capture
    bind(stub, FileManagerTab, "_guess_deploy_base")
    stub._guess_deploy_base(
        deploy, rule, SimpleNamespace(remote=snapshot(server), local=snapshot(local))
    )
    assert done.wait(60), "the guess never answered"
    return got["payload"], stub


def sizes(files):
    return {rel: len(data) for rel, data in files.items()}


def test_the_sizes_say_which_commit_and_git_says_what_came_after(repo):
    v1 = {"site/a.php": b"<?php 1;\n", "site/b.php": b"b one\n", "site/c.php": b"c\n"}
    first = commit(repo, v1, "first")
    commit(repo, {"site/a.php": b"<?php 22;\n"}, "second")
    third = commit(repo, {"site/b.php": b"b three\n", "site/d.php": b"d\n"}, "third")
    local = {"a.php": 10, "b.php": 8, "c.php": 2, "d.php": 2}
    server = {"a.php": 9, "b.php": 6, "c.php": 2}  # what the first commit has
    rule = make_rule(repo.abs("site"))
    deploy = make_deploy(repo=repo.path, new=third, lock_held=True)
    payload, _ = guess_payload(repo, deploy, rule, server, local)
    guess = payload["guess"]
    assert guess.found and guess.base == first
    assert sorted(path for _status, path in payload["changes"]) == [
        "site/a.php", "site/b.php", "site/d.php",
    ]


def test_a_listing_with_unreadable_folders_is_not_guessed_from(repo):
    first = commit(repo, {"site/a.php": b"1"}, "first")
    rule = make_rule(repo.abs("site"))
    deploy = make_deploy(repo=repo.path, new=first, lock_held=True)
    remote = snapshot({"a.php": 1})
    remote.errors.append("uploads/tablet: permission denied")
    stub = tab_stub()
    bind(stub, FileManagerTab, "_guess_deploy_base")
    stub._guess_deploy_base(deploy, rule, SimpleNamespace(remote=remote, local=snapshot({})))
    stub._deploy_guess_failed.assert_called_once()
    assert "could not be read" in stub._deploy_guess_failed.call_args[0][2]
    stub._deploy_guess_ready.emit.assert_not_called()


# ----- the answer --------------------------------------------------------------
def answer_stub(deploy, rule):
    stub = tab_stub(_deploys={deploy.token: deploy}, _closing=False)
    stub._rule.return_value = rule
    return bind(stub, FileManagerTab, "_on_deploy_guess")


def found(base, drift=(), compared=12, window=40):
    return deployguess.Guess(
        deployguess.FOUND, base=base, window=window, compared=compared,
        drift=list(drift),
    )


def test_a_found_commit_sends_what_came_after_it_and_what_drifted(tmp_path):
    rule, deploy = make_rule(str(tmp_path)), make_deploy(lock_held=True)
    stub = answer_stub(deploy, rule)
    changes = [("M", "site/a.php"), ("A", "site/d.php")]
    stub._on_deploy_guess(deploy.token, {
        "guess": found("c" * 40, drift=["site/a.php", "site/old.php"]),
        "changes": changes, "subject": "the old one",
    })
    stub._send_deploy.assert_called_once()
    sent = stub._send_deploy.call_args[0][2]
    assert sent == changes + [("M", "site/old.php")]
    assert deploy.guessed == "c" * 40


def test_a_found_commit_is_explained_in_the_log(tmp_path):
    rule, deploy = make_rule(str(tmp_path)), make_deploy(lock_held=True)
    stub = answer_stub(deploy, rule)
    stub._on_deploy_guess(deploy.token, {
        "guess": found("c" * 40), "changes": [], "subject": "the old one",
    })
    notes = stub._activity.return_value.add_notes.call_args
    assert "cccccccc the old one" in notes[0][1][0]
    assert "nothing was downloaded" in notes[0][1][1]


def test_no_answer_stops_and_asks(tmp_path):
    rule, deploy = make_rule(str(tmp_path)), make_deploy(lock_held=True)
    stub = answer_stub(deploy, rule)
    stub._on_deploy_guess(deploy.token, {
        "guess": deployguess.Guess(deployguess.INCONCLUSIVE, why="it matches nothing"),
    })
    stub._deploy_guess_failed.assert_called_once_with(deploy, rule, "it matches nothing")
    stub._send_deploy.assert_not_called()


def test_git_unable_to_diff_stops_and_asks(tmp_path):
    rule, deploy = make_rule(str(tmp_path)), make_deploy(lock_held=True)
    stub = answer_stub(deploy, rule)
    stub._on_deploy_guess(deploy.token, {
        "guess": found("c" * 40), "changes": None, "subject": "",
    })
    stub._deploy_guess_failed.assert_called_once()
    stub._send_deploy.assert_not_called()


def test_an_abandoned_deploy_ignores_a_late_guess(tmp_path):
    rule = make_rule(str(tmp_path))
    stub = tab_stub(_deploys={}, _closing=False)
    bind(stub, FileManagerTab, "_on_deploy_guess")
    stub._on_deploy_guess("gone", {"guess": found("c" * 40), "changes": []})
    stub._send_deploy.assert_not_called()
    stub._finish_deploy.assert_not_called()


# ----- when there is no answer --------------------------------------------------
def failed_stub(deploy, rule):
    stub = tab_stub(_connected=True)
    return bind(stub, FileManagerTab, "_deploy_guess_failed")


def test_a_failed_guess_releases_the_lock_and_sends_nothing(tmp_path):
    rule, deploy = make_rule(str(tmp_path)), make_deploy(lock_held=True, old="b" * 40)
    stub = failed_stub(deploy, rule)
    stub._deploy_guess_failed(deploy, rule, "it matches nothing")
    args, kwargs = stub._finish_deploy.call_args
    assert args[0] is deploy and kwargs["kind"] == "failed"
    assert "could not tell which commit" in args[1] and "mark" not in kwargs
    stub._send_deploy.assert_not_called()


def test_the_user_chooses_how_to_go_on(tmp_path):
    rule, deploy = make_rule(str(tmp_path)), make_deploy(lock_held=True, old="b" * 40)
    stub = failed_stub(deploy, rule)
    stub._deploy_guess_failed(deploy, rule, "it matches nothing")
    actions = dict(stub._notice.show_notice.call_args[0][1])
    assert set(actions) == {
        "Compare everything (reads every file)", f"Assume it is at {'b' * 8}",
    }
    actions["Compare everything (reads every file)"]()
    again = stub._begin_deploy.call_args[0][0]
    assert again.first_mode == "compare" and again.new == TOKEN_NEW
    actions[f"Assume it is at {'b' * 8}"]()
    assert stub._begin_deploy.call_args[0][0].first_mode == "assume"


def test_a_deploy_with_no_previous_head_cannot_assume_one(tmp_path):
    rule, deploy = make_rule(str(tmp_path)), make_deploy(lock_held=True, old="")
    stub = failed_stub(deploy, rule)
    stub._deploy_guess_failed(deploy, rule, "it matches nothing")
    labels = [label for label, _ in stub._notice.show_notice.call_args[0][1]]
    assert labels == ["Compare everything (reads every file)"]


# ----- finishing ------------------------------------------------------------------
def test_a_guessed_deploy_records_how_its_commit_was_found():
    deploy = make_deploy(lock_held=True, remote="/site", guessed="c" * 40,
                         markable=True, rechecked=True)
    marker = finish_payload(deploy)["marker"]
    assert marker is not None and marker.commit == TOKEN_NEW
    assert "cccccccc" in marker.note and "by size" in marker.note
    assert "note:" in marker.to_text()
    assert dm.DeployMarker.from_text(marker.to_text()).note == marker.note


def test_a_guessed_deploy_is_checked_once_more_before_it_marks():
    deploy = make_deploy(lock_held=True, remote="/site", guessed="c" * 40)
    stub = tab_stub(_connected=True)
    bind(stub, FileManagerTab, "_finish_deploy")
    stub._finish_deploy(deploy, None, mark=True)
    stub._recheck_then_finish.assert_called_once()
    stub._deploy_finish_requested.emit.assert_not_called()


def test_a_marker_without_a_note_reads_as_before():
    marker = dm.DeployMarker(commit="a" * 40, by="x", at=dm.now_iso())
    assert "note:" not in marker.to_text()


def test_a_guessed_deploy_with_nothing_to_send_says_it_is_in_step(tmp_path):
    rule = make_rule(str(tmp_path))
    deploy = make_deploy(lock_held=True, guessed="c" * 40)
    stub = bind(tab_stub(), FileManagerTab, "_send_targets")
    stub._send_targets(deploy, rule, [], [])
    args, kwargs = stub._finish_deploy.call_args
    assert args[1] is None and kwargs["mark"] is True


def test_a_trusted_server_is_said_so_in_the_marker():
    deploy = make_deploy(lock_held=True, remote="/site", old="b" * 40,
                         how=dm.FIRST, trusted="b" * 40)
    marker = finish_payload(deploy)["marker"]
    assert marker is not None and "taken to be at bbbbbbbb" in marker.note


# ----- no marker: trust the server --------------------------------------------------
def test_a_commit_to_a_server_with_no_marker_is_a_diff_from_the_previous_head(repo):
    first = commit(repo, {"site/a.php": b"1"}, "first")
    second = commit(repo, {"site/a.php": b"22", "site/b.php": b"b"}, "second")
    rule = make_rule(repo.abs("site"))
    deploy = make_deploy(repo=repo.path, old=first, new=second, marker=None, lock_held=True)
    answer = _plan_thread(repo, deploy, rule)
    assert answer["action"] == dm.DEPLOY and answer["base"] == first
    assert sorted(path for _status, path in answer["changes"]) == ["site/a.php", "site/b.php"]


def test_nothing_is_scanned_to_trust_the_server(tmp_path):
    rule = make_rule(str(tmp_path))
    deploy = make_deploy(lock_held=True, old="b" * 40, how=dm.FIRST)
    stub = plan_stub(deploy, rule)
    stub._on_deploy_plan(deploy.token, plan(action=dm.DEPLOY, base="b" * 40,
                                            changes=[("M", "site/a.php")]))
    stub._compare_for_deploy.assert_not_called()
    stub._send_deploy.assert_called_once()
    assert deploy.trusted == "b" * 40
    notes = stub._activity.return_value.add_notes.call_args[0][1]
    assert "no record of a commit" in notes[0] and "bbbbbbbb" in notes[0]


def test_a_marker_on_the_server_is_not_trusted_over_but_followed(tmp_path):
    rule = make_rule(str(tmp_path))
    marker = dm.DeployMarker(commit="c" * 40, by="x", at=dm.now_iso())
    deploy = make_deploy(lock_held=True, old="b" * 40, how="ahead", marker=marker)
    stub = plan_stub(deploy, rule)
    stub._on_deploy_plan(deploy.token, plan(action=dm.DEPLOY, how="ahead",
                                            base="c" * 40, changes=[("M", "site/a.php")]))
    assert deploy.trusted == ""


def test_with_no_previous_head_the_sizes_are_read_instead(repo):
    commit(repo, {"site/a.php": b"1"}, "first")
    second = commit(repo, {"site/a.php": b"22"}, "second")
    rule = make_rule(repo.abs("site"))
    deploy = make_deploy(repo=repo.path, old="", new=second, marker=None, lock_held=True)
    assert _plan_thread(repo, deploy, rule)["action"] == dm.FULL
