"""The export window, and the connection list's own menu that opens it."""
from unittest.mock import MagicMock

from PyQt6.QtWidgets import QMenu, QTreeWidgetItem

from fakes import bind
from mysql_runner.storage.models import ConnectionKind, ServerProfile
from mysql_runner.ui import main_window as mw
from mysql_runner.ui.export_dialog import ExportDialog


def _vault():
    bastion = ServerProfile(label="bastion", kind=ConnectionKind.SSH, host="b")
    site = ServerProfile(label="site", kind=ConnectionKind.SFTP, host="s",
                         jump_profile_id=bastion.id)
    other = ServerProfile(label="other", kind=ConnectionKind.FTP, host="o")
    return [bastion, site, other]


def _dialog(profiles, picked):
    by_id = {p.id: p for p in profiles}
    return ExportDialog(
        profiles, picked=picked, category_of=mw._category_of,
        category_key=mw._category_sort_key, lookup=by_id.get,
    )


def test_one_connection_shared_without_passwords_by_default(qapp):
    profiles = _vault()
    site = profiles[1]
    dialog = _dialog(profiles, {site.id})
    assert [p.label for p in dialog.picked()] == ["site"]
    assert [p.label for p in dialog.chosen()] == ["site", "bastion"]
    assert "bastion" in dialog._extra.text()
    assert not dialog.include_passwords()
    assert dialog._lock.isHidden()
    assert dialog._ok.isEnabled()
    assert dialog.passphrase() == ""


def test_passwords_need_the_passphrase_typed_twice(qapp):
    profiles = _vault()
    dialog = _dialog(profiles, {p.id for p in profiles})
    dialog._passwords.setChecked(True)
    assert not dialog._lock.isHidden()
    assert not dialog._ok.isEnabled()
    dialog._phrase.setText("correct horse")
    assert not dialog._ok.isEnabled()
    dialog._again.setText("correct hose")
    assert not dialog._ok.isEnabled()
    assert "differ" in dialog._problem.text()
    dialog._again.setText("correct horse")
    assert dialog._ok.isEnabled()
    assert dialog.passphrase() == "correct horse"


def test_nothing_ticked_exports_nothing(qapp):
    dialog = _dialog(_vault(), set())
    assert not dialog._ok.isEnabled()


# ----- the list's right-click menu -------------------------------------------
def _labels(menu):
    return [a.text() for a in menu.actions() if not a.isSeparator()]


def _window(profiles):
    window = MagicMock()
    window._store.all.return_value = profiles
    return bind(window, mw.MainWindow, "_fill_tree_menu")


def test_a_connection_gets_export_and_a_link_and_nothing_greyed(qapp):
    profiles = _vault()
    window = _window(profiles)
    menu = QMenu()
    window._fill_tree_menu(menu, QTreeWidgetItem(), profiles[2])  # FTP
    labels = _labels(menu)
    assert "Copy connection link" in labels and "Export…" in labels
    assert "Add…" not in labels  # that is what empty space is for
    assert all(a.isEnabled() for a in menu.actions())
    next(a for a in menu.actions() if a.text() == "Export…").trigger()
    window._export_connections.assert_called_once_with([profiles[2].id])


def test_a_heading_exports_its_group(qapp):
    profiles = _vault()
    window = _window(profiles)
    heading = QTreeWidgetItem(["SSH"])
    heading.setData(0, mw._GROUP_ROLE, mw._category_of(profiles[0]))
    menu = QMenu()
    window._fill_tree_menu(menu, heading, None)
    first = menu.actions()[0]
    assert first.text().startswith("Export “")
    first.trigger()
    window._export_connections.assert_called_once_with([profiles[0].id])


def test_empty_space_offers_adding_and_importing(qapp):
    window = _window(_vault())
    menu = QMenu()
    window._fill_tree_menu(menu, None, None)
    assert _labels(menu) == [
        "Add…",
        "Add from a hosting provider…",
        "Add from a connection string…",
        "Import connections…",
        "Export connections…",
    ]
