"""The "a new version is available" dialog.

Says which version, what changed (the headlines the release was signed with),
and offers three answers: update now, skip this version, or later. Nothing is
downloaded until "Update now" is pressed - see updater.py and
MainWindow._start_update for what happens then.
"""

from __future__ import annotations

import html

from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from mysql_runner.updater import Release, is_mac

#: What exec() returns for each answer.
LATER = 0
UPDATE = 1
SKIP = 2


class UpdateDialog(QDialog):
    def __init__(
        self,
        release: Release,
        current: str,
        *,
        can_install: bool,
        why_not: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Update Sitekeeper")
        self.setModal(True)
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)

        title = QLabel(f"<b>Sitekeeper {html.escape(release.version)} is available</b>")
        layout.addWidget(title)
        when = f", released {html.escape(release.released)}" if release.released else ""
        layout.addWidget(QLabel(f"You have {html.escape(current)}{when}."))

        if release.notes:
            items = "".join(f"<li>{html.escape(note)}</li>" for note in release.notes)
            notes = QLabel(f"What's new:<ul style='margin-left:-20px'>{items}</ul>")
            notes.setWordWrap(True)
            layout.addWidget(notes)

        if can_install and is_mac():
            how = (
                "Update now downloads the new Sitekeeper.app, checks it is the "
                "one Sitekeeper's release key signed for, then closes "
                "Sitekeeper, puts the new version in place of this one and "
                "opens it again."
            )
        elif can_install:
            how = (
                "Update now downloads the installer, checks it is the one "
                "Sitekeeper's release key signed for, then closes Sitekeeper, "
                "installs it and opens it again. Windows asks for permission "
                "first."
            )
        elif is_mac():
            how = (
                f"{why_not} The new version will be downloaded, checked and "
                "shown in Finder for you to put in place."
            )
        else:
            how = (
                f"{why_not} The installer will be downloaded and checked, and "
                "you can run it yourself."
            )
        hint = QLabel(how)
        hint.setWordWrap(True)
        hint.setObjectName("hint")
        layout.addWidget(hint)

        buttons = QDialogButtonBox()
        update = QPushButton("Update now" if can_install else "Download")
        update.setDefault(True)
        skip = QPushButton("Skip this version")
        later = QPushButton("Later")
        buttons.addButton(update, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(skip, QDialogButtonBox.ButtonRole.DestructiveRole)
        buttons.addButton(later, QDialogButtonBox.ButtonRole.RejectRole)
        update.clicked.connect(lambda: self.done(UPDATE))
        skip.clicked.connect(lambda: self.done(SKIP))
        later.clicked.connect(lambda: self.done(LATER))
        layout.addWidget(buttons)
