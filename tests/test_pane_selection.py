"""A selection can always be let go of: Esc, or the Clear button beside it."""
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest


def _pick(pane, *names):
    table = pane._table
    model = table.selectionModel()
    flags = model.SelectionFlag.Select | model.SelectionFlag.Rows
    for row in range(table.rowCount()):
        item = table.item(row, 0)
        if item is not None and item.data(Qt.ItemDataRole.UserRole)[0] in names:
            model.select(table.model().index(row, 0), flags)


def test_clear_shows_only_while_something_is_picked(real_tab):
    pane = real_tab._local
    assert not pane._clear_btn.isVisible()
    _pick(pane, "index.php")
    assert pane.selection() == [("index.php", False)]
    assert pane._clear_btn.isVisible()
    assert "Upload 1" in real_tab._upload_btn.text()

    pane._clear_btn.click()
    assert pane.selection() == []
    assert not pane._clear_btn.isVisible()
    assert "Upload 1" not in real_tab._upload_btn.text()


def test_escape_in_the_listing_unselects(real_tab):
    pane = real_tab._local
    _pick(pane, "index.php", "cart.php")
    assert len(pane.selection()) == 2
    pane._table.setFocus()
    QTest.keyClick(pane._table, Qt.Key.Key_Escape)
    assert pane.selection() == []


def test_escape_in_the_filter_still_clears_the_filter_first(real_tab):
    pane = real_tab._local
    _pick(pane, "index.php")
    pane._filter_edit.setText("index")
    QTest.keyClick(pane._filter_edit, Qt.Key.Key_Escape)
    assert pane._filter_edit.text() == ""
    assert pane.selection() == [("index.php", False)]  # one Esc, one job
