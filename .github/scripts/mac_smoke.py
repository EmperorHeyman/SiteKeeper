"""Smoke test for the macOS build, run from source on the CI runner.

Imports every module, then builds the main window, the settings dialog and an
SFTP file-manager tab headless, the way the app does once it is unlocked.
Anything Windows-only that slipped into a path a Mac reaches fails here, with a
traceback in the log, instead of on somebody's Mac.

    QT_QPA_PLATFORM=offscreen python .github/scripts/mac_smoke.py
"""

from __future__ import annotations

import importlib
import os
import pkgutil
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# A throwaway home, so the vault, settings and known hosts it creates land
# nowhere that matters, and no keychain prompt can stall the run.
HOME = tempfile.mkdtemp(prefix="sitekeeper-smoke-")
# APPDATA as well: Windows pays no attention to HOME, and run there this once
# put its own vault in place of a real one.
for name in ("HOME", "APPDATA", "LOCALAPPDATA"):
    os.environ[name] = HOME
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"

# WebEngine has to be imported before the QApplication exists.
from PyQt6 import QtWebEngineWidgets  # noqa: E402,F401
from PyQt6.QtCore import QTimer  # noqa: E402
from PyQt6.QtWidgets import QApplication, QGroupBox  # noqa: E402

app = QApplication(sys.argv)


def step(text: str) -> None:
    print(f"ok  {text}", flush=True)


import mysql_runner  # noqa: E402

failed = []
for module in pkgutil.walk_packages(mysql_runner.__path__, "mysql_runner."):
    try:
        importlib.import_module(module.name)
    except Exception:
        failed.append(module.name)
        traceback.print_exc()
if failed:
    sys.exit("could not import: " + ", ".join(failed))
step("every module imports")

from mysql_runner import updater  # noqa: E402
from mysql_runner.crypto import vault as vault_mod  # noqa: E402
from mysql_runner.paths import app_data_dir  # noqa: E402
from mysql_runner.storage.models import ConnectionKind, ServerProfile  # noqa: E402
from mysql_runner.storage.settings import Settings  # noqa: E402
from mysql_runner.storage.store import ServerStore  # noqa: E402
from mysql_runner.ui.file_manager_tab import FileManagerTab  # noqa: E402
from mysql_runner.ui.main_window import MainWindow  # noqa: E402
from mysql_runner.ui.settings_dialog import SettingsDialog  # noqa: E402

assert updater.supported(), "the updater must be on for a Mac"
assert updater.can_install_itself()[0] is False, "a source copy must not try to replace itself"

assert Path(HOME) in app_data_dir().parents, f"{app_data_dir()} is not a throwaway folder"
assert not vault_mod.is_initialized(), "there is a vault here already"
vault = vault_mod.initialize("smoke-test-password")
store = ServerStore(vault)
settings = Settings.load()
# The checks are scheduled, but none may reach the network from CI.
settings.check_for_updates = False
step("vault created and opened")

window = MainWindow(store, settings, on_lock=lambda: None, on_settings_changed=lambda: None)
window.show()
assert window._update_timer.isActive(), "update checks are not scheduled on a Mac"
step("main window built, update checks scheduled")

dialog = SettingsDialog(settings, window)
hidden = [box.title() for box in dialog.findChildren(QGroupBox) if box.isHidden()]
assert "Updates" not in hidden, "the Updates settings are hidden on a Mac"
step("settings dialog built, Updates group showing")

profile = ServerProfile(
    label="smoke", kind=ConnectionKind.SFTP, host="127.0.0.1", port=1, username="x"
)
tab = FileManagerTab(profile, dark_mode=True, settings=settings)
tab.show()
step("SFTP file-manager tab built")

# Let the event loop run: timers, the local pane's first listing, and the
# failed connection to port 1 all happen here.
QTimer.singleShot(4000, app.quit)
app.exec()
step("event loop ran for 4 s")

sys.stdout.flush()
# Skip Qt's teardown of half-closed tabs and worker threads: what is being
# tested is that it all starts, not how it exits.
os._exit(0)
