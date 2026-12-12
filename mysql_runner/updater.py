"""Finding, fetching and installing a newer Sitekeeper.

The site publishes two small files beside the installers:

* ``latest.json`` - the newest version, its installer's address, size and
  SHA-256, and a few lines saying what changed;
* ``latest.json.sig`` - an Ed25519 signature over those exact bytes.

The signature is the point. The installer is not code-signed, so a checksum
served by the same web server as the installer proves nothing if that server
is ever taken over: whoever can replace one can replace both. The private key
lives only on the machine that builds releases (see make_update_manifest.py);
the public half is compiled into the app, below, and nothing - no setting, no
environment variable - can swap it. A manifest that does not verify is not
read at all, let alone acted on.

What the manifest may then say is narrow on purpose: an https address on this
site and nowhere else, a size with a ceiling, a digest, and a version that has
to be newer than the one running - an old signed manifest replayed by a
stale cache or an attacker cannot walk anyone back to an older release.

Installing means running that installer elevated and silently, then quitting.
The installer waits for this process to exit, closes anything still holding
the files, installs, and starts the app again. Only the installed copy can do
that to itself: a copy run from source or from a build folder is told about
the update and nothing more.

A Mac has no installer to run. The manifest's ``macos`` entry names a zip of
the signed Sitekeeper.app instead, held to the same rules - this site, a size,
a digest, all under the same signature. It is unpacked beside the running
bundle and checked (the right app, the right version, a signature that
verifies), and a small shell script started beside the app waits for it to
quit, swaps the bundles and opens the new one. A bundle the account cannot
replace - on a read-only disk image, translocated by Gatekeeper, in an
/Applications this user may not write to - gets the zip downloaded and shown
in Finder instead.

Nothing here imports Qt.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import plistlib
import re
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from mysql_runner import __version__

#: Where releases come from, and the only host an installer may come from.
SITE_HOST = "sitekeeper.em-production.eu"
MANIFEST_URL = f"https://{SITE_HOST}/latest.json"
SIGNATURE_URL = MANIFEST_URL + ".sig"

#: The release-signing public key: Ed25519, the raw 32 bytes in base64.
PUBLIC_KEY = "bpB1lHAWV2q04CA3TkQjFtxUrhIvz1ZbeOssCJu/XhI="

#: An automatic check happens at most this often.
CHECK_INTERVAL = 24 * 60 * 60

#: Ceilings, so a hostile or broken server cannot fill the disk or the memory.
MAX_MANIFEST = 64 * 1024
MAX_SIGNATURE = 1024
MAX_INSTALLER = 512 * 1024 * 1024
MAX_NOTES = 12

TIMEOUT = 20.0
CHUNK = 256 * 1024
USER_AGENT = (
    f"Sitekeeper/{__version__} "
    f"({'macOS' if sys.platform == 'darwin' else 'Windows'}) update-check"
)

#: The manifest key a Mac build is described under.
MAC_KEY = "macos"
#: The bundle identifier a Mac update must carry to be installed over this one.
MAC_BUNDLE_ID = "eu.em-production.sitekeeper"

_VERSION = re.compile(r"^\d+(\.\d+){1,3}$")
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")


class UpdateError(Exception):
    """Something about an update could not be trusted or could not be done."""


@dataclass(frozen=True)
class Release:
    """A release the signed manifest describes."""

    version: str
    url: str
    size: int
    sha256: str
    released: str = ""
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def filename(self) -> str:
        return urlsplit(self.url).path.rsplit("/", 1)[-1]


# ----- versions -------------------------------------------------------------
def version_tuple(text: str) -> tuple[int, ...]:
    """"1.15.0" -> (1, 15, 0, 0). Anything unreadable sorts as the oldest."""
    text = str(text).strip()
    if not _VERSION.match(text):
        return (0, 0, 0, 0)
    parts = [int(part) for part in text.split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def is_newer(candidate: str, current: str = __version__) -> bool:
    return version_tuple(candidate) > version_tuple(current)


def supported(platform: str | None = None) -> bool:
    """Whether this platform has anything to update from: Windows and macOS."""
    return (platform or sys.platform) in ("win32", "darwin")


def is_mac(platform: str | None = None) -> bool:
    return (platform or sys.platform) == "darwin"


def due(last_check: float, now: float | None = None) -> bool:
    """Whether an automatic check is due, given when the last one succeeded."""
    now = time.time() if now is None else now
    return not last_check or now - last_check >= CHECK_INTERVAL or now < last_check


# ----- the manifest -----------------------------------------------------------
class NoBuild(UpdateError):
    """The newest release has no build for this platform (yet)."""


def verify(
    manifest: bytes,
    signature: bytes,
    *,
    public_key: str = PUBLIC_KEY,
    platform: str | None = None,
) -> Release:
    """Check the signature over the raw bytes, then read what they say.

    ``public_key`` is a parameter for the tests' throwaway keys only; the app
    always uses the one compiled in. ``platform`` picks the build: the
    top-level entry is Windows's (older copies read nothing else), and a Mac
    reads the ``macos`` entry - raising NoBuild when there is none.
    """
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        raw_signature = base64.b64decode(signature.strip(), validate=True)
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True))
    except (ValueError, TypeError) as exc:
        raise UpdateError(f"The update's signature cannot be read ({exc}).") from exc
    try:
        key.verify(raw_signature, manifest)
    except InvalidSignature as exc:
        raise UpdateError(
            "The update information is not signed by Sitekeeper's release key, "
            "so it was ignored."
        ) from exc
    try:
        data = json.loads(manifest.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UpdateError("The update information is not readable.") from exc
    if not isinstance(data, dict):
        raise UpdateError("The update information is not readable.")
    if is_mac(platform):
        build = data.get(MAC_KEY)
        if not isinstance(build, dict):
            raise NoBuild("The newest release has no Mac build yet.")
        # Version, date and notes are the release's; where to get it, how big
        # it is and its digest are the Mac build's own.
        merged = {**data, **{k: build.get(k) for k in ("url", "size", "sha256")}}
        return _release_from(merged, suffix=".zip")
    return _release_from(data)


def _release_from(data: dict, *, suffix: str = ".exe") -> Release:
    version = str(data.get("version", "")).strip()
    if not _VERSION.match(version):
        raise UpdateError(f"The update names no usable version ({version!r}).")
    url = str(data.get("url", "") or "").strip()
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or (parts.hostname or "").lower() != SITE_HOST
        or parts.port not in (None, 443)
        or parts.username
        or parts.password
        or not parts.path.lower().endswith(suffix)
        or parts.query
        or parts.fragment
    ):
        raise UpdateError(f"The update points somewhere it may not: {url}")
    size = data.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= MAX_INSTALLER:
        raise UpdateError("The update's size is missing or implausible.")
    sha256 = str(data.get("sha256", "")).strip()
    if not _SHA256.match(sha256):
        raise UpdateError("The update has no usable checksum.")
    raw_notes = data.get("notes") or []
    notes = tuple(
        " ".join(str(note).split())[:300]
        for note in (raw_notes if isinstance(raw_notes, list) else [])
        if str(note).strip()
    )[:MAX_NOTES]
    return Release(
        version=version,
        url=url,
        size=size,
        sha256=sha256.lower(),
        released=str(data.get("released", "") or "")[:40],
        notes=notes,
    )


# ----- the network -------------------------------------------------------------
#: The CA bundle macOS itself ships, kept up to date by Apple.
MAC_CA_BUNDLE = "/etc/ssl/cert.pem"


def tls_context(platform: str | None = None, ca_bundle: str = MAC_CA_BUNDLE) -> ssl.SSLContext:
    """Certificate checking that works in the frozen Mac app as well.

    The bundled OpenSSL looks for certificates where the build machine kept
    them, which on somebody else's Mac is nowhere - and then every https
    address fails as unverifiable. The bundle macOS ships is added on top, so
    verification stays on and simply has something to verify against.
    """
    context = ssl.create_default_context()
    if is_mac(platform) and os.path.exists(ca_bundle):
        try:
            context.load_verify_locations(cafile=ca_bundle)
        except (OSError, ssl.SSLError):
            pass
    return context


def _open(url: str):
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Cache-Control": "no-cache"}
    )
    return urllib.request.urlopen(request, timeout=TIMEOUT, context=tls_context())


def fetch(url: str, limit: int) -> bytes:
    """A small file, refused if it is bigger than ``limit``."""
    try:
        with _open(url) as response:
            data = response.read(limit + 1)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise UpdateError(f"Could not reach the update server: {reason}") from exc
    if len(data) > limit:
        raise UpdateError(f"{url} is larger than an update file can be.")
    return data


def check(
    current: str = __version__, *, get=fetch, platform: str | None = None
) -> Release | None:
    """The release to update to, or None when this one is the newest.

    A Mac whose newest release has no Mac build yet is told it is up to date:
    there is nothing for it to install, and it will be offered the build as
    soon as the manifest names one.
    """
    manifest = get(MANIFEST_URL, MAX_MANIFEST)
    signature = get(SIGNATURE_URL, MAX_SIGNATURE)
    try:
        release = verify(manifest, signature, platform=platform)
    except NoBuild:
        return None
    return release if is_newer(release.version, current) else None


def download(
    release: Release,
    *,
    progress=None,
    cancelled=None,
    opener=_open,
    folder: str | None = None,
) -> str:
    """Fetch the installer into a fresh folder and prove it is the right one.

    The folder is a new random one under this user's temp directory - on
    local disk, because the installer runs elevated and an elevated process
    cannot see this user's mapped network drives. Returns the file's path.
    ``progress(done, total)`` is called as it arrives; ``cancelled()`` is
    polled, and returning True stops the download.
    """
    folder = folder or tempfile.mkdtemp(prefix="sitekeeper-update-")
    fallback = "Sitekeeper-macOS.zip" if release.url.lower().endswith(".zip") else "Sitekeeper-Setup.exe"
    target = os.path.join(folder, release.filename or fallback)
    partial = target + ".part"
    digest = hashlib.sha256()
    received = 0
    try:
        with opener(release.url) as response, open(partial, "wb") as handle:
            while True:
                if cancelled is not None and cancelled():
                    raise UpdateError("The download was cancelled.")
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                received += len(chunk)
                if received > release.size:
                    raise UpdateError("The download is larger than the update said it would be.")
                digest.update(chunk)
                handle.write(chunk)
                if progress is not None:
                    progress(received, release.size)
    except UpdateError:
        _discard(partial)
        raise
    except (urllib.error.URLError, OSError, ValueError) as exc:
        _discard(partial)
        reason = getattr(exc, "reason", None) or exc
        raise UpdateError(f"The download failed: {reason}") from exc
    if received != release.size or digest.hexdigest() != release.sha256:
        _discard(partial)
        raise UpdateError(
            "The downloaded installer is not the one the update describes "
            "(its size or checksum differs), so it was deleted."
        )
    os.replace(partial, target)
    return target


def _discard(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def verify_file(path: str, release: Release) -> None:
    """Check a downloaded installer again - right before it is run."""
    digest = hashlib.sha256()
    size = 0
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(CHUNK), b""):
                size += len(chunk)
                digest.update(chunk)
    except OSError as exc:
        raise UpdateError(f"The installer cannot be read: {exc}") from exc
    if size != release.size or digest.hexdigest() != release.sha256:
        raise UpdateError("The installer changed after it was downloaded; not running it.")


# ----- installing ---------------------------------------------------------------
def installed_dir() -> str:
    """Where the installer put Sitekeeper, from the registry, or "".

    The installer is 32-bit, so its value usually sits in the 32-bit view
    (WOW6432Node); both are read.
    """
    if os.name != "nt":
        return ""
    import winreg

    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"Software\Sitekeeper", 0,
                winreg.KEY_READ | view,
            ) as key:
                value, _kind = winreg.QueryValueEx(key, "InstallDir")
        except OSError:
            continue
        if value:
            return str(value)
    return ""


def can_install_itself() -> tuple[bool, str]:
    """Whether this copy can update itself in place, and why not if it cannot."""
    if is_mac():
        return _mac_can_install()
    if os.name != "nt":
        return False, "Updates install on Windows and macOS only."
    if not getattr(sys, "frozen", False):
        return False, "This copy runs from source, not from an installation."
    here = os.path.normcase(os.path.normpath(os.path.dirname(os.path.abspath(sys.executable))))
    installed = installed_dir()
    if not installed:
        return False, "No installed Sitekeeper was found on this computer."
    if os.path.normcase(os.path.normpath(installed)) != here:
        return False, (
            f"This copy runs from {os.path.dirname(sys.executable)}, not from "
            f"the installation in {installed}."
        )
    return True, ""


def launch_installer(path: str, release: Release, *, pid: int | None = None) -> None:
    """Start the installer elevated and silent. Raises if it did not start.

    On a Mac "the installer" is the bundle swap - see :func:`install_mac`.

    ``/WAITPID`` makes it wait for this process to exit before touching any
    file, and ``/RELAUNCH`` makes it start the app again when it is done. The
    UAC prompt is Windows asking the user; a "No" there comes back as an
    UpdateError, and the app simply carries on.
    """
    if is_mac():
        install_mac(path, release, pid=pid)
        return
    verify_file(path, release)
    import ctypes
    from ctypes import wintypes

    shell_execute = ctypes.windll.shell32.ShellExecuteW
    shell_execute.argtypes = [
        wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
        wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int,
    ]
    shell_execute.restype = ctypes.c_void_p
    params = f"/S /RELAUNCH /WAITPID={pid or os.getpid()}"
    result = shell_execute(None, "runas", path, params, os.path.dirname(path), 1) or 0
    if result <= 32:
        if result == 5:  # SE_ERR_ACCESSDENIED: the UAC prompt was declined
            raise UpdateError("Windows did not get permission to install the update.")
        raise UpdateError(f"Windows could not start the installer (error {result}).")


def open_download(path: str) -> None:
    """Hand a downloaded update to the user: run it, or show it in Finder."""
    if is_mac():
        subprocess.run(["open", "-R", path], check=False)
    else:
        os.startfile(path)  # noqa: S606 - the user asked to run it


# ----- macOS ---------------------------------------------------------------------
def app_bundle(executable: str | None = None) -> str:
    """The Sitekeeper.app this process runs from, or "" when it is not one.

    A frozen Mac build's executable is Sitekeeper.app/Contents/MacOS/Sitekeeper.
    """
    executable = os.path.abspath(executable or sys.executable)
    macos = os.path.dirname(executable)
    contents = os.path.dirname(macos)
    bundle = os.path.dirname(contents)
    if (
        os.path.basename(macos) == "MacOS"
        and os.path.basename(contents) == "Contents"
        and bundle.endswith(".app")
    ):
        return bundle
    return ""


def _mac_can_install(executable: str | None = None, *, frozen: bool | None = None) -> tuple[bool, str]:
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if not frozen:
        return False, "This copy runs from source, not from Sitekeeper.app."
    bundle = app_bundle(executable)
    if not bundle:
        return False, "This copy is not running from Sitekeeper.app."
    if "AppTranslocation" in bundle.replace("\\", "/").split("/"):
        return False, (
            "macOS is running Sitekeeper from a temporary, read-only copy "
            "(it was opened straight from the download). Move Sitekeeper.app "
            "into Applications and open it from there to update in place."
        )
    if bundle.startswith("/Volumes/") and not os.access(bundle, os.W_OK):
        return False, (
            "Sitekeeper is running from the disk image. Drag it into "
            "Applications and open it from there to update in place."
        )
    parent = os.path.dirname(bundle)
    if not os.access(parent, os.W_OK) or not os.access(bundle, os.W_OK):
        return False, (
            f"This account cannot replace Sitekeeper.app in {parent}."
        )
    return True, ""


#: Started detached beside the app: waits for it to quit, swaps the bundles,
#: opens the new one. Every failure puts the old bundle back first.
SWAP_SCRIPT = """#!/bin/sh
# Sitekeeper update: wait for the app to quit, swap the bundle, open it again.
pid="$1"; new="$2"; target="$3"; staging="$4"; relaunch="$5"
backup="$staging/previous.app"
n=0
while kill -0 "$pid" 2>/dev/null; do
  n=$((n + 1))
  if [ "$n" -gt 600 ]; then
    echo "Sitekeeper did not quit within two minutes; update abandoned."
    rm -rf "$staging"
    exit 1
  fi
  sleep 0.2
done
if ! mv "$target" "$backup"; then
  echo "Could not move the old Sitekeeper aside; nothing changed."
  rm -rf "$staging"
  [ "$relaunch" = "1" ] && open "$target"
  exit 1
fi
if mv "$new" "$target"; then
  echo "Sitekeeper updated."
  status=0
else
  echo "Could not move the new Sitekeeper in; putting the old one back."
  mv "$backup" "$target"
  status=1
fi
rm -rf "$staging"
[ "$relaunch" = "1" ] && open "$target"
exit $status
"""


def _plist(bundle: str) -> dict:
    try:
        with open(os.path.join(bundle, "Contents", "Info.plist"), "rb") as handle:
            data = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError) as exc:
        raise UpdateError(f"The downloaded app cannot be read ({exc}).") from exc
    return data if isinstance(data, dict) else {}


def install_mac(
    path: str,
    release: Release,
    *,
    pid: int | None = None,
    bundle: str | None = None,
    relaunch: bool = True,
    run=subprocess.run,
    spawn=subprocess.Popen,
):
    """Unpack the update beside the running app and start the swap.

    Everything that can fail does so here, before the app quits: the zip is
    checked again, unpacked next to the bundle (so the swap is a rename on
    one volume), and the new app must be Sitekeeper, must be the version the
    manifest promised and must carry a signature that verifies - Apple
    Silicon refuses to start one that does not, and calls it "damaged".
    Returns the swap process, which the app does not wait for.
    """
    verify_file(path, release)
    bundle = bundle or app_bundle()
    if not bundle:
        raise UpdateError("This copy is not running from Sitekeeper.app.")
    parent = os.path.dirname(bundle)
    try:
        staging = tempfile.mkdtemp(prefix=".sitekeeper-update-", dir=parent)
    except OSError as exc:
        raise UpdateError(f"Cannot write beside Sitekeeper.app in {parent}: {exc}") from exc
    try:
        unpacked = run(
            ["/usr/bin/ditto", "-x", "-k", path, staging],
            capture_output=True, text=True,
        )
        if unpacked.returncode != 0:
            raise UpdateError(
                f"The update could not be unpacked: {(unpacked.stderr or '').strip()}"
            )
        new = os.path.join(staging, os.path.basename(bundle))
        if not os.path.isdir(new):
            apps = [n for n in os.listdir(staging) if n.endswith(".app")]
            if len(apps) != 1:
                raise UpdateError("The update does not hold a single Sitekeeper.app.")
            new = os.path.join(staging, apps[0])
        info = _plist(new)
        if info.get("CFBundleIdentifier") != MAC_BUNDLE_ID:
            raise UpdateError("The downloaded app is not Sitekeeper; not installing it.")
        if str(info.get("CFBundleShortVersionString", "")) != release.version:
            raise UpdateError(
                f"The downloaded app is version {info.get('CFBundleShortVersionString')!r}, "
                f"not {release.version}; not installing it."
            )
        signed = run(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", new],
            capture_output=True, text=True,
        )
        if signed.returncode != 0:
            raise UpdateError(
                "The downloaded app's signature does not verify, so macOS "
                "would refuse to open it; not installing it."
            )
        # Downloaded by this process, so normally there is no quarantine flag
        # to clear; if something added one, it must not turn the first start
        # of the new version into a Gatekeeper prompt.
        run(["/usr/bin/xattr", "-dr", "com.apple.quarantine", new], capture_output=True)
        script = os.path.join(staging, "swap.sh")
        with open(script, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(SWAP_SCRIPT)
        log = open(os.path.join(tempfile.gettempdir(), "sitekeeper-update.log"), "ab")
        try:
            return spawn(
                ["/bin/sh", script, str(pid or os.getpid()), new, bundle, staging,
                 "1" if relaunch else "0"],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
        finally:
            log.close()
    except UpdateError:
        _remove_tree(staging)
        raise
    except OSError as exc:
        _remove_tree(staging)
        raise UpdateError(f"The update could not be prepared: {exc}") from exc


def _remove_tree(path: str) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)
