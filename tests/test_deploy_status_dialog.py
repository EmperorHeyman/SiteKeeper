import pytest
from PyQt6.QtWidgets import QLabel, QPushButton, QTreeWidget

from mysql_runner.transfer import deploymarker as dm
from mysql_runner.transfer import deploystatus as ds
from mysql_runner.transfer.githistory import Commit
from mysql_runner.ui.deploy_status_dialog import DeployStatusDialog

HEAD = "1234567890abcdef" * 2 + "12345678"


def marker():
    return dm.DeployMarker(commit="a" * 40, branch="main", by="a @ pc", at=dm.now_iso())


def status(state, rid="r1", **kw):
    return ds.RuleStatus(
        rule_id=rid, name="Site", local="C:/site", remote="/subdomains/site",
        state=state, **kw,
    )


def commits(n):
    return tuple(
        Commit(sha=f"{i:02d}" + "c" * 38, author="Lukas", when=1_700_000_000.0 + i, subject=f"change {i}")
        for i in range(n, 0, -1)
    )


@pytest.fixture
def dialog(qapp):
    window = DeployStatusDialog()
    yield window
    window.close()
    window.deleteLater()


def line(dialog, rid="r1"):
    return dialog.findChild(QLabel, f"state-{rid}")


def button(dialog, rid="r1"):
    return dialog.findChild(QPushButton, f"deploy-{rid}")


def test_behind_row_lists_commits_and_offers_a_counted_deploy(dialog):
    dialog.set_statuses([status(ds.BEHIND, marker=marker(), head=HEAD, commits=commits(2))])
    tree = dialog.findChild(QTreeWidget, "commits-r1")
    assert tree.topLevelItemCount() == 2
    assert "change 2" in tree.topLevelItem(0).text(1)  # newest first
    assert button(dialog).text() == "Deploy 2 commits" and button(dialog).isEnabled()
    assert "2 commits not deployed" in line(dialog).text()
    assert marker().short in line(dialog).text()


def test_one_commit_reads_singular(dialog):
    dialog.set_statuses([status(ds.BEHIND, marker=marker(), head=HEAD, commits=commits(1))])
    assert button(dialog).text() == "Deploy 1 commit"
    assert "1 commit not deployed" in line(dialog).text()


def test_clicking_deploy_emits_the_rule_id(dialog):
    got = []
    dialog.deploy_requested.connect(lambda rid, brk: got.append((rid, brk)))
    dialog.set_statuses([status(ds.BEHIND, marker=marker(), head=HEAD, commits=commits(1))])
    button(dialog).click()
    assert got == [("r1", False)]


def test_not_recorded_offers_the_whole_folder_comparison(dialog):
    dialog.set_statuses([status(ds.NOT_RECORDED, head=HEAD)])
    assert button(dialog).text() == "Deploy (compare the whole folder)"
    assert button(dialog).isEnabled()
    assert "No record" in line(dialog).text() and HEAD[:8] in line(dialog).text()
    assert dialog.findChild(QTreeWidget, "commits-r1") is None


@pytest.mark.parametrize("state,reason", [
    (ds.BLOCKED, "The server is already at a newer commit. Pull first."),
    (ds.ERROR, "connection reset"),
])
def test_blocked_and_error_have_a_disabled_button_with_the_reason_as_tooltip(dialog, state, reason):
    dialog.set_statuses([status(state, reason=reason, head=HEAD, marker=marker())])
    assert not button(dialog).isEnabled()
    assert button(dialog).toolTip() == reason
    assert line(dialog).text() == reason


def test_up_to_date_has_a_disabled_button_and_a_tooltip(dialog):
    dialog.set_statuses([status(ds.UP_TO_DATE, marker=marker(), head=HEAD,
                                reason="Nothing under this folder has changed since.")])
    assert not button(dialog).isEnabled()
    assert button(dialog).toolTip() == "Nothing under this folder has changed since."
    assert "Up to date" in line(dialog).text()
    assert "Nothing under this folder" in line(dialog).text()
    dialog.set_statuses([status(ds.UP_TO_DATE, marker=marker(), head=HEAD)])
    assert button(dialog).toolTip()  # never an empty tooltip on a dead button


def test_breakable_lock_offers_break_and_deploy_and_emits_break_lock_true(dialog):
    got = []
    dialog.deploy_requested.connect(lambda rid, brk: got.append((rid, brk)))
    dialog.set_statuses([status(ds.LOCKED, reason="me @ pc, started 12 min ago",
                                breakable=True, head=HEAD)])
    assert button(dialog).text() == "Break the lock and deploy"
    assert button(dialog).isEnabled()
    assert "me @ pc, started 12 min ago" in line(dialog).text()
    assert "did not finish" in line(dialog).text()
    button(dialog).click()
    assert got == [("r1", True)]


def test_foreign_fresh_lock_is_disabled(dialog):
    dialog.set_statuses([status(ds.LOCKED, reason="other @ pc, started 1 min ago",
                                breakable=False, head=HEAD)])
    assert not button(dialog).isEnabled()
    assert "other @ pc, started 1 min ago" in line(dialog).text()
    assert "other @ pc, started 1 min ago" in button(dialog).toolTip()


def test_set_deploying_disables_and_relabels(dialog):
    dialog.set_statuses([
        status(ds.BEHIND, rid="r1", marker=marker(), head=HEAD, commits=commits(1)),
        status(ds.NOT_RECORDED, rid="r2", head=HEAD),
    ])
    dialog.set_deploying({"r1"})
    assert button(dialog, "r1").text() == "Deploying…" and not button(dialog, "r1").isEnabled()
    assert button(dialog, "r2").isEnabled()


def test_set_loading_disables_every_button(dialog):
    dialog.set_statuses([
        status(ds.BEHIND, rid="r1", marker=marker(), head=HEAD, commits=commits(1)),
        status(ds.NOT_RECORDED, rid="r2", head=HEAD),
    ])
    dialog.set_loading()
    assert not button(dialog, "r1").isEnabled() and not button(dialog, "r2").isEnabled()
    assert "Reading what the servers have" in dialog.findChild(QLabel, "hint").text()


def test_new_statuses_replace_the_old_rows_and_clear_the_loading_note(dialog):
    dialog.set_statuses([status(ds.NOT_RECORDED, rid="r1", head=HEAD)])
    dialog.set_loading()
    dialog.set_statuses([status(ds.NOT_RECORDED, rid="r2", head=HEAD)])
    assert button(dialog, "r1") is None and button(dialog, "r2") is not None
    assert "Reading" not in dialog.findChild(QLabel, "hint").text()


def test_empty_list_says_no_folder_is_set_up(dialog):
    dialog.set_statuses([])
    texts = " ".join(label.text() for label in dialog.findChildren(QLabel))
    assert "No folder is set to deploy on commit." in texts


def test_refresh_button_asks_for_a_refresh(dialog):
    got = []
    dialog.refresh_requested.connect(lambda: got.append(True))
    refresh = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Refresh")
    refresh.click()
    assert got == [True]


def test_heading_names_the_folder_and_the_server_path(dialog):
    dialog.set_statuses([status(ds.NOT_RECORDED, head=HEAD)])
    texts = [label.text() for label in dialog.findChildren(QLabel)]
    assert any("Site" in t and "/subdomains/site" in t for t in texts)


def test_a_cut_list_does_not_pretend_to_be_the_whole_count(dialog):
    dialog.set_statuses(
        [status(ds.BEHIND, marker=marker(), head=HEAD, commits=commits(3), more=True)]
    )
    assert "Over 3 commits not deployed" in line(dialog).text()
    assert button(dialog).text() == "Deploy over 3 commits"
