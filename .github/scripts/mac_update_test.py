"""Install the freshly built app over an older copy, the way an update does.

    python .github/scripts/mac_update_test.py dist/Sitekeeper.app Sitekeeper-X-macOS-AppleSilicon.zip

Runs on the CI Mac after the build, against the zip that is about to be
published. A stand-in "old" Sitekeeper.app goes into a scratch Applications
folder, a throwaway process plays the app that has to quit first, and
updater.install_mac does the rest exactly as the app would: check the zip,
unpack it beside the bundle, check the new app, start the swap. Passes when
the scratch copy is the new version, its signature verifies, nothing is left
beside it - and when a zip that does not match what the manifest promised is
refused without anything moving.
"""

from __future__ import annotations

import hashlib
import os
import plistlib
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from mysql_runner import __version__, updater  # noqa: E402


def step(text: str) -> None:
    print(f"ok - {text}", flush=True)


def version_of(bundle: str) -> str:
    with open(os.path.join(bundle, "Contents", "Info.plist"), "rb") as handle:
        return str(plistlib.load(handle).get("CFBundleShortVersionString", ""))


app, archive = sys.argv[1], sys.argv[2]
scratch = tempfile.mkdtemp()
applications = os.path.join(scratch, "Applications")
os.makedirs(applications)
target = os.path.join(applications, "Sitekeeper.app")
subprocess.run(["ditto", app, target], check=True)
plist = os.path.join(target, "Contents", "Info.plist")
with open(plist, "rb") as handle:
    info = plistlib.load(handle)
info["CFBundleShortVersionString"] = "0.0.1"
with open(plist, "wb") as handle:
    plistlib.dump(info, handle)
step("an old Sitekeeper.app is in a scratch Applications folder")

ok, why = updater._mac_can_install(
    os.path.join(target, "Contents", "MacOS", "Sitekeeper"), frozen=True
)
assert ok, f"the scratch copy should be able to update itself: {why}"
step("it may replace itself")

with open(archive, "rb") as handle:
    blob = handle.read()
release = updater.Release(
    version=__version__,
    url=f"https://{updater.SITE_HOST}/download/{os.path.basename(archive)}",
    size=len(blob),
    sha256=hashlib.sha256(blob).hexdigest(),
)

# A zip that is not the version the manifest names is refused before anything
# moves, and leaves nothing behind.
wrong = updater.Release(
    version="99.0.0", url=release.url, size=release.size, sha256=release.sha256
)
try:
    updater.install_mac(archive, wrong, pid=os.getpid(), bundle=target, relaunch=False)
except updater.UpdateError as exc:
    assert "not 99.0.0" in str(exc), exc
else:
    raise AssertionError("a zip of the wrong version was accepted")
assert os.listdir(applications) == ["Sitekeeper.app"], os.listdir(applications)
assert version_of(target) == "0.0.1"
step("a zip of the wrong version is refused and nothing moves")

app_process = subprocess.Popen(["sleep", "3"])
swap = updater.install_mac(
    archive, release, pid=app_process.pid, bundle=target, relaunch=False
)
# Reaped first: a zombie still answers kill -0, and the swap would wait on it.
app_process.wait()
status = swap.wait(timeout=120)
log = os.path.join(tempfile.gettempdir(), "sitekeeper-update.log")
if os.path.exists(log):
    print(open(log, encoding="utf-8", errors="replace").read())
assert status == 0, f"the swap script exited {status}"
assert version_of(target) == __version__, version_of(target)
subprocess.run(["codesign", "--verify", "--deep", "--strict", target], check=True)
assert os.listdir(applications) == ["Sitekeeper.app"], os.listdir(applications)
step(f"updated in place to {__version__}; signature verifies; nothing left beside it")

# The frozen app's OpenSSL looks for certificates where this build machine
# keeps them, which on a user's Mac is nowhere. Pointing the defaults at
# nothing reproduces that; the check has to get through on macOS's own bundle.
os.environ["SSL_CERT_FILE"] = os.path.join(scratch, "no-such-cert.pem")
os.environ["SSL_CERT_DIR"] = os.path.join(scratch, "no-such-certs")
try:
    found = updater.check(platform="darwin")
except updater.UpdateError as exc:
    if "CERTIFICATE" in str(exc).upper():
        raise AssertionError(f"the update check cannot verify the site: {exc}")
    print(f"warning - the site could not be checked ({exc}); TLS itself was not the problem")
else:
    step(f"the update check verifies the site on macOS's own CA bundle (offered: {found and found.version})")
