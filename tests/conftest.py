"""pytest setup: headless Qt, the project on sys.path, shared fixtures."""
import os
import sys

# Before any Qt import anywhere: no display needed.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import pytest  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def repo(tmp_path):
    from gitrepo import Repo

    return Repo(tmp_path / "repo")


@pytest.fixture
def real_tab(qapp, tmp_path, monkeypatch):
    """A real FileManagerTab, offscreen, that never touches the network.

    APPDATA points into tmp_path so the stores it opens (settings, history,
    sync rules) are throwaway; the app resolves that path on each call, so
    redirecting it here is enough even with the modules already imported.
    The tab is "connected" by hand, the way the worker would report it.
    """
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    from mysql_runner.storage.models import ConnectionKind, ServerProfile
    from mysql_runner.ui import file_manager_tab as fmt

    monkeypatch.setattr(fmt.FileManagerTab, "_connect_to_server", lambda self: None)
    local = tmp_path / "site"
    (local / "assets").mkdir(parents=True)
    (local / "index.php").write_text("<?php", encoding="utf-8")
    (local / "cart.php").write_text("x", encoding="utf-8")
    profile = ServerProfile(
        label="test", kind=ConnectionKind.SFTP, host="h", username="u",
        local_dir=str(local),
    )
    tab = fmt.FileManagerTab(profile)
    tab.resize(1200, 800)
    tab.show()
    tab._on_connected("Connected to h as u (SFTP)")
    qapp.processEvents()
    yield tab
    tab.cleanup()
    tab.deleteLater()
    qapp.processEvents()
