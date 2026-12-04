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
