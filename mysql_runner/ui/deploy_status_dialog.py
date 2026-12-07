"""Which commits each on-commit folder's server has not got, and a way to send them.

Commit-triggered sync can leave a server behind without a sound: a deploy that
failed, a laptop that was off, a colleague's deploy in the way. This window
answers "is the server at my latest commit?" for every folder set to deploy on
commit, and the button next to each one runs the same deploy a commit would
(``FileManagerTab._begin_deploy``) - same lock, same rollback guard, same
marker.

The window only shows what it is given (``transfer/deploystatus.py`` works the
rows out) and says what was asked; it deploys nothing itself.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from mysql_runner.transfer import deploystatus as ds
from mysql_runner.transfer.deploystatus import RuleStatus
from mysql_runner.ui import theme

#: Rows of the commit list shown before it scrolls.
_LIST_ROWS = 6


def _commits(count: int) -> str:
    return f"{count} commit" if count == 1 else f"{count} commits"


class DeployStatusDialog(QDialog):
    """One section per on-commit folder: what the server is at, and Deploy."""

    #: (rule id, break_lock): deploy this folder; break_lock when the server
    #: holds a lock this computer may take back.
    deploy_requested = pyqtSignal(str, bool)
    refresh_requested = pyqtSignal()

    def __init__(self, dark: bool = False, parent=None) -> None:
        super().__init__(parent)
        self._dark = dark
        self._buttons: dict[str, QPushButton] = {}
        self.setWindowTitle("Deploy status")
        self.setModal(False)
        self.resize(760, 540)

        layout = QVBoxLayout(self)
        heading = QLabel(
            "Folders that deploy when you commit - and whether the server has "
            "every commit yet."
        )
        heading.setObjectName("title")
        heading.setWordWrap(True)
        layout.addWidget(heading)

        self._body = QWidget()
        self._rows = QVBoxLayout(self._body)
        self._rows.setContentsMargins(0, 0, 0, 0)
        self._rows.setSpacing(10)
        self._rows.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self._body)
        layout.addWidget(scroll, 1)

        self._note = QLabel("")
        self._note.setObjectName("hint")
        self._note.setWordWrap(True)
        layout.addWidget(self._note)

        row = QHBoxLayout()
        refresh = QPushButton("Refresh")
        refresh.setToolTip("Read what each server has again")
        refresh.clicked.connect(self.refresh_requested.emit)
        row.addWidget(refresh)
        row.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.close)
        row.addWidget(buttons)
        layout.addLayout(row)

    # ----- what the owner can ask ------------------------------------------
    def set_loading(self) -> None:
        """The servers are being read: nothing can be deployed from stale rows."""
        self._note.setText("Reading what the servers have…")
        for button in self._buttons.values():
            button.setEnabled(False)

    def set_statuses(self, statuses: list[RuleStatus]) -> None:
        """Replace every section with these, in order."""
        self._note.setText("")
        self._clear()
        if not statuses:
            empty = QLabel("No folder is set to deploy on commit.")
            empty.setWordWrap(True)
            self._rows.insertWidget(0, empty)
            return
        for index, status in enumerate(statuses):
            self._rows.insertWidget(index, self._section(status))

    def set_deploying(self, rule_ids: set[str]) -> None:
        """These folders are being deployed right now."""
        for rule_id in rule_ids:
            button = self._buttons.get(rule_id)
            if button is not None:
                button.setText("Deploying…")
                button.setEnabled(False)

    # ----- building --------------------------------------------------------
    def _clear(self) -> None:
        self._buttons.clear()
        while self._rows.count() > 1:  # the last item is the stretch
            item = self._rows.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # Out of the child list now, not at the next event loop pass:
                # a deleteLater() widget is still found by name until then.
                widget.setParent(None)
                widget.deleteLater()

    def _section(self, status: RuleStatus) -> QWidget:
        colours = theme.palette(self._dark)
        card = QFrame()
        card.setFrameShape(QFrame.Shape.StyledPanel)
        box = QVBoxLayout(card)

        title = QLabel(f"<b>{_escape(status.name)}</b> → {_escape(status.remote)}")
        title.setTextFormat(Qt.TextFormat.RichText)
        title.setWordWrap(True)
        box.addWidget(title)

        text, label, tip, enabled, colour = self._describe(status, colours)
        state = QLabel(text)
        state.setObjectName(f"state-{status.rule_id}")
        state.setWordWrap(True)
        state.setStyleSheet(f"color: {colour};")
        box.addWidget(state)

        if status.state == ds.BEHIND and status.commits:
            box.addWidget(self._commit_list(status))

        row = QHBoxLayout()
        button = QPushButton(label)
        button.setObjectName(f"deploy-{status.rule_id}")
        button.setEnabled(enabled)
        if enabled:
            button.clicked.connect(
                lambda _checked=False, rid=status.rule_id,
                brk=(status.state == ds.LOCKED): self.deploy_requested.emit(rid, brk)
            )
        if tip:
            button.setToolTip(tip)
        row.addWidget(button)
        row.addStretch(1)
        box.addLayout(row)
        self._buttons[status.rule_id] = button
        return card

    def _describe(self, status: RuleStatus, colours):
        """(state line, button label, tooltip, button enabled, line colour)."""
        marker = status.marker
        if status.state == ds.NOT_RECORDED:
            return (
                "No record of what this folder is at on the server. Deploying "
                "reads the size of its files to work out which commit it is at, "
                f"sends what came after, then records {status.head[:8]}.",
                "Deploy (find the server's commit)", "", True, colours.amber,
            )
        if status.state == ds.BEHIND:
            count = _commits(len(status.commits))
            if status.more:
                # The list stops at its limit; the count must not pretend to.
                count = f"Over {len(status.commits)} commits"
            at = marker.describe() if marker is not None else "an unknown commit"
            return (
                f"Server is at {at}. {count} not deployed:",
                f"Deploy {count[0].lower() + count[1:]}", "", True, colours.amber,
            )
        if status.state == ds.UP_TO_DATE:
            said = f"Up to date - {marker.describe()}" if marker is not None else "Up to date"
            if status.reason:
                said = f"{said}. {status.reason}"
            return (
                said, "Deploy", status.reason or "Nothing to deploy: the server has every commit.",
                False, colours.green,
            )
        if status.state == ds.LOCKED:
            if status.breakable:
                return (
                    f"A deploy lock is held: {status.reason}. Left by a deploy "
                    "that did not finish, or another tab is deploying right now.",
                    "Break the lock and deploy", "", True, colours.amber,
                )
            line = f"A deploy is running: {status.reason}. Try again once it is done."
            return line, "Deploy", line, False, colours.amber
        # BLOCKED and ERROR: the reason is the whole story.
        reason = status.reason or "Cannot deploy."
        return reason, "Deploy", reason, False, colours.red

    def _commit_list(self, status: RuleStatus) -> QTreeWidget:
        tree = QTreeWidget()
        tree.setObjectName(f"commits-{status.rule_id}")
        tree.setColumnCount(4)
        tree.setHeaderLabels(["Commit", "Message", "Who", "When"])
        tree.setRootIsDecorated(False)
        tree.setAlternatingRowColors(True)
        tree.setUniformRowHeights(True)
        tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        tree.header().resizeSection(0, 80)
        tree.header().resizeSection(2, 110)
        tree.header().resizeSection(3, 120)
        for commit in status.commits:
            tree.addTopLevelItem(
                QTreeWidgetItem([commit.short, commit.subject, commit.author, commit.date])
            )
        # Just tall enough for its rows, so three commits do not sit in a
        # box built for six.
        row = max(tree.sizeHintForRow(0), 20)
        tree.setFixedHeight(
            tree.header().sizeHint().height() + row * min(len(status.commits), _LIST_ROWS) + 8
        )
        return tree


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
