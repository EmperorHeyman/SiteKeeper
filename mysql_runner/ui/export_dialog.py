"""Choose which connections to export, and whether their passwords go too.

Two different jobs share this window. Handing one connection to a friend wants
a file with no secrets in it - nothing to encrypt, nothing to agree a
passphrase for. Moving everything to another PC wants the passwords, and then
the file has to be locked. The checkbox in the middle is that choice, and the
passphrase fields only exist while it is ticked.
"""

from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from mysql_runner.storage.models import ServerProfile
from mysql_runner.storage.portable import with_jump_hosts

_SHARE_NOTE = (
    "For sharing. The file is plain text with no passwords in it - and no key "
    "file or local folder paths from this PC. Whoever imports it adds the "
    "password themselves."
)
_LOCKED_NOTE = (
    "For moving to another PC of yours. Passwords are included, so the file "
    "is encrypted: you will need this passphrase to import it."
)


class ExportDialog(QDialog):
    def __init__(
        self,
        profiles: list[ServerProfile],
        *,
        picked: set[str],
        category_of: Callable[[ServerProfile], str],
        category_key: Callable[[str], object] = str.lower,
        lookup: Callable[[str], ServerProfile | None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export connections")
        self.resize(460, 520)
        self._lookup = lookup
        self._by_id = {p.id: p for p in profiles}

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Connections to export:"))

        self._tree = QTreeWidget()
        self._tree.setHeaderHidden(True)
        self._tree.setRootIsDecorated(False)
        groups: dict[str, list[ServerProfile]] = {}
        for profile in profiles:
            groups.setdefault(category_of(profile), []).append(profile)
        for name in sorted(groups, key=category_key):
            heading = QTreeWidgetItem([name])
            heading.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsAutoTristate
            )
            self._tree.addTopLevelItem(heading)
            for profile in sorted(groups[name], key=lambda p: p.label.lower()):
                item = QTreeWidgetItem([profile.label])
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                item.setData(0, Qt.ItemDataRole.UserRole, profile.id)
                item.setToolTip(0, profile.describe_target())
                item.setCheckState(
                    0,
                    Qt.CheckState.Checked
                    if profile.id in picked
                    else Qt.CheckState.Unchecked,
                )
                heading.addChild(item)
            heading.setExpanded(True)
        self._tree.itemChanged.connect(lambda *_: self._refresh())
        layout.addWidget(self._tree, 1)

        self._extra = QLabel("")
        self._extra.setObjectName("hint")
        self._extra.setWordWrap(True)
        layout.addWidget(self._extra)

        self._passwords = QCheckBox("Include passwords")
        self._passwords.toggled.connect(lambda *_: self._refresh())
        layout.addWidget(self._passwords)

        self._note = QLabel("")
        self._note.setObjectName("hint")
        self._note.setWordWrap(True)
        layout.addWidget(self._note)

        self._lock = QWidget()
        form = QFormLayout(self._lock)
        form.setContentsMargins(0, 0, 0, 0)
        self._phrase = QLineEdit()
        self._phrase.setEchoMode(QLineEdit.EchoMode.Password)
        self._phrase.textChanged.connect(lambda *_: self._refresh())
        self._again = QLineEdit()
        self._again.setEchoMode(QLineEdit.EchoMode.Password)
        self._again.textChanged.connect(lambda *_: self._refresh())
        form.addRow("Passphrase:", self._phrase)
        form.addRow("Repeat it:", self._again)
        layout.addWidget(self._lock)

        self._problem = QLabel("")
        self._problem.setObjectName("hint")
        layout.addWidget(self._problem)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self._ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self._ok.setText("Export…")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._refresh()

    # ----- what was chosen ------------------------------------------------
    def picked(self) -> list[ServerProfile]:
        """The connections ticked, in list order, without their jump hosts."""
        out = []
        for i in range(self._tree.topLevelItemCount()):
            heading = self._tree.topLevelItem(i)
            for j in range(heading.childCount()):
                item = heading.child(j)
                if item.checkState(0) == Qt.CheckState.Checked:
                    profile = self._by_id.get(item.data(0, Qt.ItemDataRole.UserRole))
                    if profile is not None:
                        out.append(profile)
        return out

    def chosen(self) -> list[ServerProfile]:
        """Everything the file will hold: the ticked ones and their bastions."""
        return with_jump_hosts(self.picked(), self._lookup)[0]

    def include_passwords(self) -> bool:
        return self._passwords.isChecked()

    def passphrase(self) -> str:
        return self._phrase.text() if self.include_passwords() else ""

    # ----- keeping the window honest --------------------------------------
    def _refresh(self) -> None:
        picked = self.picked()
        _all, added = with_jump_hosts(picked, self._lookup)
        if added:
            lines = [
                f"Also included: {bastion.label} - {needer.label} connects through it."
                for bastion, needer in added
            ]
            self._extra.setText("\n".join(lines))
        self._extra.setVisible(bool(added))

        locked = self._passwords.isChecked()
        self._note.setText(_LOCKED_NOTE if locked else _SHARE_NOTE)
        self._lock.setVisible(locked)

        # Every problem disables Export; only the ones that are not obvious
        # from an empty field are also put into words.
        problem, say = "", True
        if not picked:
            problem = "Tick at least one connection."
        elif locked and not self._phrase.text():
            problem, say = "Choose a passphrase.", False
        elif locked and self._phrase.text() != self._again.text():
            problem = "The two passphrases differ."
            say = bool(self._again.text())  # not while it is still being typed
        self._problem.setText(problem if say else "")
        self._problem.setVisible(bool(problem and say))
        self._ok.setEnabled(not problem)
