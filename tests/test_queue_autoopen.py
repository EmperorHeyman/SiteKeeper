"""The queue opens itself for a batch, and folds away only if it did."""
from mysql_runner.ui.transfer_queue_panel import origin_with_note


def _finish_linger(tab):
    """Run the fold the linger timer would, without waiting for it."""
    assert tab._queue_linger.isActive()
    tab._queue_linger.stop()
    tab._fold_queue()


def test_a_single_file_upload_opens_the_queue(real_tab):
    assert not real_tab._queue_btn.isChecked()
    real_tab._on_queue_started(1, "")
    assert real_tab._queue_btn.isChecked()
    assert real_tab._queue_panel.isVisible()


def test_it_folds_away_after_a_clean_finish(real_tab):
    real_tab._on_queue_started(3, origin_with_note("git", "Fix the cart"))
    real_tab._on_queue_finished(3, 0, False)
    assert real_tab._queue_btn.isChecked()  # lingers first
    _finish_linger(real_tab)
    assert not real_tab._queue_btn.isChecked()


def test_a_failure_keeps_it_open(real_tab):
    real_tab._on_queue_started(3, "")
    real_tab._on_queue_finished(2, 1, False)
    assert not real_tab._queue_linger.isActive()
    assert real_tab._queue_btn.isChecked()


def test_opened_by_hand_it_stays_open(real_tab):
    real_tab._queue_btn.setChecked(True)
    real_tab._on_queue_started(2, "")
    real_tab._on_queue_finished(2, 0, False)
    assert not real_tab._queue_linger.isActive()
    assert real_tab._queue_btn.isChecked()


def test_closed_by_hand_while_running_is_not_reopened_by_the_finish(real_tab):
    real_tab._on_queue_started(2, "")
    real_tab._queue_btn.setChecked(False)  # the user closes it
    real_tab._on_queue_finished(2, 0, False)
    assert not real_tab._queue_btn.isChecked()
    assert not real_tab._queue_linger.isActive()


def test_saves_in_a_synced_folder_do_not_open_it(real_tab):
    for origin in ("save", "edit"):
        real_tab._on_queue_started(1, origin)
        assert not real_tab._queue_btn.isChecked(), origin
        real_tab._on_queue_finished(1, 0, False)
        assert not real_tab._queue_btn.isChecked(), origin


def test_but_a_failed_save_does(real_tab):
    real_tab._on_queue_started(1, "save")
    real_tab._on_queue_finished(0, 1, False)
    assert real_tab._queue_btn.isChecked()
    assert not real_tab._queue_linger.isActive()


def test_a_new_batch_holds_the_fold_off(real_tab):
    real_tab._on_queue_started(1, "")
    real_tab._on_queue_finished(1, 0, False)
    real_tab._on_queue_started(1, "")  # next one starts before the fold
    assert not real_tab._queue_linger.isActive()
    real_tab._fold_queue()  # a stale timeout while it runs changes nothing
    assert real_tab._queue_btn.isChecked()
    real_tab._on_queue_finished(1, 0, False)
    _finish_linger(real_tab)
    assert not real_tab._queue_btn.isChecked()


def test_nothing_to_send_does_not_open_it(real_tab):
    real_tab._on_queue_started(0, "")
    assert not real_tab._queue_btn.isChecked()


# ----- saves made while the connection was down --------------------------------
def _on_save_rule(tab):
    from mysql_runner.transfer.syncrules import SyncMode, SyncRule

    return tab._sync_store.put(SyncRule(
        profile_id=tab._profile.id, local=tab._local.path, remote="/www",
        mode=SyncMode.ON_SAVE,
    ))


def _scan_result(tab, rule, monkeypatch):
    """Feed back a comparison that says one file must go up; return its origin."""
    sent = []
    monkeypatch.setattr(tab, "_report_targets", lambda r, rep: ([rule.local + "/index.php"], []))
    monkeypatch.setattr(tab, "_upload_tree", lambda *a, **k: sent.append(k["origin"]))
    tab._on_sync_scan({"rule_id": rule.id, "report": object()})
    return sent


def test_a_save_made_offline_catches_up_quietly_on_reconnect(real_tab, monkeypatch):
    from mysql_runner.transfer.watcher import Change, ChangeKind

    rule = _on_save_rule(real_tab)
    real_tab._connected = False
    path = real_tab._local_child("index.php")
    real_tab._on_sync_changes(rule.id, [Change(ChangeKind.MODIFIED, "index.php", path)])
    assert rule.id in real_tab._sync_pending and rule.id in real_tab._sync_quiet

    assert _scan_result(real_tab, rule, monkeypatch) == ["save"]
    assert rule.id not in real_tab._sync_quiet  # used up


def test_a_sync_you_ask_for_is_not_quiet(real_tab, monkeypatch):
    rule = _on_save_rule(real_tab)
    assert _scan_result(real_tab, rule, monkeypatch) == ["sync"]
