"""The Sync menu lists what applies to the folder in play, and nothing else."""
from PyQt6.QtWidgets import QMenu

from gitrepo import Repo
from mysql_runner.transfer.syncrules import SyncMode


def _menu(tab):
    menu = QMenu()
    tab._fill_sync_menu(menu)
    return menu


def _labels(menu):
    return [a.text() for a in menu.actions() if not a.isSeparator()]


def _sub(menu, prefix):
    for action in menu.actions():
        if action.menu() is not None and action.text().startswith(prefix):
            return action.menu()
    raise AssertionError(f"no submenu {prefix!r} in {_labels(menu)}")


def test_a_plain_folder_gets_a_short_menu_with_nothing_greyed_out(real_tab):
    menu = _menu(real_tab)
    assert _labels(menu) == [
        "Sync \u201csite\u201d now",
        "Compare with the server (F9)",
        "Keep in sync: Off",
    ]
    assert all(a.isEnabled() for a in menu.actions())
    keep = _sub(menu, "Keep in sync")
    assert _labels(keep) == ["Off", "On save", "Include subfolders"]
    assert [a.text() for a in keep.actions() if a.isChecked()] == [
        "Off", "Include subfolders",
    ]
    assert keep.actions()[0].actionGroup() is not None  # a choice of one


def test_on_git_commit_and_git_history_appear_inside_a_repository(qapp, tmp_path, real_tab):
    repo = Repo(tmp_path / "shop")
    repo.commit({"index.php": "<?php"}, "first")
    real_tab._load_local(repo.path)
    menu = _menu(real_tab)
    assert "Git history\u2026" in _labels(menu)
    assert "On git commit" in _labels(_sub(menu, "Keep in sync"))
    assert "Deploy status\u2026" not in _labels(menu)  # no on-commit folder yet


def test_a_synced_folder_shows_its_mode_and_can_be_forgotten(real_tab, monkeypatch):
    # Arming syncs straight away; that part is not what this is about.
    monkeypatch.setattr(real_tab, "_sync_now", lambda rule: None)
    menu = _menu(real_tab)  # held: the submenu dies with it
    keep = _sub(menu, "Keep in sync")
    next(a for a in keep.actions() if a.text() == "On save").trigger()

    menu = _menu(real_tab)
    keep = _sub(menu, "Keep in sync")
    assert _labels(menu)[2] == "Keep in sync: On save"
    assert [a.text() for a in keep.actions() if a.isChecked()][0] == "On save"
    assert "Forget this folder" in _labels(keep)
    synced = _sub(menu, "Synced folders (1)")
    assert "Manage synced folders\u2026" in _labels(synced)
    assert "Sync all of them now" not in _labels(synced)  # one folder: no "all"

    next(a for a in keep.actions() if a.text() == "Off").trigger()
    rule = real_tab._sync_store.find(real_tab._profile.id, real_tab._local.path)
    assert rule is not None and rule.mode is SyncMode.OFF
    assert _labels(_menu(real_tab))[2] == "Keep in sync: Paused"

    menu = _menu(real_tab)
    keep = _sub(menu, "Keep in sync")
    next(a for a in keep.actions() if a.text() == "Forget this folder").trigger()
    assert real_tab._sync_store.find(real_tab._profile.id, real_tab._local.path) is None
    assert "Synced folders" not in " ".join(_labels(_menu(real_tab)))
