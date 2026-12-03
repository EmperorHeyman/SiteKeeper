# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the macOS app bundle.

PyInstaller cannot cross-compile, so this only builds on a Mac - in practice
on GitHub's macOS runners, see .github/workflows/macos.yml. By hand, on a Mac:

    pip install -r requirements.txt pillow     (pyodbc may be left out)
    pyinstaller SitekeeperMac.spec

Output:
    dist/Sitekeeper.app

Differences from the Windows build (Sitekeeper.spec): a one-folder .app rather
than a one-file exe, since macOS expects a bundle and a one-file app would
unpack two hundred megabytes of Qt on every start; no UPX, which breaks
macOS code signatures; no pyodbc, whose Mac wheel needs unixODBC and Microsoft's
driver installed first - without it only the SQL Server console says what is
missing; and the macOS keychain backend for keyring instead of the Windows one.
"""

import re
from pathlib import Path

ROOT = Path().resolve()
ICON_PATH = ROOT / "icon.ico"  # PyInstaller turns it into .icns (needs Pillow)
DARKREADER_PATH = ROOT / "mysql_runner" / "web" / "vendor" / "darkreader.js"
VERSION = re.search(
    r'__version__\s*=\s*"([^"]+)"',
    (ROOT / "mysql_runner" / "__init__.py").read_text(encoding="utf-8"),
).group(1)

datas = [
    (str(ICON_PATH), "."),
    (str(DARKREADER_PATH), "mysql_runner/web/vendor"),
]
hiddenimports = [
    "pymysql",
    "paramiko",
    "keyring",
    "keyring.backends.macOS",
]

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "turtle",
        "unittest",
        "test",
        "pydoc",
        "doctest",
        "xmlrpc",
        "pyodbc",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Sitekeeper",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Sitekeeper",
)

app = BUNDLE(
    coll,
    name="Sitekeeper.app",
    icon=str(ICON_PATH),
    bundle_identifier="eu.em-production.sitekeeper",
    version=VERSION,
    info_plist={
        "CFBundleDisplayName": "Sitekeeper",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "NSHighResolutionCapable": True,
        # Follow the system's light/dark setting rather than forcing light.
        "NSRequiresAquaSystemAppearance": False,
        "LSApplicationCategoryType": "public.app-category.developer-tools",
        "NSHumanReadableCopyright": "MIT licensed - RAPL Group, s.r.o.",
    },
)
