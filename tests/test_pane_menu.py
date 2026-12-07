"""Right-click in a pane: only what applies to what is picked."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QMenu

from mysql_runner.transfer.base import RemoteEntry


def _labels(menu):
    return [a.text() for a in menu.actions() if not a.isSeparator()]


def _menu(tab, *, remote):
    menu = QMenu()
    tab._fill_pane_menu(menu, remote=remote)
    return menu


def _pick(pane, name):
    table = pane._table
    for row in range(table.rowCount()):
        item = table.item(row, 0)
        if item is not None and item.data(Qt.ItemDataRole.UserRole)[0] == name:
            table.selectRow(row)
            return
    raise AssertionError(name)


def _remote_listing(tab):
    entries = [
        RemoteEntry(name="assets", is_dir=True, size=0, modified=1.7e9),
        RemoteEntry(name="index.php", is_dir=False, size=10, modified=1.7e9),
    ]
    tab._on_listing("/www/shop", entries)


def test_local_with_nothing_picked_has_no_dead_entries(real_tab):
    menu = _menu(real_tab, remote=False)
    labels = _labels(menu)
    for gone in ("Upload", "Open", "Rename (F2)", "Delete (Del)", "Never deploy",
                 "Git history…"):
        assert gone not in labels, gone
    assert labels[:2] == ["New folder (F7)", "New file (Shift+F4)"]
    assert "Compare with the server (F9)" in labels


def test_local_with_a_file_picked_offers_what_acts_on_it(real_tab):
    _pick(real_tab._local, "index.php")
    labels = _labels(_menu(real_tab, remote=False))
    assert labels[:4] == ["Upload", "Open", "Rename (F2)", "Delete (Del)"]
    assert "Never deploy" in labels


def test_remote_server_tools_live_in_one_submenu(real_tab):
    _remote_listing(real_tab)
    _pick(real_tab._remote, "index.php")
    menu = _menu(real_tab, remote=True)
    labels = _labels(menu)
    assert labels[:2] == ["Download", "Edit locally"]
    assert "On the server" in labels
    for moved in ("Permissions…", "Digest…", "Search here…", "Open a shell here"):
        assert moved not in labels, moved
    server = next(a.menu() for a in menu.actions() if a.text() == "On the server")
    assert "Digest…" in _labels(server)
    assert "Open a shell here" in _labels(server)
    assert len(labels) <= 15


def test_remote_with_nothing_picked_is_short(real_tab):
    _remote_listing(real_tab)
    labels = _labels(_menu(real_tab, remote=True))
    assert "Download" not in labels and "Delete (Del)" not in labels
    assert len(labels) <= 9
