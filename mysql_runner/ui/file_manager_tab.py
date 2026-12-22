"""Dual-pane FTP/FTPS/SFTP file manager tab.

Local files on the left, the remote server on the right, and a transfer bar in
between - the WinSCP layout. Both panes are the same widget class fed from
different sources: the local one reads the disk directly, the remote one is
filled by the transfer worker thread so the window never blocks on the network.

Beyond copying files, the tab is the front end for everything in
``mysql_runner/transfer``: per-pane navigation history with a real Back button,
folder sizes and dates that account for their contents, hash comparison
between the two sides, an ignore engine, a controllable multi-connection
transfer queue, shadow backups with undo, mirrored navigation, permissions,
symlinks, and - on SFTP - server-side archives, search, disk usage, a shell and
live logs.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from PyQt6.QtCore import (
    QEvent,
    QItemSelection,
    QItemSelectionModel,
    QMimeData,
    QSize,
    QThread,
    QTimer,
    Qt,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import QActionGroup, QBrush, QColor, QDrag, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from mysql_runner import __version__
from mysql_runner.runtime_mode import mapped_drive_letter, running_elevated
from mysql_runner.storage.models import (
    ConnectionKind,
    Environment,
    ServerProfile,
)
from mysql_runner.storage.settings import Settings
from mysql_runner.transfer import deploymarker, deploystatus, deployguess, editors
from mysql_runner.transfer import permissions as perm
from mysql_runner.transfer.base import (
    Capability,
    RemoteEntry,
    RemoteFS,
    local_relative,
)
from mysql_runner.transfer.githistory import (
    Export,
    commit_subject,
    export_files,
    folder_changes,
    working_tree_changes,
)
from mysql_runner.transfer.gitwatch import (
    CommitEvent,
    GitCommitWatcher,
    commit_changes,
    describe_repo,
    find_repo,
    git_dir,
    head_commit,
    head_ref,
)
from mysql_runner.transfer.hashing import DiffStatus
from mysql_runner.transfer import hostkeys, localnames
from mysql_runner.transfer.history import HistoryStore
from mysql_runner.transfer.shellhistory import ShellHistory
from mysql_runner.transfer.ignore import (
    IgnoreRules,
    add_patterns,
    ignore_file_path,
    pattern_for,
)
from mysql_runner.transfer.navhistory import NavHistory, mirror_path
from mysql_runner.transfer.pool import JobState, Overwrite, PoolOptions
from mysql_runner.transfer.snippets import SnippetLibrary
from mysql_runner.transfer.syncrules import (
    SyncMode,
    SyncRule,
    SyncRuleStore,
    normalise_remote,
)
from mysql_runner.transfer.treestat import FolderStatsCache, local_folder_stats
from mysql_runner.transfer.watcher import ChangeKind, DirectoryWatcher, summarise
from mysql_runner.transfer.worker import ConnectionSpec, TransferWorker
from mysql_runner.ui import theme
from mysql_runner.ui.commit_plan_dialog import CommitPlanDialog
from mysql_runner.ui.compare_dialog import CompareDialog
from mysql_runner.ui.deploy_status_dialog import DeployStatusDialog
from mysql_runner.ui.git_history_dialog import GitHistoryDialog
from mysql_runner.ui.history_dialog import HistoryDialog
from mysql_runner.ui.sync_activity_dialog import SyncActivityDialog
from mysql_runner.ui.log_viewer import LogViewerDialog
from mysql_runner.ui.permissions_dialog import PermissionsDialog
from mysql_runner.ui.remote_folder_dialog import RemoteFolderDialog
from mysql_runner.ui.sync_dialog import SyncFoldersDialog
from mysql_runner.ui.remote_tools import (
    ArchiveDialog,
    CommandBar,
    DiskUsageDialog,
    LinkTargetDialog,
    RemoteSearchDialog,
    SnippetsDialog,
    ToolProgressBar,
)
from mysql_runner.ui.transfer_queue_panel import (
    TransferQueuePanel,
    origin_key,
    origin_with_note,
)

_PARENT = ".."

#: Batches that start on their own, a file at a time, while you work - a save
#: in a synced folder, an edit-in-place write-back. The queue opening for each
#: of those would be the window twitching on every Ctrl+S, so it opens for them
#: only when one fails.
_QUIET_ORIGINS = frozenset({"save", "edit"})

#: How long a queue that opened by itself stays up after a clean finish.
_QUEUE_LINGER_MS = 4000
_COLUMNS = ("Name", "Size", "Modified", "Mode", "Sync")
_NAME, _SIZE, _MODIFIED, _MODE, _SYNC = range(5)

#: Marker per comparison verdict; the colour comes from the theme.
_DIFF_MARK = {
    DiffStatus.SAME: "=",
    DiffStatus.DIFFERENT: "≠",
    DiffStatus.LOCAL_ONLY: "→",
    DiffStatus.REMOTE_ONLY: "←",
    DiffStatus.UNKNOWN: "?",
}

#: Don't try to measure every subfolder of a directory with hundreds of them.
_MAX_STAT_FOLDERS = 120

#: Rows dragged from one pane to the other travel under this MIME type. Local
#: rows also carry text/uri-list, so they can be dropped on Explorer or an
#: editor as well; remote rows have no real files to offer, so they cannot.
_ROWS_MIME = "application/x-mysqlrunner-rows"

#: Mark on a folder that keeps itself on the server.
_SYNC_MARK = "⟳"

#: Deleting more than this many server files in one automatic sync is treated
#: as a mistake worth asking about, even when removals were approved once.
_BULK_REMOVAL = 25
#: Times a refused scan is asked again (every 4 s): a plain sync, and a commit
#: deploy that holds the server's lock meanwhile.
_SCAN_RETRIES = 15
_DEPLOY_SCAN_RETRIES = 60
#: How often a running deploy stamps its lock: well inside STALE_AFTER, so
#: even a couple of missed stamps never make a live deploy look abandoned.
_LOCK_REFRESH_MS = deploymarker.STALE_AFTER * 1000 // 5

#: Editing a remote file bigger than this asks first - the whole file comes
#: down now and goes back up on every save.
_MAX_EDIT_BYTES = 20 * 1024 * 1024

#: Shown on the greyed-out "Open in VS Code" entries, because a disabled item
#: that says nothing is a dead end.
_NO_EDITOR_HINT = (
    "No VS Code on this machine - or its command line is not on PATH. "
    "Visual Studio Code, Insiders, Cursor, VSCodium and Windsurf are all "
    "looked for."
)

#: How close to a pane's top or bottom edge a drag has to be before the
#: listing starts scrolling itself, and how often it steps while it is there.
_DRAG_EDGE = 32
_DRAG_SCROLL_MS = 60

#: Extension -> icon flavour. The icons are painted (see theme.entry_icon), so
#: remote files - which have no real path for the native icon provider to look
#: at - get exactly the same glyphs as local ones.
_CODE_EXT = frozenset((
    ".php", ".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".html", ".htm",
    ".css", ".scss", ".less", ".sql", ".json", ".xml", ".yml", ".yaml",
    ".sh", ".ps1", ".bat", ".ini", ".conf", ".env", ".htaccess", ".twig",
    ".vue", ".c", ".h", ".cpp", ".cs", ".java", ".rb", ".go", ".rs", ".pl",
    ".toml", ".md", ".lock",
))
_IMAGE_EXT = frozenset((
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg", ".ico",
    ".tif", ".tiff", ".avif",
))
_ARCHIVE_EXT = frozenset(
    (".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".rar", ".7z")
)


def _icon_kind(name: str, is_dir: bool) -> str:
    if is_dir:
        return "folder"
    ext = os.path.splitext(name)[1].lower()
    if ext in _CODE_EXT:
        return "file-code"
    if ext in _IMAGE_EXT:
        return "file-image"
    if ext in _ARCHIVE_EXT:
        return "file-archive"
    return "file"


class _FileTable(QTableWidget):
    """Listing table that reports when it takes focus, and starts drags."""

    focused = pyqtSignal()
    delete_pressed = pyqtSignal()
    #: The mouse's own Back / Forward buttons, pressed over this pane.
    back_requested = pyqtSignal()
    forward_requested = pyqtSignal()

    def __init__(self, rows: int, columns: int) -> None:
        super().__init__(rows, columns)
        # The pane installs this: it knows which side it is and what is picked.
        self.drag_payload = lambda: None

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self.focused.emit()
        super().focusInEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        # The thumb buttons navigate, the way every browser and Explorer do.
        if event.button() == Qt.MouseButton.BackButton:
            self.back_requested.emit()
            event.accept()
            return
        if event.button() == Qt.MouseButton.ForwardButton:
            self.forward_requested.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        # Handled here rather than as a window shortcut, so pressing Delete
        # while typing in a filter or path box can never mean "delete files".
        if event.key() == Qt.Key.Key_Delete:
            self.delete_pressed.emit()
            return
        if event.key() == Qt.Key.Key_Escape and self.selectionModel().hasSelection():
            # A long listing has no empty row left to click into, and that was
            # the only other way to let go of what you had picked.
            self.clearSelection()
            return
        super().keyPressEvent(event)

    def startDrag(self, _actions) -> None:  # noqa: N802 - Qt naming
        """Begin dragging the selected rows out of this pane."""
        data = self.drag_payload()
        if data is None:
            return
        drag = QDrag(self)
        drag.setMimeData(data)
        drag.exec(Qt.DropAction.CopyAction)


class _ElidedLabel(QLabel):
    """One line that shortens itself to fit, with the whole text on hover.

    The tab's status used to be a wrapping line of its own under the footer,
    which turned a long message into a paragraph across the bottom of the
    window. It now shares the footer row, so it has to know how to be short.
    """

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full = ""
        # Ignored, so a long message never widens the window to fit itself.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(40)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 - Qt naming
        self._full = text or ""
        self._elide()

    def text(self) -> str:
        return self._full

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._elide()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        # A message cut short is a click away, not only a hover away: the
        # long ones are usually the explanations worth reading.
        if self.toolTip():
            QToolTip.showText(self.mapToGlobal(self.rect().topLeft()), self._full, self)
        super().mousePressEvent(event)

    def _elide(self) -> None:
        one_line = " ".join(self._full.split())
        shown = self.fontMetrics().elidedText(
            one_line, Qt.TextElideMode.ElideRight, max(0, self.width())
        )
        QLabel.setText(self, shown)
        self.setToolTip(self._full if shown != one_line else "")


class _NoticeBar(QWidget):
    """A dismissible strip above the panes that says something and offers actions.

    Deliberately not a QMessageBox: what appears here is noticed in the
    background - a commit, most of all - and background news must never seize
    the window. A modal box stole focus mid-keystroke and had to be answered
    before anything else could happen, which is exactly the wrong shape for
    "by the way, want me to push that?". This waits instead, and the offer
    stays in the Sync menu even after it is dismissed.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("notice")
        # A QWidget subclass paints no stylesheet background or border without
        # this - the strip would be an invisible row of loose buttons.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setVisible(False)
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 6, 6)
        row.setSpacing(8)
        self._label = QLabel("")
        self._label.setWordWrap(True)
        self._label.setObjectName("noticetext")
        # The buttons answer the offer; clicking the sentence asks what the
        # offer actually is, which for anything involving a file list is the
        # question that gets asked first.
        self._label.mousePressEvent = (  # type: ignore[method-assign]
            lambda _event: self._click()
        )
        row.addWidget(self._label, 1)
        self._remember = QCheckBox("")
        self._remember.setVisible(False)
        row.addWidget(self._remember)
        #: Action buttons, rebuilt per notice.
        self._buttons: list[QPushButton] = []
        self._row = row
        self._on_dismiss = None
        self._on_click = None
        close = QToolButton()
        close.setObjectName("tabclose")
        close.setText("✕")
        close.setToolTip("Dismiss")
        close.setAutoRaise(True)
        close.setFixedSize(18, 18)
        close.clicked.connect(self.dismiss)
        self._close = close
        row.addWidget(close)

    def show_notice(
        self,
        text: str,
        actions: list[tuple[str, object]],
        *,
        detail: str = "",
        checkbox: str = "",
        on_dismiss=None,
        on_click=None,
    ) -> None:
        """Say ``text`` and offer ``actions`` as (label, callback) pairs.

        A callback runs on the GUI thread when its button is pressed; the bar
        hides itself first, so a callback that opens something of its own is
        never drawn behind this strip. ``on_dismiss`` is called when the strip
        is closed instead - which is how a ticked checkbox is honoured by
        someone who answers by walking away. ``on_click`` runs when the text
        itself is clicked, for a notice that has more to say than fits.
        """
        self._on_dismiss = on_dismiss
        self._on_click = on_click
        self._clear_buttons()
        self._label.setText(text)
        self._label.setCursor(
            Qt.CursorShape.PointingHandCursor
            if on_click is not None
            else Qt.CursorShape.ArrowCursor
        )
        hint = "Click for the whole list." if on_click is not None else ""
        self._label.setToolTip(
            "\n\n".join(part for part in (detail, hint) if part)
        )
        self._remember.setVisible(bool(checkbox))
        self._remember.setText(checkbox)
        self._remember.setChecked(False)
        for index, (label, callback) in enumerate(actions):
            button = QPushButton(label)
            if index == 0:
                button.setObjectName("primary")
            button.clicked.connect(
                lambda _checked=False, run=callback: self._run(run)
            )
            # Before the checkbox and the close button, after the text.
            self._row.insertWidget(1 + index, button)
            self._buttons.append(button)
        self.setVisible(True)

    def remembered(self) -> bool:
        """Whether the notice's checkbox was ticked."""
        return self._remember.isChecked()

    def dismiss(self) -> None:
        self.setVisible(False)
        callback, self._on_dismiss = self._on_dismiss, None
        self._on_click = None
        self._clear_buttons()
        self._label.setText("")
        if callback is not None:
            callback()

    def hide_quietly(self) -> None:
        """Take the strip down without counting it as an answer.

        For when what the notice said stops being true rather than the user
        having closed it - the folder it named moved out from under it, say.
        Firing the dismissal callback there would record an answer nobody gave.
        """
        self._on_dismiss = None
        self._on_click = None
        self.setVisible(False)
        self._clear_buttons()
        self._label.setText("")

    def _click(self) -> None:
        if self._on_click is not None:
            self._on_click()

    def _run(self, callback) -> None:
        self.setVisible(False)
        self._on_dismiss = None  # answered; the dismissal path is not owed one
        self._on_click = None
        try:
            callback()
        finally:
            self._clear_buttons()

    def _clear_buttons(self) -> None:
        for button in self._buttons:
            self._row.removeWidget(button)
            button.deleteLater()
        self._buttons.clear()


class _PathBar(QWidget):
    """The current path as clickable crumbs, with the plain edit a click away.

    Each segment is a button that jumps straight back to that folder - being
    three levels deep and wanting the first one back is the single most common
    navigation there is. Clicking the empty space to the right of the crumbs
    turns the bar into the familiar line edit for typing or pasting a path;
    Enter navigates, Escape or clicking elsewhere puts the crumbs back.
    """

    navigate = pyqtSignal(str)
    #: The Browse button was pressed; the pane decides what browsing means.
    browse = pyqtSignal()

    #: More segments than this collapse into one "…" menu after the root, so
    #: a deep path cannot push the folder you are in out of view.
    _MAX_CRUMBS = 7

    def __init__(self, *, posix: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._posix = posix
        self._path = ""

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._edit = QLineEdit()
        self._edit.setPlaceholderText("Path")
        self._edit.returnPressed.connect(self._commit_edit)
        self._edit.installEventFilter(self)

        self._crumbs = QWidget()
        self._crumbs.setObjectName("pathbar")
        self._crumbs.setToolTip(
            "Click a folder to go back to it; click the empty space to type a path"
        )
        self._crumbs.setFixedHeight(self._edit.sizeHint().height())
        self._crumbs.mousePressEvent = (  # type: ignore[method-assign]
            lambda _event: self._start_edit()
        )
        self._row = QHBoxLayout(self._crumbs)
        self._row.setContentsMargins(4, 0, 4, 0)
        self._row.setSpacing(0)

        # Typing a path means knowing it; a picker is for the far commoner
        # case of knowing the folder when you see it. Local opens Windows's own
        # dialog, remote a tree of the server - see FileManagerTab.
        self._browse = _icon_button(
            "browse",
            "Browse the server for a folder…"
            if posix
            else "Browse for a local folder…",
        )
        self._browse.clicked.connect(self.browse.emit)

        layout.addWidget(self._crumbs)
        layout.addWidget(self._edit)
        layout.addWidget(self._browse)
        self._show_crumbs()

    def mark_side(self, *, remote: bool, live: bool = False) -> None:
        """Tint the crumb strip by which side of the transfer this is.

        The strip carrying ``#pathbar`` is the one inside the bar, not the bar
        itself, so the property has to go on that or the rule matches nothing.
        """
        strip = self._crumbs
        strip.setProperty("side", "remote" if remote else "local")
        strip.setProperty("live", "true" if live else "false")
        strip.style().unpolish(strip)
        strip.style().polish(strip)

    # ----- state ------------------------------------------------------------
    def set_path(self, path: str) -> None:
        self._path = path
        # A listing arriving while the edit is open means the answer came back;
        # showing it as crumbs is the confirmation.
        self._show_crumbs()

    def _show_crumbs(self) -> None:
        if not self._path:
            # Nowhere to crumb to yet: typing is the only way in.
            self._crumbs.setVisible(False)
            self._edit.setVisible(True)
            return
        self._edit.setVisible(False)
        self._rebuild()
        self._crumbs.setVisible(True)

    # ----- edit mode ----------------------------------------------------------
    def _start_edit(self) -> None:
        if not self.isEnabled():
            return
        self._crumbs.setVisible(False)
        self._edit.setText(self._path)
        self._edit.setVisible(True)
        self._edit.setFocus()
        self._edit.selectAll()

    def _commit_edit(self) -> None:
        text = self._edit.text().strip()
        self._show_crumbs()
        if text:
            self.navigate.emit(text)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt naming
        if obj is self._edit and self._path:
            if (
                event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Escape
            ):
                self._show_crumbs()
                return True
            if event.type() == QEvent.Type.FocusOut:
                self._show_crumbs()
        return super().eventFilter(obj, event)

    # ----- building the crumbs ------------------------------------------------
    def _rebuild(self) -> None:
        while self._row.count():
            item = self._row.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        segments = self._segments()
        hidden: list[tuple[str, str]] = []
        if len(segments) > self._MAX_CRUMBS:
            keep_tail = self._MAX_CRUMBS - 2
            hidden = segments[1:-keep_tail]
            segments = [segments[0]] + segments[-keep_tail:]
        for position, (label, target) in enumerate(segments):
            if position == 1 and hidden:
                self._row.addWidget(self._separator())
                self._row.addWidget(self._overflow_button(hidden))
            if position:
                self._row.addWidget(self._separator())
            crumb = self._crumb_button(label, target)
            if position == len(segments) - 1:
                crumb.setObjectName("crumbnow")  # the folder you are in
            self._row.addWidget(crumb)
        self._row.addStretch(1)

    def _crumb_button(self, label: str, target: str) -> QToolButton:
        button = QToolButton()
        shown = button.fontMetrics().elidedText(
            label, Qt.TextElideMode.ElideMiddle, 200
        )
        button.setText(shown)
        button.setToolTip(target)
        button.setAutoRaise(True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda _checked=False, t=target: self.navigate.emit(t))
        return button

    def _overflow_button(self, hidden: list[tuple[str, str]]) -> QToolButton:
        button = QToolButton()
        button.setText("…")
        button.setToolTip("Folders in between")
        button.setAutoRaise(True)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(button)
        for label, target in hidden:
            menu.addAction(label, lambda t=target: self.navigate.emit(t))
        button.setMenu(menu)
        return button

    @staticmethod
    def _separator() -> QLabel:
        return QLabel("›")

    def _segments(self) -> list[tuple[str, str]]:
        """(label, full path) per crumb, root first."""
        path = self._path
        if not path:
            return []
        if self._posix:
            clean = path.rstrip("/") or "/"
            crumbs = [("/", "/")]
            current = ""
            for part in clean.lstrip("/").split("/"):
                if not part:
                    continue
                current = f"{current}/{part}"
                crumbs.append((part, current))
            return crumbs
        # A UNC share's \\server\share is the root, not two folders.
        drive, tail = os.path.splitdrive(path)
        root = drive + os.sep if drive else os.sep
        crumbs = [(drive or os.sep, root)]
        current = root
        for part in tail.strip("\\/").split(os.sep):
            if not part:
                continue
            current = os.path.join(current, part)
            crumbs.append((part, current))
        return crumbs


class _FilePane(QWidget):
    """A path bar plus a listing table, used for both the local and remote side."""

    #: The user asked to show a different directory.
    navigate = pyqtSignal(str)
    #: The path bar's Browse button was pressed.
    browse = pyqtSignal()
    #: A file row was double-clicked (name only; the owner knows the side).
    open_file = pyqtSignal(str)
    #: Delete was pressed while this pane's table had focus.
    delete_requested = pyqtSignal()
    #: The table gained focus (so it is the pane commands act on).
    focused = pyqtSignal()
    #: A right-click, with the global position for the menu.
    menu_requested = pyqtSignal(object)
    #: Local paths dropped on this pane from outside the app:
    #: {"paths": [...], "target": directory}.
    paths_dropped = pyqtSignal(object)
    #: Rows dragged in from the other pane:
    #: {"remote": bool, "base": str, "items": [[name, is_dir]], "target": str}.
    transfer_dropped = pyqtSignal(object)
    #: The listing was re-sorted by hand: (column, descending). Sorting by
    #: Modified is worth a folder-statistics pass the listing did not pay for
    #: on its own, so the owner hears about it.
    sort_changed = pyqtSignal(int, bool)
    #: Rows were selected or deselected. The transfer buttons say how many
    #: items they are about to move and where to, so they need to hear this.
    selection_changed = pyqtSignal()
    #: The permissions column was shown or hidden from the header's menu.
    mode_column_toggled = pyqtSignal(bool)

    def __init__(self, title: str, parent: QWidget | None = None, *, posix: bool = False) -> None:
        super().__init__(parent)
        self._path = ""
        self._entries: list[RemoteEntry] = []
        self._posix = posix
        self._history = NavHistory()
        self._replaying = False
        self._dark = False
        # Newest first by default: on a live site, "what changed?" is the
        # question a listing answers far more often than "what is here?".
        self._sort_column = _MODIFIED
        self._sort_desc = True
        self._filter = ""
        self._diff_colours = theme.diff_colours(False)
        #: name -> tooltip for folders that keep themselves on the server.
        self._sync_marks: dict[str, str] = {}
        #: Row a drop would land in, tinted while a drag hovers over it.
        self._hover_row = -1
        self._hover_colour = _hover_colour(False)
        #: Held drag near an edge scrolls the listing: -1 up, +1 down, 0 still.
        self._scroll_step = 0
        self._drag_point = None
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(_DRAG_SCROLL_MS)
        self._scroll_timer.timeout.connect(self._auto_scroll)
        # Replaced by bind_paths(); the defaults keep the pane inert until then.
        self._child_path = lambda name: name
        self._parent_path = lambda: self._path

        #: Whether this is the pane commands act on; see set_active.
        self._active = False
        #: Folders whose size has been measured. A directory's own size from
        #: a listing is the size of its index on disk - 4.0 KB on most
        #: servers, whatever is inside - so it is only shown once measured.
        self._measured: set[str] = set()

        # One card per pane: header row, listing, footer. See pane_stylesheet.
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._card = QFrame()
        self._card.setObjectName("panecard")
        outer.addWidget(self._card)
        layout = QVBoxLayout(self._card)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)

        head = QWidget()
        head.setObjectName("panehead")
        head_row = QHBoxLayout(head)
        head_row.setContentsMargins(6, 5, 8, 5)
        head_row.setSpacing(2)
        # The pane's name is also a way into it: clicking it makes this the
        # pane the commands act on, as clicking the listing does.
        self._dot = QLabel()
        self._dot.setObjectName("panedot")
        self._title = QToolButton()
        self._title.setObjectName("panetitle")
        self._title.setText(title)
        self._title.setAutoRaise(True)
        self._title.clicked.connect(lambda: self._table.setFocus())

        self._count = QLabel("")
        self._count.setObjectName("count")
        self._note_icon = QLabel()
        self._note = QLabel("")
        self._note_icon.setVisible(False)
        self._note.setVisible(False)
        self._selinfo = QLabel("")
        self._selinfo.setObjectName("selinfo")
        # Shown only while something is picked: the way back out of a
        # selection, for listings too long to have an empty spot to click.
        self._clear_btn = QToolButton()
        self._clear_btn.setText("Clear")
        self._clear_btn.setToolTip("Unselect everything in this pane (Esc)")
        self._clear_btn.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self._clear_btn.setIconSize(QSize(12, 12))
        self._clear_btn.clicked.connect(self.clear_selection)
        self._clear_btn.setVisible(False)
        self._back = _icon_button("back", "Back (Alt+Left)")
        self._back.clicked.connect(self.go_back)
        self._forward = _icon_button("forward", "Forward (Alt+Right)")
        self._forward.clicked.connect(self.go_forward)
        self._recent = _icon_button("down", "Recently visited")
        self._recent.clicked.connect(self._show_recent)
        self._up = _icon_button("up", "Parent directory (Alt+Up)")
        self._up.clicked.connect(self._go_up)
        self._refresh_btn = _icon_button("refresh", "Refresh (F5)")
        self._refresh_btn.clicked.connect(self.refresh)
        self._filter_edit = QLineEdit()
        self._filter_edit.setPlaceholderText("Filter")
        self._filter_edit.setToolTip(
            "Show only names containing this (Ctrl+F; Esc clears)"
        )
        self._filter_edit.setClearButtonEnabled(True)
        self._filter_edit.setFixedWidth(150)
        self._filter_icon = self._filter_edit.addAction(
            theme.line_icon("search", True, size=14),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        self._filter_edit.textChanged.connect(self._on_filter)
        self._filter_edit.installEventFilter(self)
        self._nav_buttons = {
            "back": self._back,
            "forward": self._forward,
            "down": self._recent,
            "up": self._up,
            "refresh": self._refresh_btn,
        }

        self._path_bar = _PathBar(posix=posix)
        self._path_bar.navigate.connect(self.navigate.emit)
        self._path_bar.browse.connect(self.browse.emit)

        # Name, then the way around (back, forward, recent, up), then where
        # you are, then the filter and refresh: one row instead of three.
        head_row.addWidget(self._dot)
        head_row.addWidget(self._title)
        head_row.addSpacing(4)
        for button in (self._back, self._forward, self._recent, self._up):
            head_row.addWidget(button)
        head_row.addSpacing(4)
        head_row.addWidget(self._path_bar, 1)
        head_row.addSpacing(6)
        head_row.addWidget(self._filter_edit)
        head_row.addWidget(self._refresh_btn)
        layout.addWidget(head)

        self._table = _FileTable(0, len(_COLUMNS))
        self._table.focused.connect(self.focused.emit)
        self._table.delete_pressed.connect(self.delete_requested.emit)
        self._table.back_requested.connect(self._on_mouse_back)
        self._table.forward_requested.connect(self.go_forward)
        self._table.setHorizontalHeaderLabels(list(_COLUMNS))
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self._table.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setShowGrid(False)
        # Qt's own sorting cannot be used: it sorts the text ("1.2 MB"), and
        # the ".." row must stay on top. _sorted() does it properly instead.
        self._table.setSortingEnabled(False)
        self._table.setAlternatingRowColors(False)
        # 25px rows were the cramped half of the old listing. 30 leaves room
        # to aim and to read, and still shows a screenful.
        self._table.verticalHeader().setDefaultSectionSize(30)
        self._table.setIconSize(QSize(16, 16))
        self._table.setFrameShape(QFrame.Shape.NoFrame)
        header = self._table.horizontalHeader()
        header.setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        # Numbers line up on the right, so their headings do too.
        for column in (_SIZE, _MODIFIED):
            heading = self._table.horizontalHeaderItem(column)
            if heading is not None:
                heading.setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
        header.setHighlightSections(False)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setSortIndicator(_MODIFIED, Qt.SortOrder.DescendingOrder)
        header.sectionClicked.connect(self._on_sort)
        # The name takes whatever is left; the rest hold fixed, draggable
        # widths sized for their content ("999.9 MB", "Yesterday 23:39").
        # Nothing re-fits them later, so a width the user drags out stays.
        header.setSectionResizeMode(_NAME, QHeaderView.ResizeMode.Stretch)
        for column, width in (
            (_SIZE, 90), (_MODIFIED, 132), (_MODE, 60), (_SYNC, 46)
        ):
            header.resizeSection(column, width)
        # Two columns that are empty nearly all the time do not get space all
        # the time. Sync appears with a comparison's verdicts (set_diff);
        # permissions are a right-click on the header away, and remembered.
        self._table.setColumnHidden(_MODE, True)
        self._table.setColumnHidden(_SYNC, True)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._on_header_menu)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._on_menu)
        self._table.cellDoubleClicked.connect(self._on_double_click)
        self._table.setAcceptDrops(True)
        self._table.setDragEnabled(True)
        self._table.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self._table.setDefaultDropAction(Qt.DropAction.CopyAction)
        self._table.drag_payload = self._drag_payload
        self._table.dragEnterEvent = self._on_drag  # type: ignore[method-assign]
        self._table.dragMoveEvent = self._on_drag  # type: ignore[method-assign]
        self._table.dragLeaveEvent = self._on_drag_leave  # type: ignore[method-assign]
        self._table.dropEvent = self._on_drop  # type: ignore[method-assign]
        self._table.itemSelectionChanged.connect(self._update_count)
        layout.addWidget(self._table, 1)

        # What is here on the left, what is picked on the right.
        foot = QWidget()
        foot.setObjectName("panefoot")
        foot.setFixedHeight(30)
        foot_row = QHBoxLayout(foot)
        foot_row.setContentsMargins(12, 0, 6, 0)
        foot_row.setSpacing(10)
        note = QHBoxLayout()
        note.setSpacing(5)
        note.addWidget(self._note_icon)
        note.addWidget(self._note)
        foot_row.addWidget(self._count)
        foot_row.addLayout(note)
        foot_row.addStretch(1)
        foot_row.addWidget(self._selinfo)
        foot_row.addWidget(self._clear_btn)
        layout.addWidget(foot)

        self._sync_buttons()

    # ----- content --------------------------------------------------------
    def set_listing(self, path: str, entries: list[RemoteEntry], *, at_root: bool) -> None:
        if path != self._path:
            if self._filter:
                # The filter belongs to the directory it was typed in.
                self._filter_edit.blockSignals(True)
                self._filter_edit.clear()
                self._filter_edit.blockSignals(False)
                self._filter = ""
            # Going somewhere else: what was picked in the old directory
            # means nothing here, so the selection does not travel. Only
            # a re-listing of the *same* directory keeps it (see _render).
            self._table.clearSelection()
        # A fresh listing carries raw directory sizes again; measurements
        # arrive afterwards through update_entries.
        self._measured = set()
        self._path = path
        self._entries = list(entries)
        self._path_bar.set_path(path)
        if not self._replaying:
            self._history.visit(path)
        self._sync_buttons()
        self._render()

    def _on_filter(self, text: str) -> None:
        self._filter = text.strip().lower()
        self._render()

    def focus_filter(self) -> None:
        self._filter_edit.setFocus()
        self._filter_edit.selectAll()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt naming
        if (
            obj is self._filter_edit
            and event.type() == QEvent.Type.KeyPress
            and event.key() == Qt.Key.Key_Escape
        ):
            self._filter_edit.clear()
            self._table.setFocus()
            return True
        return super().eventFilter(obj, event)

    def _on_header_menu(self, position) -> None:
        """Right-click on the column headings: the columns that hide."""
        menu = QMenu(self)
        action = menu.addAction("Show permissions")
        action.setCheckable(True)
        action.setChecked(not self._table.isColumnHidden(_MODE))
        chosen = menu.exec(self._table.horizontalHeader().mapToGlobal(position))
        if chosen is action:
            self.mode_column_toggled.emit(action.isChecked())

    def set_mode_column(self, visible: bool) -> None:
        self._table.setColumnHidden(_MODE, not visible)

    def _on_sort(self, column: int) -> None:
        if column == _SYNC:
            return  # the comparison marks have no order worth sorting by
        if column == self._sort_column:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_column, self._sort_desc = column, False
        order = (
            Qt.SortOrder.DescendingOrder
            if self._sort_desc
            else Qt.SortOrder.AscendingOrder
        )
        self._table.horizontalHeader().setSortIndicator(column, order)
        self._render()
        self.sort_changed.emit(self._sort_column, self._sort_desc)

    @property
    def sort_column(self) -> int:
        return self._sort_column

    def _sorted(self) -> list[RemoteEntry]:
        """The listing in display order: folders first, then the chosen column.

        Folders keep the top of the list whichever column is sorted - that is
        what a file manager does - so the date they are ordered by has to be a
        date worth ordering by. A directory's own mtime is not: it moves only
        when something is created or deleted directly inside it, so a file
        edited three levels down leaves every parent looking untouched. The
        listing therefore sorts on the *newest thing below* a folder, which is
        what ``treestat`` fills in a moment after the rows appear (see
        ``FileManagerTab._request_local_stats``).

        Until it does - and on a connection where it cannot be worked out at
        all - a folder has no date, and an unknown date sorts to the bottom of
        the folder block in both directions rather than pretending to be 1970.
        """
        column = self._sort_column
        descending = self._sort_desc

        def key(entry: RemoteEntry):
            if column == _SIZE:
                return (entry.size, entry.name.lower())
            if column == _MODIFIED:
                return (entry.modified or 0.0, entry.name.lower())
            if column == _MODE:
                return (
                    entry.mode if entry.mode is not None else -1,
                    entry.name.lower(),
                )
            return entry.name.lower()

        def unknown(entry: RemoteEntry) -> bool:
            if column == _MODIFIED:
                return entry.modified is None
            if column == _MODE:
                return entry.mode is None
            return False

        ordered = sorted(self._entries, key=key, reverse=descending)
        # Two stable passes: what has no value goes last, then folders go
        # first. Both keep the ordering the sort above worked out.
        ordered.sort(key=unknown)
        ordered.sort(key=lambda e: not e.is_dir)
        if self._filter:
            ordered = [e for e in ordered if self._filter in e.name.lower()]
        return ordered

    def _render(self) -> None:
        # Rebuilding the rows drops whatever was picked, and a re-render is
        # nearly always a refresh of the directory already on show: a sort
        # click, a filter, folder statistics landing - and, the one that
        # actually hurt, a background sync's queue draining. A commit-driven
        # sync submits one batch per sub-directory, so the pool falls idle
        # between them and both panes were being re-listed over and over
        # while the user was trying to use them. Losing the selection there
        # disarms every manual transfer at once: the buttons go dim, and a
        # drag begun a moment later finds nothing to carry, so it never
        # starts and nothing whatsoever appears to happen. Navigation clears
        # the selection itself before getting here, so what survives is only
        # ever a name in the directory it was picked in.
        chosen = {name for name, _ in self.selection()}
        table = self._table
        table.setRowCount(0)
        self._hover_row = -1
        if not self._at_root():
            self._append_row(_PARENT, "", "", "", is_parent=True)
        shown = self._sorted()
        for entry in shown:
            self._append_row(
                _display_name(entry),
                "" if entry.is_dir and entry.name not in self._measured
                else _human_size(entry.size),
                _short_time(entry.modified),
                perm.to_octal(entry.mode) if entry.mode is not None else "",
                modified_full=_human_time(entry.modified),
                is_dir=entry.is_dir,
                name=entry.name,
                is_link=entry.is_link,
                sync_hint=self._sync_marks.get(entry.name, ""),
            )
        # Column widths are deliberately left alone here: re-fitting them on
        # every render (each sort click renders) collapsed whatever the user
        # had dragged the columns to.
        self._update_count(shown)
        if chosen:
            self._reselect(chosen)

    def _update_count(self, shown: list[RemoteEntry] | None = None) -> None:
        """The little truth next to the title: what is here, or what is picked."""
        selected = self.selected_entries()
        self._clear_btn.setVisible(bool(selected))
        self.selection_changed.emit()
        if selected:
            text = f"{len(selected)} selected"
            # A total that quietly leaves out unmeasured folders would be a
            # wrong number, so it is shown only when every part is known.
            if all(not e.is_dir or e.name in self._measured for e in selected):
                text += f"  ·  {_human_size(sum(e.size for e in selected))}"
            self._selinfo.setText(text)
        else:
            self._selinfo.setText("")
        if shown is None:
            return  # only the selection changed; what is listed did not
        folders = sum(1 for entry in shown if entry.is_dir)
        files = len(shown) - folders
        text = f"{_plural(folders, 'folder')}  ·  {_plural(files, 'file')}"
        if self._filter and len(shown) != len(self._entries):
            text += f"  (filtered from {len(self._entries)})"
        self._count.setText(text if shown or self._entries else "")

    def _at_root(self) -> bool:
        if not self._path:
            return True
        if self._posix:
            return self._path in ("/", "")
        return os.path.dirname(self._path.rstrip("\\/")) in ("", self._path)

    def _append_row(  # noqa: PLR0913 - one row, one argument each
        self,
        label: str,
        size: str,
        modified: str,
        mode: str,
        *,
        is_dir: bool = False,
        is_parent: bool = False,
        name: str = "",
        is_link: bool = False,
        sync_hint: str = "",
        modified_full: str = "",
    ) -> None:
        row = self._table.rowCount()
        self._table.insertRow(row)
        first = QTableWidgetItem(f"{_SYNC_MARK} {label}" if sync_hint else label)
        first.setIcon(
            theme.entry_icon(
                _icon_kind(name or label, is_dir or is_parent), self._dark
            )
        )
        first.setData(
            Qt.ItemDataRole.UserRole,
            (name or label, is_dir or is_parent, is_parent),
        )
        if is_parent:
            first.setToolTip("Go up one directory")
        elif sync_hint:
            first.setToolTip(sync_hint)
        if is_link:
            font = first.font()
            font.setItalic(True)
            first.setFont(font)
        self._table.setItem(row, _NAME, first)
        size_item = QTableWidgetItem(size)
        size_item.setTextAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self._table.setItem(row, _SIZE, size_item)
        modified_item = QTableWidgetItem(modified)
        modified_item.setTextAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        if modified_full:
            modified_item.setToolTip(modified_full)
        self._table.setItem(row, _MODIFIED, modified_item)
        self._table.setItem(row, _MODE, QTableWidgetItem(mode))
        self._table.setItem(row, _SYNC, QTableWidgetItem(""))

    def update_entries(
        self, entries: list[RemoteEntry], *, measured=()
    ) -> None:
        """Replace the rows in place (used when folder statistics arrive).

        ``measured`` names the folders whose size in ``entries`` is now a real
        total, so the listing can show it.

        Whatever was selected stays selected: statistics landing a second later
        must not throw away the selection the user just made. _render keeps it
        for every caller now, so there is nothing extra to do here.
        """
        self._entries = list(entries)
        self._measured.update(measured)
        self._render()

    def _reselect(self, names: set[str]) -> None:
        """Pick these rows by name - all of them, in one go.

        selectRow() cannot be used in a loop here. Under ExtendedSelection it
        issues a ClearAndSelect, so each call threw away the last one and a
        multi-row selection came back as whichever row happened to match
        last: pick four files, let anything refresh the pane, and three of
        them were quietly gone. Handing the selection model one range per row
        keeps every one.
        """
        model = self._table.model()
        last_column = max(0, model.columnCount() - 1)
        wanted = QItemSelection()
        for row in range(self._table.rowCount()):
            item = self._table.item(row, _NAME)
            if item is None:
                continue
            name, _is_dir, is_parent = item.data(Qt.ItemDataRole.UserRole)
            if not is_parent and name in names:
                wanted.select(model.index(row, 0), model.index(row, last_column))
        self._table.selectionModel().select(
            wanted,
            QItemSelectionModel.SelectionFlag.ClearAndSelect
            | QItemSelectionModel.SelectionFlag.Rows,
        )

    @property
    def entries(self) -> list[RemoteEntry]:
        return list(self._entries)

    def set_diff(self, report, base_rel_of) -> None:
        """Mark each row with how it compares to the other side."""
        # The column exists for these marks, so it shows only with them.
        self._table.setColumnHidden(_SYNC, report is None)
        for row in range(self._table.rowCount()):
            item = self._table.item(row, _NAME)
            sync = self._table.item(row, _SYNC)
            if item is None or sync is None:
                continue
            name, is_dir, is_parent = item.data(Qt.ItemDataRole.UserRole)
            if is_parent:
                continue
            status = None
            if report is not None:
                rel = base_rel_of(name)
                if rel is not None:
                    status = report.status_of_name(
                        os.path.dirname(rel).replace("\\", "/"),
                        os.path.basename(rel),
                        is_dir=is_dir,
                    )
            sync.setText(_DIFF_MARK.get(status, ""))
            colour = self._diff_colours.get(status.value) if status is not None else ""
            if colour:
                sync.setForeground(QColor(colour))

    def set_diff_colours(self, colours: dict[str, str]) -> None:
        """Follow the application theme when marking comparison verdicts."""
        self._diff_colours = colours

    def set_sync_marks(self, marks: dict[str, str]) -> None:
        """Mark folders kept on the server: entry name -> what to say about it."""
        if marks == self._sync_marks:
            return
        self._sync_marks = dict(marks)
        self._render()

    def mark_side(self, *, remote: bool, live: bool = False) -> None:
        """Colour this pane's path bar by what it is: yours, or the server's."""
        self._path_bar.mark_side(remote=remote, live=live)

    def set_active(self, active: bool) -> None:
        """Mark this as the pane commands act on, or not.

        The card's edge, the dot by its name and its selected rows take the
        action colour, so which side the transfer button will act on is
        visible without reading the button.
        """
        if active == self._active:
            return
        self._active = active
        value = "true" if active else "false"
        for widget in (self._card, self._table, self._dot, self._title):
            widget.setProperty("active", value)
            # A property only restyles once the widget is polished again.
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        self._table.viewport().update()

    def set_note(self, text: str) -> None:
        """A short fact about this folder for the footer, e.g. how it syncs."""
        self._note.setText(text)
        self._note.setVisible(bool(text))
        self._note_icon.setVisible(bool(text))

    def set_theme(self, dark: bool) -> None:
        """Repaint the navigation and listing glyphs for the current theme."""
        for kind, button in self._nav_buttons.items():
            button.setIcon(theme.nav_icon(kind, dark))
        self._filter_icon.setIcon(theme.line_icon("search", dark, size=14))
        self._clear_btn.setIcon(theme.line_icon("close", dark, size=12))
        self._note_icon.setPixmap(
            theme.line_icon("sync", dark, size=13).pixmap(QSize(13, 13))
        )
        self._hover_colour = _hover_colour(dark)
        if dark != self._dark:
            self._dark = dark
            self._render()  # the row icons carry the old palette otherwise

    def clear_diff(self) -> None:
        self._table.setColumnHidden(_SYNC, True)
        for row in range(self._table.rowCount()):
            item = self._table.item(row, _SYNC)
            if item is not None:
                item.setText("")

    # ----- accessors ------------------------------------------------------
    @property
    def path(self) -> str:
        return self._path

    @property
    def history(self) -> NavHistory:
        return self._history

    def clear_selection(self) -> None:
        self._table.clearSelection()

    def selection(self) -> list[tuple[str, bool]]:
        """Selected (name, is_dir) pairs, excluding the ".." row."""
        chosen: list[tuple[str, bool]] = []
        for index in self._table.selectionModel().selectedRows():
            item = self._table.item(index.row(), _NAME)
            if item is None:
                continue
            name, is_dir, is_parent = item.data(Qt.ItemDataRole.UserRole)
            if not is_parent:
                chosen.append((name, is_dir))
        return chosen

    def selected_entries(self) -> list[RemoteEntry]:
        names = {name for name, _ in self.selection()}
        return [entry for entry in self._entries if entry.name in names]

    def entry(self, name: str) -> RemoteEntry | None:
        return next((item for item in self._entries if item.name == name), None)

    def set_busy(self, busy: bool) -> None:
        self._table.setEnabled(not busy)
        self._path_bar.setEnabled(not busy)

    def set_title(self, text: str) -> None:
        self._title.setText(text)

    # ----- navigation -----------------------------------------------------
    def refresh(self) -> None:
        self.navigate.emit(self._path)

    def go_back(self) -> None:
        target = self._history.back()
        if target:
            self._replay(target)

    def go_forward(self) -> None:
        target = self._history.forward()
        if target:
            self._replay(target)

    def _on_mouse_back(self) -> None:
        """The mouse's Back button: back through history, or up when empty."""
        if self._history.can_go_back():
            self.go_back()
        else:
            self._go_up()

    def _replay(self, target: str) -> None:
        """Navigate without disturbing the history stack."""
        self._replaying = True
        try:
            self.navigate.emit(target)
        finally:
            self._replaying = False
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self._back.setEnabled(self._history.can_go_back())
        self._forward.setEnabled(self._history.can_go_forward())
        self._recent.setEnabled(bool(self._history.entries))

    def _show_recent(self) -> None:
        menu = QMenu(self)
        entries = self._history.entries
        for index in range(len(entries) - 1, -1, -1):
            action = menu.addAction(entries[index])
            action.setData(index)
            if index == self._history.index:
                action.setCheckable(True)
                action.setChecked(True)
        chosen = menu.exec(self._recent.mapToGlobal(self._recent.rect().bottomLeft()))
        if chosen is None:
            return
        target = self._history.go(int(chosen.data()))
        if target:
            self._replay(target)

    def _on_double_click(self, row: int, _column: int) -> None:
        item = self._table.item(row, _NAME)
        if item is None:
            return
        name, is_dir, is_parent = item.data(Qt.ItemDataRole.UserRole)
        if is_parent:
            self._go_up()
        elif is_dir:
            self.navigate.emit(self._child_path(name))
        else:
            self.open_file.emit(name)

    def _go_up(self) -> None:
        self.navigate.emit(self._parent_path())

    def _on_menu(self, position) -> None:
        self.focused.emit()
        self.menu_requested.emit(self._table.viewport().mapToGlobal(position))

    # ----- drag and drop --------------------------------------------------
    # Dragging between the panes is how this layout is meant to be used: rows
    # carry their own MIME type so a drop knows which side they came from, and
    # dropping on a folder row lands inside that folder rather than in whichever
    # directory happens to be open. Local rows also carry file URLs, so they can
    # be dragged out to Explorer or an editor; remote rows have no real files to
    # offer, so they cannot leave the app.
    def _drag_payload(self) -> QMimeData | None:
        """What a drag out of this pane carries."""
        selection = self.selection()
        if not selection:
            return None
        data = QMimeData()
        payload = {
            "pane": id(self),
            "remote": self._posix,
            "base": self._path,
            "items": [[name, is_dir] for name, is_dir in selection],
        }
        data.setData(_ROWS_MIME, json.dumps(payload).encode("utf-8"))
        if not self._posix:
            data.setUrls(
                [QUrl.fromLocalFile(self._child_path(name)) for name, _ in selection]
            )
        return data

    def _on_drag(self, event) -> None:
        mime = event.mimeData()
        point = event.position().toPoint()
        if mime.hasFormat(_ROWS_MIME):
            payload = _decode_rows(mime)
            if payload is None or payload.get("pane") == id(self):
                self._end_drag()
                event.ignore()
                return
            self._track_drag(point)
            event.acceptProposedAction()
            return
        if mime.hasUrls():
            self._track_drag(point)
            event.acceptProposedAction()
            return
        event.ignore()

    def _on_drag_leave(self, _event) -> None:
        self._end_drag()

    # A long listing cannot be dropped into without this: the folder you want
    # is below the fold, and a drag in progress cannot turn the wheel. Holding
    # near an edge scrolls, the way a file manager is expected to.
    def _track_drag(self, point) -> None:
        self._drag_point = point
        self._hover_at(point)
        height = self._table.viewport().height()
        if point.y() < _DRAG_EDGE:
            self._scroll_step = -1
        elif point.y() > height - _DRAG_EDGE:
            self._scroll_step = 1
        else:
            self._scroll_step = 0
        if self._scroll_step and not self._scroll_timer.isActive():
            self._scroll_timer.start()
        elif not self._scroll_step and self._scroll_timer.isActive():
            self._scroll_timer.stop()

    def _auto_scroll(self) -> None:
        """One step of the edge scroll, and re-aim at whatever is now there."""
        if not self._scroll_step:
            self._scroll_timer.stop()
            return
        bar = self._table.verticalScrollBar()
        before = bar.value()
        # A sixth of a screen per tick: a full page in about a third of a
        # second, and the same speed whether the bar counts pixels or rows.
        stride = max(1, bar.pageStep() // 6, bar.singleStep())
        bar.setValue(before + self._scroll_step * stride)
        if bar.value() == before:
            self._scroll_timer.stop()   # already at the end
            return
        if self._drag_point is not None:
            # The pointer has not moved but the rows under it have.
            self._hover_at(self._drag_point)

    def _end_drag(self) -> None:
        self._scroll_timer.stop()
        self._scroll_step = 0
        self._drag_point = None
        self._set_hover(-1)

    def _on_drop(self, event) -> None:
        mime = event.mimeData()
        target = self._drop_target(event.position().toPoint())
        self._end_drag()
        payload = _decode_rows(mime)
        if payload is not None:
            if payload.get("pane") == id(self):
                event.ignore()
                return
            event.acceptProposedAction()
            self.transfer_dropped.emit({**payload, "target": target})
            return
        paths = [url.toLocalFile() for url in mime.urls() if url.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.paths_dropped.emit({"paths": paths, "target": target})

    def _drop_target(self, point) -> str:
        """Where a drop at this point belongs: a folder row, or this directory."""
        cell = self._table.itemAt(point)
        if cell is None:
            return self._path
        item = self._table.item(cell.row(), _NAME)
        if item is None:
            return self._path
        name, is_dir, is_parent = item.data(Qt.ItemDataRole.UserRole)
        if is_parent:
            return self._parent_path()
        return self._child_path(name) if is_dir else self._path

    def _hover_at(self, point) -> None:
        cell = self._table.itemAt(point)
        item = self._table.item(cell.row(), _NAME) if cell is not None else None
        if item is None or cell is None:
            self._set_hover(-1)
            return
        _name, is_dir, _is_parent = item.data(Qt.ItemDataRole.UserRole)
        self._set_hover(cell.row() if is_dir else -1)

    def _set_hover(self, row: int) -> None:
        """Tint the folder a drop would land in, so the target is never a guess."""
        if row == self._hover_row:
            return
        for index, brush in (
            (self._hover_row, QBrush()),
            (row, QBrush(self._hover_colour)),
        ):
            if index < 0 or index >= self._table.rowCount():
                continue
            for column in range(self._table.columnCount()):
                cell = self._table.item(index, column)
                if cell is not None:
                    cell.setBackground(brush)
        self._hover_row = row if 0 <= row < self._table.rowCount() else -1

    # Path arithmetic differs per side; the owner installs the right callables.
    def bind_paths(self, child, parent) -> None:
        self._child_path = child
        self._parent_path = parent


@dataclass
class _Deploy:
    """One commit on its way to a server folder - see FileManagerTab._begin_deploy.

    Lives from the moment a commit is noticed (or a push is asked for) until
    the server's lock is let go again, through: the gate (marker read, lock
    taken), the plan (git decides what to send), the upload batch, and the
    finish (removals, the new marker, the lock released).
    """

    rule_id: str
    repo: str
    #: The HEAD this copy saw before the commit: the diff base when the server
    #: has no marker yet, as it always was before markers existed.
    old: str
    new: str
    branch: str = ""
    #: "main at abc12345 (fix login)", for the log.
    detail: str = ""
    #: "Deploy anyway" was pressed: a commit the server's history is not part
    #: of goes up regardless.
    force: bool = False
    #: Break a stale lock on the way in.
    break_lock: bool = False
    #: "Deploy without checking": the server could not be checked, and the
    #: user chose to deploy as before markers - no gate, no lock, no marker.
    unchecked: bool = False
    token: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    remote: str = ""
    entry: object = None
    marker: deploymarker.DeployMarker | None = None
    lock_held: bool = False
    #: How the commit stands against the marker (gitwatch.SAME, FORWARD, ...).
    how: str = ""
    subject: str = ""
    uploads: int = 0
    #: Remote paths to delete once every upload has landed.
    removals: list = field(default_factory=list)
    #: False when removals were left alone: the server then falls short of
    #: the commit, and it is not marked as deployed.
    complete: bool = True
    #: What to log when the server answers: (text or None, colour kind).
    outcome: tuple = (None, "")
    #: False when what goes up may not be what the commit holds - uncommitted
    #: edits in the folder a full comparison uploads, or git unable to say. The
    #: deploy runs, but the server is not marked as being at the commit.
    markable: bool = True
    #: Why it is not marked, for the log.
    unmarked: str = ""
    #: The whole folder was compared with the server (no marker to diff from).
    compared: bool = False
    #: A compared deploy looks once more - HEAD still the commit, nothing
    #: edited meanwhile - just before it would mark, since the comparison and
    #: the upload can take minutes.
    rechecked: bool = False
    #: The lock holder somebody looked at when choosing to break it (the
    #: Deploy status window): only that lock is broken, not whatever is there
    #: by the time the click is acted on.
    break_expect: deploymarker.LockInfo | None = None
    #: A heartbeat found the lock taken from this deploy (see
    #: FileManagerTab._on_deploy_lock_refreshed).
    lock_lost: bool = False
    #: What a deploy to a server with no marker does about not knowing what it
    #: holds. "" trusts it: the server is taken to have everything up to
    #: ``old``, the HEAD this copy was at before the commit, and only the
    #: commit goes up. With no ``old`` (the Deploy status window) it reads the
    #: server's file sizes - a listing, no downloads - and works out which
    #: commit those are the files of. "compare" reads every file; "assume" is
    #: the trust above, asked for.
    first_mode: str = ""
    #: The server's file sizes are being read, to guess its commit.
    guessing: bool = False
    #: The commit those sizes were matched to (a full sha), once they were.
    guessed: str = ""
    #: The commit the server was taken to be at, on trust, because it has no
    #: marker and this copy knows what it was at before the commit.
    trusted: str = ""

    def again(self, **changes) -> "_Deploy":
        """The same commit, as a new deploy: a retry, or "Deploy anyway".

        Breaking a lock is never carried over: it was decided about the lock
        somebody saw then, and a "Try again" or a re-run after reconnecting
        would otherwise break whoever holds the lock by now. Pass
        ``break_lock`` (with the ``break_expect`` it is about) to break one.
        """
        base = replace(
            self, token=uuid.uuid4().hex[:12], entry=None, marker=None,
            lock_held=False, how="", uploads=0, removals=[], complete=True,
            outcome=(None, ""), markable=True, unmarked="", compared=False,
            rechecked=False, break_lock=False, break_expect=None, lock_lost=False,
            guessing=False, guessed="", trusted="",
        )
        return replace(base, **changes)


class FileManagerTab(QWidget):
    """One FTP/FTPS/SFTP session as a dual-pane transfer view."""

    status_message = pyqtSignal(str)
    title_changed = pyqtSignal(str)
    #: Asks the window to open a terminal for (profile, directory). The
    #: window resolves where the shell is - an FTP connection borrows SSH,
    #: see transfer/shellaccess.py - because it owns the vault the answer is
    #: remembered in.
    shell_requested = pyqtSignal(object, str)
    #: The same request, for the terminal program on this machine rather than
    #: the embedded one: (profile, directory).
    external_shell_requested = pyqtSignal(object, str)
    #: This connection's saved settings changed and want writing to disk.
    profile_changed = pyqtSignal(object)

    # Requests handed to the worker thread.
    _open_requested = pyqtSignal(object)
    _list_requested = pyqtSignal(str)
    _home_requested = pyqtSignal()
    _mkdir_requested = pyqtSignal(str)
    _mkfile_requested = pyqtSignal(str)
    #: The whole selection at once: [(remote path, is_dir), ...]. One
    #: signal rather than one per file, because the worker answers each of
    #: them with a full directory listing and thirty of those is the wait.
    _delete_requested = pyqtSignal(object)
    _rename_requested = pyqtSignal(str, str)
    _download_requested = pyqtSignal(object, str)
    #: A whole tree, grouped by destination folder, as one queue.
    _download_groups_requested = pyqtSignal(object)
    _upload_requested = pyqtSignal(object, str)
    #: A whole tree, grouped by sub-directory, as one queue: (payload,
    #: base directory, quiet). See TransferWorker.upload_groups.
    _upload_groups_requested = pyqtSignal(object, str, bool)
    #: MCP-bridge work that is not a transfer, carrying a request id so the
    #: answer can be matched to the caller blocked on it.
    _bridge_delete_requested = pyqtSignal(str, object)
    _bridge_mkdir_requested = pyqtSignal(str, str)
    _bridge_exec_requested = pyqtSignal(str, str, str, float)
    _close_requested = pyqtSignal()
    _chmod_requested = pyqtSignal(str, int, bool, str)
    _symlink_requested = pyqtSignal(str, str)
    _archive_requested = pyqtSignal(str, str, str, str)
    _extract_requested = pyqtSignal(str, str)
    _exec_requested = pyqtSignal(str, str)
    _undo_requested = pyqtSignal(str)
    _compare_requested = pyqtSignal(str, str, bool, object)
    _sync_scan_requested = pyqtSignal(str, str, bool, object, str, bool)
    _sync_delete_requested = pyqtSignal(object)
    _folder_stats_requested = pyqtSignal(str, object)
    #: Ask the worker to name the directories inside one remote folder.
    _folders_requested = pyqtSignal(str)
    _digest_requested = pyqtSignal(str)
    _grep_requested = pyqtSignal(str, str, bool, bool, str)
    _disk_usage_requested = pyqtSignal(str)
    _logs_requested = pyqtSignal(str)
    _pause_requested = pyqtSignal()
    _resume_requested = pyqtSignal()
    _cancel_item_requested = pyqtSignal(str)
    _prioritize_requested = pyqtSignal(str)
    _reorder_requested = pyqtSignal(object)
    _clear_finished_requested = pyqtSignal()
    _retry_failed_requested = pyqtSignal()
    _retry_item_requested = pyqtSignal(str)
    _workers_requested = pyqtSignal(int)
    _options_changed = pyqtSignal(object)
    _edit_requested = pyqtSignal(str, str)
    _upload_quiet_requested = pyqtSignal(object, str, bool)

    #: Marshals a synced folder's local changes onto the GUI thread.
    _sync_changes = pyqtSignal(str, object)
    #: Marshals a synced folder's git commits onto the GUI thread.
    _sync_commit = pyqtSignal(str, object)
    #: Commit deploys, to the worker: read the marker and take the lock
    #: (token, request), send the files (token, payload, remote folder), and
    #: finish on the server (token, request).
    _deploy_gate_requested = pyqtSignal(str, object)
    _deploy_upload_requested = pyqtSignal(str, object, str)
    _deploy_finish_requested = pyqtSignal(str, object)
    #: A running deploy vouching for its lock: (token, {"root", "session"}).
    _deploy_refresh_requested = pyqtSignal(str, object)
    #: What git says a deploy should send, worked out off the GUI thread:
    #: (token, {"how", "action", "base", "changes", "subject"}).
    _deploy_plan_ready = pyqtSignal(str, object)
    #: Which commit a server with no marker looks like it is at, worked out off
    #: the GUI thread: (token, {"guess", "changes", "subject"}).
    _deploy_guess_ready = pyqtSignal(str, object)
    #: The Deploy status window's reads: to the worker (token, {"root"}), and
    #: back from the thread that worked a folder's answer out (generation,
    #: deploystatus.RuleStatus).
    _deploy_status_requested = pyqtSignal(str, object)
    _deploy_status_computed = pyqtSignal(int, object)
    #: The last look at git before a compared deploy marks the server:
    #: (token, {"head", "dirty", and the finish it was asked to make}).
    _deploy_recheck_ready = pyqtSignal(str, object)
    #: Marshals commits seen in the (unsynced) repository the local pane is
    #: browsing onto the GUI thread.
    _pane_commit = pyqtSignal(object)
    #: The diff for such a commit: (repo root, CommitEvent, changes or None).
    _pane_commit_diff = pyqtSignal(str, object, object)
    #: Marshals background local folder statistics onto the GUI thread.
    _local_stats_ready = pyqtSignal(str, object)
    #: An old version of some files has been extracted from git and is
    #: ready to upload: (commit sha, rule id, repository root, Export).
    _commit_export_ready = pyqtSignal(str, str, str, object)

    def __init__(
        self,
        profile: ServerProfile,
        parent: QWidget | None = None,
        *,
        dark_mode: bool = False,
        settings: Settings | None = None,
        jump: object = None,
    ) -> None:
        super().__init__(parent)
        self._profile = profile
        self._settings = settings or Settings()
        self._connected = False
        self._closing = False
        self._remote_active = True
        self._queue_total = 0
        self._queue_done = 0
        self._capabilities: frozenset[Capability] = frozenset()
        self._history_store = HistoryStore()
        self._snippets = SnippetLibrary()
        self._stats_cache = FolderStatsCache()
        #: Set to end the measuring of local folders that is under way.
        self._stats_stop = threading.Event()
        #: Watches the repository the local pane is inside even when no sync
        #: rule exists, so a commit there can offer itself for pushing.
        self._repo_watcher: GitCommitWatcher | None = None
        #: Folders this connection keeps on the server, and their watchers.
        self._sync_store = SyncRuleStore()
        self._sync_watchers: dict[str, DirectoryWatcher] = {}
        self._git_watchers: dict[str, GitCommitWatcher] = {}
        #: Rules whose trigger fired while the connection was down.
        self._sync_pending: set[str] = set()
        #: Of those, the ones only saves were waiting on. Their catch-up on
        #: reconnect is background work like the saves themselves, so it is
        #: sent as "save" and does not open the queue unless it fails.
        self._sync_quiet: set[str] = set()
        #: The last commit noticed in the pane's repository and what it
        #: touched, so it can still be pushed after the notice is gone:
        #: {"repo", "detail", "short", "changes", "commit", "old", "branch"}.
        self._last_commit: dict | None = None
        #: The commit whose offer is still on the strip, kept so the offer can
        #: be worked out again for a new folder pair when either pane moves.
        self._pending_commit: dict | None = None
        #: Whether that offer is still waiting for an answer.
        self._commit_notice_open = False
        #: The folder pair the strip was last worked out for, so a refresh of
        #: a listing does not re-stat a whole commit for the same answer.
        self._commit_notice_pair: tuple[str, str] | None = None
        #: One-shot rules made by "Sync now" on a folder that is not armed.
        self._sync_transient: dict[str, SyncRule] = {}
        #: Scope the next new rule gets, until told otherwise.
        self._sync_recursive_default = True
        #: Rules with a scan in flight, and how often each has been re-queued.
        self._sync_running: set[str] = set()
        self._sync_retries: dict[str, int] = {}
        #: Per rule, the activity-log entry still waiting for its scan result.
        self._activity_events: dict[str, object] = {}
        #: Commit deploys in flight, by token (see _begin_deploy).
        self._deploys: dict[str, _Deploy] = {}
        #: Remote folder -> the token of the deploy running into it. One at a
        #: time per folder: the server's lock would refuse this app's second.
        self._deploy_roots: dict[str, str] = {}
        #: Remote folder -> the newest deploy waiting for that one to end.
        #: Only the newest: it deploys everything since the marker anyway.
        self._deploy_waiting: dict[str, _Deploy] = {}
        #: Rule -> the commit deploy that arrived while disconnected.
        self._deploy_offline: dict[str, _Deploy] = {}
        #: Rule -> the token of the deploy whose full comparison is in flight.
        #: The scan's result belongs to that deploy, not to a plain sync.
        self._deploy_scans: dict[str, str] = {}
        #: Rules whose deploy is waiting for a scan that was already running
        #: when it asked - one started before it held the lock, so not its to
        #: use. Once that scan ends, a fresh one runs for the deploy.
        self._deploy_rescan: set[str] = set()
        #: Rules whose server would not create the deploy lock (some FTP
        #: servers refuse dotfile names). They deploy without a marker, so
        #: "no record yet" is how they always look - not a reason to nag.
        self._ungated_rules: set[str] = set()
        #: While a deploy holds a lock, it stamps the lock now and then: a big
        #: comparison and upload outlast STALE_AFTER, and a lock that looks
        #: abandoned invites a colleague to break it mid-deploy.
        #: When a transfer or a scan last moved (time.monotonic), and when the
        #: heartbeat last looked: a deploy stuck on a question left open, or
        #: a connection that stalled, stops stamping its lock - so it can go
        #: stale and be broken, which is what stale is for.
        self._deploy_progress_at = 0.0
        self._deploy_beat_at = 0.0
        self._deploy_heartbeat = QTimer(self)
        self._deploy_heartbeat.setInterval(_LOCK_REFRESH_MS)
        self._deploy_heartbeat.timeout.connect(self._refresh_deploy_locks)
        self._deploy_heartbeat.start()
        #: The Deploy status window's refresh. Every refresh is a new
        #: generation, and an answer from an older one is dropped, so Refresh
        #: clicked as a commit lands cannot show the older picture last.
        self._status_gen = 0
        self._status_rules: list[str] = []
        self._status_results: dict[str, deploystatus.RuleStatus] = {}
        #: Which on-commit folders the last refresh asked about; a different
        #: set (a rule added, removed, pointed elsewhere) asks again.
        self._status_sig: tuple = ()
        #: Folders with something to deploy, for the Sync button.
        self._behind = 0
        #: Bursts of triggers (a connect, a commit, a deploy ending) become
        #: one read.
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.setInterval(1000)
        self._status_timer.timeout.connect(self._refresh_deploy_status)
        #: The queue opens itself when a batch starts and folds away again
        #: after a clean finish - but only if it was the one that opened it.
        #: Opened or closed by hand, it stays the way the user left it.
        self._queue_auto_opened = False
        self._queue_origin = ""
        self._queue_running = False
        self._queue_linger = QTimer(self)
        self._queue_linger.setSingleShot(True)
        self._queue_linger.setInterval(_QUEUE_LINGER_MS)
        self._queue_linger.timeout.connect(self._fold_queue)
        #: Written into every deploy lock this tab takes. Per tab, not per
        #: app: one connection open in two tabs must not take the other's
        #: live lock for its own.
        self._deploy_session = uuid.uuid4().hex[:12]
        #: Scratch copies that were asked for by name: copy -> editor. The
        #: choice is made when the download is requested and has to survive
        #: until the file lands, which is a round trip later.
        self._edit_editors: dict[str, editors.Editor] = {}
        #: The editor found for the current preference, worked out once per tab
        #: rather than per right-click: looking for five programs means walking
        #: PATH, and a PATH with a network drive on it is not free. Installing
        #: an editor while the app is open shows up in the next tab.
        self._editor_found: tuple[str, editors.Editor | None] | None = None
        #: Remote files being edited locally: scratch copy -> remote path.
        self._edit_watch: dict[str, str] = {}
        #: Transfers handed to this tab by the MCP bridge and not yet
        #: finished, matched to their queue rows. See accept_bridge_upload.
        self._bridge_jobs: list[dict] = []
        #: Bridge deletes and folder creations waiting on the worker, by
        #: request id. See accept_bridge_delete.
        self._bridge_ops: dict[str, object] = {}
        self._edit_mtimes: dict[str, float] = {}
        self._edit_dirty: dict[str, float] = {}
        self._edit_root = os.path.join(
            tempfile.gettempdir(), "Sitekeeper", "edit", uuid.uuid4().hex[:8]
        )
        #: Where files pulled out of git's history are written before being
        #: uploaded. Never inside the working tree: publishing an old version
        #: must not put an old version back on disk.
        self._export_root = os.path.join(
            tempfile.gettempdir(), "Sitekeeper", "publish", uuid.uuid4().hex[:8]
        )
        #: Per commit being published, the activity-log entry waiting for it.
        self._publish_events: dict[str, object] = {}
        #: Per commit being published, its subject, read while it is extracted.
        self._publish_notes: dict[str, str] = {}
        self._edit_timer = QTimer(self)
        self._edit_timer.setInterval(1500)
        self._edit_timer.timeout.connect(self._poll_edits)
        self._diff_report = None
        self._diff_local = ""
        self._diff_remote = ""
        self._mirroring = False
        self._mirror_local_base = ""
        self._mirror_remote_base = ""
        # The same memory the shell tab uses: both are 'commands I ran
        # on this server', and keeping two of them meant the quick
        # runner and the shell each forgot what the other had done.
        self._shell_history = ShellHistory(profile.id)
        self._dialogs: dict[str, QWidget] = {}
        self._jump = jump
        self._spec = ConnectionSpec.for_profile(profile, jump)

        self._build_ui()
        self._refresh_actions()
        self.set_dark_mode(dark_mode)
        self._start_worker()
        self._install_shortcuts()
        self._load_local(profile.local_dir or os.path.expanduser("~"))
        self._start_sync_rules()
        self._connect_to_server()

    # ----- UI -------------------------------------------------------------
    def _iconize(self, button, name: str, *, size: int = 15) -> None:
        """Give a bar button its line icon, and re-tint it with the theme."""
        button.setIconSize(QSize(size, size))
        button.setIcon(theme.line_icon(name, self._dark, size=size))
        if isinstance(button, QToolButton):
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._icon_widgets.append((button, name, size))

    def _build_ui(self) -> None:
        #: (button, icon name, size) for everything _iconize dressed.
        self._icon_widgets: list[tuple[QWidget, str, int]] = []
        self._dark = True
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        layout.addWidget(self._build_header())

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(10, 10, 10, 8)
        body_layout.setSpacing(8)
        layout.addWidget(body, 1)
        layout = body_layout  # everything below lives inside the padded body

        self._notice = _NoticeBar()
        layout.addWidget(self._notice)

        self._local = _FilePane("Local")
        self._local.bind_paths(self._local_child, self._local_parent)
        self._local.navigate.connect(self._load_local)
        self._local.open_file.connect(self._on_open_local)
        self._local.delete_requested.connect(self._on_delete)
        self._local.focused.connect(lambda: self._set_active(remote=False))
        self._local.menu_requested.connect(lambda pos: self._show_menu(pos, remote=False))
        self._local.paths_dropped.connect(self._on_local_drop)
        self._local.transfer_dropped.connect(self._on_pane_drop)
        self._local.browse.connect(self._on_browse_local)
        self._local.sort_changed.connect(
            lambda column, _desc: self._on_sort_changed(column, remote=False)
        )
        self._local.selection_changed.connect(self._refresh_actions)

        # The tab already names the connection, so the pane does not repeat it.
        self._remote = _FilePane("Remote", posix=True)
        self._remote.bind_paths(self._remote_child, self._remote_parent)
        self._remote.navigate.connect(self._list_remote)
        self._remote.open_file.connect(self._on_edit_remote)
        self._remote.delete_requested.connect(self._on_delete)
        self._remote.focused.connect(lambda: self._set_active(remote=True))
        self._remote.menu_requested.connect(lambda pos: self._show_menu(pos, remote=True))
        self._remote.paths_dropped.connect(self._on_remote_drop)
        self._remote.transfer_dropped.connect(self._on_pane_drop)
        self._remote.browse.connect(self._on_browse_remote)
        self._remote.sort_changed.connect(
            lambda column, _desc: self._on_sort_changed(column, remote=True)
        )
        self._remote.selection_changed.connect(self._refresh_actions)
        self._remote.mark_side(remote=True, live=self._is_production)
        self._local.mark_side(remote=False)
        show_mode = self._settings.show_permissions
        for pane in (self._local, self._remote):
            pane.set_mode_column(show_mode)
            pane.mode_column_toggled.connect(self._on_mode_column_toggled)
        self._local.set_active(not self._remote_active)
        self._remote.set_active(self._remote_active)

        panes = QSplitter(Qt.Orientation.Horizontal)
        panes.addWidget(self._local)
        panes.addWidget(self._remote)
        panes.setSizes([500, 500])
        # Two cards with a gutter between them, rather than a hairline.
        panes.setHandleWidth(10)
        panes.setObjectName("panesplit")

        self._queue_panel = TransferQueuePanel(workers=self._settings.transfer_workers)
        self._queue_panel.setVisible(False)
        self._queue_panel.pause_requested.connect(self._pause_requested.emit)
        self._queue_panel.resume_requested.connect(self._resume_requested.emit)
        self._queue_panel.cancel_all_requested.connect(self._on_cancel)
        self._queue_panel.cancel_item_requested.connect(self._cancel_item_requested.emit)
        self._queue_panel.prioritize_item_requested.connect(self._prioritize_requested.emit)
        self._queue_panel.reorder_requested.connect(self._reorder_requested.emit)
        self._queue_panel.clear_finished_requested.connect(self._on_clear_finished)
        self._queue_panel.retry_failed_requested.connect(self._retry_failed_requested.emit)
        self._queue_panel.retry_item_requested.connect(self._retry_item_requested.emit)
        self._queue_panel.workers_changed.connect(self._workers_requested.emit)

        # The queue shares a vertical splitter with the panes, so its height
        # is the user's to drag - down to a sliver when it is in the way.
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(panes)
        split.addWidget(self._queue_panel)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        split.setCollapsible(0, False)
        layout.addWidget(split, 1)

        self.layout().addWidget(self._build_footer())

    def _build_header(self) -> QWidget:
        """The session bar: what acts on the connection rather than a selection.

        Everything that needs a shell lives in one menu instead of seven loose
        buttons - the row used to wrap, and on a plain FTP session most of it
        was hidden anyway, which left a ragged gap.
        """
        bar = QWidget()
        bar.setObjectName("toolbar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(12, 6, 10, 6)
        row.setSpacing(4)

        # A dot in the state's colour, the state in words, the protocol in
        # grey. It used to be an outlined pill, which read as a button.
        self._state_dot = QLabel()
        self._state_dot.setObjectName("statedot")
        self._state_dot.setProperty("state", "busy")
        self._state_pill = QLabel("Connecting…")
        self._state_pill.setObjectName("connstate")
        kind = QLabel(self._profile.kind.value.upper())
        kind.setObjectName("connkind")
        row.addWidget(self._state_dot)
        row.addSpacing(4)
        row.addWidget(self._state_pill)
        row.addSpacing(4)
        row.addWidget(kind)
        if self._is_production:
            row.addSpacing(6)
            row.addWidget(
                theme.production_badge("Files here are live. Uploads take effect at once.")
            )
        row.addSpacing(10)
        row.addWidget(theme.divider(vertical=True))
        row.addSpacing(6)

        # Comparing is occasional - a question you ask now and then, not a
        # mode you sit in - so it lives in the Sync menu, on F9, and in both
        # context menus rather than taking permanent space in the bar.
        self._sync_btn = QToolButton()
        self._sync_btn.setObjectName("menubutton")
        self._sync_btn.setText("Sync  ▾")
        self._sync_btn.setToolTip(
            "Keep a local folder on the server: on every save, or on every git "
            "commit"
        )
        self._sync_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        sync_menu = QMenu(self._sync_btn)
        sync_menu.aboutToShow.connect(lambda: self._fill_sync_menu(sync_menu))
        self._sync_btn.setMenu(sync_menu)
        self._iconize(self._sync_btn, "sync")
        row.addWidget(self._sync_btn)

        self._queue_btn = QPushButton("Queue")
        self._queue_btn.setCheckable(True)
        self._queue_btn.setToolTip("Show the transfer queue (Ctrl+Shift+Q)")
        self._queue_btn.toggled.connect(self._queue_panel_visible)
        self._iconize(self._queue_btn, "queue")
        row.addWidget(self._queue_btn)

        # Undo is one step of the history, not a button of its own: it was
        # greyed out nearly all the time and still took a slot in the bar.
        self._history_btn = QToolButton()
        self._history_btn.setObjectName("menubutton")
        self._history_btn.setText("History  ▾")
        self._history_btn.setToolTip("Files this app overwrote, and how to put them back")
        self._history_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        history_menu = QMenu(self._history_btn)
        history_menu.aboutToShow.connect(lambda: self._fill_history_menu(history_menu))
        self._history_btn.setMenu(history_menu)
        self._iconize(self._history_btn, "history")
        row.addWidget(self._history_btn)

        row.addStretch(1)

        # A terminal is the one server-side thing every connection can have,
        # so it is the one that never hides. It used to live inside Server
        # tools, which disappears on FTP - and "this protocol has no shell"
        # was read, reasonably, as "this server has no shell". It has one; the
        # window opens SSH to the same host for it.
        self._terminal_btn = _menu_button(
            "Terminal",
            "A shell on this server - embedded here, or in PuTTY / your own "
            "terminal",
            (
                ("Open a shell here", "Ctrl+T", self._on_terminal),
                ("Open in PuTTY / your terminal", "", self._on_external_terminal),
            ),
        )
        self._iconize(self._terminal_btn, "terminal")
        row.addWidget(self._terminal_btn)

        self._server_btn = _menu_button(
            "Server tools",
            "Archives, search, disk usage and logs - all run on the server",
            (
                ("Run a command…", "Ctrl+P", self._on_command_bar),
                ("Snippets…", "", self._on_snippets),
                (None, "", None),
                ("Search file contents…", "Ctrl+Shift+F", self._on_search),
                ("Disk usage…", "", self._on_disk_usage),
                ("Live logs…", "", self._on_logs),
                (None, "", None),
                (
                    f"Open this folder in {self._editor_name()} over SSH",
                    "",
                    self._open_remote_folder_in_editor,
                ),
            ),
        )
        self._iconize(self._server_btn, "server")
        # Hidden until the connection says it really has a shell.
        self._server_btn.setVisible(False)
        self._shell_buttons: list[QWidget] = [self._server_btn]
        row.addWidget(self._server_btn)
        return bar

    def _build_footer(self) -> QWidget:
        """The transfer bar: what acts on the current selection."""
        bar = QWidget()
        bar.setObjectName("footerbar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(10, 7, 10, 7)
        row.setSpacing(6)

        # Upload and Download are the same pair of buttons in the same place
        # always - what changes is which of them is *the* action right now,
        # and that follows the pane you are working in. Two loud buttons would
        # be no louder than none; see _refresh_actions.
        self._upload_btn = QPushButton("Upload")
        self._upload_btn.setObjectName("primary")
        self._upload_btn.clicked.connect(self._on_upload)
        self._download_btn = QPushButton("Download")
        self._download_btn.setObjectName("secondary")
        self._download_btn.clicked.connect(self._on_download)
        row.addWidget(self._upload_btn)
        row.addWidget(self._download_btn)

        row.addSpacing(6)
        row.addWidget(theme.divider(vertical=True))
        row.addSpacing(6)

        mkdir_btn = QPushButton("New folder")
        mkdir_btn.setToolTip(
            "F7. A path makes every folder in it: releases/2026/08"
        )
        mkdir_btn.clicked.connect(self._on_mkdir)
        self._iconize(mkdir_btn, "folder-plus")
        mkfile_btn = QPushButton("New file")
        mkfile_btn.setToolTip(
            "Shift+F4. Creates it empty; an existing file is left alone"
        )
        mkfile_btn.clicked.connect(self._on_mkfile)
        self._iconize(mkfile_btn, "file-plus")
        rename_btn = QPushButton("Rename")
        rename_btn.setToolTip("F2")
        rename_btn.clicked.connect(self._on_rename)
        self._iconize(rename_btn, "rename")
        for button in (mkdir_btn, mkfile_btn, rename_btn):
            row.addWidget(button)

        # Delete is in here, not on the bar. A red button at rest was the
        # second-loudest thing in the window and the one you least want to
        # hit by accident; the Del key, both right-click menus and the
        # confirmation it asks for are where the red belongs.
        more = _menu_button(
            "More",
            "Delete, permissions and less frequent actions",
            (
                ("Delete…", "Del", self._on_delete),
                (None, "", None),
                ("Permissions…", "", self._on_permissions),
                ("Link target…", "", self._on_link_target),
                ("Digest…", "", self._on_digest_selected),
                (None, "", None),
                ("Archive on the server…", "", self._on_archive),
                ("Unpack here…", "", self._on_extract),
                (None, "", None),
                ("Browse local…", "", self._on_browse_local),
            ),
        )
        self._iconize(more, "more")
        row.addWidget(more)
        row.addSpacing(12)

        # The tab's status shares this row instead of a line of its own.
        self._status = _ElidedLabel("Connecting…")
        self._status.setObjectName("footstatus")
        row.addWidget(self._status, 1)

        # Said once, briefly, with the reason a hover away - it used to be a
        # sentence appended to the status line on every connect.
        self._limits_btn = QToolButton()
        self._limits_btn.setText("File transfer only")
        self._limits_btn.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self._limits_btn.setToolTip(
            "This connection only transfers files, so archives, search and "
            "disk usage are not available here. Terminal still opens a shell "
            "on this server over SSH."
        )
        self._limits_btn.clicked.connect(
            lambda: QToolTip.showText(
                self._limits_btn.mapToGlobal(self._limits_btn.rect().topLeft()),
                self._limits_btn.toolTip(),
                self._limits_btn,
            )
        )
        self._iconize(self._limits_btn, "info", size=14)
        self._limits_btn.setVisible(False)
        row.addWidget(self._limits_btn)

        self._progress = QProgressBar()
        self._progress.setVisible(False)
        self._progress.setFixedWidth(170)
        self._progress_label = QLabel("")
        self._progress_label.setObjectName("hint")
        self._cancel_btn = QPushButton("Cancel")
        self._cancel_btn.setVisible(False)
        self._cancel_btn.clicked.connect(self._on_cancel)
        self._tool_progress = ToolProgressBar()
        self._tool_progress.cancel_requested.connect(self._on_cancel_tools)
        row.addWidget(self._progress_label)
        row.addWidget(self._progress)
        row.addWidget(self._cancel_btn)
        row.addWidget(self._tool_progress)
        return bar

    def _install_shortcuts(self) -> None:
        pairs = (
            ("Alt+Left", lambda: self._active_pane().go_back()),
            ("Alt+Right", lambda: self._active_pane().go_forward()),
            ("Alt+Up", lambda: self._active_pane()._go_up()),
            ("F5", lambda: self._active_pane().refresh()),
            ("Ctrl+F", lambda: self._active_pane().focus_filter()),
            ("F2", self._on_rename),
            ("F7", self._on_mkdir),
            ("Shift+F4", self._on_mkfile),
            ("F9", lambda: self._on_compare(with_hashes=True)),
            ("Ctrl+T", self._on_terminal),
            ("Ctrl+P", self._on_command_bar),
            ("Ctrl+Shift+F", self._on_search),
            ("Ctrl+Z", self._on_undo_last),
            ("Ctrl+Shift+Q", lambda: self._queue_btn.toggle()),
            ("Ctrl+Shift+S", self._on_sync_current_now),
        )
        for keys, slot in pairs:
            QShortcut(QKeySequence(keys), self, slot)

    def set_dark_mode(self, enable: bool) -> None:
        self._dark = enable
        self.setStyleSheet(theme.pane_stylesheet(enable))
        for button, name, size in self._icon_widgets:
            button.setIcon(theme.line_icon(name, enable, size=size))
        if hasattr(self, "_upload_btn"):
            self._refresh_actions()  # the transfer arrows are tinted by role
        colours = theme.diff_colours(enable)
        for pane in (self._local, self._remote):
            pane.set_diff_colours(colours)
            pane.set_theme(enable)
        self._queue_panel.set_theme(enable)
        activity = self._activity(create=False)
        if activity is not None:
            activity.set_theme(enable)
        self._apply_diff_marks()

    def apply_settings(self, settings: Settings) -> None:
        """Take new preferences without reconnecting."""
        self._settings = settings
        # Unconditionally: the window edits the very object this tab holds,
        # so "did it change?" cannot be asked here. Re-anchoring on the pair
        # on screen is what turning it on should do, and harmless otherwise.
        self._anchor_mirror(settings.mirror_navigation)
        self._queue_panel.set_workers(settings.transfer_workers)
        self._options_changed.emit(self._pool_options())

    def current_title(self) -> str:
        return f"{self._profile.label} - {self._profile.kind.value.upper()}"

    @property
    def server_profile(self) -> ServerProfile:
        return self._profile

    @property
    def _is_production(self) -> bool:
        return self._profile.environment == Environment.PROD

    # ----- worker wiring --------------------------------------------------
    def _pool_options(self) -> PoolOptions:
        settings = self._settings
        return PoolOptions(
            workers=settings.transfer_workers,
            atomic=settings.atomic_uploads,
            keep_backups=settings.shadow_backups,
            overwrite=Overwrite.ALWAYS,
            verify=settings.verify_uploads,
            preserve_times=settings.preserve_times,
            # Stored in kilobytes because that is the unit anybody setting a
            # limit thinks in; the pool counts bytes.
            rate_limit=max(0, settings.transfer_rate_kb) * 1024,
        ).sane()

    def _ignore_rules(self) -> IgnoreRules:
        """The rules to apply to batch transfers and comparisons."""
        if not self._settings.use_ignore_rules:
            return IgnoreRules.empty()
        return IgnoreRules.from_local_dir(
            self._local.path or os.path.expanduser("~"),
            with_defaults=self._settings.ignore_defaults,
        )

    def _start_worker(self) -> None:
        self._thread = QThread(self)
        self._worker = TransferWorker(
            options=self._pool_options(),
            history=self._history_store if self._settings.shadow_backups else None,
            profile_id=self._profile.id,
            profile_label=self._profile.label,
        )
        self._worker.moveToThread(self._thread)

        outgoing = (
            (self._open_requested, self._worker.open_connection),
            (self._list_requested, self._worker.list_dir),
            (self._home_requested, self._worker.request_home),
            (self._mkdir_requested, self._worker.make_dir),
            (self._mkfile_requested, self._worker.make_file),
            (self._delete_requested, self._worker.delete_entries),
            (self._rename_requested, self._worker.rename_entry),
            (self._download_requested, self._worker.run_download),
            (self._download_groups_requested, self._worker.download_groups),
            (self._upload_requested, self._worker.run_upload),
            (self._upload_groups_requested, self._worker.upload_groups),
            (self._close_requested, self._worker.close_connection),
            (self._chmod_requested, self._worker.request_chmod),
            (self._symlink_requested, self._worker.request_symlink),
            (self._archive_requested, self._worker.request_archive),
            (self._extract_requested, self._worker.request_extract),
            (self._exec_requested, self._worker.request_exec),
            (self._undo_requested, self._worker.request_undo),
            (self._compare_requested, self._worker.request_compare),
            (self._sync_scan_requested, self._worker.request_sync_scan),
            (self._sync_delete_requested, self._worker.delete_quietly),
            (self._folder_stats_requested, self._worker.request_folder_stats),
            (self._folders_requested, self._worker.request_folders),
            (self._digest_requested, self._worker.request_digest),
            (self._grep_requested, self._worker.request_grep),
            (self._disk_usage_requested, self._worker.request_disk_usage),
            (self._logs_requested, self._worker.request_logs),
            (self._pause_requested, self._worker.pause_queue),
            (self._resume_requested, self._worker.resume_queue),
            (self._cancel_item_requested, self._worker.cancel_item),
            (self._prioritize_requested, self._worker.prioritize_item),
            (self._reorder_requested, self._worker.reorder_queue),
            (self._clear_finished_requested, self._worker.clear_finished),
            (self._retry_failed_requested, self._worker.retry_failed),
            (self._retry_item_requested, self._worker.retry_item),
            (self._workers_requested, self._worker.set_workers),
            (self._options_changed, self._worker.update_options),
            (self._edit_requested, self._worker.fetch_for_edit),
            (self._upload_quiet_requested, self._worker.upload_quietly),
            (self._bridge_delete_requested, self._worker.bridge_delete),
            (self._bridge_mkdir_requested, self._worker.bridge_make_dir),
            (self._bridge_exec_requested, self._worker.bridge_exec),
            (self._deploy_gate_requested, self._worker.deploy_gate),
            (self._deploy_upload_requested, self._worker.deploy_upload),
            (self._deploy_finish_requested, self._worker.deploy_finish),
            (self._deploy_refresh_requested, self._worker.deploy_refresh),
            (self._deploy_status_requested, self._worker.deploy_status),
        )
        for signal, slot in outgoing:
            signal.connect(slot)

        incoming = (
            (self._worker.connected, self._on_connected),
            (self._worker.capabilities_ready, self._on_capabilities),
            (self._worker.failed, self._on_failed),
            (self._worker.host_key_unknown, self._on_host_key_unknown),
            (self._worker.listing, self._on_listing),
            (self._worker.op_failed, self._on_op_message),
            (self._worker.op_done, self._on_op_message),
            (self._worker.queue_started, self._on_queue_started),
            (self._worker.progress, self._on_progress),
            (self._worker.file_finished, self._on_file_finished),
            (self._worker.queue_finished, self._on_queue_finished),
            (self._worker.deploy_gate_ready, self._on_deploy_gate),
            (self._worker.deploy_batch_done, self._on_deploy_batch_done),
            (self._worker.deploy_finished, self._on_deploy_finished),
            (self._worker.deploy_lock_refreshed, self._on_deploy_lock_refreshed),
            (self._worker.deploy_status_ready, self._on_deploy_status_read),
            (self._worker.queue_item, self._queue_panel.update_item),
            (self._worker.queue_item, self._on_activity_item),
            (self._worker.queue_item, self._on_bridge_item),
            (self._worker.bridge_op, self._on_bridge_op),
            (self._worker.queue_stats, self._queue_panel.update_stats),
            (self._worker.tool_result, self._on_tool_result),
            (self._worker.tool_failed, self._on_tool_failed),
            (self._worker.tool_progress, self._on_tool_progress),
            # Signs that a deploy is getting somewhere, for its lock's heartbeat.
            (self._worker.progress, self._note_deploy_progress),
            (self._worker.file_finished, self._note_deploy_progress),
            (self._worker.queue_item, self._note_deploy_progress),
            (self._worker.tool_progress, self._note_deploy_progress),
            (self._worker.folders_listed, self._on_folders_listed),
            (self._worker.folders_failed, self._on_folders_failed),
            (self._worker.edit_ready, self._on_edit_ready),
            (self._worker.closed, self._on_closed),
        )
        for signal, slot in incoming:
            signal.connect(slot)

        self._sync_changes.connect(self._on_sync_changes)
        self._sync_commit.connect(self._on_sync_commit)
        self._deploy_plan_ready.connect(self._on_deploy_plan)
        self._deploy_guess_ready.connect(self._on_deploy_guess)
        self._deploy_status_computed.connect(self._on_deploy_status_computed)
        self._deploy_recheck_ready.connect(self._on_deploy_recheck)
        self._pane_commit.connect(self._on_pane_commit)
        self._pane_commit_diff.connect(self._on_pane_commit_diff)
        self._local_stats_ready.connect(self._on_local_stats)
        self._commit_export_ready.connect(self._on_commit_export)
        self._thread.start()

    def _connect_to_server(self) -> None:
        profile = self._profile
        self._set_connection_state("busy", f"Connecting to {profile.describe_target()}")
        self._set_status(f"Connecting to {profile.describe_target()} …")
        self._open_requested.emit(self._spec)

    def _on_host_key_unknown(self, unknown: object) -> None:
        """First contact with this server: show its fingerprint and ask.

        Answering yes records the key and connects; answering no leaves the tab
        disconnected and says why, rather than retrying into the same question.
        """
        from mysql_runner.ui.host_key_dialog import ask

        if not isinstance(unknown, hostkeys.HostKeyUnknown):
            return
        if ask(unknown, self):
            self._set_status("Server confirmed. Connecting…")
            self._connect_to_server()
            return
        self._on_failed(
            f"Not connected: {unknown.host} was not confirmed as your server."
        )

    # ----- worker callbacks -----------------------------------------------
    def _on_connected(self, banner: str) -> None:
        self._connected = True
        self._set_connection_state("ok", banner)
        self._refresh_actions()
        self._set_status(banner)
        self.status_message.emit(f"Connected to {self._profile.label}")
        self.title_changed.emit(self.current_title())
        start = self._profile.remote_dir.strip()
        if start:
            self._list_remote(start)
        else:
            self._home_requested.emit()
        self._flush_pending_syncs()
        self._request_deploy_status()

    def _on_capabilities(self, capabilities: object) -> None:
        assert isinstance(capabilities, frozenset)
        self._capabilities = capabilities
        has_shell = Capability.EXEC in capabilities
        for button in self._shell_buttons:
            button.setVisible(has_shell)
        self._limits_btn.setVisible(not has_shell)

    def _on_failed(self, message: str) -> None:
        self._connected = False
        self._abandon_deploys()
        if self._closing:
            return
        self._set_connection_state("fail", message)
        self._refresh_actions()
        self._set_status(message)
        self.status_message.emit(f"{self._profile.label}: {message}")
        QMessageBox.warning(self, "Connection failed", message)

    def _on_listing(self, path: str, entries: object) -> None:
        assert isinstance(entries, list)
        self._remote.set_listing(path, entries, at_root=path in ("/", ""))
        self._apply_diff_marks()
        self._refresh_actions()  # the folder the buttons name just changed
        self._request_remote_stats(path, entries)
        if self._settings.mirror_navigation:
            self._mirror_to_local(path)
        # The other half of the pair a commit offer names - see _load_local.
        self._show_pane_commit_notice()

    def _on_op_message(self, message: str) -> None:
        """Both success and failure of a single operation just report text."""
        self._set_status(message)
        self.status_message.emit(message)
        # An undo finishes on the worker thread, so this is the first moment the
        # History window can show the entry as restored.
        dialog = self._dialogs.get("history")
        if isinstance(dialog, HistoryDialog) and dialog.isVisible():
            dialog.refresh()

    def _on_queue_started(self, total: int, origin: str = "") -> None:
        self._queue_total = total
        self._queue_done = 0
        self._queue_panel.start_batch(total, origin)
        self._progress.setVisible(total > 0)
        self._cancel_btn.setVisible(total > 0)
        self._progress.setValue(0)
        self._queue_origin = origin_key(origin)
        self._queue_running = total > 0
        if total == 0:
            self._set_status("Nothing to transfer.")
            return
        self._queue_linger.stop()
        if self._queue_origin not in _QUIET_ORIGINS:
            self._open_queue()

    def _open_queue(self) -> None:
        """Show the queue on the batch's behalf, unless it is already up."""
        if self._queue_btn.isChecked():
            return
        self._queue_btn.setChecked(True)
        # After setChecked: the toggle handler clears this for every change,
        # which is how a click by the user takes the queue back.
        self._queue_auto_opened = True

    def _fold_queue(self) -> None:
        if not self._queue_auto_opened or not self._queue_btn.isChecked():
            return
        if self._queue_running or self._queue_panel.underMouse():
            # Busy again, or being read right now; try again in a moment.
            self._queue_linger.start()
            return
        self._queue_btn.setChecked(False)

    def _on_progress(self, name: str, transferred: int, total: int) -> None:
        if total > 0:
            self._progress.setRange(0, 100)
            self._progress.setValue(int(transferred * 100 / total))
        else:
            # Unknown size: show an indeterminate bar rather than a fake number.
            self._progress.setRange(0, 0)
        position = f"{self._queue_done + 1}/{self._queue_total}" if self._queue_total else ""
        self._progress_label.setText(f"{position}  {name}  {_human_size(transferred)}")

    def _on_file_finished(self, _name: str) -> None:
        self._queue_done += 1

    def _on_queue_finished(self, completed: int, failed: int, cancelled: bool) -> None:
        self._queue_running = False
        self._progress.setVisible(False)
        self._cancel_btn.setVisible(False)
        self._progress_label.setText("")
        parts = [f"{completed} file(s) transferred"]
        if failed:
            parts.append(f"{failed} failed")
        if cancelled:
            parts.append("cancelled")
        message = ", ".join(parts) + "."
        self._set_status(message)
        self.status_message.emit(message)
        if failed:
            # A failure is worth seeing whatever started the batch, quiet
            # ones included, and the queue is where it can be retried.
            self._queue_linger.stop()
            self._open_queue()
            self._queue_auto_opened = False
        elif self._queue_auto_opened and not cancelled:
            self._queue_linger.start()
        self._stats_cache.invalidate()
        # The local side may have gained files; the remote refresh is done by
        # the worker itself.
        self._load_local(self._local.path)

    def _on_closed(self) -> None:
        self._connected = False
        self._abandon_bridge_jobs("the connection closed before it finished")
        self._abandon_deploys()
        if self._closing:
            return
        self._set_connection_state("fail", "The connection was closed.")
        self._refresh_actions()
        self._set_status("Disconnected.")

    # ----- tool results ---------------------------------------------------
    def _on_tool_result(self, kind: str, payload: object) -> None:
        self._tool_progress.stop()
        handlers = {
            "folder_stats": self._apply_remote_stats,
            "compare": self._show_compare,
            "sync_scan": self._on_sync_scan,
            "digest": self._show_digest,
            "disk_usage": self._show_disk_usage,
            "grep": self._show_grep,
            "logs": self._show_logs,
            "exec": self._show_exec,
        }
        handler = handlers.get(kind)
        if handler is not None:
            handler(payload)

    def _on_tool_failed(self, kind: str, message: str) -> None:
        self._tool_progress.stop()
        if kind == "sync_scan":
            self._on_sync_scan_failed(message)
            return
        dialog = self._dialogs.get(kind)
        if dialog is not None and hasattr(dialog, "show_error"):
            dialog.show_error(message)  # type: ignore[attr-defined]
        if kind != "folder_stats":
            self._set_status(message)

    def _on_tool_progress(self, _kind: str, text: str) -> None:
        self._tool_progress.update_text(text)

    def _on_cancel_tools(self) -> None:
        self._worker.cancel_tools()
        self._tool_progress.stop()
        self._set_status("Stopping…")

    # ----- folder statistics ---------------------------------------------
    # A folder's own timestamp is not the date anybody means by "when did this
    # change?" - it moves when an entry is added or removed directly inside,
    # and not when a file three levels down is edited. So the listing shows,
    # and sorts by, the newest thing *below* a folder, which costs a walk of
    # the tree. That walk is paid for lazily: automatically while the setting
    # is on, and on demand the moment somebody sorts by Modified, which is the
    # one click that makes the difference visible.
    def _on_sort_changed(self, column: int, *, remote: bool) -> None:
        """Sorting by Modified is a request for real folder dates."""
        if column != _MODIFIED:
            return
        pane = self._remote if remote else self._local
        if not pane.path:
            return
        if remote:
            self._request_remote_stats(pane.path, pane.entries, forced=True)
        else:
            self._request_local_stats(pane.path, pane.entries, forced=True)

    def _request_remote_stats(
        self, path: str, entries: list, *, forced: bool = False
    ) -> None:
        if not (self._settings.folder_stats or forced):
            return
        names = [entry.name for entry in entries if entry.is_dir and not entry.is_link]
        if not names or len(names) > _MAX_STAT_FOLDERS:
            if names and forced:
                self._set_status(
                    f"{len(names)} folders here is too many to measure; their "
                    "dates are the server's own."
                )
            return
        cached = {
            name: self._stats_cache.get("remote", RemoteFS.join(path, name))
            for name in names
        }
        if all(value is not None for value in cached.values()):
            self._apply_remote_stats({"parent": path, "stats": cached})
            return
        self._folder_stats_requested.emit(path, names)

    def _apply_remote_stats(self, payload: object) -> None:
        if not isinstance(payload, dict) or payload.get("parent") != self._remote.path:
            return
        stats = payload.get("stats") or {}
        for name, value in stats.items():
            if value is not None:
                self._stats_cache.put(
                    "remote", RemoteFS.join(self._remote.path, name), value
                )
        from mysql_runner.transfer.treestat import apply_folder_stats

        self._remote.update_entries(
            apply_folder_stats(self._remote.entries, stats),
            measured=[name for name, value in stats.items() if value is not None],
        )
        self._apply_diff_marks()

    def _request_local_stats(
        self, path: str, entries: list, *, forced: bool = False
    ) -> None:
        if not (self._settings.folder_stats or forced):
            return
        names = [entry.name for entry in entries if entry.is_dir and not entry.is_link]
        if not names or len(names) > _MAX_STAT_FOLDERS:
            if names and forced:
                self._set_status(
                    f"{len(names)} folders here is too many to measure; their "
                    "dates are the folders' own."
                )
            return

        # Only the latest request is of any use, and each can take minutes: a
        # home folder is most of a disk. What was measured so far is kept.
        self._stats_stop.set()
        stop = self._stats_stop = threading.Event()

        def measure() -> None:
            found = {}
            for name in names:
                full = os.path.join(path, name)
                cached = self._stats_cache.get("local", full)
                if cached is None:
                    try:
                        cached = local_folder_stats(full, stop=stop.is_set)
                    except OSError:
                        continue
                    if cached is None:
                        return
                    self._stats_cache.put("local", full, cached)
                found[name] = cached
            if not stop.is_set():
                self._local_stats_ready.emit(path, found)

        threading.Thread(target=measure, name="local-stats", daemon=True).start()

    def _on_local_stats(self, path: str, stats: object) -> None:
        if path != self._local.path or not isinstance(stats, dict):
            return
        from mysql_runner.transfer.treestat import apply_folder_stats

        self._local.update_entries(
            apply_folder_stats(self._local.entries, stats),
            measured=[name for name, value in stats.items() if value is not None],
        )
        self._apply_diff_marks()

    # ----- local side -----------------------------------------------------
    def _load_local(self, path: str) -> None:
        target = os.path.abspath(os.path.expanduser(path or "~"))
        if not os.path.isdir(target):
            self._set_status(_missing_local_reason(target))
            return
        try:
            entries = _scan_local(target)
        except OSError as exc:
            self._set_status(f"Cannot read {target}: {exc}")
            return
        at_root = os.path.dirname(target) == target
        self._local.set_listing(target, entries, at_root=at_root)
        self._apply_diff_marks()
        self._refresh_actions()
        self._request_local_stats(target, entries)
        if self._settings.mirror_navigation:
            self._mirror_to_remote(target)
        self._apply_sync_marks()
        self._watch_pane_repo(target)
        # A live commit offer is between two folders, and one of them just
        # changed, so what the strip says has to be worked out again.
        self._show_pane_commit_notice()

    def _local_child(self, name: str) -> str:
        return os.path.join(self._local.path, name)

    def _local_parent(self) -> str:
        return os.path.dirname(self._local.path.rstrip("\\/")) or self._local.path

    # ----- remote side ----------------------------------------------------
    def _list_remote(self, path: str) -> None:
        if not self._connected:
            self._set_status("Not connected.")
            return
        self._list_requested.emit(path or "/")

    def _remote_child(self, name: str) -> str:
        return RemoteFS.join(self._remote.path, name)

    def _remote_parent(self) -> str:
        return RemoteFS.parent(self._remote.path)

    # ----- mirrored navigation -------------------------------------------
    def _anchor_mirror(self, enabled: bool) -> None:
        """(Re)anchor mirroring at the pair of directories on screen now.

        The anchor used to survive from whenever mirroring was first used, so
        turning it on after browsing elsewhere left it matched against
        directories long gone - it looked simply broken. Enabling always
        anchors afresh; disabling forgets, so the next enable does too.
        """
        self._mirror_local_base = self._local.path if enabled else ""
        self._mirror_remote_base = self._remote.path if enabled else ""

    def _mirror_to_local(self, remote_path: str) -> None:
        if self._mirroring or not self._mirror_bases_known():
            return
        target = mirror_path(self._mirror_remote_base, remote_path,
                             self._mirror_local_base, posix=False)
        if not target:
            # The user left the anchored tree. Follow them - the pair on
            # screen becomes the new anchor - rather than going silent.
            self._mirror_remote_base = remote_path
            self._mirror_local_base = self._local.path
            return
        if target == self._local.path:
            return
        if not os.path.isdir(target):
            self._set_status(f"Mirror: there is no {target} on this side.")
            return
        self._mirroring = True
        try:
            self._load_local(target)
        finally:
            self._mirroring = False

    def _mirror_to_remote(self, local_path: str) -> None:
        if self._mirroring or not self._mirror_bases_known():
            return
        target = mirror_path(self._mirror_local_base, local_path,
                             self._mirror_remote_base, posix=True)
        if not target:
            self._mirror_local_base = local_path
            self._mirror_remote_base = self._remote.path
            return
        if target == self._remote.path:
            return
        self._mirroring = True
        try:
            self._list_remote(target)
        finally:
            self._mirroring = False

    def _mirror_bases_known(self) -> bool:
        """Whether mirroring has a pair to work from, anchoring it if it can."""
        if not self._mirror_local_base or not self._mirror_remote_base:
            if self._local.path and self._remote.path:
                self._mirror_local_base = self._local.path
                self._mirror_remote_base = self._remote.path
            else:
                return False
        return True

    # ----- opening and editing files ---------------------------------------
    # Double-clicking a local file opens it the way Explorer would. Double-
    # clicking a remote file downloads it to a scratch folder, opens it the
    # same way, and from then on every save is noticed and uploaded back -
    # because "download, edit, re-upload, delete the copy" is exactly the loop
    # this app exists to remove.
    def _on_open_local(self, name: str) -> None:
        from PyQt6.QtGui import QDesktopServices

        QDesktopServices.openUrl(QUrl.fromLocalFile(self._local_child(name)))

    def _on_edit_remote(
        self, name: str, *, editor: editors.Editor | None = None
    ) -> None:
        if not self._require_connection():
            return
        entry = self._remote.entry(name)
        if entry is not None and entry.size > _MAX_EDIT_BYTES:
            confirm = QMessageBox.question(
                self,
                "Large file",
                f"{name} is {_human_size(entry.size)}. Download it for "
                "editing anyway?",
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return
        # One question up front covers the saves that follow: agreeing to
        # edit a production file is agreeing to upload the edits.
        if not self._confirm_production(f"edit {name} (each save uploads to)"):
            return
        problem = localnames.problem(name)
        if problem:
            self._set_status(f"{name} cannot be opened here: {problem}.")
            return
        remote = self._remote_child(name)
        local = os.path.join(self._edit_root, uuid.uuid4().hex[:8], name)
        if editor is not None:
            self._edit_editors[local] = editor
        where = f" for {editor.name}" if editor is not None else " for editing"
        self._set_status(f"Fetching {name}{where}…")
        self._edit_requested.emit(remote, local)

    def _on_edit_ready(self, local: str, remote: str) -> None:
        try:
            self._edit_mtimes[local] = os.path.getmtime(local)
        except OSError as exc:
            self._set_status(f"{os.path.basename(local)}: {exc}")
            return
        self._edit_watch[local] = remote
        if not self._edit_timer.isActive():
            self._edit_timer.start()
        name = os.path.basename(local)
        editor = self._edit_editors.pop(local, None)
        opened_with = ""
        if editor is not None:
            try:
                editors.open_paths(editor, [local])
                opened_with = f" in {editor.name}"
            except OSError as exc:
                # The file is here and the watch is armed; falling back to
                # whatever Windows opens it with is better than a status line
                # about a program the user cannot do anything about right now.
                self._set_status(f"{editor.name} would not start ({exc}).")
        if not opened_with:
            from PyQt6.QtGui import QDesktopServices

            QDesktopServices.openUrl(QUrl.fromLocalFile(local))
        self._set_status(
            f"Editing {name}{opened_with} - every save uploads back to "
            f"{remote} while this tab is open."
        )

    def _poll_edits(self) -> None:
        """Notice saves to edited copies, once their timestamps hold still.

        A save is only pushed when the same new timestamp is seen twice, so an
        editor still writing a large file is never caught mid-write.
        """
        for local, remote in list(self._edit_watch.items()):
            try:
                stamp = os.path.getmtime(local)
            except OSError:
                continue  # mid-save, or the copy is gone; look again next tick
            if stamp <= self._edit_mtimes.get(local, 0.0):
                continue
            if self._edit_dirty.get(local) != stamp:
                self._edit_dirty[local] = stamp
                continue
            self._edit_dirty.pop(local, None)
            self._edit_mtimes[local] = stamp
            self._push_edit(local, remote)

    def _push_edit(self, local: str, remote: str) -> None:
        name = os.path.basename(local)
        if not self._connected:
            self._set_status(f"{name} changed, but the connection is down.")
            return
        self._upload_quiet_requested.emit(
            ([(local, False)], IgnoreRules.empty(), "edit"),
            RemoteFS.parent(remote),
            False,
        )
        self._set_status(f"Uploading {name} → {remote}")

    # ----- VS Code --------------------------------------------------------
    # Two jobs, one editor, and the difference is worth knowing before you pick
    # an entry. A *file* is fetched to a scratch copy and every save goes back
    # up - the loop above, aimed at a named program instead of whatever Windows
    # has registered for .php. A *folder* is not fetched at all: VS Code opens
    # it over its own SSH session and edits the files where they are, which is
    # the only way its search, its git and its terminal are the server's.
    # Remote-SSH authenticates itself, so it never sees this app's stored
    # password - see transfer/editors.py.
    def _editor(self) -> editors.Editor | None:
        """The editor to open things in, or None when none is installed."""
        wanted = self._settings.editor_program
        if self._editor_found is None or self._editor_found[0] != wanted:
            self._editor_found = (wanted, editors.find_editor(wanted))
        return self._editor_found[1]

    def _editor_name(self) -> str:
        """What to call it in a menu, whether or not it is installed."""
        editor = self._editor()
        return editor.name if editor is not None else "VS Code"

    def _open_remote_in_editor(self, name: str) -> None:
        """Fetch one server file into the editor, saves going back up."""
        editor = self._editor()
        if editor is None:
            self._no_editor_note()
            return
        self._on_edit_remote(name, editor=editor)

    def _open_remote_folder_in_editor(self) -> None:
        """Open a server folder in place, over the editor's own SSH session."""
        editor = self._editor()
        if editor is None:
            self._no_editor_note()
            return
        blocked = self._remote_ssh_block()
        if blocked:
            QMessageBox.information(self, "Not over this connection", blocked)
            return
        selection = self._remote.selection()
        if len(selection) == 1 and selection[0][1]:
            path = self._remote_child(selection[0][0])
        else:
            path = self._remote.path or "/"
        # Nothing is queued and nothing is compared: from here on the editor
        # writes to the server directly, which on a production box is exactly
        # the thing the guard exists for.
        if not self._confirm_production(
            f"open {path} in {editor.name}, which then writes straight to"
        ):
            return
        target = editors.RemoteTarget(
            host=self._profile.host,
            port=self._profile.effective_port,
            username=self._profile.username,
        )
        try:
            editors.open_remote(editor, target, path)
        except OSError as exc:
            QMessageBox.warning(self, f"Could not start {editor.name}", str(exc))
            return
        self._set_status(
            f"{editor.name} is opening {path} on {target.authority()}. It "
            "connects itself, so it asks for the key or password rather than "
            "taking this connection's."
        )

    def _open_local_in_editor(self) -> None:
        """Open the local selection - or the folder on show - in the editor."""
        editor = self._editor()
        if editor is None:
            self._no_editor_note()
            return
        selection = self._local.selection()
        paths = [self._local_child(name) for name, _is_dir in selection]
        if not paths and self._local.path:
            paths = [self._local.path]
        if not paths:
            self._set_status("There is nothing here to open.")
            return
        try:
            editors.open_paths(editor, paths)
        except OSError as exc:
            QMessageBox.warning(self, f"Could not start {editor.name}", str(exc))
            return
        what = paths[0] if len(paths) == 1 else f"{len(paths)} items"
        self._set_status(f"Opened {what} in {editor.name}.")

    def _remote_ssh_block(self) -> str:
        """Why the editor cannot open this connection's folders in place, or "".

        Said in full rather than by hiding the entry: "why is this greyed out"
        is a question with a real answer in every one of these cases, and two
        of them are answered by doing something the app cannot do for you.
        """
        if self._profile.kind != ConnectionKind.SFTP:
            return (
                "VS Code can only open a folder in place over SSH, and this is "
                f"an {self._profile.kind.value.upper()} connection. Opening a "
                "single file still works: it comes down as a copy and every "
                "save goes back up."
            )
        if self._profile.jump_profile_id or self._profile.proxy_command:
            return (
                "This connection is routed through a jump host or a proxy "
                "command, and there is no way to hand that to VS Code on a "
                "command line. Give the server a Host entry in ~/.ssh/config "
                "and open it from VS Code itself."
            )
        if not self._profile.host:
            return "This connection has no host name to give VS Code."
        return ""

    def _no_editor_note(self) -> None:
        QMessageBox.information(
            self,
            "No editor found",
            "Visual Studio Code, VS Code Insiders, Cursor, VSCodium and "
            "Windsurf were all looked for on this machine, and none of them "
            "is installed - or the one that is has no command line on PATH.\n\n"
            "Installing VS Code with its “Add to PATH” option ticked is "
            "enough. Settings ▸ File transfer picks between them when there "
            "is more than one.",
        )

    # ----- comparison ----------------------------------------------------
    def _on_compare(self, *, with_hashes: bool = True) -> None:
        if not self._require_connection():
            return
        if not self._local.path:
            return
        self._tool_progress.start("Comparing…")
        self._set_status("Comparing both sides…")
        self._compare_requested.emit(
            self._local.path, self._remote.path or "/", with_hashes, self._ignore_rules()
        )

    def _show_compare(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        self._diff_report = payload.get("report")
        self._diff_local = payload.get("local_dir", "")
        self._diff_remote = payload.get("remote_dir", "")
        self._apply_diff_marks()
        dialog = self._dialogs.get("compare")
        if isinstance(dialog, CompareDialog):
            dialog.set_report(payload)
            dialog.raise_()
            return
        dialog = CompareDialog({**payload, "dark": self._settings.dark_mode}, self)
        dialog.upload_requested.connect(self._upload_relative)
        dialog.download_requested.connect(self._download_relative)
        dialog.refresh_requested.connect(
            lambda hashes: self._on_compare(with_hashes=hashes)
        )
        self._dialogs["compare"] = dialog
        dialog.show()
        if self._diff_report is not None:
            self._set_status(self._diff_report.summary())

    def _apply_diff_marks(self) -> None:
        report = self._diff_report
        if report is None:
            return

        def local_rel(name: str):
            base = self._local.path
            if not base or not self._diff_local:
                return None
            full = os.path.join(base, name)
            rel = os.path.relpath(full, self._diff_local)
            return None if rel.startswith("..") else rel.replace("\\", "/")

        def remote_rel(name: str):
            base = self._remote.path
            if not base or not self._diff_remote:
                return None
            full = RemoteFS.join(base, name)
            prefix = self._diff_remote.rstrip("/") + "/"
            if full == self._diff_remote:
                return ""
            return full[len(prefix):] if full.startswith(prefix) else None

        self._local.set_diff(report, local_rel)
        self._remote.set_diff(report, remote_rel)

    def _upload_relative(self, relatives: object) -> None:
        """Upload files named relative to the compared local directory."""
        if not isinstance(relatives, list) or not self._require_connection():
            return
        base = self._diff_local or self._local.path
        items = [
            (os.path.join(base, rel.replace("/", os.sep)), False) for rel in relatives
        ]
        existing = [item for item in items if os.path.exists(item[0])]
        if not existing:
            self._set_status("Those files are no longer here.")
            return
        if not self._confirm_production(f"replace {len(existing)} file(s) on"):
            return
        self._upload_tree(
            existing,
            self._diff_remote or self._remote.path,
            flatten=base,
            origin="compare",
        )

    def _download_relative(self, relatives: object) -> None:
        if not isinstance(relatives, list) or not self._require_connection():
            return
        base = self._diff_remote or self._remote.path
        items = [(RemoteFS.join(base, rel), False) for rel in relatives]
        self._download_tree(items, self._diff_local or self._local.path, flatten=base)

    def _upload_tree(
        self, items, remote_dir: str, *, flatten: str = "", rules=None,
        quiet: bool = False, origin: str = "",
    ) -> None:
        """Send items, keeping their layout relative to ``flatten`` if given.

        ``quiet`` sends them without the remote pane following the transfer.
        Anything a trigger starts has to be quiet: nobody asked to be taken
        anywhere. The refresh when the queue drains still repaints whatever
        directory the user is actually in.

        ``origin`` names the trigger, so the queue can group the batch under
        it and say what started an upload nobody pressed a button for.
        """
        ignore = rules if rules is not None else self._ignore_rules()
        if not flatten:
            if quiet:
                # True: a trigger's target can be a folder the commit only
                # just added, which the upload has to make for itself.
                self._upload_quiet_requested.emit(
                    (items, ignore, origin), remote_dir, True
                )
            else:
                self._upload_requested.emit((items, ignore, origin), remote_dir)
            return
        groups = self._group_for_upload(items, remote_dir, flatten)
        if not groups:
            return
        self._upload_groups_requested.emit((groups, ignore, origin), remote_dir, quiet)

    @staticmethod
    def _group_for_upload(items, remote_dir: str, flatten: str) -> list:
        """(remote directory, [(local path, is_dir), ...]) for a tree push.

        Grouped by sub-directory so nested files land in the right place -
        but handed over in one go. Sending a group at a time made each its
        own queue, and a sync of a twenty-folder site then started, drained
        and reported twenty separate batches, re-listing the server and
        reloading the local pane after every one.
        """
        by_dir: dict[str, list[tuple[str, bool]]] = {}
        for path, is_dir in items:
            rel_dir = os.path.dirname(os.path.relpath(path, flatten))
            target = RemoteFS.join(remote_dir, rel_dir.replace("\\", "/")) if rel_dir else remote_dir
            by_dir.setdefault(target, []).append((path, is_dir))
        return list(by_dir.items())

    def _download_tree(self, items, local_dir: str, *, flatten: str = "") -> None:
        if not flatten:
            self._download_requested.emit((items, self._ignore_rules()), local_dir)
            return
        # Grouped by destination folder, then sent as one queue - see
        # _upload_tree for why a group at a time was the wrong shape. The
        # folders themselves are made on the worker thread with the rest.
        by_dir: dict[str, list[tuple[str, bool]]] = {}
        for path, is_dir in items:
            rel = path[len(flatten.rstrip("/")) + 1:] if path.startswith(flatten) else ""
            rel_dir = os.path.dirname(rel)
            problem = next(
                filter(None, map(localnames.problem, rel_dir.split("/"))), ""
            ) if rel_dir else ""
            if problem:
                self._set_status(f"Not downloaded: {rel} ({problem}).")
                continue
            target = os.path.join(local_dir, rel_dir.replace("/", os.sep)) if rel_dir else local_dir
            by_dir.setdefault(target, []).append((path, is_dir))
        if not by_dir:
            return
        self._download_groups_requested.emit(
            (list(by_dir.items()), self._ignore_rules(), "compare")
        )

    # ----- synced folders -------------------------------------------------
    # A synced folder is a local directory paired with a remote one and a
    # trigger. On save, each file goes up as soon as its size and timestamp stop
    # moving. On git commit, the whole folder is compared with the server and
    # brought into step - which is what a commit means: not "this file changed"
    # but "this tree is now the one I want deployed". Rules are stored per
    # connection and armed again when the tab is reopened, and every removal
    # they perform is confined to the folder the rule names.
    def _sync_rules(self) -> list[SyncRule]:
        return self._sync_store.for_profile(self._profile.id)

    def _rule(self, rule_id: str) -> SyncRule | None:
        """A stored rule, or a one-shot rule made for a single Sync now."""
        return self._sync_store.get(rule_id) or self._sync_transient.get(rule_id)

    def _armed_rules(self) -> set[str]:
        return set(self._sync_watchers) | set(self._git_watchers)

    def _rule_ignores(self, rule: SyncRule) -> IgnoreRules:
        """The ignore rules for one synced folder, read from that folder."""
        if not (rule.use_ignore_rules and self._settings.use_ignore_rules):
            return IgnoreRules.empty()
        return IgnoreRules.from_local_dir(
            rule.local, with_defaults=self._settings.ignore_defaults
        )

    def _sync_with_hashes(self) -> bool:
        """Whether an automatic sync should hash both sides.

        The old answer was "only when the server refuses to be given a
        timestamp", on the reasoning that uploads carry the local mtime over,
        so a preserved timestamp is as good as a digest and enormously
        cheaper. That reasoning has one hole, and it is a big one: it assumes
        the local mtime means "when this content was written". After a clone,
        a pull, a checkout or a fresh CI workspace it does not - git stamps
        every file it writes with *now*, so a colleague who pulls the same
        commit gets timestamps hours newer than the identical bytes on the
        server. Everything then reads as changed, every sync re-uploads the
        whole tree, and nothing about it looks like a bug from the inside.

        So content is the default and the timestamp shortcut is opt-in.

        The cost is smaller than it sounds even at its worst. With a shell the
        whole remote tree is digested by one command (see
        ``remote_exec.digest_tree``) - a round trip, not a download. Without
        one, hashing does mean reading every remote file - but the alternative
        is worse, not better: every file that only *looks* changed is uploaded,
        and shadow backups download the copy being replaced first, so the
        timestamp shortcut spends a download *and* an upload per file to avoid
        spending one download. It is still switchable for the case where
        neither is wanted and the timestamps really can be trusted.
        """
        if self._settings.sync_compare_hashes:
            return True
        return Capability.SET_MTIME not in self._capabilities

    # ----- arming and disarming -------------------------------------------
    def _start_sync_rules(self) -> None:
        for rule in self._sync_rules():
            self._start_sync_rule(rule)
        self._apply_sync_marks()

    def _start_sync_rule(self, rule: SyncRule) -> None:
        """Give one rule the watcher its trigger needs."""
        self._stop_sync_rule(rule.id)
        if not rule.mode.is_live:
            return
        if not os.path.isdir(rule.local):
            self._set_status(f"{rule.local} is not on this machine; sync idle.")
            return
        if rule.mode is SyncMode.ON_SAVE:
            watcher = DirectoryWatcher(
                rule.local,
                lambda changes, rid=rule.id: self._sync_changes.emit(rid, changes),
                rules=self._rule_ignores(rule),
                on_message=self.status_message.emit,
                recursive=rule.recursive,
            )
            watcher.start(prime=True)
            self._sync_watchers[rule.id] = watcher
            return
        watcher = GitCommitWatcher(
            rule.local,
            lambda event, rid=rule.id: self._sync_commit.emit(rid, event),
            on_message=self.status_message.emit,
        )
        if not watcher.valid:
            self._set_status(
                f"{rule.name} is not inside a git repository, so there are no "
                "commits to watch."
            )
            return
        watcher.start(prime=True)
        self._git_watchers[rule.id] = watcher

    def _stop_sync_rule(self, rule_id: str) -> None:
        watcher = self._sync_watchers.pop(rule_id, None)
        if watcher is not None:
            watcher.stop()
        git = self._git_watchers.pop(rule_id, None)
        if git is not None:
            git.stop()

    def _selected_local_dir(self) -> str:
        """The folder the sync commands act on: the one picked, or the one open."""
        selection = self._local.selection()
        folders = [name for name, is_dir in selection if is_dir]
        if len(folders) == 1:
            return self._local_child(folders[0])
        return self._local.path

    def _remote_target_for(self, local: str) -> str:
        """Where a local folder belongs on the server, from what is on screen."""
        remote_base = self._remote.path or self._profile.remote_dir.strip() or "/"
        base_local = self._local.path
        if not base_local or not local:
            return remote_base
        rel = os.path.relpath(local, base_local)
        if rel in (".", "") or rel.startswith(".."):
            return remote_base
        return RemoteFS.join(remote_base, rel.replace("\\", "/"))

    def _arm_sync(self, local: str, mode: SyncMode) -> None:
        """Mark a folder as synced, then bring it into step straight away."""
        if not local or not os.path.isdir(local):
            self._set_status("Pick a local folder to sync.")
            return
        rule = self._sync_store.find(self._profile.id, local)
        elsewhere = ""      # the pane's folder, when it is not the rule's own
        nested = [
            other
            for other in self._sync_rules()
            if other.local != local and other.covers(local) is False
            and _inside(other.local, local)
        ]
        if rule is None:
            remote = self._remote_target_for(local)
            if not remote:
                self._set_status("Connect first, so the folder has a server side.")
                return
            # A folder that already has synced folders under it is almost
            # always a site root: sync the loose files at the top and leave the
            # subfolders to the rules that already own them.
            rule = SyncRule(
                profile_id=self._profile.id,
                local=local,
                remote=remote,
                mode=mode,
                recursive=self._sync_recursive_default and not nested,
            )
        else:
            rule.mode = mode
            # Arming does not re-point a rule that already exists: a pane that
            # happens to be elsewhere must not silently move a working target.
            # Which one is kept is said outright below, because the difference
            # is otherwise discovered from the uploaded paths.
            implied = normalise_remote(self._remote_target_for(local))
            if implied and implied != rule.remote:
                elsewhere = implied
        rule = self._sync_store.put(rule)
        self._sync_transient.pop(rule.id, None)
        self._start_sync_rule(rule)
        self._apply_sync_marks()
        self._refresh_sync_dialog()
        if mode is SyncMode.ON_COMMIT and not describe_repo(rule.local):
            QMessageBox.information(
                self,
                "Not a git repository",
                f"{rule.local} is not inside a git work tree, so no commit can "
                "be seen from there. The folder is remembered - switch it to "
                "On save, or point it at a checkout.",
            )
            return
        repo = describe_repo(rule.local) if mode is SyncMode.ON_COMMIT else ""
        trigger = f"on each commit in {repo}" if repo else mode.label.lower()
        because = (
            f" - files in it only, since {len(nested)} folder(s) under it are "
            "synced in their own right"
            if nested and not rule.recursive
            else f" ({rule.scope})"
        )
        aside = (
            f" The pane is on {elsewhere}, but this rule keeps {rule.remote} - "
            "Sync ▸ Synced folders ▸ Manage synced folders… ▸ Server folder… "
            "changes it."
            if elsewhere
            else ""
        )
        self._set_status(
            f"Syncing {rule.local} to {rule.remote} {trigger}{because}.{aside}"
        )
        self.status_message.emit(f"{self._profile.label}: syncing {rule.name} {trigger}")
        self._sync_now(rule)

    def _stop_sync_folder(self, local: str) -> None:
        rule = self._sync_store.find(self._profile.id, local)
        if rule is None:
            return
        self._on_sync_forget(rule.id)

    def _on_sync_forget(self, rule_id: str) -> None:
        rule = self._sync_store.get(rule_id)
        self._stop_sync_rule(rule_id)
        self._sync_store.remove(rule_id)
        self._apply_sync_marks()
        self._refresh_sync_dialog()
        if rule is not None:
            self._set_status(f"Stopped syncing {rule.local}.")

    def _on_sync_mode_changed(self, rule_id: str, value: str) -> None:
        try:
            mode = SyncMode(value)
        except ValueError:
            return
        rule = self._sync_store.set_mode(rule_id, mode)
        if rule is None:
            return
        self._start_sync_rule(rule)
        self._apply_sync_marks()
        self._refresh_sync_dialog()
        self._set_status(f"{rule.name}: {rule.mode.label.lower()}.")

    def _toggle_sync_scope(self, local: str) -> None:
        """Flip whether a folder's rule reaches into its subfolders.

        With no rule on the folder yet this sets what the next one will be, so
        the choice can be made before arming rather than corrected after.
        """
        rule = self._sync_store.find(self._profile.id, local) if local else None
        if rule is None:
            self._sync_recursive_default = not self._sync_recursive_default
            scope = "with subfolders" if self._sync_recursive_default else (
                "the files in it only"
            )
            self._set_status(f"The next folder you sync will cover {scope}.")
            return
        self._on_sync_scope_changed(rule.id, not rule.recursive)

    def _on_sync_scope_changed(self, rule_id: str, recursive: bool) -> None:
        rule = self._sync_store.set_flag(rule_id, "recursive", recursive)
        if rule is None:
            return
        self._start_sync_rule(rule)   # the watcher has a different scope now
        self._apply_sync_marks()
        self._refresh_sync_dialog()
        self._set_status(f"{rule.name}: syncing {rule.scope}.")

    def _on_sync_edit_remote(self, rule_id: str) -> None:
        """Re-point one rule at another folder on the server.

        Opens the folder tree on the rule's current target, so the usual case -
        "this is one level too deep" - is a click on the parent.
        """
        rule = self._sync_store.get(rule_id)
        if rule is None or not self._require_connection():
            return
        self._open_folder_picker(
            rule.remote or "/",
            f"Where {rule.name} belongs on {self._profile.label}.",
            lambda path: self._apply_sync_remote(rule_id, path),
        )

    def _apply_sync_remote(self, rule_id: str, remote: str) -> None:
        before = self._sync_store.get(rule_id)
        was = before.remote if before is not None else ""
        rule = self._sync_store.set_remote(rule_id, remote)
        if rule is None:
            self._set_status("That folder cannot be used as a sync target.")
            return
        self._apply_sync_marks()
        self._refresh_sync_dialog()
        if rule.remote == was:
            self._set_status(f"{rule.name}: already syncing to {rule.remote}.")
            return
        self._set_status(
            f"{rule.name}: now syncing to {rule.remote} (was {was}). Nothing has "
            "been sent yet - use Sync now to bring the new folder into step."
        )
        self.status_message.emit(
            f"{self._profile.label}: {rule.name} now syncs to {rule.remote}"
        )

    def _on_sync_edit_local(self, rule_id: str) -> None:
        """Re-point one rule at another folder on this machine."""
        rule = self._sync_store.get(rule_id)
        if rule is None:
            return
        chosen = QFileDialog.getExistingDirectory(
            self, f"The local side of {rule.remote}", rule.local
        )
        if not chosen:
            return
        clash = self._sync_store.find(self._profile.id, chosen)
        if clash is not None and clash.id != rule.id:
            self._set_status(
                f"{clash.name} already syncs that folder, to {clash.remote}. "
                "Two rules on one folder would be ambiguous."
            )
            return
        was = rule.local
        updated = self._sync_store.set_local(rule_id, chosen)
        if updated is None:
            self._set_status("That folder cannot be used as a sync source.")
            return
        # The watcher was rooted at the old folder, so it has to be replaced.
        self._start_sync_rule(updated)
        self._apply_sync_marks()
        self._refresh_sync_dialog()
        self._set_status(
            f"Syncing {updated.local} to {updated.remote} (was {was})."
        )

    def _on_sync_removals_changed(self, rule_id: str, mirror: bool) -> None:
        rule = self._sync_store.set_flag(rule_id, "delete_remote", mirror)
        if rule is None:
            return
        self._refresh_sync_dialog()
        state = "mirrored" if mirror else "left alone"
        self._set_status(f"{rule.name}: removals are {state}.")

    # ----- running a sync -------------------------------------------------
    def _sync_folder_now(self, local: str) -> None:
        """Reconcile a folder once, whether or not it is armed."""
        if not local or not os.path.isdir(local):
            self._set_status("Pick a local folder to sync.")
            return
        rule = self._sync_store.find(self._profile.id, local)
        if rule is None:
            rule = SyncRule(
                profile_id=self._profile.id,
                local=local,
                remote=self._remote_target_for(local),
                mode=SyncMode.OFF,
            )
            self._sync_transient[rule.id] = rule
        self._sync_now(rule)

    def _on_sync_current_now(self) -> None:
        self._sync_folder_now(self._selected_local_dir())

    def _sync_all_now(self) -> None:
        for rule in self._sync_rules():
            self._sync_now(rule)

    def _guessing_deploy(self, rule_id: str) -> bool:
        """Whether the scan asked for this folder is a deploy reading file sizes."""
        deploy = self._deploys.get(self._deploy_scans.get(rule_id, ""))
        return deploy is not None and deploy.guessing

    def _sync_now(self, rule: SyncRule | None) -> bool:
        """Ask for a full comparison of one synced folder.

        True only when a scan was actually requested - a commit deploy that
        needs the comparison must know, or it would wait for a result that is
        never coming while holding the server's lock.
        """
        if rule is None or self._closing:
            return False
        if not os.path.isdir(rule.local):
            self._set_status(f"{rule.local} is not on this machine any more.")
            return False
        if not self._connected:
            self._sync_pending.add(rule.id)
            entry = self._activity_events.get(rule.id)
            if entry is not None:
                self._activity().set_outcome(
                    entry, "waiting for the connection…", kind="info"
                )
            self._set_status(f"{rule.name}: will sync once the connection is up.")
            return False
        if rule.id in self._sync_running:
            return False
        self._sync_running.add(rule.id)
        # A deploy that is guessing which commit the server is at wants the
        # listing only: sizes cost a request per folder, content a download
        # per file.
        guessing = self._guessing_deploy(rule.id)
        hashes = False if guessing else self._sync_with_hashes()
        self._tool_progress.start(f"Syncing {rule.name}…")
        # Say which comparison is about to run, because the two feel completely
        # different: on a server with no shell, hashing reads every remote file
        # and a first sync of a big tree is not quick. Better said up front
        # than diagnosed as a hang.
        how = "by content"
        if guessing:
            how = "by file size only (nothing is downloaded)"
        elif hashes and Capability.EXEC not in self._capabilities:
            how = "by content (reading every file - this server cannot hash)"
        elif not hashes:
            how = "by size and time"
        self._set_status(f"{rule.name}: comparing with {rule.remote}, {how}…")
        self._sync_scan_requested.emit(
            rule.local,
            rule.remote,
            hashes,
            self._rule_ignores(rule),
            rule.id,
            rule.recursive,
        )
        return True

    def _flush_pending_syncs(self) -> None:
        """Run the syncs whose trigger fired while the connection was down.

        Commits go through the deploy gate like any other: a full comparison
        here would upload the whole working folder, and if a colleague
        deployed in the meantime that is exactly how the server gets rolled
        back. Saves are still compared in full.
        """
        waiting, self._sync_pending = sorted(self._sync_pending), set()
        for rule_id in waiting:
            if rule_id in self._deploy_offline:
                continue  # its commit deploy below covers it
            self._sync_now(self._rule(rule_id))
        offline, self._deploy_offline = list(self._deploy_offline.values()), {}
        for deploy in offline:
            self._begin_deploy(deploy)

    def _on_sync_changes(self, rule_id: str, changes: object) -> None:
        """A synced folder in on-save mode saw files settle on disk."""
        rule = self._rule(rule_id)
        if rule is None or not isinstance(changes, list) or not changes:
            return
        if rule.covers(self._local.path):
            self._load_local(self._local.path)
        # Folders can be nested - a repository synced whole, one of its
        # directories synced somewhere else - and both watchers see the same
        # save. The innermost rule owns it, so the file goes up once.
        changes = [
            change for change in changes if self._owns_change(rule, change.path)
        ]
        if not changes:
            return
        uploads = [
            change
            for change in changes
            if change.kind in (ChangeKind.ADDED, ChangeKind.MODIFIED)
            and os.path.isfile(change.path)
        ]
        removals = (
            [change for change in changes if change.kind is ChangeKind.REMOVED]
            if rule.delete_remote
            else []
        )
        if not uploads and not removals:
            return
        if not self._connected:
            self._sync_pending.add(rule.id)
            self._sync_quiet.add(rule.id)
            self._set_status(
                f"{rule.name}: {summarise(changes)} - waiting for the connection."
            )
            return
        if self._is_production and self._settings.production_guard:
            # Uploading to production the moment a file is saved is exactly the
            # accident this guard exists for, so it asks once per batch. Saying
            # no pauses the rule rather than dropping it.
            what = f"sync {len(uploads)} change(s) and {len(removals)} removal(s) to"
            if not self._confirm_production(what):
                self._sync_store.set_mode(rule.id, SyncMode.OFF)
                self._stop_sync_rule(rule.id)
                self._apply_sync_marks()
                self._refresh_sync_dialog()
                self._set_status(f"{rule.name}: sync paused.")
                return
        log = self._activity()
        entry = log.log_event(
            f"Save - {rule.name}", detail=summarise(changes)
        )
        if uploads:
            log.add_files(
                entry,
                [
                    (change.path, local_relative(rule.local, change.path))
                    for change in uploads
                ],
            )
            self._upload_tree(
                [(change.path, False) for change in uploads],
                rule.remote,
                flatten=rule.local,
                rules=self._rule_ignores(rule),
                quiet=True,
                origin="save",
            )
        gone = [rule.remote_for(change.path) for change in removals]
        gone = [path for path in gone if path and path != rule.remote]
        if gone:
            log.add_notes(entry, gone, outcome="removal requested")
            # A watched removal is unambiguous - the file was there and the user
            # deleted it - so this one does not stop to ask.
            self._sync_delete_requested.emit(gone)
        self._set_status(
            f"{rule.name}: {summarise(changes)} → {rule.remote}"
        )

    def _owns_change(self, rule: SyncRule, path: str) -> bool:
        """Whether this rule, not a deeper one, is the one to act on a path."""
        if not rule.owns(path):
            return False  # below a files-only rule: not this rule's business
        owner = self._sync_store.owner(self._profile.id, path)
        if owner is None or owner.id == rule.id or not owner.mode.is_live:
            return True
        return len(owner.local) <= len(rule.local)

    def _on_sync_commit(self, rule_id: str, event: object) -> None:
        """A synced folder in on-commit mode saw its repository move.

        The commit itself says which files it changed, so those are what goes
        up - re-scanning a whole site against the server for every commit took
        minutes on big trees, and its removal pass kept tripping over files
        that only ever existed on the server (logs, caches, uploads). The full
        comparison remains the fallback for when git cannot answer.

        What changed with deploy markers: the diff is taken from the commit the
        *server* says it is at, not from this copy's previous HEAD, and a
        commit the server's history is not part of is refused - see
        _begin_deploy.
        """
        rule = self._rule(rule_id)
        if rule is None:
            return
        self._request_deploy_status()  # the server is now one commit behind
        detail = event.describe() if isinstance(event, CommitEvent) else ""
        headline = f"{rule.name}: commit {detail}" if detail else f"{rule.name}: commit"
        self._set_status(f"{headline} - syncing…")
        self.status_message.emit(f"{self._profile.label}: {headline}")
        if not isinstance(event, CommitEvent):
            self._activity_events[rule_id] = self._activity().log_event(
                f"Commit - {rule.name}", detail="HEAD moved - comparing…"
            )
            self._sync_now(rule)
            return
        self._begin_deploy(
            _Deploy(
                rule_id=rule.id,
                repo=find_repo(rule.local) or rule.local,
                old=event.old,
                new=event.new,
                branch=event.branch if event.ref else "",
                detail=detail,
            )
        )

    # ----- commit deploys ----------------------------------------------------
    # One pipeline for every commit that goes to a server: an armed rule's
    # commit, a push from the commit offer, a retry and "Deploy anyway".
    #
    #   gate    the worker reads the server's marker and takes its lock
    #   plan    git says how the commit stands against the marker, and what
    #           changed since - since the *marker*, not since this copy's last
    #           HEAD, so a pull deploys nothing twice and missed commits are
    #           caught up
    #   send    the files go through the queue as one batch the worker tracks
    #   finish  removals, then the new marker, then the lock is let go
    #
    # Whatever happens in between - a "no" at the production guard, a commit
    # that would roll the server back, a failed upload - goes through
    # _finish_deploy, which always lets the lock go. See deploymarker.py.
    def _begin_deploy(self, deploy: _Deploy) -> None:
        rule = self._rule(deploy.rule_id)
        if rule is None or self._closing:
            return
        log = self._activity()
        if deploy.entry is None:
            title = f"Commit - {rule.name}"
            if deploy.force:
                title = f"Deploy anyway - {rule.name}"
            elif deploy.unchecked:
                title = f"Deploy without checking - {rule.name}"
            deploy.entry = log.log_event(title, detail=deploy.detail or deploy.new[:8])
        if not self._connected:
            earlier = self._deploy_offline.get(rule.id)
            if earlier is not None:
                # A first deploy (no marker yet) diffs from the oldest HEAD
                # nothing has been sent from; with a marker it does not matter.
                deploy.old = earlier.old or deploy.old
                log.set_outcome(earlier.entry, "superseded by a newer commit", kind="info")
            self._deploy_offline[rule.id] = deploy
            log.set_outcome(deploy.entry, "waiting for the connection…", kind="info")
            self._set_status(f"{rule.name}: will deploy once the connection is up.")
            return
        root = rule.remote
        deploy.remote = root
        if root in self._deploy_roots:
            key = (root, rule.id)
            waiting = self._deploy_waiting.get(key)
            if waiting is not None:
                deploy.old = waiting.old or deploy.old
                log.set_outcome(waiting.entry, "superseded by a newer commit", kind="info")
            self._deploy_waiting[key] = deploy
            log.set_outcome(
                deploy.entry, "waiting for the deploy before it to finish…", kind="info"
            )
            return
        self._deploys[deploy.token] = deploy
        self._deploy_roots[root] = deploy.token
        if deploy.unchecked:
            deploy.how = deploymarker.UNGATED
            self._plan_deploy(deploy)
            return
        log.set_outcome(deploy.entry, "checking what the server has…")
        self._deploy_gate_requested.emit(
            deploy.token,
            {
                "root": root,
                "lock": deploymarker.my_lock(deploy.new, session=self._deploy_session),
                "break_lock": deploy.break_lock,
                "break_expect": deploy.break_expect,
            },
        )

    def _on_deploy_gate(self, token: str, gate: object) -> None:
        """The server's marker has been read and its lock taken - or not."""
        if not isinstance(gate, deploymarker.Gate):
            gate = deploymarker.Gate(error="the server did not answer")
        deploy = self._deploys.get(token)
        if deploy is None:
            return
        deploy.lock_held = gate.locked
        deploy.marker = gate.marker
        rule = self._rule(deploy.rule_id)
        if rule is None or self._closing:
            self._finish_deploy(deploy, "the folder is no longer synced", kind="cancelled")
            return
        if gate.error and gate.lock_refused:
            # The folder is there and has no marker, but this server will not
            # create the lock - some FTP servers refuse dotfile names. Markers
            # cannot work here at all, so it deploys as before they existed
            # and writes none.
            deploy.how = deploymarker.UNGATED
            self._ungated_rules.add(rule.id)
            self._activity().add_notes(
                deploy.entry,
                [f"This server would not create the deploy lock: {gate.error}"],
                outcome="deploying without it",
            )
            self._plan_deploy(deploy)
            return
        if gate.error:
            # Anything else - a marker that is there but could not be read, a
            # connection that would not open - stops here. Carrying on blind
            # is exactly the rollback the marker is there to prevent.
            self._deploy_unchecked_offer(deploy, rule, gate.error)
            return
        if not gate.locked:
            holder = gate.holder or deploymarker.LockInfo()
            if holder.held_by(self._deploy_session) and not deploy.break_lock:
                # Left by a deploy this session lost track of - a dropped
                # connection mid-deploy. It is this app's to take back: that
                # lock, and only if it is still the one there.
                self._close_deploy(deploy)
                self._begin_deploy(
                    deploy.again(break_lock=True, break_expect=holder, entry=deploy.entry)
                )
                return
            self._deploy_contended(deploy, rule, holder)
            return
        self._ungated_rules.discard(rule.id)
        self._plan_deploy(deploy)

    def _deploy_contended(
        self, deploy: _Deploy, rule: SyncRule, holder: deploymarker.LockInfo
    ) -> None:
        """Someone else is deploying into this folder right now."""
        who = holder.describe()
        self._close_deploy(
            deploy, f"not deployed - {who} is deploying here", kind="cancelled"
        )
        text = (
            f"{rule.name}: commit {deploy.new[:8]} was not deployed - "
            f"{who} is deploying to {deploy.remote} right now."
        )
        actions = [("Try again", lambda d=deploy: self._begin_deploy(d.again()))]
        mine = bool(holder.by) and holder.by == deploymarker.who()
        if holder.stale() or mine:
            if holder.stale():
                text += (
                    " That deploy has not finished for a long time; the app "
                    "that started it may have crashed."
                )
            else:
                text += (
                    " The lock names you and this computer - left by Sitekeeper "
                    "closing mid-deploy, or held by another tab right now."
                )
            # Only the lock described above: if it changes hands before the
            # click, the gate leaves the new one alone and says who has it.
            actions.append(
                (
                    "Break the lock and deploy",
                    lambda d=deploy, h=holder: self._begin_deploy(
                        d.again(break_lock=True, break_expect=h)
                    ),
                )
            )
        else:
            text += " Try again once theirs is done."
        self._notice.show_notice(text, actions)
        self._set_status(f"{rule.name}: {who} is deploying here; yours waits.")

    def _deploy_unchecked_offer(self, deploy: _Deploy, rule: SyncRule, error: str) -> None:
        """The server could not be checked: say so, and let the user decide."""
        self._close_deploy(
            deploy, f"not deployed - could not check the server: {error}", kind="failed"
        )
        self._notice.show_notice(
            f"{rule.name}: commit {deploy.new[:8]} was not deployed - Sitekeeper "
            f"could not check which commit {deploy.remote} is at ({error}). "
            "Deploying without that check could put older files back over "
            "someone else's.",
            [
                ("Try again", lambda d=deploy: self._begin_deploy(d.again())),
                (
                    "Deploy without checking",
                    lambda d=deploy: self._begin_deploy(d.again(unchecked=True)),
                ),
            ],
        )
        self._set_status(f"{rule.name}: not deployed - could not check the server.")

    def _plan_deploy(self, deploy: _Deploy) -> None:
        """Ask git how the commit stands against the marker, off the GUI thread."""
        self._activity().set_outcome(deploy.entry, "reading the commit…")
        token = deploy.token
        repo, old, new, marker = deploy.repo, deploy.old, deploy.new, deploy.marker
        how, force = deploy.how, deploy.force
        rule = self._rule(deploy.rule_id)
        folder = rule.local if rule is not None else ""
        # Only a folder set to deploy on commit is made to match the server
        # when it has no record. One commit pushed from the offer strip into a
        # folder nothing is syncing stays that commit.
        # No marker means nobody has recorded what the server holds. A commit
        # deploy then trusts that it has everything up to the HEAD this copy
        # was at before the commit, sends the commit, and records it - which is
        # what makes the next deploy a plain diff. Only a deploy that does not
        # know that HEAD (Deploy status) has to find out what the server holds.
        first_mode = deploy.first_mode
        trust = first_mode == "assume" or (first_mode == "" and bool(old))
        compare_first = (
            rule is not None and rule.mode is SyncMode.ON_COMMIT and not trust
        )
        # The comparison's own rules: a file they leave out never goes up, so
        # it cannot make what is sent differ from the commit.
        ignores = self._rule_ignores(rule) if rule is not None else None

        def measure() -> None:
            # git on a network drive can take a moment, and this is up to
            # four git calls: whether the marker's commit is here, the two
            # ancestry checks, the diff and the subject.
            relation = how or deploymarker.relation(repo, marker, new)
            action, base = deploymarker.decide(
                relation, marker=marker, old=old, force=force,
                compare_first=compare_first,
            )
            changes = (
                commit_changes(repo, base, new)
                if action == deploymarker.DEPLOY
                else None
            )
            # A comparison uploads what is on disk, which is the commit only
            # when nothing under the folder is uncommitted. Asked here, off
            # the GUI thread, and only when a comparison is what will run.
            compares = action == deploymarker.FULL or (
                action == deploymarker.DEPLOY and changes is None
            )
            state = folder_changes(repo, folder, ignores) if compares else None
            self._deploy_plan_ready.emit(
                token,
                {
                    "how": relation,
                    "action": action,
                    "base": base,
                    "changes": changes,
                    "dirty": (state.dirty if state is not None else None)
                    if compares else [],
                    "gitignored": state.ignored if state is not None else [],
                    "subject": commit_subject(repo, new) or "",
                },
            )

        threading.Thread(target=measure, name="deploy-plan", daemon=True).start()

    def _on_deploy_plan(self, token: str, plan: object) -> None:
        deploy = self._deploys.get(token)
        if deploy is None or not isinstance(plan, dict):
            return
        rule = self._rule(deploy.rule_id)
        if rule is None or self._closing:
            self._finish_deploy(deploy, "the folder is no longer synced", kind="cancelled")
            return
        deploy.how = str(plan.get("how", ""))
        deploy.subject = str(plan.get("subject") or "") or deploy.detail
        action = plan.get("action")
        live = deploy.marker
        if action == deploymarker.SKIP:
            said = live.describe() if live is not None else deploy.new[:8]
            self._finish_deploy(deploy, f"already live - {said}", kind="info")
            self._set_status(f"{rule.name}: already on the server - {said}.")
            return
        if action == deploymarker.BLOCK:
            reason = deploymarker.block_reason(deploy.how, live)
            self._finish_deploy(
                deploy, "not deployed - it would roll the server back", kind="failed"
            )
            self._show_deploy_blocked(deploy, rule, reason)
            return
        changes = plan.get("changes")
        if action == deploymarker.FULL or not isinstance(changes, list):
            # The server has no marker, or git cannot say what changed since
            # its commit: the whole folder is compared with the server instead.
            # It happens under this deploy's lock, as one tracked batch, so
            # the marker can be written when it lands - see _compare_for_deploy.
            dirty = plan.get("dirty")
            deploy.markable = dirty == []
            if dirty is None:
                deploy.unmarked = (
                    "git could not say whether the folder has uncommitted changes"
                )
            elif dirty:
                deploy.unmarked = (
                    f"there are uncommitted changes in {rule.local}; "
                    "commit or stash them and deploy again"
                )
            # No marker, and nothing to trust it up to (no previous HEAD, or git
            # cannot diff from it): the server's file sizes will say which commit
            # it is at (see deployguess). The whole folder is read by content only
            # when asked for, or when they cannot.
            guess = deploy.how == deploymarker.FIRST and not deploy.first_mode
            gitignored = plan.get("gitignored") or []
            if gitignored and not guess:
                # Not a reason to withhold the marker - no commit will ever
                # hold these, and later deploys leave them be - but the
                # comparison sends them, so say which.
                shown = list(gitignored[:20])
                if len(gitignored) > len(shown):
                    shown.append(f"… and {len(gitignored) - len(shown)} more")
                self._activity().add_notes(
                    deploy.entry,
                    shown,
                    outcome="git ignores these, but this folder's rules do not: "
                    "the comparison sends them if they differ",
                )
            self._compare_for_deploy(deploy, rule, guess=guess)
            return
        base = str(plan.get("base") or "")
        if live is not None and base == live.commit and base != deploy.old:
            self._activity().add_notes(
                deploy.entry,
                [f"Everything since {live.describe()}"],
                outcome="what the server had",
            )
        elif live is None and base and deploy.how == deploymarker.FIRST:
            deploy.trusted = base
            self._activity().add_notes(
                deploy.entry,
                [
                    "The server has no record of a commit, so it is taken to have "
                    f"everything up to {base[:8]}, the HEAD before this commit."
                ],
                outcome="trusting what is on the server",
            )
        self._send_deploy(deploy, rule, changes)

    def _send_deploy(self, deploy: _Deploy, rule: SyncRule, changes: list) -> None:
        """git named the files; send exactly those, as one tracked batch."""
        uploads, removals = self._commit_targets(
            rule, deploy.repo, changes, self._rule_ignores(rule)
        )
        if not rule.delete_remote:
            removals = []  # the rule never deletes; the marker still advances
        self._send_targets(deploy, rule, uploads, removals)

    def _compare_for_deploy(
        self, deploy: _Deploy, rule: SyncRule, *, guess: bool = False
    ) -> None:
        """Compare the whole folder with the server, under this deploy's lock.

        ``guess`` reads only the server's file sizes, to work out which commit
        it is at (_guess_deploy_base) instead of comparing content.

        Used when there is nothing to diff from: no marker on the server (what
        it holds is unknown - an earlier deploy may have died half way), or git
        cannot list the changes. The scan is tagged with the deploy's token so
        _on_sync_scan hands its result back here, where it goes out as the
        tracked batch and the marker is written once it has landed.
        """
        deploy.compared = not guess
        deploy.guessing = guess
        self._deploy_scans[rule.id] = deploy.token
        if rule.id in self._sync_running:
            # A comparison of this folder is already running - a plain sync,
            # or one a deploy that has since gone asked for. It began before
            # this deploy held the lock, so what it saw of the server may be
            # out of date: once it ends, a fresh one runs for this deploy.
            self._deploy_rescan.add(rule.id)
            self._activity().set_outcome(
                deploy.entry,
                "waiting for the comparison already running on this folder…",
            )
            return
        self._activity().set_outcome(
            deploy.entry,
            "reading the file sizes on the server…"
            if guess
            else "comparing the whole folder with the server…",
        )
        if not self._sync_now(rule):
            self._deploy_scans.pop(rule.id, None)
            self._finish_deploy(
                deploy, "could not start the comparison", kind="failed"
            )

    def _guess_deploy_base(self, deploy: _Deploy, rule: SyncRule, report) -> None:
        """The server's file sizes are in: which commit do they say it is at?"""
        remote, local = report.remote, report.local
        problems = []
        if getattr(remote, "truncated", False) or getattr(local, "truncated", False):
            problems.append("the folder has more files than one listing reads")
        if getattr(remote, "errors", None):
            problems.append(f"{len(remote.errors)} path(s) on the server could not be read")
        if any(info.size is None for info in remote.files.values()):
            problems.append("the server does not say how big its files are")
        if problems:
            self._deploy_guess_failed(deploy, rule, "; ".join(problems))
            return
        server = {rel: info.size for rel, info in remote.files.items()}
        local_sizes = {rel: info.size for rel, info in local.files.items()}
        ignores = self._rule_ignores(rule)
        repo, folder, new, token = deploy.repo, rule.local, deploy.new, deploy.token
        recursive = rule.recursive
        self._activity().set_outcome(
            deploy.entry, "matching the server's files to your recent commits…"
        )
        beat = self._note_deploy_progress  # git on a network drive is slow, not stuck

        def work() -> None:
            payload: dict = {}
            try:
                guess = deployguess.guess_base(
                    repo, folder, new, server, local_sizes, ignores,
                    recursive=recursive, on_progress=beat,
                )
                payload["guess"] = guess
                if guess.found:
                    payload["changes"] = commit_changes(repo, guess.base, new)
                    payload["subject"] = commit_subject(repo, guess.base) or ""
            except Exception as exc:  # a lock is held: whatever happens must answer
                payload["guess"] = deployguess.Guess(
                    deployguess.NO_GIT, why=str(exc) or exc.__class__.__name__
                )
            self._deploy_guess_ready.emit(token, payload)

        threading.Thread(target=work, name="deploy-guess", daemon=True).start()

    def _on_deploy_guess(self, token: str, payload: object) -> None:
        """Which commit the server looks like it is at: send what came after."""
        deploy = self._deploys.get(token)
        if deploy is None or not isinstance(payload, dict):
            return
        rule = self._rule(deploy.rule_id)
        if rule is None or self._closing:
            self._finish_deploy(deploy, "the folder is no longer synced", kind="cancelled")
            return
        guess = payload.get("guess")
        if not isinstance(guess, deployguess.Guess) or not guess.found:
            self._deploy_guess_failed(
                deploy, rule, getattr(guess, "why", "") or "git gave no answer"
            )
            return
        changes = payload.get("changes")
        if not isinstance(changes, list):
            self._deploy_guess_failed(
                deploy, rule, "git could not list what changed since that commit"
            )
            return
        deploy.guessed = guess.base
        known = {path for _status, path in changes}
        extra = [("M", path) for path in guess.drift if path not in known]
        said = f"{guess.base[:8]} {payload.get('subject') or ''}".strip()
        lines = [
            f"The server has no record, but its files are those of {said}.",
            f"Matched by the size of {guess.compared} file(s) that differ between "
            f"your last {guess.window} commits; nothing was downloaded.",
        ]
        if extra:
            lines.append(
                f"{len(extra)} more file(s) here are not what the server has, "
                "and are sent too."
            )
        self._activity().add_notes(
            deploy.entry, lines,
            outcome=f"the server looks like it is at {guess.base[:8]}",
        )
        self._send_deploy(deploy, rule, list(changes) + extra)

    def _deploy_guess_failed(self, deploy: _Deploy, rule: SyncRule, why: str) -> None:
        """The sizes could not say which commit: nothing is sent, and the user chooses.

        Reading every file is what a first deploy used to do unasked, and what
        no one should wait for without being told - so it is an answer, not
        the fallback.
        """
        self._finish_deploy(
            deploy,
            f"nothing sent - could not tell which commit the server is at ({why})",
            kind="failed",
        )
        actions = [
            (
                "Compare everything (reads every file)",
                lambda d=deploy: self._begin_deploy(d.again(first_mode="compare")),
            )
        ]
        if deploy.old and deploy.old != deploy.new:
            actions.append(
                (
                    f"Assume it is at {deploy.old[:8]}",
                    lambda d=deploy: self._begin_deploy(d.again(first_mode="assume")),
                )
            )
        self._notice.show_notice(
            f"{rule.name}: commit {deploy.new[:8]} was not deployed - Sitekeeper "
            f"could not tell which commit {deploy.remote} has: {why}. Nothing "
            "was sent.",
            actions,
        )
        self._set_status(f"{rule.name}: not deployed - the server's commit is unknown.")

    def _report_targets(self, rule: SyncRule, report) -> tuple[list[str], list[str]]:
        """(local files to upload, remote paths to remove) from a comparison."""
        uploads = [
            os.path.join(rule.local, rel.replace("/", os.sep))
            for rel in report.to_upload()
        ]
        uploads = [path for path in uploads if os.path.isfile(path)]
        removals = self._removal_paths(rule, report) if rule.delete_remote else []
        if getattr(getattr(report, "local", None), "truncated", False):
            # The walk of this computer stopped at its file limit, so every
            # file past it looks "only on the server". Removing those would
            # delete files that exist here.
            removals = []
        return uploads, removals

    def _withhold_marker(self, deploy: _Deploy, reason: str) -> None:
        """This deploy still runs, but will not claim the server is at the commit."""
        deploy.markable = False
        deploy.unmarked = f"{deploy.unmarked}; also {reason}" if deploy.unmarked else reason

    def _on_deploy_scan(self, token: str, rule: SyncRule | None, report: object) -> None:
        """The comparison a deploy asked for came back."""
        deploy = self._deploys.get(token)
        if deploy is None:
            return  # the deploy was abandoned meanwhile; the result is moot
        if rule is None or self._closing:
            self._finish_deploy(deploy, "the folder is no longer synced", kind="cancelled")
            return
        if report is None:
            self._finish_deploy(deploy, "the comparison returned nothing", kind="failed")
            return
        if deploy.guessing:
            deploy.guessing = False
            self._guess_deploy_base(deploy, rule, report)
            return
        gaps = deploystatus.comparison_gaps(report)
        if gaps:
            self._withhold_marker(deploy, gaps)
        uploads, removals = self._report_targets(rule, report)
        self._send_targets(deploy, rule, uploads, removals)

    def _send_targets(
        self, deploy: _Deploy, rule: SyncRule, uploads: list[str], removals: list[str]
    ) -> None:
        """Send these files as one tracked batch, then finish: removals, marker, lock.

        The targets come from git's list of changed files, or from a comparison
        of the whole folder; everything after that - the production guard, the
        removal question, the log, the batch - is the same.
        """
        ignores = self._rule_ignores(rule)
        log = self._activity()
        entry = deploy.entry
        looked = deploy.compared or bool(deploy.guessed)
        if not uploads and not removals:
            if looked and deploy.lock_held:
                # Said once the server has answered (_on_deploy_finished):
                # the last look at git before marking can still withhold the
                # marker, and the log must not claim otherwise.
                outcome = None
            elif looked:
                outcome = "already in step with the server"
            else:
                outcome = "nothing in the commit touches this folder"
            self._finish_deploy(deploy, outcome, kind="info", mark=True)
            self._set_status(
                f"{rule.name}: "
                + (
                    f"already in step with {rule.remote}."
                    if looked
                    else "the commit changed nothing under this folder."
                )
            )
            return
        what = (
            f"sync {len(uploads)} file(s) and {len(removals)} removal(s) "
            "from this commit to"
        )
        if not self._confirm_production(what):
            self._finish_deploy(deploy, "stopped at the production guard", kind="cancelled")
            return
        removing = bool(removals)
        if deploy.compared and removals:
            # A comparison cannot tell "you deleted this" from "the server
            # wrote this" (uploads, logs, caches): the usual question, with
            # the folder's remembered answer, before anything is removed.
            removing = self._confirm_removals(rule, removals)
        elif len(removals) > _BULK_REMOVAL:
            # A checkout or reset moves HEAD too, and can "delete" thousands
            # of files; that much removal is worth a question even here.
            removing = self._confirm_removals(rule, removals)
        if removals:
            shown = removals[:20]
            if len(removals) > len(shown):
                shown = shown + [f"… and {len(removals) - len(shown)} more"]
            left = "left alone"
            if deploy.compared:
                left = "left alone - kept on the server, and not asked about again"
            log.add_notes(
                entry,
                shown,
                outcome="removal requested" if removing else left,
            )
        deploy.removals = removals if removing else []
        # Files git deleted that the user chose to keep leave the server short
        # of this commit, so it is not marked: the next commit diffs from the
        # older marker and asks about them again. A comparison is different:
        # what it would remove is whatever only the server has - uploads,
        # logs, caches - and keeping those is the usual answer, not a gap.
        # Holding the marker back for them would re-compare the whole folder
        # on every commit and ask the same question each time.
        deploy.complete = removing or not removals or deploy.compared
        if uploads:
            deploy.uploads = len(uploads)
            log.add_files(
                entry,
                [(path, local_relative(rule.local, path)) for path in uploads],
            )
            groups = self._group_for_upload(
                [(path, False) for path in uploads], rule.remote, rule.local
            )
            self._deploy_upload_requested.emit(
                deploy.token,
                (groups, ignores, origin_with_note("git", deploy.subject)),
                rule.remote,
            )
        else:
            self._finish_deploy(
                deploy, None, removals=deploy.removals, mark=deploy.complete
            )
        parts = []
        if uploads:
            parts.append(f"uploading {len(uploads)} file(s)")
        if removing:
            parts.append(f"removing {len(removals)} item(s)")
        elif removals:
            parts.append(f"leaving {len(removals)} removal(s) alone")
        self._set_status(f"{rule.name}: " + ", ".join(parts) + ".")

    def _on_deploy_batch_done(self, token: str, summary: object) -> None:
        """Every file of a deploy has finished one way or another."""
        deploy = self._deploys.get(token)
        if deploy is None:
            return
        values = summary if isinstance(summary, dict) else {}
        problems = []
        if values.get("error"):
            problems.append(str(values["error"]))
        if values.get("failed"):
            problems.append(f"{len(values['failed'])} failed")
        if values.get("cancelled"):
            problems.append("cancelled")
        if values.get("kept"):
            problems.append(f"{len(values['kept'])} kept by the overwrite setting")
        if values.get("unsent"):
            problems.append(f"{len(values['unsent'])} not sent")
        if problems:
            # Neither removals nor a marker: the server is not at this commit.
            # The next deploy starts again from the marker that is there.
            self._finish_deploy(
                deploy,
                "not marked as deployed - " + ", ".join(problems)
                + "; the next commit sends these again",
                kind="failed",
            )
            return
        self._finish_deploy(
            deploy, None, removals=deploy.removals, mark=deploy.complete
        )

    def _finish_deploy(
        self,
        deploy: _Deploy,
        outcome: str | None,
        *,
        kind: str = "",
        removals: list | None = None,
        mark: bool = False,
    ) -> None:
        """End a deploy on the server: removals, the marker, the lock.

        ``outcome`` None means "say what the server ended up with" once the
        worker has answered. ``mark`` writes the marker, and only for a deploy
        that holds the lock - an ungated deploy never claims a commit.
        """
        if (
            mark and (deploy.compared or deploy.guessed) and deploy.lock_held
            and deploy.markable and not deploy.rechecked
        ):
            self._recheck_then_finish(deploy, outcome, kind, removals)
            return
        deploy.outcome = (outcome, kind)
        marker = None
        if mark and deploy.lock_held and deploy.markable:
            marker = deploymarker.DeployMarker(
                commit=deploy.new,
                branch=deploy.branch,
                by=deploymarker.who(),
                at=deploymarker.now_iso(),
                app=f"Sitekeeper {__version__}",
                note=(
                    f"first deploy: the server's files matched {deploy.guessed[:8]} by size"
                    if deploy.guessed
                    else f"first deploy: the server was taken to be at {deploy.trusted[:8]}"
                    if deploy.trusted
                    else ""
                ),
            )
        removals = list(removals or [])
        if not (deploy.lock_held or removals or marker is not None):
            self._close_deploy(deploy, outcome, kind=kind)
            return
        if not self._connected:
            # The lock stays behind on the server. This session will take it
            # back on its next deploy; anyone else sees it go stale.
            self._close_deploy(
                deploy, (outcome or "deployed") + " - connection lost", kind="failed"
            )
            return
        self._deploy_finish_requested.emit(
            deploy.token,
            {
                "root": deploy.remote,
                "removals": removals,
                "marker": marker,
                "release": deploy.lock_held,
                # Lets the server side see a lock broken meanwhile, and then
                # remove, mark and release nothing (deploymarker.close_gate).
                "owner": self._deploy_session,
            },
        )

    def _recheck_then_finish(
        self, deploy: _Deploy, outcome: str | None, kind: str, removals: list | None
    ) -> None:
        """One last look at git before a compared deploy marks the server.

        The comparison and the upload can take minutes, and they send what is
        on disk. A file edited meanwhile went up as work in progress; a HEAD
        that moved (a retry re-runs an older commit) means the files sent are
        not the commit the marker would name. Either way the deploy ends the
        same, minus the marker. Off the GUI thread, like the other git calls.
        """
        rule = self._rule(deploy.rule_id)
        folder = rule.local if rule is not None else ""
        ignores = self._rule_ignores(rule) if rule is not None else None
        repo, token = deploy.repo, deploy.token
        self._activity().set_outcome(deploy.entry, "checking nothing changed meanwhile…")

        def measure() -> None:
            gdir = git_dir(repo)
            self._deploy_recheck_ready.emit(
                token,
                {
                    "head": head_commit(gdir) if gdir else "",
                    "dirty": working_tree_changes(repo, folder, ignores),
                    "outcome": outcome,
                    "kind": kind,
                    "removals": list(removals or []),
                },
            )

        threading.Thread(target=measure, name="deploy-recheck", daemon=True).start()

    def _on_deploy_recheck(self, token: str, answer: object) -> None:
        deploy = self._deploys.get(token)
        if deploy is None or not isinstance(answer, dict):
            return  # abandoned meanwhile; nothing is waiting on it
        deploy.rechecked = True
        head, dirty = str(answer.get("head") or ""), answer.get("dirty")
        if not head:
            self._withhold_marker(deploy, "git could not say what HEAD is now")
        elif head != deploy.new:
            self._withhold_marker(
                deploy,
                f"HEAD moved to {head[:8]} while this was being deployed",
            )
        elif dirty is None:
            self._withhold_marker(
                deploy, "git could not say whether the folder changed meanwhile"
            )
        elif dirty:
            self._withhold_marker(
                deploy,
                "the folder was edited while it was being deployed; commit or "
                "stash the changes and deploy again",
            )
        self._finish_deploy(
            deploy,
            answer.get("outcome"),
            kind=str(answer.get("kind") or ""),
            removals=answer.get("removals") or [],
            mark=True,
        )

    def _on_deploy_finished(self, token: str, closed: object) -> None:
        deploy = self._deploys.get(token)
        if deploy is None:
            return
        if not isinstance(closed, deploymarker.Closed):
            closed = deploymarker.Closed(error="the server did not answer")
        rule = self._rule(deploy.rule_id)
        name = rule.name if rule is not None else "Sync"
        outcome, kind = deploy.outcome
        log = self._activity()
        if closed.failures and deploy.entry is not None:
            log.add_notes(deploy.entry, closed.failures[:10], outcome="could not remove")
        if (
            deploy.lock_held and not closed.released and not closed.lost
            and deploy.entry is not None
        ):
            log.add_notes(
                deploy.entry,
                ["The deploy lock could not be removed from the server."],
                outcome="others will see it as held until it goes stale",
            )
        if outcome is None:
            short = deploy.new[:8]
            if deploy.uploads:
                sent = f"all {deploy.uploads} uploaded"
            elif (deploy.compared or deploy.guessed) and not deploy.removals:
                sent = "already in step with the server"
            else:
                sent = "deployed"
            if closed.marker_written:
                outcome, kind = f"{sent} - the server is now at {short}", "done"
                self._set_status(f"{name}: deployed {short} to {deploy.remote}.")
            elif closed.failures:
                outcome = (
                    f"{sent}, but {len(closed.failures)} removal(s) failed - "
                    "not marked as deployed"
                )
                kind = "failed"
            elif closed.error:
                outcome, kind = f"{sent}, but {closed.error}", "failed"
            elif deploy.lock_held and deploy.unmarked:
                outcome, kind = f"{sent} - not marked: {deploy.unmarked}", "info"
            elif deploy.lock_held and not deploy.complete:
                outcome, kind = f"{sent} - removals left alone, so not marked", "info"
            else:
                outcome, kind = sent, "done"
        elif closed.error:
            outcome = f"{outcome} ({closed.error})"
        self._close_deploy(deploy, outcome, kind=kind)

    def _close_deploy(
        self, deploy: _Deploy, outcome: str | None = None, *, kind: str = ""
    ) -> None:
        """Forget a deploy here and start the one waiting behind it, if any."""
        if outcome and deploy.entry is not None:
            self._activity().set_outcome(deploy.entry, outcome, kind=kind)
        self._deploys.pop(deploy.token, None)
        # A scan this deploy asked for is not forgotten here: its report is
        # still on the way, and the entry is what makes _on_sync_scan drop it
        # instead of treating it as a plain Sync now.
        self._request_deploy_status()  # what the server has just changed
        root = deploy.remote
        if self._deploy_roots.get(root) == deploy.token:
            self._deploy_roots.pop(root, None)
        if root in self._deploy_roots or self._closing:
            return
        for key in list(self._deploy_waiting):
            if key[0] == root:
                self._begin_deploy(self._deploy_waiting.pop(key))
                return

    def busy(self) -> str:
        """What quitting the app now would cut off here, or "".

        Asked before Sitekeeper closes itself to install an update. A commit
        deploy matters most: quitting mid-deploy leaves its lock on the
        server, and a colleague's next deploy waits ten minutes for it.
        """
        if self._deploys:
            return "a commit deploy"
        # isHidden, not isVisible: a tab that is not the one on screen has a
        # hidden ancestor, so isVisible says False for its progress bar even
        # while its queue runs - and the update would cut that transfer off.
        if not self._progress.isHidden():
            return "a file transfer"
        return ""

    def _abandon_deploys(self) -> None:
        """The connection went: everything in flight runs again on reconnect."""
        pending = list(self._deploys.values()) + list(self._deploy_waiting.values())
        self._deploys.clear()
        self._deploy_roots.clear()
        self._deploy_waiting.clear()
        for rule_id in list(self._deploy_scans):
            # A retry waiting to ask again for this folder's comparison would
            # come back as a plain, ungated sync of the whole folder: off.
            self._sync_retries.pop(rule_id, None)
            self._deploy_rescan.discard(rule_id)
            if rule_id not in self._sync_running:
                del self._deploy_scans[rule_id]
            # Otherwise the scan is still on its way. The entry stays, naming
            # a deploy that is gone, so its result is dropped rather than
            # uploaded as a plain sync (see _scan_not_for_deploy).
        for deploy in pending:
            if deploy.entry is not None:
                self._activity().set_outcome(
                    deploy.entry,
                    "connection lost - deploys again once reconnected",
                    kind="info",
                )
            self._deploy_offline[deploy.rule_id] = deploy.again(entry=deploy.entry)

    def _note_deploy_progress(self, *_args) -> None:
        """A byte, a file or a scan step went by. See _refresh_deploy_locks."""
        self._deploy_progress_at = time.monotonic()

    def _refresh_deploy_locks(self) -> None:
        """Every deploy holding a lock says it is still running (the heartbeat).

        Only when something has moved since the last beat. "Still running" is
        the claim, and a deploy that sits on an unanswered production-guard
        question, or on a connection that stopped answering, is not: left
        unstamped, its lock goes stale after STALE_AFTER and can be broken.
        """
        moved = self._deploy_progress_at > self._deploy_beat_at
        self._deploy_beat_at = time.monotonic()
        if not moved or not self._connected or self._closing:
            return
        for deploy in list(self._deploys.values()):
            if deploy.lock_held and not deploy.lock_lost and deploy.remote:
                self._deploy_refresh_requested.emit(
                    deploy.token,
                    {"root": deploy.remote, "session": self._deploy_session},
                )

    def _on_deploy_lock_refreshed(self, token: str, answer: object) -> None:
        """A heartbeat came back. Only "the lock is not ours any more" matters."""
        deploy = self._deploys.get(token)
        values = answer if isinstance(answer, dict) else {}
        if deploy is None or not deploy.lock_held or deploy.lock_lost:
            return
        if values.get("error") or values.get("ours"):
            return  # all well, or the server could not be asked: next time
        holder = values.get("holder")
        who = (
            f"{holder.describe()} holds it now"
            if isinstance(holder, deploymarker.LockInfo)
            else "nobody holds it now"
        )
        # Somebody broke this deploy's lock. The upload carries on - stopping
        # half way helps nobody - but it no longer speaks for the server: no
        # marker, no removals, and the lock it would release is not its own.
        # The finish asks the server again and refuses all three there
        # (deploymarker.close_gate, given the owner); this says why early.
        deploy.lock_lost = True
        self._withhold_marker(deploy, "the deploy lock was broken while this ran")
        if deploy.entry is not None:
            self._activity().add_notes(
                deploy.entry,
                [f"The deploy lock was broken - {who}."],
                outcome="this deploy no longer holds the folder",
            )

    def _show_deploy_blocked(self, deploy: _Deploy, rule: SyncRule, reason: str) -> None:
        text = f"{rule.name}: commit {deploy.new[:8]} was not deployed. {reason}"
        self._notice.show_notice(
            text,
            [("Deploy anyway…", lambda d=deploy: self._deploy_anyway(d))],
            detail=(
                f"Your commit: {deploy.new}\n"
                + (f"On the server: {deploy.marker.commit}\n" if deploy.marker else "")
                + f"Folder: {deploy.remote}"
            ),
        )
        self._set_status(f"{rule.name}: not deployed - {reason}")

    def _deploy_anyway(self, deploy: _Deploy) -> None:
        """Put this commit on the server even though the server is elsewhere."""
        live = deploy.marker.describe() if deploy.marker is not None else "another commit"
        answer = QMessageBox.warning(
            self,
            "Deploy anyway",
            f"The server is at {live}.\n\n"
            f"Deploying {deploy.new[:8]} replaces what is live with your "
            "commit. Changes on the server that your commit does not have "
            "will be undone.\n\nDeploy anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._begin_deploy(deploy.again(force=True))

    def _commit_plan(
        self, rule: SyncRule, repo: str, changes: list, ignores: IgnoreRules
    ) -> dict:
        """Everything one commit means for one rule, with the reasons kept.

        Filters the commit's file list down to what the rule owns and what
        ``ignores`` allows, and - unlike the counts that used to be all anyone
        saw - records the server path each file is going to and why the rest
        are staying put. Removals come back regardless of the rule's
        delete_remote flag; the caller decides whether to act on them.

        ``uploads`` are (local path, path within the folder, remote path),
        ``removals`` are (path within the folder, remote path), and ``skipped``
        are (path within the repository, why it is not going).
        """
        uploads: list[tuple[str, str, str]] = []
        removals: list[tuple[str, str]] = []
        skipped: list[tuple[str, str]] = []
        for status, rel in changes:
            path = os.path.normpath(os.path.join(repo, rel.replace("/", os.sep)))
            if not rule.owns(path):
                skipped.append((rel, "outside the folder on the left"))
                continue
            relative = rule.relative(path)
            if not relative:
                skipped.append((rel, "is the folder itself"))
                continue
            if ignores.is_ignored(relative):
                skipped.append((rel, "matched by .deployignore / .gitignore"))
                continue
            if status == "D":
                remote = rule.remote_for(path)
                if remote and remote != rule.remote:
                    removals.append((relative, remote))
                else:
                    skipped.append((rel, "deleted, but not a file this rule owns"))
            elif os.path.isfile(path):
                uploads.append((path, relative, rule.remote_for(path)))
            else:
                # A committed file already gone from disk again is the next
                # commit's (or the watcher's) business, not this one's.
                skipped.append((rel, "gone from disk again since the commit"))
        return {
            "uploads": uploads,
            "removals": removals,
            "skipped": skipped,
            "local": rule.local,
            "remote": rule.remote,
        }

    def _commit_targets(
        self, rule: SyncRule, repo: str, changes: list, ignores: IgnoreRules
    ) -> tuple[list[str], list[str]]:
        """(local uploads, remote removals) for one commit - the acting view."""
        plan = self._commit_plan(rule, repo, changes, ignores)
        return (
            [local for local, _rel, _remote in plan["uploads"]],
            [remote for _rel, remote in plan["removals"]],
        )

    # ----- the Deploy status window ----------------------------------------
    # "Is the server at my latest commit?" had no answer anywhere. For every
    # folder set to deploy on commit the worker reads the server's marker and
    # lock (never taking the lock), git works out what is missing, and the
    # window offers the same deploy a commit would start.
    def _request_deploy_status(self) -> None:
        """Read the servers soon: bursts of triggers become one read."""
        self._status_timer.start()

    def _status_window(self) -> DeployStatusDialog | None:
        dialog = self._dialogs.get("deploy_status")
        if not isinstance(dialog, DeployStatusDialog):
            return None
        try:
            return dialog if dialog.isVisible() else None
        except RuntimeError:
            self._dialogs.pop("deploy_status", None)  # its C++ side has gone
            return None

    def _refresh_deploy_status(self) -> None:
        if self._closing:
            return
        rules = self._on_commit_rules()
        self._status_sig = self._on_commit_signature(rules)
        window = self._status_window()
        if not self._connected:
            # A new generation all the same: answers to a refresh asked while
            # connected must not land on top of this, and nothing can be
            # known to be behind while the server cannot be asked.
            self._status_gen += 1
            self._status_rules = []
            self._status_results = {}
            self._behind = 0
            self._apply_sync_marks()
            if window is not None:
                window.set_statuses(
                    [
                        deploystatus.RuleStatus(
                            rule_id=r.id, name=r.name, local=r.local, remote=r.remote,
                            state=deploystatus.ERROR, reason="Not connected.",
                        )
                        for r in rules
                    ]
                )
            return
        self._status_gen += 1
        self._status_rules = [r.id for r in rules]
        self._status_results = {}
        if not rules:
            self._behind = 0
            self._apply_sync_marks()
            if window is not None:
                window.set_statuses([])
            return
        if window is not None:
            window.set_loading()
        for rule in rules:
            self._deploy_status_requested.emit(
                f"{self._status_gen}:{rule.id}", {"root": rule.remote}
            )

    def _on_commit_rules(self) -> list[SyncRule]:
        return [r for r in self._sync_rules() if r.mode is SyncMode.ON_COMMIT]

    def _on_commit_signature(self, rules: list[SyncRule]) -> tuple:
        """Which folders the Deploy status window is about, to notice a change."""
        return tuple(sorted((r.id, r.local, r.remote) for r in rules))

    def _on_deploy_status_read(self, token: str, status: object) -> None:
        """The worker read one folder; work out what that means, off the GUI thread."""
        gen_text, _, rule_id = str(token).partition(":")
        try:
            gen = int(gen_text)
        except ValueError:
            return
        if gen != self._status_gen:
            return
        rule = self._rule(rule_id)
        if rule is None:
            # Removed since the question was asked: stop waiting for it.
            self._status_rules = [r for r in self._status_rules if r != rule_id]
            self._status_progress()
            return
        name, local, remote = rule.name, rule.local, rule.remote
        if not isinstance(status, deploymarker.Status):
            status = deploymarker.Status(error="The server did not answer.")

        def work() -> None:
            # Git, up to a few calls: not on the GUI thread. Whatever goes
            # wrong still answers - the window waits for every folder.
            try:
                outcome = deploystatus.compute_status(
                    rule_id=rule_id, name=name, local=local, remote=remote,
                    repo=find_repo(local) or "", read=status,
                )
            except Exception as exc:  # noqa: BLE001
                outcome = deploystatus.RuleStatus(
                    rule_id=rule_id, name=name, local=local, remote=remote,
                    state=deploystatus.ERROR,
                    reason=f"Could not work out the status: {exc}",
                )
            self._deploy_status_computed.emit(gen, outcome)

        threading.Thread(target=work, name="deploy-status", daemon=True).start()

    def _on_deploy_status_computed(self, gen: int, result: object) -> None:
        if gen != self._status_gen or not isinstance(result, deploystatus.RuleStatus):
            return
        self._status_results[result.rule_id] = result
        self._status_progress()

    def _status_progress(self) -> None:
        """Show the picture once every folder asked about has answered."""
        if any(rid not in self._status_results for rid in self._status_rules):
            return
        ordered = [self._status_results[rid] for rid in self._status_rules]
        # A folder this tab is deploying right now shows a lock - its own.
        # Offering "Break the lock" on it would be offering to cut it off,
        # and it is not "behind" either: the deploy is the catching up.
        running = {d.rule_id for d in self._deploys.values()}
        running |= {d.rule_id for d in self._deploy_waiting.values()}
        self._behind = sum(
            1
            for status in ordered
            if status.can_deploy
            and status.rule_id not in running
            # A server that will not take the lock never gets a marker, so it
            # always says "no record yet"; that is not news on every commit.
            and not (
                status.state == deploystatus.NOT_RECORDED
                and status.rule_id in self._ungated_rules
            )
        )
        self._apply_sync_marks()
        window = self._status_window()
        if window is None:
            return
        window.set_statuses(ordered)
        if running:
            window.set_deploying(running)

    def _open_deploy_status(self) -> None:
        dialog = self._dialogs.get("deploy_status")
        if isinstance(dialog, DeployStatusDialog):
            try:
                dialog.isVisible()
                self._present(dialog)
                self._refresh_deploy_status()
                return
            except RuntimeError:
                self._dialogs.pop("deploy_status", None)
        dialog = DeployStatusDialog(dark=self._settings.dark_mode, parent=self)
        dialog.deploy_requested.connect(self._deploy_from_status)
        dialog.refresh_requested.connect(self._refresh_deploy_status)
        self._dialogs["deploy_status"] = dialog
        self._present(dialog)
        self._refresh_deploy_status()

    def _deploy_from_status(self, rule_id: str, break_lock: bool) -> None:
        """Deploy HEAD to one folder, exactly as a commit there would."""
        if not self._require_connection():
            return
        rule = self._rule(rule_id)
        if rule is None:
            self._set_status("That folder is not synced any more.")
            return
        repo = find_repo(rule.local)
        if not repo:
            self._set_status(f"{rule.local} is not inside a git repository.")
            return
        gdir = git_dir(repo)
        new = head_commit(gdir) if gdir else ""
        if not new:
            self._set_status(f"{rule.name}: this repository has no commits yet.")
            return
        expect = None
        if break_lock:
            seen = self._status_results.get(rule.id)
            expect = seen.holder if seen is not None else None
            # Always asked. A lock that has gone quiet is most likely left by
            # a crash, but "most likely" is not "is": a deploy on a
            # connection that stalled stamps nothing either.
            if seen is not None and seen.stale:
                why = (
                    "That deploy has not shown any sign of life for over "
                    f"{deploymarker.STALE_AFTER // 60} minutes - the app that "
                    "started it has probably crashed or lost its connection."
                )
            else:
                why = (
                    "It may be a live deploy - another tab, or another "
                    "Sitekeeper on this computer."
                )
            answer = QMessageBox.question(
                self,
                "Break the deploy lock?",
                f"{rule.remote} is locked"
                + (f" by {seen.reason}" if seen is not None and seen.reason else "")
                + f".\n\n{why}\n\nIf it is still running, breaking its lock "
                "lets two deploys run at once. Break it and deploy?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        ref = head_ref(gdir)
        self._begin_deploy(
            _Deploy(
                rule_id=rule.id,
                repo=repo,
                old="",  # the server's marker, not this copy's last HEAD, is the base
                new=new,
                branch=ref.rsplit("/", 1)[-1] if ref else "",
                detail=f"deploy from the status window - {new[:8]}",
                break_lock=break_lock,
                break_expect=expect,
            )
        )
        window = self._status_window()
        if window is not None:
            window.set_deploying({rule.id})

    # ----- offering to push commits nothing is syncing ---------------------
    # "I committed" is the strongest signal this app ever gets that a tree is
    # meant to go somewhere - waiting for the user to configure a sync first
    # meant the commits before that quietly went nowhere. So the repository
    # the local pane is browsing is watched even with no rule, and a commit
    # there offers itself: push once, push every commit, or stop asking.
    def _watch_pane_repo(self, path: str) -> None:
        """Keep one commit watcher on the repository the local pane is in."""
        repo = find_repo(path) or ""
        current = self._repo_watcher.repo if self._repo_watcher is not None else ""
        if repo == current:
            return
        # A different repository entirely: whatever the old one committed is
        # no longer what the pane is about, so the offer goes with it.
        if self._commit_notice_open:
            self._notice.hide_quietly()
        self._pending_commit = None
        self._commit_notice_open = False
        if self._repo_watcher is not None:
            self._repo_watcher.stop()
            self._repo_watcher = None
        if not repo:
            return
        watcher = GitCommitWatcher(repo, self._pane_commit.emit)
        if watcher.valid and watcher.start(prime=True):
            self._repo_watcher = watcher

    def _on_pane_commit(self, event: object) -> None:
        """The repository on show recorded a commit; consider offering a push."""
        if self._closing or not isinstance(event, CommitEvent):
            return
        if not self._connected or not self._local.path or not self._remote.path:
            return
        repo = self._repo_watcher.repo if self._repo_watcher is not None else ""
        if not repo:
            return
        # A folder the user has already made a sync decision about - any rule,
        # any mode, anywhere in this repository - is never nagged about. An
        # armed on-commit rule handles the push itself; a paused one is the
        # user having said "stop asking".
        for rule in self._sync_rules():
            if rule.covers(self._local.path):
                return
            if _inside(rule.local, repo) or _same_path(rule.local, repo):
                return

        def measure() -> None:
            self._pane_commit_diff.emit(
                repo, event, commit_changes(repo, event.old, event.new)
            )

        threading.Thread(target=measure, name="pane-commit-diff", daemon=True).start()

    def _on_pane_commit_diff(self, repo: str, event: object, changes: object) -> None:
        """Offer to push a commit made in a folder nothing is syncing yet."""
        if self._closing or not self._connected:
            return
        detail = event.describe() if isinstance(event, CommitEvent) else "HEAD moved"
        short = event.short if isinstance(event, CommitEvent) else ""
        if not isinstance(changes, list):
            self._set_status(f"Commit noticed ({detail}); use Sync to push it.")
            return
        # Remembered whatever the answer turns out to be, so "Push the last
        # commit" in the Sync menu still works once this notice is gone.
        self._pending_commit = {
            "repo": repo, "detail": detail, "short": short, "changes": changes,
            # The whole commit ids, for the deploy gate: a push is checked
            # against the server's marker like any armed commit is.
            "commit": event.new if isinstance(event, CommitEvent) else "",
            "old": event.old if isinstance(event, CommitEvent) else "",
            "branch": event.branch if isinstance(event, CommitEvent) and event.ref else "",
        }
        self._last_commit = dict(self._pending_commit)
        self._commit_notice_open = True
        self._commit_notice_pair = None  # a new commit; nothing is up to date
        self._show_pane_commit_notice()

    def _pane_commit_plan(self) -> dict | None:
        """What the last noticed commit would do, for the panes as they are.

        There is no rule for this folder - that is the whole reason the offer
        exists - so the only pairing available is the one on screen. Working it
        out fresh each time is what keeps the strip honest: the folder it names
        is the folder the push uses, even after the panes have moved.
        """
        last = self._pending_commit or self._last_commit
        if not last or not self._local.path or not self._remote.path:
            return None
        changes = last.get("changes")
        if not isinstance(changes, list):
            return None
        repo = str(last.get("repo", ""))
        rule = self._pane_commit_rule()
        plan = self._commit_plan(rule, repo, changes, self._rule_ignores(rule))
        plan.update(
            repo=repo,
            repo_label=describe_repo(repo) or os.path.basename(repo),
            detail=str(last.get("detail", "")),
            short=str(last.get("short", "")),
        )
        return plan

    def _show_pane_commit_notice(self) -> None:
        """Say which two folders the offer is between, in so many words.

        Saying only "this would upload 3 files" left the destination to be
        guessed, and the guess - whichever folder happens to be open - is
        exactly the thing worth being told. So both paths are named, the
        pairing is admitted to be the panes, and files the commit touched that
        are *not* going anywhere are counted rather than quietly dropped.
        """
        if not self._commit_notice_open or self._closing or not self._connected:
            return
        pair = (self._local.path, self._remote.path)
        if pair == self._commit_notice_pair:
            return  # same two folders; a re-listing changes none of this
        self._commit_notice_pair = pair
        plan = self._pane_commit_plan()
        if plan is None:
            return
        self._refresh_commit_plan_dialog(plan)
        uploads, removals, skipped = (
            plan["uploads"], plan["removals"], plan["skipped"]
        )
        commit = plan["short"] or plan["detail"] or "HEAD"
        if not uploads and not removals:
            # Nothing of the commit lives under the folder on show. The offer
            # is not withdrawn - moving either pane brings it back - but there
            # is nothing to put on the strip in the meantime.
            self._notice.hide_quietly()
            self._set_status(
                f"Commit {commit}: nothing it changed is under {plan['local']}."
            )
            return
        parts = [f"upload {len(uploads)} file(s)"]
        if removals:
            parts.append(f"delete {len(removals)} file(s) from the server")
        where = plan["repo_label"]
        text = (
            f"Commit {commit}" + (f" in {where}" if where else "")
            + ": pushing it would " + " and ".join(parts)
            + f" - from {plan['local']} to {plan['remote']}, the two folders "
            "open in the panes."
        )
        if skipped:
            text += (
                f" {len(skipped)} other file(s) in the commit are not under that "
                "folder and stay where they are."
            )
        listing = "\n".join(
            [f"{rel}  →  {remote}" for _local, rel, remote in uploads[:60]]
            + [f"delete  {remote}" for _rel, remote in removals[:20]]
        )
        self._notice.show_notice(
            text,
            [
                ("Push", lambda: self._push_pane_commit(arm=False)),
                ("Push every commit", lambda: self._push_pane_commit(arm=True)),
                ("What goes where…", self._open_commit_plan),
            ],
            detail=listing,
            checkbox="Don't ask again",
            on_dismiss=self._remember_pane_answer,
            on_click=self._open_commit_plan,
        )

    # ----- the file-by-file view of an offer -------------------------------
    def _open_commit_plan(self) -> None:
        """Show every file the commit would send, and where each one lands."""
        plan = self._pane_commit_plan()
        if plan is None:
            self._set_status("No commit has been noticed in this folder yet.")
            return
        dialog = self._commit_plan_dialog(create=True)
        if dialog is None:
            return
        dialog.set_plan(plan)
        self._present(dialog)

    def _commit_plan_dialog(self, *, create: bool) -> CommitPlanDialog | None:
        dialog = self._dialogs.get("commit_plan")
        if isinstance(dialog, CommitPlanDialog):
            try:
                dialog.isVisible()  # probes that the C++ side is still there
                return dialog
            except RuntimeError:
                self._dialogs.pop("commit_plan", None)
        if not create:
            return None
        dialog = CommitPlanDialog(self._settings.dark_mode, self)
        dialog.push_requested.connect(
            lambda arm: self._push_pane_commit(arm=bool(arm))
        )
        self._dialogs["commit_plan"] = dialog
        return dialog

    def _refresh_commit_plan_dialog(self, plan: dict) -> None:
        """Keep an open plan window in step with the panes underneath it."""
        dialog = self._commit_plan_dialog(create=False)
        if dialog is None:
            return
        try:
            dialog.set_plan(plan)
        except RuntimeError:
            self._dialogs.pop("commit_plan", None)

    def _remember_pane_answer(self) -> None:
        """Closing the notice with "Don't ask again" ticked is an answer too."""
        self._commit_notice_open = False
        if not self._notice.remembered():
            return
        rule = self._pane_commit_rule()
        if not rule.local or not rule.remote:
            return
        self._sync_store.put(rule)  # paused: remembered, but never triggers
        self._apply_sync_marks()
        self._refresh_sync_dialog()
        self._set_status(
            f"{rule.name}: no more commit prompts for this folder. The Sync "
            "menu can still push it whenever you want."
        )

    def _pane_commit_rule(self) -> SyncRule:
        """A rule pairing the two directories on show, for a one-off push."""
        return SyncRule(
            profile_id=self._profile.id,
            local=self._local.path,
            remote=self._remote.path,
            mode=SyncMode.OFF,
        )

    def _push_pane_commit(self, *, arm: bool) -> None:
        """Act on the offer: push the noticed commit, arming the pair if asked.

        The commit is taken from what is remembered rather than from arguments
        bound when the strip was drawn, so pushing cannot send a different
        commit - or into a different folder - than the strip described.
        """
        self._commit_notice_open = False
        last = self._pending_commit or self._last_commit
        if not last:
            self._set_status("No commit has been noticed in this folder yet.")
            return
        repo = str(last.get("repo", ""))
        rule = self._pane_commit_rule()
        if not rule.local or not rule.remote:
            return
        if arm:
            rule.mode = SyncMode.ON_COMMIT
        if arm or self._notice.remembered():
            # Stored even when paused: no more prompts, and the folder shows
            # up in the Sync menu ready to be armed properly later.
            rule = self._sync_store.put(rule)
            if arm:
                self._start_sync_rule(rule)
                self._set_status(
                    f"Syncing {rule.local} to {rule.remote} on each commit."
                )
            self._apply_sync_marks()
            self._refresh_sync_dialog()
        if self._sync_store.get(rule.id) is None:
            self._sync_transient[rule.id] = rule
        commit = str(last.get("commit", ""))
        if not commit:
            self._set_status("That commit can no longer be identified; commit again to push.")
            return
        self._begin_deploy(
            _Deploy(
                rule_id=rule.id,
                repo=repo,
                old=str(last.get("old", "")),
                new=commit,
                branch=str(last.get("branch", "")),
                detail=str(last.get("detail", "")),
            )
        )

    def _push_last_commit(self) -> None:
        """Push the most recent commit again, from the Sync menu."""
        if not self._last_commit or not self._require_connection():
            self._set_status("No commit has been noticed in this folder yet.")
            return
        self._push_pane_commit(arm=False)

    # ----- publishing out of history --------------------------------------
    # Everything else this app deploys is whatever is on disk now, which is
    # right until the moment it is badly wrong: the bad release is live, the
    # fix is "put Friday's version back", and the working tree is three commits
    # past Friday. Doing that with git means checkout, deploy, checkout back -
    # three chances to leave the wrong thing somewhere. So the old bytes are
    # extracted to a scratch folder and uploaded from there. HEAD never moves
    # and the working tree is never touched.
    def _open_git_history(self) -> None:
        repo = find_repo(self._local.path)
        if not repo:
            self._set_status(
                f"{self._local.path} is not inside a git repository, so there "
                "is no history to read."
            )
            return
        dialog = self._dialogs.get("git_history")
        if isinstance(dialog, GitHistoryDialog):
            try:
                dialog.isVisible()
                self._present(dialog)
                return
            except RuntimeError:
                self._dialogs.pop("git_history", None)
        dialog = GitHistoryDialog(
            repo,
            remote=self._publish_rule().remote,
            dark=self._settings.dark_mode,
            parent=self,
        )
        dialog.publish_requested.connect(
            lambda sha, rels: self._publish_from_commit(repo, str(sha), rels)
        )
        self._dialogs["git_history"] = dialog
        self._present(dialog)

    def _publish_from_commit(self, repo: str, sha: str, rels: object) -> None:
        """Send some files as they were at ``sha``, wherever they belong now."""
        if not isinstance(rels, list) or not rels or not sha:
            return
        if not self._require_connection():
            return
        rule = self._publish_rule()
        if not rule.local or not rule.remote:
            self._set_status(
                "Open the folder to publish into on the right first - that "
                "pairing is where these files go."
            )
            return
        # Which of them this pairing can actually place, worked out before
        # anything is extracted: a file outside the folder on the left has
        # nowhere to land, and saying so now beats a silent short delivery.
        placeable = [
            rel
            for rel in rels
            if rule.owns(os.path.join(repo, rel.replace("/", os.sep)))
        ]
        if not placeable:
            self._set_status(
                f"None of those {len(rels)} file(s) sit under {rule.local}, so "
                "this folder pairing cannot place them."
            )
            return
        if not self._confirm_production(
            f"publish {len(placeable)} file(s) from commit {sha[:8]} to"
        ):
            return
        short = sha[:8]
        entry = self._activity().log_event(
            f"Publish - commit {short}",
            detail=f"{len(placeable)} file(s) from history → {rule.remote}",
        )
        self._publish_events[sha] = entry
        self._tool_progress.start(f"Reading commit {short}…")
        self._set_status(
            f"Extracting {len(placeable)} file(s) from {short} - your working "
            "copy is not touched."
        )
        dest = os.path.join(self._export_root, f"{short}-{uuid.uuid4().hex[:6]}")

        def extract() -> None:
            # git runs off the GUI thread: a big commit is several seconds.
            self._publish_notes[sha] = commit_subject(repo, sha)
            try:
                export = export_files(repo, sha, placeable, dest)
            except OSError as exc:
                export = Export(root=dest, files=[], failures=[("", str(exc))])
            self._commit_export_ready.emit(sha, rule.id, repo, export)

        threading.Thread(target=extract, name="git-export", daemon=True).start()

    def _publish_rule(self) -> SyncRule:
        """Where a file published from history lands.

        The rule that owns the folder on the left if there is one, because that
        is the pairing the user already configured; otherwise the two panes,
        which is the only other honest answer.
        """
        rule = self._sync_store.owner(self._profile.id, self._local.path)
        if rule is not None and rule.remote:
            return rule
        return self._pane_commit_rule()

    def _on_commit_export(
        self, sha: str, rule_id: str, repo: str, export: object
    ) -> None:
        """The old bytes are on disk; put them where the pairing says."""
        self._tool_progress.stop()
        if self._closing or not isinstance(export, Export):
            return
        log = self._activity()
        entry = self._publish_events.pop(sha, None)
        note = f"{sha[:8]} {self._publish_notes.pop(sha, '')}".strip()
        rule = self._rule(rule_id) or self._publish_rule()
        if not export.ok:
            reason = export.failures[0][1] if export.failures else "nothing to send"
            if entry is not None:
                log.set_outcome(entry, f"could not be read from git: {reason}")
            self._set_status(f"Nothing was published from {sha[:8]}: {reason}")
            return
        # The scratch tree mirrors the repository, so the rule's own path
        # arithmetic gives the right answer as long as it is asked about
        # the repository path rather than the scratch one.
        by_dir: dict[str, list[tuple[str, bool]]] = {}
        for local_path, rel in export.files:
            target = RemoteFS.parent(
                rule.remote_for(os.path.join(repo, rel.replace("/", os.sep)))
            )
            by_dir.setdefault(target, []).append((local_path, False))
        origin = origin_with_note("publish", note)
        for target, group in by_dir.items():
            self._upload_quiet_requested.emit(
                (group, IgnoreRules.empty(), origin), target, True
            )
        if entry is not None:
            log.add_files(entry, list(export.files))
            if export.failures:
                log.add_notes(
                    entry,
                    [f"{rel}: {why}" for rel, why in export.failures[:20]],
                    outcome="not published",
                )
        missed = f", {len(export.failures)} skipped" if export.failures else ""
        self._set_status(
            f"Publishing {len(export.files)} file(s) from commit {sha[:8]} "
            f"to {rule.remote}{missed}."
        )

    def _on_sync_scan(self, payload: object) -> None:
        """A comparison for one synced folder came back: act on it."""
        if not isinstance(payload, dict):
            return
        rule_id = str(payload.get("rule_id", ""))
        if self._scan_not_for_deploy(rule_id):
            return
        if payload.get("error"):
            # The scan could not run, and says for which folder - so only that
            # folder's sync (or deploy) is failed or retried.
            self._on_sync_scan_error(
                rule_id, str(payload["error"]), busy=bool(payload.get("busy"))
            )
            return
        self._sync_running.discard(rule_id)
        self._sync_retries.pop(rule_id, None)
        rule = self._rule(rule_id)
        report = payload.get("report")
        deploy_token = self._deploy_scans.pop(rule_id, None)
        if deploy_token is not None:
            # A commit deploy asked for this comparison and still holds the
            # server's lock: the result is its to send, not a plain sync's.
            self._on_deploy_scan(deploy_token, rule, report)
            return
        quiet = rule_id in self._sync_quiet
        self._sync_quiet.discard(rule_id)
        if rule is None or report is None:
            return
        self._sync_transient.pop(rule_id, None)
        uploads, removals = self._report_targets(rule, report)
        log = self._activity()
        entry = self._activity_events.pop(rule_id, None)
        if entry is None:
            entry = log.log_event(
                f"Sync - {rule.name}", detail=f"compared with {rule.remote}"
            )
        if not uploads and not removals:
            log.set_outcome(
                entry,
                f"already in step (compared by {report.compared_by})",
                kind="info",
            )
            self._set_status(
                f"{rule.name}: already in step with {rule.remote} "
                f"(compared by {report.compared_by})."
            )
            return
        if uploads and not self._confirm_production(
            f"upload {len(uploads)} file(s) to"
        ):
            log.set_outcome(entry, "stopped at the production guard", kind="cancelled")
            return
        removing = bool(removals) and self._confirm_removals(rule, removals)
        if uploads:
            log.add_files(
                entry,
                [(path, local_relative(rule.local, path)) for path in uploads],
            )
            self._upload_tree(
                [(path, False) for path in uploads],
                rule.remote,
                flatten=rule.local,
                rules=self._rule_ignores(rule),
                quiet=True,
                origin="save" if quiet else "sync",
            )
        if removals:
            shown = removals[:20]
            if len(removals) > len(shown):
                shown = shown + [f"… and {len(removals) - len(shown)} more"]
            log.add_notes(
                entry,
                shown,
                outcome="removal requested" if removing else "left alone",
            )
        if removing:
            self._sync_delete_requested.emit(removals)
        parts = []
        if uploads:
            parts.append(f"uploading {len(uploads)} file(s)")
        if removing:
            parts.append(f"removing {len(removals)} item(s)")
        elif removals:
            parts.append(f"leaving {len(removals)} server-only item(s) alone")
        self._set_status(f"{rule.name}: " + ", ".join(parts) + ".")

    def _on_sync_scan_failed(self, message: str) -> None:
        """A scan could not run, and nothing says which folder it was for.

        The tool channel takes one job at a time, so a sync that lands during a
        comparison is re-queued instead of being lost. Scans that fail under
        their own folder's name arrive through _on_sync_scan_error; this is
        what is left - the channel itself failing - which ends every scan in
        flight.
        """
        waiting, self._sync_running = sorted(self._sync_running), set()
        busy = "busy" in message.lower()
        for rule_id in waiting:
            self._on_sync_scan_error(rule_id, message, busy=busy)
        if busy and waiting:
            self._set_status("Sync is waiting for the running job to finish…")

    def _scan_not_for_deploy(self, rule_id: str) -> bool:
        """A scan of this folder ended that the deploy waiting on it cannot use.

        Two cases, both handled here and both True:

        * A deploy asked while another comparison of the folder was running
          (_compare_for_deploy): that one is dropped, and the deploy's own
          comparison starts now.
        * The deploy that asked is gone - abandoned when the connection
          dropped, and queued to run again from scratch. Its comparison is
          dropped, never uploaded as a plain sync, which would put the whole
          folder up with no lock and no marker check.
        """
        token = self._deploy_scans.get(rule_id)
        if token is None:
            return False
        if rule_id in self._deploy_rescan:
            self._deploy_rescan.discard(rule_id)
        elif token in self._deploys:
            return False  # the deploy's own comparison: _on_sync_scan's to use
        self._sync_running.discard(rule_id)
        self._sync_retries.pop(rule_id, None)
        entry = self._activity_events.pop(rule_id, None)
        if entry is not None:
            self._activity().set_outcome(
                entry, "taken over by a commit deploy of this folder", kind="info"
            )
        if token not in self._deploys:
            self._deploy_scans.pop(rule_id, None)
            return True
        self._activity().set_outcome(
            self._deploys[token].entry,
            "reading the file sizes on the server…"
            if self._deploys[token].guessing
            else "comparing the whole folder with the server…",
        )
        if not self._sync_now(self._rule(rule_id)):
            self._fail_deploy_scan(rule_id, "could not start the comparison")
        return True

    def _on_sync_scan_error(self, rule_id: str, message: str, *, busy: bool) -> None:
        """One folder's scan failed, or was refused because the channel was busy."""
        if self._scan_not_for_deploy(rule_id):
            return
        self._sync_running.discard(rule_id)
        attempts = self._sync_retries.get(rule_id, 0)
        # Folder statistics on a big directory can hold the tool channel for
        # well over the 20 seconds that 5 retries allowed, and a sync dropped
        # for that reason looked exactly like "git sync does not work". A
        # minute of patience costs nothing. A commit deploy waits longer: it
        # is queued behind another folder's comparison, which on a big first
        # deploy takes minutes, and giving up here costs it a whole commit.
        limit = _DEPLOY_SCAN_RETRIES if rule_id in self._deploy_scans else _SCAN_RETRIES
        if busy and attempts < limit and not self._closing:
            self._sync_retries[rule_id] = attempts + 1
            # Parented to this widget, so a tab closed in the meantime
            # takes its pending retries with it.
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda rid=rule_id: self._retry_sync(rid))
            timer.start(4000)
            return
        self._sync_retries.pop(rule_id, None)
        self._sync_quiet.discard(rule_id)
        rule = self._rule(rule_id)
        entry = self._activity_events.pop(rule_id, None)
        if entry is not None:
            self._activity().set_outcome(entry, message, kind="failed")
        self._set_status(f"{rule.name if rule else 'Sync'}: {message}")
        self._fail_deploy_scan(rule_id, f"could not compare the folder: {message}")

    def _retry_sync(self, rule_id: str) -> None:
        """Re-run a scan that found the tool channel busy.

        A commit deploy may be waiting on it with the server's lock held, so
        a retry that cannot even start must end that deploy rather than leave
        it waiting. One that finds a scan already running has nothing to do:
        that scan's result reaches the deploy the same way.

        A retry no longer counted in _sync_retries was called off - the scan
        ran some other way meanwhile, or the deploy it was for was abandoned -
        and must not start a scan nobody is waiting for.
        """
        if rule_id not in self._sync_retries:
            return
        if self._sync_now(self._rule(rule_id)) or rule_id in self._sync_running:
            return
        self._fail_deploy_scan(rule_id, "could not restart the comparison")

    def _fail_deploy_scan(self, rule_id: str, message: str) -> None:
        """End the commit deploy waiting on this rule's comparison, if any."""
        token = self._deploy_scans.pop(rule_id, None)
        deploy = self._deploys.get(token) if token is not None else None
        if deploy is not None:
            self._finish_deploy(deploy, message, kind="failed")

    def _removal_paths(self, rule: SyncRule, report) -> list[str]:
        """What a full sync would remove, confined to this folder.

        Only paths inside the rule's own remote folder are ever returned: a rule
        deletes within the folder it was given and nowhere else. Directories the
        local side no longer has are collapsed to their topmost parent, and the
        files inside them need no separate delete.
        """
        remote_tree = getattr(report, "remote", None)
        local_tree = getattr(report, "local", None)
        tops: list[str] = []
        if rule.recursive and remote_tree is not None and local_tree is not None:
            for rel in sorted(remote_tree.dirs):
                if not rel or rel in local_tree.dirs:
                    continue
                if any(rel == top or rel.startswith(f"{top}/") for top in tops):
                    continue
                tops.append(rel)
        files = [
            rel
            for rel in report.paths(DiffStatus.REMOTE_ONLY)
            if not any(rel.startswith(f"{top}/") for top in tops)
            # A files-only rule never looked inside the subfolders, so it has
            # no business removing anything it finds there.
            and (rule.recursive or "/" not in rel)
        ]
        prefix = "/" if rule.remote == "/" else f"{rule.remote}/"
        paths = [RemoteFS.join(rule.remote, rel) for rel in tops + files]
        return [
            path for path in paths if path.startswith(prefix) and path != rule.remote
        ]

    def _confirm_removals(self, rule: SyncRule, paths: list[str]) -> bool:
        """Ask before a full sync removes files that only the server has.

        A comparison cannot tell "you deleted this" from "the server wrote
        this": an uploads folder, a log or a cache looks exactly like a file that
        used to be local. So the first removal on a folder asks, with the list,
        and remembers the answer for that folder - while an unusually large
        batch asks again even when the answer was yes.
        """
        if rule.auto_remove and len(paths) <= _BULK_REMOVAL:
            return True
        if not self._confirm_production(f"remove {len(paths)} item(s) from"):
            return False
        box = QMessageBox(self)
        box.setWindowTitle("Remove what only the server has?")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(
            f"{rule.name}: {len(paths)} item(s) are on the server but not in "
            f"{rule.local}."
        )
        box.setInformativeText(
            "Removing them makes the server match the folder exactly. Anything "
            "the server produces itself - uploads, logs, caches - belongs in "
            ".deployignore instead, and then no sync will touch it."
        )
        box.setDetailedText("\n".join(paths[:200]))
        remember = QCheckBox("Remove these without asking from now on")
        box.setCheckBox(remember)
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return False
        if remember.isChecked():
            self._sync_store.set_flag(rule.id, "auto_remove", True)
        return True

    # ----- showing what is synced -----------------------------------------
    def _apply_sync_marks(self) -> None:
        """Mark synced folders in the local pane and count them on the button."""
        rules = self._sync_rules()
        base = self._local.path
        marks: dict[str, str] = {}
        for rule in rules:
            parent = os.path.dirname(rule.local)
            if base and os.path.normcase(parent) == os.path.normcase(base):
                marks[os.path.basename(rule.local)] = (
                    f"Synced to {rule.remote} - {rule.mode.label.lower()}, "
                    f"{rule.scope}"
                )
        self._local.set_sync_marks(marks)
        here = self._sync_store.find(self._profile.id, base) if base else None
        self._local.set_note(
            f"Synced {here.mode.label.lower()}, {here.scope}" if here else ""
        )
        if hasattr(self, "_sync_btn"):
            live = len(self._armed_rules())
            self._sync_btn.setText(self._sync_button_text(live, self._behind))
        # A folder added to, removed from or pointed elsewhere among the
        # on-commit rules changes what the Deploy status window is about.
        on_commit = [r for r in rules if r.mode is SyncMode.ON_COMMIT]
        if self._on_commit_signature(on_commit) != self._status_sig:
            self._request_deploy_status()

    def _sync_button_text(self, live: int, behind: int) -> str:
        """"Sync (3) · 2 to deploy  ▾": folders armed, folders the server is short of."""
        text = "Sync"
        if live:
            text += f" ({live})"
        if behind:
            text += f" · {behind} to deploy"
        return text + "  ▾"

    def _fill_sync_menu(self, menu) -> None:
        """Build the sync menu for whichever folder is in play.

        Only what applies is listed. It used to show every entry and grey out
        the ones that did not fit - fifteen lines, most of them dead, for a
        menu people open to do one thing.
        """
        menu.clear()
        local = self._selected_local_dir()
        rule = self._sync_store.find(self._profile.id, local) if local else None
        repo = find_repo(local) if local else None
        name = (os.path.basename(local.rstrip("\\/")) or local) if local else ""

        if local:
            menu.addAction(
                f"Sync “{name}” now", lambda: self._sync_folder_now(local)
            ).setToolTip(f"Upload what changed in {local}")
        menu.addAction(
            "Compare with the server (F9)", lambda: self._on_compare()
        ).setToolTip("Hash both sides and show exactly what differs")
        if local:
            self._fill_keep_in_sync(menu.addMenu(""), local, rule, repo)

        git: list = []
        last = self._last_commit
        if last:
            # The offer a commit made survives being dismissed: the commit is
            # remembered, so pushing it is still one click away afterwards.
            commit = last.get("short") or "HEAD"
            target = self._remote.path or "the folder open on the right"
            git.append((
                f"Push the last commit ({commit})", self._push_last_commit,
                f"{last.get('detail', '')} - into {target}",
            ))
            git.append((
                f"What the last commit ({commit}) would send…",
                self._open_commit_plan,
                "Every file, and the server path each one lands on",
            ))
        if find_repo(self._local.path):
            git.append((
                "Git history…", self._open_git_history,
                "Every commit in this repository, and the files from any of "
                "them - published as they were, without touching your working "
                "copy",
            ))
        if any(r.mode is SyncMode.ON_COMMIT for r in self._sync_rules()):
            git.append((
                "Deploy status…", self._open_deploy_status,
                "Which commits each on-commit folder's server has not got yet, "
                "with a one-click deploy",
            ))
        if git:
            menu.addSeparator()
            for label, slot, tip in git:
                menu.addAction(label, slot).setToolTip(tip)

        rules = self._sync_rules()
        if rules:
            menu.addSeparator()
            listed = menu.addMenu(f"Synced folders ({len(rules)})")
            for other in rules:
                listed.addAction(
                    f"Sync {other.local} now - {other.mode.label}, {other.scope}",
                    lambda rid=other.id: self._sync_now(self._rule(rid)),
                )
            listed.addSeparator()
            if len(rules) > 1:
                listed.addAction("Sync all of them now", self._sync_all_now)
            listed.addAction("Manage synced folders…", self._open_sync_dialog)
            listed.addAction("Sync activity…", self._open_sync_activity)

    def _fill_keep_in_sync(self, sub, local: str, rule, repo) -> None:
        """One folder's trigger, as a choice of one, plus its two settings."""
        state = rule.mode.label if rule is not None else "Off"
        sub.setTitle(f"Keep in sync: {state}")
        modes = [(SyncMode.OFF, "Off"), (SyncMode.ON_SAVE, "On save")]
        if repo or (rule is not None and rule.mode is SyncMode.ON_COMMIT):
            # Only a folder inside a repository can see a commit.
            modes.append((SyncMode.ON_COMMIT, "On git commit"))
        group = QActionGroup(sub)
        current = rule.mode if rule is not None else SyncMode.OFF
        for mode, label in modes:
            if mode is SyncMode.OFF:
                slot = (
                    (lambda: self._on_sync_mode_changed(rule.id, SyncMode.OFF.value))
                    if rule is not None
                    else (lambda: None)
                )
            else:
                slot = lambda m=mode: self._arm_sync(local, m)  # noqa: E731
            action = sub.addAction(label, slot)
            action.setCheckable(True)
            action.setChecked(mode is current)
            group.addAction(action)
        sub.addSeparator()
        scope = sub.addAction(
            "Include subfolders", lambda: self._toggle_sync_scope(local)
        )
        scope.setCheckable(True)
        scope.setChecked(
            rule.recursive if rule is not None else self._sync_recursive_default
        )
        scope.setToolTip(
            "Off syncs the files sitting in this folder and nothing below it - "
            "which is how a site root is synced without dragging every "
            "subfolder up with it"
        )
        if rule is not None:
            sub.addSeparator()
            sub.addAction(
                "Forget this folder", lambda: self._stop_sync_folder(local)
            ).setToolTip(
                f"Stop syncing {rule.local} and drop its pairing with {rule.remote}"
            )

    def _open_sync_dialog(self) -> None:
        dialog = self._dialogs.get("sync")
        if isinstance(dialog, SyncFoldersDialog):
            try:
                self._refresh_sync_dialog()
                self._present(dialog)
                return
            except RuntimeError:
                self._dialogs.pop("sync", None)  # its C++ side has gone
        dialog = SyncFoldersDialog(self._profile.label, self)
        dialog.sync_now.connect(lambda rid: self._sync_now(self._rule(rid)))
        dialog.mode_changed.connect(self._on_sync_mode_changed)
        dialog.removals_changed.connect(self._on_sync_removals_changed)
        dialog.scope_changed.connect(self._on_sync_scope_changed)
        dialog.remote_requested.connect(self._on_sync_edit_remote)
        dialog.local_requested.connect(self._on_sync_edit_local)
        dialog.removed.connect(self._on_sync_forget)
        self._dialogs["sync"] = dialog
        self._refresh_sync_dialog()
        self._present(dialog)
        self._set_status(f"Synced folders: {len(self._sync_rules())} rule(s).")

    def _present(self, dialog) -> None:
        """Show a window opened from a menu, and put it where it can be seen.

        A dialog shown while a popup menu is still closing loses the race with
        Windows re-activating the main window, and a dialog parented to a widget
        has no taskbar button of its own - so it ends up behind everything with
        no way to find it, which looks exactly like nothing having happened.
        Raising it on the next turn of the event loop is what fixes that.
        """
        dialog.show()

        def front() -> None:
            try:
                dialog.raise_()
                dialog.activateWindow()
            except RuntimeError:
                pass  # closed again before the event loop got here

        QTimer.singleShot(0, front)

    def _refresh_sync_dialog(self) -> None:
        dialog = self._dialogs.get("sync")
        if isinstance(dialog, SyncFoldersDialog):
            dialog.set_rules(self._sync_rules(), active=self._armed_rules())

    # ----- the sync activity log -------------------------------------------
    # The watchers work in the background, so "did it see my commit, and did
    # everything go up?" needs somewhere to look. Events are logged into the
    # dialog whether or not it is on screen; opening it later shows the lot.
    def _activity(self, *, create: bool = True) -> SyncActivityDialog | None:
        dialog = self._dialogs.get("activity")
        if isinstance(dialog, SyncActivityDialog):
            try:
                dialog.isVisible()  # probes that the C++ side is still there
                return dialog
            except RuntimeError:
                self._dialogs.pop("activity", None)
        if not create:
            return None
        dialog = SyncActivityDialog(
            self._profile.label, dark=self._settings.dark_mode, parent=self
        )
        self._dialogs["activity"] = dialog
        return dialog

    def _open_sync_activity(self) -> None:
        self._present(self._activity())

    def _on_activity_item(self, item) -> None:
        """Feed upload outcomes to the activity log, when there is one."""
        dialog = self._activity(create=False)
        if dialog is not None and item.upload:
            dialog.update_transfer(item)

    # ----- work handed over by the MCP bridge -----------------------------
    # Everything Claude does to a server used to happen in the MCP process, on
    # its own connection, with a direct call - which is why none of it ever
    # appeared anywhere in this window. It arrives here instead and goes
    # through this tab's worker, so an upload becomes a queue row with a
    # shadow backup behind it, a delete is journalled for Undo and re-lists
    # the pane, and the caller is told what actually happened rather than that
    # it submitted something.
    #
    # Transfers are matched to their queue rows by direction and destination;
    # deletes and folder creation carry a request id, because op_done and
    # op_failed say what happened without saying which request it was about.
    def accept_bridge_upload(self, pairs, note: str, on_done) -> str:
        """Queue (local, remote) pairs for the MCP bridge.

        Returns "" once the work is queued - ``on_done`` is then called with a
        summary as soon as every file has reached a terminal state - or the
        reason it was not taken. The remote name has to match the local one:
        the queue derives it from the file it is sending, so an upload that
        also renames cannot be expressed here, and is better done by the
        caller than silently done wrong.
        """
        if not self._connected:
            return "the tab for that connection is not connected"
        wanted = []
        for local, remote in pairs:
            if not os.path.isfile(local):
                return f"{local} is not a file on this machine"
            if os.path.basename(remote) != os.path.basename(local):
                return "the upload renames the file, which the queue cannot do"
            wanted.append((local, remote))
        if not wanted:
            return "nothing to upload"

        by_dir: dict[str, list[tuple[str, bool]]] = {}
        for local, remote in wanted:
            by_dir.setdefault(RemoteFS.parent(remote) or "/", []).append(
                (local, False)
            )
        self._track_bridge_transfer(
            [_transfer_key(True, remote) for _local, remote in wanted], on_done
        )
        # One queue for the whole handover, not one per sub-directory. A
        # folder push spread over thirty directories would otherwise drain and
        # restart the pool thirty times, re-listing the server between each -
        # which is the cost upload_groups exists to avoid.
        self._upload_groups_requested.emit(
            (
                list(by_dir.items()),
                IgnoreRules.empty(),
                origin_with_note("mcp", note),
            ),
            RemoteFS.parent(wanted[0][1]) or "/",
            True,
        )
        self._set_status(
            f"Claude is uploading {len(wanted)} file(s) to {self._profile.label}."
        )
        return ""

    def accept_bridge_download(self, pairs, note: str, on_done) -> str:
        """Queue (remote, local) pairs for the MCP bridge.

        The mirror of accept_bridge_upload, and it refuses for the mirror
        reason: the queue names what it fetches after the file on the server,
        so a download that renames on the way cannot be expressed here.
        """
        if not self._connected:
            return "the tab for that connection is not connected"
        wanted = []
        for remote, local in pairs:
            if RemoteFS.basename(remote) != os.path.basename(local):
                return "the download renames the file, which the queue cannot do"
            problem = localnames.problem(os.path.basename(local))
            if problem:
                return f"{remote}: {problem}"
            wanted.append((remote, os.path.abspath(local)))
        if not wanted:
            return "nothing to download"

        by_dir: dict[str, list[tuple[str, bool]]] = {}
        for remote, local in wanted:
            by_dir.setdefault(os.path.dirname(local), []).append((remote, False))
        for local_dir in by_dir:
            try:
                os.makedirs(local_dir, exist_ok=True)
            except OSError as exc:
                return f"cannot write to {local_dir}: {exc}"
        self._track_bridge_transfer(
            [_transfer_key(False, local) for _remote, local in wanted], on_done
        )
        self._download_groups_requested.emit(
            (
                list(by_dir.items()),
                IgnoreRules.empty(),
                origin_with_note("mcp", note),
            )
        )
        self._set_status(
            f"Claude is downloading {len(wanted)} file(s) from "
            f"{self._profile.label}."
        )
        return ""

    def accept_bridge_delete(self, path: str, is_dir: bool, on_done) -> str:
        """Delete one path on the server for the MCP bridge.

        Worth routing here more than any of the others: this is the one
        destructive act with an undo, and the undo lives in this tab's
        journal. A delete done in the MCP process could not be put back.
        """
        if not self._connected:
            return "the tab for that connection is not connected"
        if not path or path.rstrip("/") in ("", "/"):
            return "that path is the root"
        request_id = self._track_bridge_op(on_done)
        # Passed through as-is, None included: bool(None) is False, which
        # would send a directory to be removed as though it were a file and
        # throw away the whole point of letting the worker stat it.
        self._bridge_delete_requested.emit(request_id, [(path, is_dir)])
        self._set_status(f"Claude is deleting {path} on {self._profile.label}.")
        return ""

    def accept_bridge_mkdir(self, path: str, on_done) -> str:
        """Create a folder on the server for the MCP bridge."""
        if not self._connected:
            return "the tab for that connection is not connected"
        if not path:
            return "no path was given"
        request_id = self._track_bridge_op(on_done)
        self._bridge_mkdir_requested.emit(request_id, path)
        return ""

    def accept_bridge_exec(
        self, command: str, cwd: str, timeout: float, on_done
    ) -> str:
        """Run one command on this tab's connection for the MCP bridge.

        Refused when this session has no shell - an FTP tab has none to lend,
        and the MCP server then opens SSH to the same host itself, which is
        what it would have done had the app not been running at all.
        """
        if not self._connected:
            return "the tab for that connection is not connected"
        if Capability.EXEC not in self._capabilities:
            return "that connection is file-transfer only, so it has no shell"
        if not command.strip():
            return "no command was given"
        # The same memory as the command bar and the shell tab: a command
        # Claude ran here is one that was run here, and worth recalling.
        self._shell_history.add(command)
        request_id = self._track_bridge_op(on_done)
        self._bridge_exec_requested.emit(request_id, command, cwd, float(timeout))
        self._set_status(
            f"Claude is running “{command}” on {self._profile.label}."
        )
        return ""

    # ----- keeping track of both kinds ------------------------------------
    def _track_bridge_transfer(self, keys, on_done) -> None:
        self._bridge_jobs.append(
            {
                "pending": set(keys),
                "done": 0,
                "failed": [],
                "on_done": on_done,
                "total": len(keys),
            }
        )

    def _track_bridge_op(self, on_done) -> str:
        request_id = uuid.uuid4().hex[:12]
        self._bridge_ops[request_id] = on_done
        return request_id

    def _on_bridge_item(self, item) -> None:
        """Tick one file off whichever bridge job was waiting for it."""
        if not self._bridge_jobs or not item.state.finished:
            return
        key = _transfer_key(item.upload, item.destination)
        for job in list(self._bridge_jobs):
            if key not in job["pending"]:
                continue
            job["pending"].discard(key)
            if item.state is JobState.DONE:
                job["done"] += 1
            else:
                reason = item.error or item.state.value
                job["failed"].append(f"{item.destination}: {reason}")
            if not job["pending"]:
                self._bridge_jobs.remove(job)
                self._finish_bridge_job(job)
            return

    def _on_bridge_op(self, request_id: str, ok: bool, message: str) -> None:
        """Answer the caller waiting on one delete or folder creation."""
        callback = self._bridge_ops.pop(request_id, None)
        if callback is None:
            return
        callback(
            {"ok": bool(ok), "detail": message, "error": "" if ok else message}
        )
        # A command's answer is its whole transcript; the status line gets the
        # first line of it, because a wrapped label handed eighty lines of
        # output pushes the panes off the bottom of the tab.
        first = message.strip().splitlines()
        self._set_status(first[0] if first else "")

    def _finish_bridge_job(self, job: dict, abandoned: str = "") -> None:
        """Tell the waiting MCP call how its files got on."""
        callback = job.get("on_done")
        if callback is None:
            return
        job["on_done"] = None  # answer once, whatever else happens
        callback(
            {
                "ok": True,
                "sent": job["done"],
                "total": job["total"],
                "failed": list(job["failed"]),
                "abandoned": abandoned,
            }
        )

    def _abandon_bridge_jobs(self, reason: str) -> None:
        """Answer anything still waiting when this tab stops being able to.

        Without this the caller waits out its whole timeout on a connection
        that has already gone - minutes of silence where one sentence would
        do.
        """
        jobs, self._bridge_jobs = self._bridge_jobs, []
        for job in jobs:
            self._finish_bridge_job(job, abandoned=reason)
        waiting, self._bridge_ops = self._bridge_ops, {}
        for callback in waiting.values():
            callback({"ok": False, "error": reason})

    # ----- commands -------------------------------------------------------
    def _set_active(self, *, remote: bool) -> None:
        self._remote_active = remote
        self._local.set_active(not remote)
        self._remote.set_active(remote)
        # Which pane you are in decides which transfer is the offered one.
        self._refresh_actions()

    def _on_mode_column_toggled(self, visible: bool) -> None:
        """Show or hide permissions in both panes, and keep the choice."""
        self._settings.show_permissions = visible
        self._settings.save()
        for pane in (self._local, self._remote):
            pane.set_mode_column(visible)

    def _active_pane(self) -> _FilePane:
        return self._remote if self._remote_active else self._local

    def _on_browse_local(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Choose a local directory", self._local.path
        )
        if chosen:
            self._load_local(chosen)

    def _on_browse_remote(self) -> None:
        """Pick a folder on the server without walking the pane there first.

        A fresh dialog every time: it is aimed at wherever the pane is now, and
        a stale tree from three folders ago is worse than no tree at all.
        """
        if not self._require_connection():
            return
        self._open_folder_picker(
            self._remote.path or "/",
            f"Folders on {self._profile.label}.",
            self._list_remote,
        )

    def _open_folder_picker(self, start: str, label: str, on_chosen) -> None:
        """Open the server's folder tree at ``start`` and report the answer.

        One dialog at a time, under the key the listing callbacks look up. A
        fresh one every time: it is aimed at wherever it was asked to start,
        and a stale tree from three folders ago is worse than no tree at all.
        """
        stale = self._dialogs.pop("folders", None)
        if stale is not None:
            try:
                stale.close()
                stale.deleteLater()  # parented here, so closing alone keeps it
            except RuntimeError:
                pass  # its C++ side has already gone
        dialog = RemoteFolderDialog(
            start or "/",
            label=label,
            dark=self._settings.dark_mode,
            parent=self,
        )
        dialog.folders_requested.connect(self._folders_requested.emit)
        dialog.chosen.connect(on_chosen)
        self._dialogs["folders"] = dialog
        self._present(dialog)
        dialog.start()  # connected first, so the answer for "/" has a home

    def _on_folders_listed(self, path: str, names: object) -> None:
        dialog = self._dialogs.get("folders")
        if not isinstance(dialog, RemoteFolderDialog) or not isinstance(names, list):
            return
        try:
            dialog.add_folders(path, names)
        except RuntimeError:
            self._dialogs.pop("folders", None)

    def _on_folders_failed(self, path: str, message: str) -> None:
        dialog = self._dialogs.get("folders")
        if isinstance(dialog, RemoteFolderDialog):
            try:
                dialog.show_error(path, message)
                return
            except RuntimeError:
                self._dialogs.pop("folders", None)
        self._set_status(f"{path}: {message}")

    def _on_local_drop(self, payload: object) -> None:
        """Files dropped on the local pane from outside are copied in."""
        paths, target = _dropped(payload, self._local.path)
        if not paths:
            return
        for path in paths:
            try:
                if os.path.isdir(path):
                    shutil.copytree(
                        path, os.path.join(target, os.path.basename(path)),
                        dirs_exist_ok=True,
                    )
                else:
                    shutil.copy2(path, target)
            except OSError as exc:
                self._set_status(f"{path}: {exc}")
        self._load_local(target)

    def _on_remote_drop(self, payload: object) -> None:
        """Files dropped on the remote pane from outside are uploaded."""
        paths, target = _dropped(payload, self._remote.path or "/")
        if not paths or not self._require_connection():
            return
        items = [(path, os.path.isdir(path)) for path in paths if os.path.exists(path)]
        if not items:
            return
        if not self._confirm_production(f"upload {len(items)} item(s) to"):
            return
        rules = self._manual_rules(items)
        self._upload_requested.emit((items, rules), target)

    def _on_pane_drop(self, payload: object) -> None:
        """Rows dragged from one pane and dropped on the other."""
        if not isinstance(payload, dict):
            return
        base = str(payload.get("base") or "")
        target = str(payload.get("target") or "")
        from_remote = bool(payload.get("remote"))
        items: list[tuple[str, bool]] = []
        for entry in payload.get("items", []):
            try:
                name, is_dir = str(entry[0]), bool(entry[1])
            except (IndexError, TypeError, ValueError):
                continue
            source = RemoteFS.join(base, name) if from_remote else os.path.join(base, name)
            items.append((source, is_dir))
        if not items or not target or not self._require_connection():
            return
        if from_remote:
            os.makedirs(target, exist_ok=True)
            self._download_requested.emit((items, self._ignore_rules()), target)
            self._set_status(f"Downloading {len(items)} item(s) to {target}.")
            return
        if not self._confirm_production(f"upload {len(items)} item(s) to"):
            return
        rules = self._manual_rules(items)
        self._upload_requested.emit((items, rules), target)

    def _on_upload(self) -> None:
        if not self._require_connection():
            return
        selection = self._local.selection()
        if not selection:
            self._set_status("Select something in the local pane to upload.")
            return
        if not self._confirm_production(f"upload {len(selection)} item(s) to"):
            return
        items = [(self._local_child(name), is_dir) for name, is_dir in selection]
        rules = self._manual_rules(items)
        self._upload_requested.emit((items, rules), self._remote.path or "/")

    def _on_download(self) -> None:
        if not self._require_connection():
            return
        selection = self._remote.selection()
        if not selection:
            self._set_status("Select something in the remote pane to download.")
            return
        items = [(self._remote_child(name), is_dir) for name, is_dir in selection]
        self._download_requested.emit((items, self._ignore_rules()), self._local.path)

    def _on_mkdir(self) -> None:
        side = "remote" if self._remote_active else "local"
        name, ok = QInputDialog.getText(
            self, "New folder", f"Name of the new {side} folder:"
        )
        name = name.strip()
        if not ok or not name:
            return
        if self._remote_active:
            if not self._require_connection():
                return
            self._mkdir_requested.emit(self._remote_child(name))
        else:
            try:
                os.mkdir(self._local_child(name))
            except OSError as exc:
                QMessageBox.warning(self, "Could not create folder", str(exc))
                return
            self._load_local(self._local.path)

    def _on_mkfile(self) -> None:
        """Create an empty file in whichever pane is active."""
        side = "remote" if self._remote_active else "local"
        name, ok = QInputDialog.getText(
            self, "New file", f"Name of the new {side} file:"
        )
        name = name.strip().replace("\\", "/").strip("/")
        if not ok or not name:
            return
        if self._remote_active:
            if not self._require_connection():
                return
            if not self._confirm_production(f"create {name} on"):
                return
            self._mkfile_requested.emit(
                RemoteFS.join(self._remote.path or "/", name)
            )
            return
        target = os.path.join(self._local.path, name.replace("/", os.sep))
        try:
            os.makedirs(os.path.dirname(target) or self._local.path, exist_ok=True)
            # "x": never truncate a file that is already there. Creating one
            # is not the same request as emptying one.
            with open(target, "x"):
                pass
        except FileExistsError:
            self._set_status(f"{name} is already there; it was left alone.")
            return
        except OSError as exc:
            QMessageBox.warning(self, "Could not create file", str(exc))
            return
        self._load_local(self._local.path)
        self._set_status(f"Created {name}.")

    def _on_rename(self) -> None:
        pane = self._active_pane()
        selection = pane.selection()
        if len(selection) != 1:
            self._set_status("Select exactly one entry to rename.")
            return
        old_name, _is_dir = selection[0]
        new_name, ok = QInputDialog.getText(
            self, "Rename", "New name:", text=old_name
        )
        new_name = new_name.strip()
        if not ok or not new_name or new_name == old_name:
            return
        if self._remote_active:
            if not self._require_connection():
                return
            self._rename_requested.emit(
                self._remote_child(old_name), self._remote_child(new_name)
            )
        else:
            try:
                os.rename(self._local_child(old_name), self._local_child(new_name))
            except OSError as exc:
                QMessageBox.warning(self, "Could not rename", str(exc))
                return
            self._load_local(self._local.path)

    def _on_delete(self) -> None:
        pane = self._active_pane()
        selection = pane.selection()
        if not selection:
            self._set_status("Select something to delete.")
            return
        side = "remote" if self._remote_active else "local"
        names = ", ".join(name for name, _ in selection[:5])
        if len(selection) > 5:
            names += f", … ({len(selection)} total)"
        has_folder = any(is_dir for _, is_dir in selection)
        detail = f"Delete the following from the {side} side?\n\n{names}"
        if has_folder:
            detail += "\n\nFolders are deleted with everything inside them."
        if self._remote_active and not self._confirm_production("delete files on"):
            return
        confirm = QMessageBox.question(self, "Delete", detail)
        if confirm != QMessageBox.StandardButton.Yes:
            return
        if self._remote_active:
            if not self._require_connection():
                return
            self._delete_requested.emit(
                [
                    (self._remote_child(name), self._deletes_as_tree(name, is_dir))
                    for name, is_dir in selection
                ]
            )
        else:
            self._delete_local(selection)

    def _deletes_as_tree(self, name: str, is_dir: bool) -> bool:
        """Whether this entry should be removed as a directory.

        A symlink pointing at a directory lists as a directory, and following
        one would empty whatever it points at while leaving the link behind.
        Deleting a link means deleting the link, so it goes as a file - which
        the pane can tell us, because the listing already knows.
        """
        if not is_dir:
            return False
        entry = self._remote.entry(name)
        return not (entry is not None and entry.is_link)

    def _delete_local(self, selection: list[tuple[str, bool]]) -> None:
        for name, is_dir in selection:
            target = self._local_child(name)
            try:
                if is_dir:
                    shutil.rmtree(target)
                else:
                    os.unlink(target)
            except OSError as exc:
                QMessageBox.warning(self, "Could not delete", f"{name}: {exc}")
        self._load_local(self._local.path)

    def _on_cancel(self) -> None:
        # cancel() only flips a flag, so calling it across threads is safe.
        self._worker.cancel()
        self._set_status("Cancelling…")

    def _on_clear_finished(self) -> None:
        self._clear_finished_requested.emit()
        self._queue_panel.remove_finished()

    def _queue_panel_visible(self, visible: bool) -> None:
        self._queue_panel.setVisible(visible)
        self._queue_auto_opened = False
        self._queue_linger.stop()

    # ----- permissions and links -----------------------------------------
    def _on_permissions(self) -> None:
        if not self._require_connection():
            return
        selection = self._remote.selection()
        if len(selection) != 1:
            self._set_status("Select exactly one remote entry.")
            return
        name, is_dir = selection[0]
        entry = self._remote.entry(name)
        dialog = PermissionsDialog(
            name,
            entry.mode if entry is not None else None,
            is_dir=is_dir,
            allow_recursive=Capability.EXEC in self._capabilities,
            parent=self,
        )
        if not dialog.exec():
            return
        mode = dialog.mode()
        if perm.is_risky(mode):
            confirm = QMessageBox.question(
                self,
                "Are you sure?",
                f"{perm.describe(mode, is_dir=is_dir)} is more permissive than "
                "it usually should be. Apply it anyway?",
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return
        self._chmod_requested.emit(
            self._remote_child(name), mode, dialog.recursive(), dialog.scope()
        )

    def _on_link_target(self) -> None:
        if not self._require_connection():
            return
        selection = self._remote.selection()
        if len(selection) != 1:
            return
        name, _is_dir = selection[0]
        entry = self._remote.entry(name)
        if entry is None or not entry.is_link:
            self._set_status(f"{name} is not a symbolic link.")
            return
        dialog = LinkTargetDialog(name, entry.link_target, self)
        if not dialog.exec():
            return
        target = dialog.target()
        if target and target != entry.link_target:
            if not self._confirm_production("change a symlink on"):
                return
            self._symlink_requested.emit(target, self._remote_child(name))

    # ----- server-side tools ---------------------------------------------
    def _on_archive(self) -> None:
        if not self._require_shell():
            return
        selection = self._remote.selection()
        if not selection:
            self._set_status("Select what to put in the archive.")
            return
        stem = selection[0][0] if len(selection) == 1 else "archive"
        dialog = ArchiveDialog(len(selection), f"{stem}.tar.gz", self)
        if not dialog.exec():
            return
        name = dialog.name()
        if not name:
            return
        self._archive_requested.emit(
            self._remote.path or "/",
            "\n".join(item[0] for item in selection),
            RemoteFS.join(self._remote.path or "/", name),
            dialog.kind(),
        )
        self._set_status(f"Packing {len(selection)} item(s) on the server…")

    def _on_extract(self) -> None:
        if not self._require_shell():
            return
        selection = self._remote.selection()
        if len(selection) != 1:
            self._set_status("Select one archive to unpack.")
            return
        name = selection[0][0]
        from mysql_runner.transfer.remote_exec import archive_kind_for

        if not archive_kind_for(name):
            self._set_status(f"{name} is not an archive this can unpack.")
            return
        target, ok = QInputDialog.getText(
            self,
            "Unpack",
            "Unpack into which directory on the server?",
            text=self._remote.path or "/",
        )
        if not ok or not target.strip():
            return
        self._extract_requested.emit(self._remote_child(name), target.strip())
        self._set_status(f"Unpacking {name} on the server…")

    def _on_search(self) -> None:
        if not self._require_shell():
            return
        dialog = self._dialogs.get("grep")
        if not isinstance(dialog, RemoteSearchDialog):
            dialog = RemoteSearchDialog(self._remote.path or "/", self)
            dialog.search_requested.connect(self._grep_requested.emit)
            dialog.open_requested.connect(self._on_open_search_hit)
            self._dialogs["grep"] = dialog
        dialog.show()
        dialog.raise_()

    def _show_grep(self, payload: object) -> None:
        dialog = self._dialogs.get("grep")
        if isinstance(dialog, RemoteSearchDialog):
            dialog.show_results(payload)

    def _on_open_search_hit(self, path: str, _line: int) -> None:
        self._list_remote(RemoteFS.parent(path))

    def _on_disk_usage(self) -> None:
        if not self._require_shell():
            return
        dialog = self._dialogs.get("disk_usage")
        if not isinstance(dialog, DiskUsageDialog):
            dialog = DiskUsageDialog(self._remote.path or "/", self)
            dialog.usage_requested.connect(self._disk_usage_requested.emit)
            dialog.open_requested.connect(self._list_remote)
            self._dialogs["disk_usage"] = dialog
        dialog.show()
        dialog.raise_()
        dialog.start()

    def _show_disk_usage(self, payload: object) -> None:
        dialog = self._dialogs.get("disk_usage")
        if isinstance(dialog, DiskUsageDialog):
            dialog.show_usage(payload)

    def _on_logs(self) -> None:
        if not self._require_shell():
            return
        self._logs_requested.emit(self._remote.path or "/")
        self._set_status("Looking for log files…")

    def _show_logs(self, payload: object) -> None:
        candidates = payload if isinstance(payload, list) else []
        first = candidates[0] if candidates else ""
        dialog = LogViewerDialog(self._spec, first, candidates=candidates, parent=self)
        self._dialogs["logs"] = dialog
        dialog.show()

    def _on_command_bar(self) -> None:
        if not self._require_shell():
            return
        dialog = self._dialogs.get("exec")
        if not isinstance(dialog, CommandBar):
            dialog = CommandBar(
                self._remote.path or "/",
                history=self._shell_history.entries(),
                parent=self,
            )
            dialog.command_requested.connect(self._on_run_command)
            self._dialogs["exec"] = dialog
        dialog.show()
        dialog.raise_()

    def _on_run_command(self, command: str, cwd: str) -> None:
        self._shell_history.add(command)
        if self._is_production and self._settings.production_guard:
            if not self._confirm_production(f"run “{command}” on"):
                return
        self._exec_requested.emit(command, cwd)

    def _show_exec(self, payload: object) -> None:
        dialog = self._dialogs.get("exec")
        if isinstance(dialog, CommandBar):
            dialog.show_result(payload)
        elif payload is not None:
            self._set_status(getattr(payload, "stdout", "").strip()[:400])

    def _on_snippets(self) -> None:
        selection = self._remote.selection()
        context = {
            "remote_dir": self._remote.path or "/",
            "local_dir": self._local.path,
            "file": selection[0][0] if selection else "",
            "path": self._remote_child(selection[0][0]) if selection else "",
            "host": self._profile.host,
            "user": self._profile.username,
        }
        dialog = SnippetsDialog(
            self._snippets,
            context,
            can_run=Capability.EXEC in self._capabilities,
            parent=self,
        )
        dialog.run_requested.connect(
            lambda command: self._on_run_command(command, self._remote.path or "/")
        )
        self._dialogs["snippets"] = dialog
        dialog.show()

    def _on_terminal(self) -> None:
        """Open a shell on this server, whatever this session is speaking.

        Deliberately not behind :meth:`_require_shell`. A shell is a property
        of the machine, not of the protocol this tab happens to be using: FTP
        has none of its own, so the window opens an SSH session to the same
        host instead. It is not behind _require_connection either - when FTP
        is refusing to log in, a terminal is exactly what you want next.
        """
        self.shell_requested.emit(self._profile, self._remote.path or "")

    def _on_external_terminal(self) -> None:
        """Hand this session to PuTTY / Windows Terminal / ssh.exe.

        Asked of the window for the same reason as the embedded shell: on an
        FTP connection this is an SSH login with credentials saved for
        something else, which is a question, and the window is what can
        remember the answer.
        """
        self.external_shell_requested.emit(self._profile, self._remote.path or "")

    # ----- history / undo -------------------------------------------------
    def _on_history(self) -> None:
        dialog = HistoryDialog(
            self._history_store,
            profile_id=self._profile.id,
            profile_label=self._profile.label,
            parent=self,
        )
        dialog.undo_requested.connect(self._on_undo_entry)
        self._dialogs["history"] = dialog
        dialog.show()

    def _on_undo_entry(self, entry_id: str) -> None:
        # The journal is re-read when the worker reports back; see
        # _on_op_message.
        self._undo_requested.emit(entry_id)

    def _on_undo_last(self) -> None:
        entry = self._history_store.latest_undoable(profile_id=self._profile.id)
        if entry is None:
            self._set_status("Nothing this app overwrote is still recoverable.")
            return
        confirm = QMessageBox.question(
            self,
            "Undo the last replace?",
            f"Put the previous version of {entry.name} back?\n\n{entry.target}",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        self._undo_requested.emit(entry.id)

    def _fill_history_menu(self, menu: QMenu) -> None:
        """Undo the last replace, when there is one, then the full history."""
        menu.clear()
        latest = self._history_store.latest_undoable(profile_id=self._profile.id)
        if latest is not None:
            undo = menu.addAction(f"Undo: put back {latest.name}", self._on_undo_last)
            undo.setShortcut(QKeySequence("Ctrl+Z"))
            # The tab owns the real shortcut; this only shows it in the menu.
            undo.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
            undo.setToolTip(latest.target)
            menu.addSeparator()
        menu.addAction("Show history…", self._on_history)

    def _show_digest(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        path = payload.get("path", "")
        digest = payload.get("digest", "")
        if not digest:
            self._set_status(f"Could not hash {path}.")
            return
        local_note = ""
        name = RemoteFS.basename(path)
        candidate = os.path.join(self._local.path, name)
        # A name like \\host\share\x would send Windows off to log in there.
        if not localnames.problem(name) and os.path.isfile(candidate):
            from mysql_runner.transfer.hashing import hash_local_file

            try:
                local_digest = hash_local_file(candidate)
            except Exception:
                local_digest = ""
            if local_digest:
                same = "identical to" if local_digest == digest else "different from"
                local_note = f"\n\nThe local {name} is {same} this."
        QMessageBox.information(
            self, f"Digest - {name}", f"sha256\n{digest}{local_note}"
        )

    # ----- context menus -------------------------------------------------
    def _show_menu(self, position, *, remote: bool) -> None:
        menu = QMenu(self)
        # Without this a disabled entry can only shrug; with it, it says why.
        menu.setToolTipsVisible(True)
        self._fill_pane_menu(menu, remote=remote)
        menu.exec(position)

    def _fill_pane_menu(self, menu: QMenu, *, remote: bool) -> None:
        """Right-click on a pane: what applies to what is picked, nothing more.

        Entries that cannot apply are left out rather than greyed - the menu
        was twenty-odd lines, most of them dead for any one click. The few
        that stay disabled do so with a reason on their tooltip.
        """
        pane = self._remote if remote else self._local
        selection = pane.selection()
        one = len(selection) == 1
        one_file = one and not selection[0][1]
        editor = self._editor()
        editor_name = self._editor_name()

        if remote:
            if selection:
                menu.addAction("Download", self._on_download)
            if one_file:
                menu.addAction(
                    "Edit locally", lambda: self._on_edit_remote(selection[0][0])
                )
                in_editor = menu.addAction(
                    f"Open in {editor_name}",
                    lambda: self._open_remote_in_editor(selection[0][0]),
                )
                in_editor.setEnabled(editor is not None)
                in_editor.setToolTip(
                    _NO_EDITOR_HINT
                    if editor is None
                    else f"Downloads {selection[0][0]} and uploads every save "
                    "back to the server while this tab is open."
                )
        else:
            if selection:
                menu.addAction("Upload", self._on_upload)
            if one_file:
                menu.addAction("Open", lambda: self._on_open_local(selection[0][0]))
        if selection:
            menu.addSeparator()
            if one:
                menu.addAction("Rename (F2)", self._on_rename)
            menu.addAction("Delete (Del)", self._on_delete)
        menu.addAction("New folder (F7)", self._on_mkdir)
        menu.addAction("New file (Shift+F4)", self._on_mkfile)
        menu.addSeparator()

        if remote:
            self._fill_server_menu(menu.addMenu("On the server"), selection)
            menu.addAction("Copy remote path", self._copy_remote_path)
        else:
            folder = self._selected_local_dir()
            synced = self._sync_store.find(self._profile.id, folder)
            sync_menu = menu.addMenu(
                "Sync folder" if synced is None else f"Sync folder ({synced.mode.label})"
            )
            self._fill_sync_menu(sync_menu)
            if selection:
                self._fill_ignore_menu(menu, selection)
            menu.addSeparator()
            menu.addAction("Open in Explorer", self._open_in_explorer)
            local_in_editor = menu.addAction(
                f"Open in {editor_name}", self._open_local_in_editor
            )
            local_in_editor.setEnabled(editor is not None)
            local_in_editor.setToolTip(
                _NO_EDITOR_HINT
                if editor is None
                else "Opens what is selected, or this folder when nothing is."
            )
            menu.addAction("Copy path", self._copy_local_path)
        menu.addAction(
            "Start here next time", lambda: self._set_default_folder(remote=remote)
        ).setToolTip(
            "Open this folder automatically whenever this connection is opened"
        )
        menu.addSeparator()
        menu.addAction("Compare with the server (F9)", lambda: self._on_compare())
        if not remote and find_repo(self._local.path):
            menu.addAction("Git history…", self._open_git_history)
        menu.addAction("Refresh", pane.refresh)

    def _fill_server_menu(self, sub: QMenu, selection: list[tuple[str, bool]]) -> None:
        """Things that run on the server, for what is picked or the folder."""
        sub.setToolTipsVisible(True)
        has_shell = Capability.EXEC in self._capabilities
        one = len(selection) == 1
        entry = self._remote.entry(selection[0][0]) if one else None
        if one and Capability.CHMOD in self._capabilities:
            sub.addAction("Permissions…", self._on_permissions)
        if entry is not None and entry.is_link:
            sub.addAction("Link target…", self._on_link_target)
        if one and not selection[0][1]:
            sub.addAction("Digest…", self._on_digest_selected)
        if has_shell and selection:
            sub.addAction("Archive on the server…", self._on_archive)
        if has_shell and one:
            sub.addAction("Unpack here…", self._on_extract)
        if not sub.isEmpty():
            sub.addSeparator()
        if has_shell:
            sub.addAction("Search here…", self._on_search)
            sub.addAction("Disk usage here…", self._on_disk_usage)
        # Not gated on has_shell: see _on_terminal.
        sub.addAction("Open a shell here", self._on_terminal)
        editor_name = self._editor_name()
        folder_in_editor = sub.addAction(
            f"Open this folder in {editor_name} over SSH",
            self._open_remote_folder_in_editor,
        )
        blocked = (
            _NO_EDITOR_HINT if self._editor() is None else self._remote_ssh_block()
        )
        if blocked:
            folder_in_editor.setEnabled(False)
            folder_in_editor.setToolTip(blocked)
        else:
            folder_in_editor.setToolTip(
                f"{editor_name} edits the files where they are, over its own "
                "SSH session - nothing is downloaded. Needs its Remote-SSH "
                "extension."
            )

    # ----- excluding things from deploys ----------------------------------
    # The rules that keep node_modules and .env off a server are a text file
    # everybody knows the syntax of and nobody wants to open mid-deploy. The
    # decision, though, is always made *looking at the file* - "not that one" -
    # so the menu on the file is where it belongs, and the rule it writes is
    # anchored to the exact path rather than the bare name, so excluding
    # /config/db.php does not also silence a db.php somewhere else.
    def _ignore_root(self) -> str:
        """The folder whose .deployignore governs what the local pane sends.

        The rules that a transfer actually consults come from the folder the
        sync rule names, or - with no rule - from the folder on show. Writing
        anywhere else produces a file that looks right and changes nothing.
        """
        rule = self._sync_store.owner(self._profile.id, self._local.path)
        if rule is not None and os.path.isdir(rule.local):
            return rule.local
        return self._local.path

    def _fill_ignore_menu(self, menu, selection: list[tuple[str, bool]]) -> None:
        """The "never deploy this" entries for the current local selection."""
        root = self._ignore_root()
        submenu = menu.addMenu("Never deploy")
        if not selection:
            submenu.setEnabled(False)
            return
        folders = sum(1 for _name, is_dir in selection if is_dir)
        files = len(selection) - folders
        if len(selection) == 1:
            name, is_dir = selection[0]
            what = f"“{name}” and everything in it" if is_dir else f"“{name}”"
        else:
            parts = []
            if folders:
                parts.append(f"{folders} folder(s) and everything in them")
            if files:
                parts.append(f"{files} file(s)")
            what = " and ".join(parts)
        exact = submenu.addAction(f"Add {what} to .deployignore")
        exact.triggered.connect(lambda: self._ignore_selection(by_name=False))
        if files:
            names = submenu.addAction(
                "Add by name, anywhere in the tree"
                if len(selection) > 1
                else f"Add every file named “{selection[0][0]}”"
            )
            names.triggered.connect(lambda: self._ignore_selection(by_name=True))
            names.setToolTip(
                "An unanchored rule: it also excludes files of that name in "
                "any subfolder"
            )
        submenu.addSeparator()
        show = submenu.addAction("Open .deployignore")
        show.triggered.connect(self._open_ignore_file)
        show.setToolTip(
            f"{ignore_file_path(root)} - the rules this folder's transfers use"
        )
        if os.path.normcase(root) != os.path.normcase(self._local.path):
            note = submenu.addAction(f"Rules live in {root}")
            note.setEnabled(False)

    def _ignore_selection(self, *, by_name: bool) -> None:
        """Write rules for the selected rows into the governing .deployignore."""
        selection = self._local.selection()
        if not selection:
            return
        root = self._ignore_root()
        if not root or not os.path.isdir(root):
            self._set_status("There is no local folder to write rules for.")
            return
        patterns: list[str] = []
        for name, is_dir in selection:
            full = self._local_child(name)
            if by_name and not is_dir:
                patterns.append(name)
                continue
            pattern = pattern_for(root, full, is_dir=is_dir)
            if pattern:
                patterns.append(pattern)
            else:
                # Outside the folder the rules govern: an anchored rule for it
                # would silently match nothing.
                self._set_status(
                    f"{full} is not inside {root}, so a rule there would not "
                    "apply to it."
                )
        if not patterns:
            return
        try:
            path, added = add_patterns(root, patterns)
        except OSError as exc:
            self._set_status(f"Could not write {root}\\.deployignore: {exc}")
            return
        if not added:
            self._set_status(f"Already in {path}: {', '.join(patterns)}")
            return
        self._set_status(
            f"Added {', '.join(added)} to {path}. "
            "Syncs, batch uploads and comparisons skip them from now on."
        )
        # The watcher and any armed rule read the file when they start, so the
        # ones running now have to be given the new rules.
        self._restart_ignore_consumers()

    def _restart_ignore_consumers(self) -> None:
        """Re-read the ignore rules everything currently watching is using."""
        for rule_id in list(self._sync_watchers):
            rule = self._rule(rule_id)
            if rule is not None:
                self._start_sync_rule(rule)

    def _open_ignore_file(self) -> None:
        """Show the rules themselves, creating the file if it is not there."""
        root = self._ignore_root()
        path = ignore_file_path(root) if root else ""
        if not path:
            return
        if not os.path.exists(path):
            try:
                open(path, "a", encoding="utf-8").close()
            except OSError as exc:
                self._set_status(f"Could not create {path}: {exc}")
                return
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices

        QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        self._set_status(f"Opened {path}")

    def _set_default_folder(self, *, remote: bool) -> None:
        """Remember the folder in view as where this connection opens.

        Every session with a server starts in the same two places, and getting
        there was four clicks that nobody should have to repeat. The folder a
        single selected directory names wins over the one on show, because
        right-clicking a folder and being sent to its parent would be a lie.
        """
        pane = self._remote if remote else self._local
        selection = pane.selection()
        if len(selection) == 1 and selection[0][1]:
            target = (
                self._remote_child(selection[0][0])
                if remote
                else self._local_child(selection[0][0])
            )
        else:
            target = pane.path
        if not target:
            self._set_status("There is no folder here to remember.")
            return
        if remote:
            self._profile.remote_dir = target
            side = "The server side"
        else:
            self._profile.local_dir = target
            side = "This machine's side"
        self.profile_changed.emit(self._profile)
        self._set_status(
            f"{side} of {self._profile.label} will open at {target} from now on."
        )

    def _on_digest_selected(self) -> None:
        selection = self._remote.selection()
        if len(selection) != 1:
            return
        self._tool_progress.start("Hashing…")
        self._digest_requested.emit(self._remote_child(selection[0][0]))

    def _copy_remote_path(self) -> None:
        selection = self._remote.selection()
        path = (
            self._remote_child(selection[0][0]) if selection else self._remote.path
        )
        self._copy_to_clipboard(path)

    def _copy_local_path(self) -> None:
        selection = self._local.selection()
        path = self._local_child(selection[0][0]) if selection else self._local.path
        self._copy_to_clipboard(path)

    def _copy_to_clipboard(self, text: str) -> None:
        from PyQt6.QtWidgets import QApplication

        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
            self._set_status(f"Copied {text}")

    def _open_in_explorer(self) -> None:
        selection = self._local.selection()
        target = (
            self._local_child(selection[0][0]) if selection else self._local.path
        )
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices

        QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    # ----- guards ---------------------------------------------------------
    def _require_connection(self) -> bool:
        if self._connected:
            return True
        self._set_status("Not connected.")
        return False

    def _require_shell(self) -> bool:
        if not self._require_connection():
            return False
        if Capability.EXEC in self._capabilities:
            return True
        QMessageBox.information(
            self,
            "Not available on this connection",
            "This is a file-transfer-only protocol, so there is no shell to run "
            "anything in. Connect over SFTP for the server-side tools.",
        )
        return False

    def _manual_rules(self, items) -> IgnoreRules:
        """The ignore rules to use for an upload somebody picked by hand.

        The ignore list keeps junk out of a bulk push - node_modules, caches,
        build output, and .env, which usually holds secrets that should not be
        copied over a server's own. For anything automatic that is right, and a
        commit-driven sync must go on obeying it: quietly overwriting a live
        .env with a developer's local one is a genuinely bad afternoon.

        Applied to a file someone selected and pressed Upload on, it is simply
        wrong. Picking the file *is* the decision, and there is nobody else to
        ask. It also failed in the worst possible way - filtered out before a
        queue was ever built, so there was no queue entry, no warning and no
        error, and .env just never went anywhere.

        So every entry named here goes, whatever the rules say. Walking *into*
        a selected folder still filters, so dragging a project folder across
        does not drag node_modules with it.
        """
        rules = self._ignore_rules()
        names = [
            os.path.basename(path.rstrip("\\/")) or path for path, _ in items
        ]
        held = [
            name
            for name, (_path, is_dir) in zip(names, items)
            if rules.is_ignored(name, is_dir=is_dir)
        ]
        if held:
            # Worth saying out loud - not worth a dialog in the way.
            shown = ", ".join(held[:4])
            if len(held) > 4:
                shown += f", and {len(held) - 4} more"
            subject = "is" if len(held) == 1 else "are"
            self._set_status(
                f"Sending {shown} - normally {subject} held back by the ignore "
                "rules, but you picked it."
            )
        return rules.allowing(names)

    def _confirm_production(self, action: str) -> bool:
        """Ask before anything destructive on a production connection.

        The warning can be switched off from inside itself, per connection:
        someone deploying to the same live site all day is answering the same
        question dozens of times, and a prompt answered by reflex has stopped
        being a safeguard. Settings can turn it back on for everything.
        """
        if not self._is_production or not self._settings.production_guard:
            return True
        if self._profile.id in self._settings.production_guard_off:
            return True
        box = QMessageBox(self)
        box.setWindowTitle("PRODUCTION")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(
            f"You are about to {action} {self._profile.label}, which is marked "
            "as production.\n\nGo ahead?"
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel
        )
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        remember = QCheckBox("Don't ask again for this connection")
        remember.setToolTip(
            "Uploads to this server stop asking. Settings ▸ Ask before "
            "production changes turns it back on for every connection."
        )
        box.setCheckBox(remember)
        confirmed = box.exec() == QMessageBox.StandardButton.Yes
        if confirmed and remember.isChecked():
            self._settings.production_guard_off.append(self._profile.id)
            self._settings.save()
            self._set_status(
                f"{self._profile.label}: production warnings are off for this "
                "connection."
            )
        return confirmed

    # ----- saying what will happen before it does --------------------------
    # The hardest thing about a two-pane transfer window is that nothing on it
    # says which way anything is about to go. Every control looks alike, so a
    # new user presses whichever word they recognise - and on a production
    # server the first word people recognise turns out to be "Compare".
    #
    # So the pair of transfer buttons is treated as one question with one
    # answer: whichever pane you are working in decides which of them is *the*
    # action, that one is the only loud control on screen, and it says out loud
    # what pressing it would do - how many items, and into which folder. A
    # button that cannot be pressed keeps its place and explains itself rather
    # than disappearing, so the layout never moves under anyone.
    def _refresh_actions(self) -> None:
        """Point the transfer pair at what is actually selected, and say so."""
        local = self._local.selection()
        remote = self._remote.selection()
        # The active pane decides, except when only the other one has anything
        # picked - then the user has already answered by selecting.
        uploading = not self._remote_active
        if local and not remote:
            uploading = True
        elif remote and not local:
            uploading = False
        elif not local and not remote:
            # Nothing picked anywhere, so nothing has been said yet. Offer
            # uploading: this is a deployment tool, and the remote pane being
            # the one that happens to hold focus at startup is not a reason to
            # point the loud button at the user's own disk.
            uploading = True

        remote_path = self._remote.path
        local_path = self._local.path
        self._dress_action(
            self._upload_btn,
            primary=uploading,
            count=len(local),
            # Local is on the left and the server on the right, so things
            # going up travel rightwards - the arrow points where they land.
            arrow="arrow-right",
            verb="Upload",
            target=remote_path or "the server",
            short=(remote_path.rstrip("/").rsplit("/", 1)[-1] or "/")
            if remote_path else "",
            empty="Pick files on the left to upload",
            blocked="" if self._connected else "Not connected yet",
        )
        self._dress_action(
            self._download_btn,
            primary=not uploading,
            count=len(remote),
            arrow="arrow-left",
            verb="Download",
            target=local_path or "this machine",
            short=(os.path.basename(local_path.rstrip("\\/")) or local_path)
            if local_path else "",
            empty="Pick files on the right to download",
            blocked="" if self._connected else "Not connected yet",
        )

    def _dress_action(
        self, button, *, primary: bool, count: int, arrow: str, verb: str,
        target: str, short: str, empty: str, blocked: str,
    ) -> None:
        """Give one transfer button its label, its tooltip and its weight.

        The label names the folder things will land in ("Upload 2 to hr"),
        so what the press does can be read off the button itself. Only the
        last folder: the whole path would make the button grow and shrink
        as you navigate, and it is in the tooltip.
        """
        role = "primary" if primary else "secondary"
        if button.objectName() != role:
            button.setObjectName(role)
            # A stylesheet is matched when the name is set, so a widget that
            # changes role has to be repolished or it keeps the old look.
            button.style().unpolish(button)
            button.style().polish(button)
        enabled = bool(count) and not blocked
        button.setEnabled(enabled)
        colours = theme.palette(self._dark)
        if not enabled:
            tint = colours.text_faint
        elif primary:
            tint = colours.primary_text
        else:
            tint = colours.text
        button.setIconSize(QSize(15, 15))
        button.setIcon(theme.line_icon(arrow, self._dark, size=15, colour=tint))
        if not count:
            button.setText(verb)
            button.setToolTip(blocked or empty)
            return
        button.setText(f"{verb} {count} to {short}" if short else f"{verb} {count}")
        button.setToolTip(
            blocked
            or f"{verb} {_plural(count, 'item')} into {target}"
        )

    def _set_connection_state(self, state: str, text: str = "") -> None:
        """The dot and word in the corner: connecting, connected, or not.

        Connection state used to live only in the status line, mixed in with
        every other message and overwritten by the next one - so "why is
        nothing happening?" had no answer on screen. One dot, always in the
        same place, in the one colour that says which of three things is true.
        """
        labels = {
            "busy": "Connecting…",
            "ok": "Connected",
            "fail": "Not connected",
        }
        pill = self._state_pill
        pill.setText(labels.get(state, state))
        pill.setToolTip(text or labels.get(state, ""))
        dot = self._state_dot
        dot.setToolTip(pill.toolTip())
        if dot.property("state") != state:
            dot.setProperty("state", state)
            dot.style().unpolish(dot)
            dot.style().polish(dot)

    # ----- status ---------------------------------------------------------
    def _set_status(self, message: str) -> None:
        self._status.setText(message)

    # ----- teardown -------------------------------------------------------
    def cleanup(self) -> None:
        """Cancel any transfer, close the connection, stop the thread."""
        self._closing = True
        self._abandon_bridge_jobs("the tab was closed before it finished")
        self._edit_timer.stop()
        self._edit_watch.clear()
        self._edit_editors.clear()
        # Scratch copies of edited files; the editor may still hold one open,
        # in which case it stays until Windows cleans the temp directory.
        shutil.rmtree(self._edit_root, ignore_errors=True)
        shutil.rmtree(self._export_root, ignore_errors=True)
        if self._repo_watcher is not None:
            self._repo_watcher.stop()
            self._repo_watcher = None
        for rule_id in list(self._sync_watchers) + list(self._git_watchers):
            self._stop_sync_rule(rule_id)
        for dialog in list(self._dialogs.values()):
            try:
                dialog.close()
            except RuntimeError:
                pass
        self._dialogs.clear()
        self._stats_stop.set()
        self._worker.cancel()
        self._worker.stop_transfers()
        self._worker.cancel_tools()
        # Stop the worker talking back before this widget starts tearing down.
        # A connection attempt still in flight would otherwise deliver its
        # result to a half-deleted tab.
        try:
            self._worker.disconnect()
        except (TypeError, RuntimeError):
            pass
        try:
            self._close_requested.emit()
        except RuntimeError:
            pass
        self._thread.quit()
        if not self._thread.wait(3000):
            _abandon_thread(self._thread, self._worker)
        elif self._worker.connected_now():
            # quit() beat the queued close to the event loop, so the session
            # is still open. Its thread has finished; closing can take a
            # moment and this one has a window to look after.
            threading.Thread(
                target=self._worker.close_connection, name="close-session", daemon=True
            ).start()


#: Worker threads that outlived the tab that owned them. See _abandon_thread.
_ABANDONED: set = set()


def _abandon_thread(thread, worker) -> None:
    """Let a thread that will not stop finish in its own time, safely.

    Closing a tab while it is still connecting is the case that matters. The
    worker is inside a blocking connect - a wrong host takes as long as the TCP
    timeout - so the quit posted to its event loop is not looked at until that
    returns, and the three-second wait gives up. What happened next was fatal
    rather than untidy: the QThread is parented to the tab, so deleting the tab
    deleted a *running* QThread, and Qt answers that by aborting the process.
    Dropping the last Python reference to the worker at the same moment did the
    same thing to a QObject another thread was still executing.

    So the pair is cut loose instead: reparented out of the widget, kept alive
    here, and dropped once the thread really does finish. The connection
    attempt runs to its timeout on a thread nobody is waiting for, which costs
    one socket for a few seconds and crashes nothing.
    """
    try:
        thread.setParent(None)
    except RuntimeError:
        return
    pair = (thread, worker)
    _ABANDONED.add(pair)

    def done() -> None:
        _ABANDONED.discard(pair)
        try:
            # The queued close never ran - quit() beat it to the event loop -
            # so the socket the connect finally opened is closed from here.
            # The worker's thread has finished, so nothing else is touching it.
            worker.close_connection()
        except Exception:
            pass
        try:
            worker.deleteLater()
            thread.deleteLater()
        except RuntimeError:
            pass

    thread.finished.connect(done)
    # It may have finished between the wait timing out and the connection
    # above being made, in which case nothing would ever fire.
    if thread.isFinished():
        done()


def _missing_local_reason(target: str) -> str:
    """Why a local directory is not there - naming the usual culprit.

    A mapped network drive that Explorer shows but this app cannot see is
    almost always elevation: mapped drives belong to the unelevated logon
    session, so running as administrator hides them completely. Saying so is
    the difference between a five-second fix and concluding the app is broken.
    """
    drive = mapped_drive_letter(target)
    if drive and running_elevated() and not os.path.isdir(drive + "\\"):
        return (
            f"{target} is not visible because Sitekeeper is running as "
            f"administrator, and Windows hides mapped network drives like "
            f"{drive} from elevated programs. Start it normally (without "
            f"'Run as administrator'), or use the \\\\server\\share path "
            "instead, which works either way."
        )
    return f"{target} is not a directory."


def _scan_local(target: str) -> list[RemoteEntry]:
    """One local directory, in the same shape as a remote listing."""
    entries: list[RemoteEntry] = []
    with os.scandir(target) as scan:
        for item in scan:
            try:
                stat_result = item.stat()
                size = stat_result.st_size
                modified = stat_result.st_mtime
            except OSError:
                size, modified = 0, None
            entries.append(
                RemoteEntry(
                    name=item.name,
                    is_dir=item.is_dir(),
                    size=size,
                    modified=modified,
                    is_link=item.is_symlink(),
                )
            )
    entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
    return entries


def _menu_button(text: str, tip: str, entries) -> QToolButton:
    """A button that drops a menu - how a row of seven buttons becomes one.

    ``entries`` is a sequence of (label, shortcut, callback); a None label
    inserts a separator.
    """
    button = QToolButton()
    button.setObjectName("menubutton")
    button.setText(f"{text}  ▾")
    button.setToolTip(tip)
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    menu = QMenu(button)
    for label, shortcut, callback in entries:
        if label is None:
            menu.addSeparator()
            continue
        action = menu.addAction(label, callback)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
            # The tab owns the real shortcuts; this only shows them in the menu.
            action.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
    button.setMenu(menu)
    return button


def _icon_button(kind: str, tip: str) -> QToolButton:
    """A small navigation button with a painted, theme-coloured glyph."""
    button = QToolButton()
    button.setIcon(theme.nav_icon(kind, True))
    button.setIconSize(QSize(14, 14))
    button.setToolTip(tip)
    button.setAutoRaise(True)
    button.setFixedSize(24, 22)
    return button


def _inside(child: str, parent: str) -> bool:
    """Whether ``child`` sits below ``parent`` (case-insensitively)."""
    if not child or not parent:
        return False
    mine = os.path.normcase(os.path.normpath(parent)).rstrip("\\/")
    theirs = os.path.normcase(os.path.normpath(child)).rstrip("\\/")
    return theirs.startswith(mine + os.sep)


def _same_path(a: str, b: str) -> bool:
    """Whether two local paths name the same directory (case-insensitively)."""
    if not a or not b:
        return False
    return (
        os.path.normcase(os.path.normpath(a)).rstrip("\\/")
        == os.path.normcase(os.path.normpath(b)).rstrip("\\/")
    )


def _dropped(payload: object, fallback: str) -> tuple[list[str], str]:
    """Unpack a paths_dropped payload: (local paths, directory to drop into)."""
    if isinstance(payload, dict):
        paths = [str(path) for path in payload.get("paths", [])]
        return paths, str(payload.get("target") or fallback)
    if isinstance(payload, list):  # older callers passed a bare list
        return [str(path) for path in payload], fallback
    return [], fallback


def _decode_rows(mime) -> dict | None:
    """The payload of a pane-to-pane drag, or None when this is not one."""
    if not mime.hasFormat(_ROWS_MIME):
        return None
    try:
        payload = json.loads(bytes(mime.data(_ROWS_MIME)).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict) or not payload.get("items"):
        return None
    return payload


def _hover_colour(dark: bool) -> QColor:
    """The tint used on the folder a drag is hovering over."""
    colour = QColor(theme.palette(dark).accent)
    colour.setAlpha(70)
    return colour


def _display_name(entry: RemoteEntry) -> str:
    """How one entry is shown: links with their target, the rest plain.

    Folders used to be bracketed; the folder icon says it now.
    """
    label = entry.name
    if entry.is_link:
        label = f"{label} →" + (f" {entry.link_target}" if entry.link_target else "")
    return label


# ----- formatting helpers -------------------------------------------------
def _transfer_key(upload: bool, destination: str) -> tuple[bool, str]:
    """Name one queued transfer the way both sides of the bridge will agree.

    Keyed on the destination rather than the source, because that is what
    identifies the job: two uploads of different local files to the same
    remote path are the same piece of work arriving twice, and the queue
    reports the destination either way. Direction is part of the key so a
    download to ``C:/x/a.php`` cannot be ticked off by an upload of it.
    """
    if upload:
        return (True, "/" + str(destination).replace("\\", "/").strip("/"))
    return (False, os.path.normcase(os.path.abspath(str(destination))))


def _human_size(size: int) -> str:
    if size <= 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB")
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def _plural(count: int, noun: str) -> str:
    """ "1 folder", "28 folders" - never "28 folder(s)"."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _short_time(epoch: float | None, *, today: date | None = None) -> str:
    """A listing date the way people say it: "Today 01:27", "3 Dec 21:11".

    A column of "2026-12-07 23:39" makes you read eleven characters to learn
    "yesterday". The full timestamp stays in the cell's tooltip. Month names
    are spelled out here rather than taken from strftime, which follows the
    machine's locale and would mix languages into an English interface.
    """
    if not epoch:
        return ""
    try:
        moment = datetime.fromtimestamp(epoch)
    except (OverflowError, OSError, ValueError):
        return ""
    today = today or date.today()
    day = moment.date()
    clock = moment.strftime("%H:%M")
    if day == today:
        return f"Today {clock}"
    if day == today - timedelta(days=1):
        return f"Yesterday {clock}"
    month = _MONTHS[day.month - 1]
    if day.year == today.year:
        return f"{day.day} {month} {clock}"
    return f"{day.day} {month} {day.year}"


def _human_time(epoch: float | None) -> str:
    if not epoch:
        return ""
    try:
        return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""
