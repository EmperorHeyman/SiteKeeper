"""The Mac half of the updater: the manifest's macos entry and the bundle swap.

ditto and codesign only exist on a Mac, so here they are stand-ins; the real
thing runs in the macOS workflow (.github/scripts/mac_update_test.py), which
installs the freshly built zip over an older copy.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import plistlib
from types import SimpleNamespace

import pytest

from mysql_runner import updater

ZIP_URL = f"https://{updater.SITE_HOST}/download/Sitekeeper-9.0.0-macOS-AppleSilicon.zip"


@pytest.fixture
def keypair():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private = Ed25519PrivateKey.generate()
    public = base64.b64encode(
        private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
    ).decode()
    return private, public


def _manifest(mac: dict | None = None) -> dict:
    data = {
        "version": "9.0.0",
        "released": "2026-12-12",
        "url": f"https://{updater.SITE_HOST}/download/Sitekeeper-9.0.0-Setup.exe",
        "size": 1000,
        "sha256": "a" * 64,
        "notes": ["One", "Two"],
    }
    if mac is not None:
        data["macos"] = mac
    return data


def _signed(private, data: dict) -> tuple[bytes, bytes]:
    body = json.dumps(data).encode()
    return body, base64.b64encode(private.sign(body))


# ----- the manifest ----------------------------------------------------------------
def test_a_mac_reads_its_own_entry_and_windows_the_top_level(keypair):
    private, public = keypair
    body, sig = _signed(private, _manifest({"url": ZIP_URL, "size": 2000, "sha256": "B" * 64}))
    mac = updater.verify(body, sig, public_key=public, platform="darwin")
    win = updater.verify(body, sig, public_key=public, platform="win32")
    assert (mac.url, mac.size, mac.sha256) == (ZIP_URL, 2000, "b" * 64)
    assert mac.version == win.version == "9.0.0"
    assert mac.notes == ("One", "Two") and mac.released == "2026-12-12"
    assert win.url.endswith(".exe") and win.size == 1000


def test_no_mac_entry_means_nothing_new_for_a_mac(keypair, monkeypatch):
    private, public = keypair
    body, sig = _signed(private, _manifest())
    with pytest.raises(updater.NoBuild):
        updater.verify(body, sig, public_key=public, platform="darwin")
    real_verify = updater.verify
    monkeypatch.setattr(
        updater, "verify",
        lambda m, s, platform=None: real_verify(m, s, public_key=public, platform=platform),
    )
    get = lambda url, limit: body if url == updater.MANIFEST_URL else sig  # noqa: E731
    assert updater.check("1.0.0", get=get, platform="darwin") is None
    assert updater.check("1.0.0", get=get, platform="win32").version == "9.0.0"


@pytest.mark.parametrize(
    "url",
    [
        f"https://{updater.SITE_HOST}/download/Sitekeeper-9.0.0-Setup.exe",  # not a zip
        "https://example.com/Sitekeeper-9.0.0-macOS-AppleSilicon.zip",  # not our site
        f"http://{updater.SITE_HOST}/download/Sitekeeper-9.0.0-macOS-AppleSilicon.zip",
    ],
)
def test_the_mac_entry_is_held_to_the_same_rules(keypair, url):
    private, public = keypair
    body, sig = _signed(private, _manifest({"url": url, "size": 2000, "sha256": "b" * 64}))
    with pytest.raises(updater.UpdateError, match="points somewhere"):
        updater.verify(body, sig, public_key=public, platform="darwin")


def test_a_tampered_mac_entry_fails_the_signature(keypair):
    private, public = keypair
    body, sig = _signed(private, _manifest({"url": ZIP_URL, "size": 2000, "sha256": "b" * 64}))
    tampered = body.replace(b"b" * 64, b"c" * 64)
    with pytest.raises(updater.UpdateError, match="not signed"):
        updater.verify(tampered, sig, public_key=public, platform="darwin")


def test_both_platforms_are_supported():
    assert updater.supported("win32") and updater.supported("darwin")
    assert not updater.supported("linux")


# ----- may this copy replace itself? -------------------------------------------------
def _bundle(root, name="Sitekeeper.app", version="1.0.0", ident=updater.MAC_BUNDLE_ID):
    app = root / name
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "MacOS" / "Sitekeeper").write_text("binary")
    with open(app / "Contents" / "Info.plist", "wb") as handle:
        plistlib.dump({"CFBundleIdentifier": ident, "CFBundleShortVersionString": version}, handle)
    return app


def test_the_bundle_is_found_from_the_executable(tmp_path):
    app = _bundle(tmp_path)
    exe = str(app / "Contents" / "MacOS" / "Sitekeeper")
    assert updater.app_bundle(exe) == str(app)
    assert updater.app_bundle(str(tmp_path / "python")) == ""


def test_who_may_replace_themselves(tmp_path, monkeypatch):
    app = _bundle(tmp_path)
    exe = str(app / "Contents" / "MacOS" / "Sitekeeper")
    assert updater._mac_can_install(exe, frozen=True) == (True, "")
    assert updater._mac_can_install(exe, frozen=False)[0] is False
    translocated = "/private/var/folders/x/AppTranslocation/ABC/d/Sitekeeper.app/Contents/MacOS/Sitekeeper"
    ok, why = updater._mac_can_install(translocated, frozen=True)
    assert not ok and "Applications" in why
    monkeypatch.setattr(updater.os, "access", lambda path, mode: False)
    ok, why = updater._mac_can_install(exe, frozen=True)
    assert not ok and "cannot replace" in why


# ----- the swap ------------------------------------------------------------------------
class FakeMac:
    """ditto, codesign and xattr, as far as install_mac needs them."""

    def __init__(self, unpack_version="9.0.0", ident=updater.MAC_BUNDLE_ID, signed=True):
        self.unpack_version, self.ident, self.signed = unpack_version, ident, signed
        self.commands: list[list[str]] = []
        self.spawned: list[list[str]] = []

    def run(self, command, **kwargs):
        self.commands.append(command)
        tool = os.path.basename(command[0])
        if tool == "ditto":
            from pathlib import Path

            _bundle(Path(command[-1]), version=self.unpack_version, ident=self.ident)
            return SimpleNamespace(returncode=0, stderr="")
        if tool == "codesign":
            return SimpleNamespace(returncode=0 if self.signed else 1, stderr="invalid")
        return SimpleNamespace(returncode=0, stderr="")

    def spawn(self, command, **kwargs):
        self.spawned.append(command)
        assert kwargs["start_new_session"] is True
        return SimpleNamespace(pid=1)


def _download(tmp_path, version="9.0.0"):
    data = b"zip bytes"
    path = tmp_path / f"Sitekeeper-{version}-macOS-AppleSilicon.zip"
    path.write_bytes(data)
    release = updater.Release(
        version=version, url=ZIP_URL, size=len(data), sha256=hashlib.sha256(data).hexdigest()
    )
    return str(path), release


def test_the_swap_is_prepared_beside_the_app_and_started(tmp_path):
    apps = tmp_path / "Applications"
    apps.mkdir()
    app = _bundle(apps)
    path, release = _download(tmp_path)
    mac = FakeMac()
    updater.install_mac(path, release, pid=4242, bundle=str(app), run=mac.run, spawn=mac.spawn)
    [command] = mac.spawned
    assert command[0] == "/bin/sh" and command[2] == "4242"
    new, target, staging, relaunch = command[3:]
    assert target == str(app) and relaunch == "1"
    assert os.path.dirname(staging) == str(apps)  # same volume: the swap is a rename
    assert os.path.basename(staging).startswith(".sitekeeper-update-")
    assert new == os.path.join(staging, "Sitekeeper.app") and os.path.isdir(new)
    script = open(command[1], encoding="utf-8").read()
    assert script == updater.SWAP_SCRIPT and "\r" not in script
    tools = [os.path.basename(c[0]) for c in mac.commands]
    assert tools == ["ditto", "codesign", "xattr"]


@pytest.mark.parametrize(
    "fake, message",
    [
        (FakeMac(unpack_version="8.0.0"), "version '8.0.0', not 9.0.0"),
        (FakeMac(ident="com.evil.app"), "not Sitekeeper"),
        (FakeMac(signed=False), "signature does not verify"),
    ],
)
def test_a_wrong_app_is_refused_and_nothing_is_left(tmp_path, fake, message):
    apps = tmp_path / "Applications"
    apps.mkdir()
    app = _bundle(apps)
    path, release = _download(tmp_path)
    with pytest.raises(updater.UpdateError, match=message):
        updater.install_mac(path, release, pid=1, bundle=str(app), run=fake.run, spawn=fake.spawn)
    assert fake.spawned == []
    assert sorted(os.listdir(apps)) == ["Sitekeeper.app"]


def test_a_changed_download_is_refused_before_unpacking(tmp_path):
    apps = tmp_path / "Applications"
    apps.mkdir()
    app = _bundle(apps)
    path, release = _download(tmp_path)
    with open(path, "ab") as handle:
        handle.write(b"tampered")
    mac = FakeMac()
    with pytest.raises(updater.UpdateError, match="changed after it was downloaded"):
        updater.install_mac(path, release, pid=1, bundle=str(app), run=mac.run, spawn=mac.spawn)
    assert mac.commands == [] and sorted(os.listdir(apps)) == ["Sitekeeper.app"]


def test_a_mac_adds_its_own_ca_bundle(tmp_path, monkeypatch):
    loaded = []

    class Context:
        def load_verify_locations(self, cafile=None):
            loaded.append(cafile)

    monkeypatch.setattr(updater.ssl, "create_default_context", lambda: Context())
    bundle = tmp_path / "cert.pem"
    bundle.write_text("x")
    updater.tls_context("darwin", str(bundle))
    assert loaded == [str(bundle)]
    updater.tls_context("win32", str(bundle))
    updater.tls_context("darwin", str(tmp_path / "missing.pem"))
    assert loaded == [str(bundle)]
