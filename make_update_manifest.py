"""Sign the update manifest the app checks for new versions.

    python make_update_manifest.py keygen
    python make_update_manifest.py sign installer\\Sitekeeper-1.16.0-Setup.exe
    python make_update_manifest.py sign installer\\Sitekeeper-1.17.1-Setup.exe \\
        --mac release\\Sitekeeper-1.17.1-macOS-AppleSilicon.zip

``keygen`` makes the release-signing key, once, and prints the public half to
paste into ``mysql_runner/updater.py``. The private key stays on this machine,
outside the repository and off the network share:

    %USERPROFILE%\\.sitekeeper-release\\update-signing-key.pem

(or wherever SITEKEEPER_UPDATE_KEY points). Back it up somewhere safe. Lose
it and every installed copy stops accepting updates - they will only trust a
manifest signed with this key, and moving to a new one means every user
installing a release by hand.

``sign`` writes ``latest.json`` and ``latest.json.sig`` next to the release
zip (``release/``, which git ignores). They are uploaded to the site exactly
as written: the signature covers the bytes, and a trip through git's line
ending conversion would break it. installer/build.ps1 runs this after every
build. The notes are the bold headlines of the version's CHANGELOG section.

``--mac`` adds the Mac build: the zip of Sitekeeper.app that the GitHub
workflow attaches to the release beside the disk image. It is described under
``macos`` - where it will be on the site, its size and its SHA-256 - inside the
same signed file, so a Mac trusts it exactly as far as Windows trusts the
installer. Without it, Macs are told there is nothing new. The zip goes up to
the site's download folder with the installer.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from mysql_runner import updater  # noqa: E402

KEY_ENV = "SITEKEEPER_UPDATE_KEY"
DEFAULT_KEY = Path.home() / ".sitekeeper-release" / "update-signing-key.pem"
_INSTALLER = re.compile(r"^Sitekeeper-(\d+(?:\.\d+){1,3})-Setup\.exe$", re.I)
_MAC_ZIP = re.compile(r"^Sitekeeper-(\d+(?:\.\d+){1,3})-macOS-[A-Za-z0-9]+\.zip$")


def key_path() -> Path:
    return Path(os.environ.get(KEY_ENV) or DEFAULT_KEY)


def public_b64(private_key) -> str:
    from cryptography.hazmat.primitives import serialization

    raw = private_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return base64.b64encode(raw).decode("ascii")


def keygen(args) -> int:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    path = Path(args.key) if args.key else key_path()
    if path.exists():
        print(f"A key already exists at {path}; not overwriting it.", file=sys.stderr)
        return 1
    private = Ed25519PrivateKey.generate()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    print(f"Private key written to {path} - back it up.")
    print(f"PUBLIC_KEY = \"{public_b64(private)}\"")
    return 0


def load_key(path: Path):
    from cryptography.hazmat.primitives import serialization

    return serialization.load_pem_private_key(path.read_bytes(), password=None)


def changelog_notes(version: str) -> list[str]:
    """The bold headline of each top-level bullet in the version's section."""
    try:
        text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    except OSError:
        return []
    section = re.search(
        rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|\Z)", text, re.M | re.S
    )
    if not section:
        return []
    notes = []
    for match in re.finditer(r"^- \*\*(.+?)\*\*", section.group(1), re.M):
        notes.append(match.group(1).strip().rstrip("."))
    return notes[: updater.MAX_NOTES]


def sign(args) -> int:
    installer = Path(args.installer)
    found = _INSTALLER.match(installer.name)
    version = args.version or (found.group(1) if found else "")
    if not version:
        print(f"Cannot tell the version from {installer.name}; pass --version.", file=sys.stderr)
        return 1
    path = Path(args.key) if args.key else key_path()
    if not path.exists():
        print(
            f"No release-signing key at {path}, so no update manifest was "
            "written. Run 'make_update_manifest.py keygen' once.",
            file=sys.stderr,
        )
        return 2
    private = load_key(path)
    if public_b64(private) != updater.PUBLIC_KEY:
        print(
            "The key on this machine is not the one the app trusts "
            "(updater.PUBLIC_KEY); a manifest signed with it would be refused.",
            file=sys.stderr,
        )
        return 1
    data = installer.read_bytes()
    manifest = {
        "version": version,
        "released": args.date or date.today().isoformat(),
        "url": f"https://{updater.SITE_HOST}/download/{installer.name}",
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "notes": changelog_notes(version),
    }
    if args.mac:
        mac = Path(args.mac)
        found_mac = _MAC_ZIP.match(mac.name)
        if not found_mac or found_mac.group(1) != version:
            print(
                f"{mac.name} is not the Mac zip of {version} "
                "(Sitekeeper-<version>-macOS-<arch>.zip).",
                file=sys.stderr,
            )
            return 1
        mac_data = mac.read_bytes()
        manifest[updater.MAC_KEY] = {
            "url": f"https://{updater.SITE_HOST}/download/{mac.name}",
            "size": len(mac_data),
            "sha256": hashlib.sha256(mac_data).hexdigest(),
        }
    body = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    signature = base64.b64encode(private.sign(body)) + b"\n"
    # The same checks the apps make, so a bad manifest never leaves this machine.
    updater.verify(body, signature, platform="win32")
    if args.mac:
        updater.verify(body, signature, platform="darwin")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "latest.json").write_bytes(body)
    (out / "latest.json.sig").write_bytes(signature)
    print(
        f"Signed update manifest for {version}"
        + (" (Windows and macOS)" if args.mac else " (Windows only)")
        + f": {out / 'latest.json'}"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("keygen", help="make the release-signing key (once)")
    gen.add_argument("--key", help=f"where to write it (default {DEFAULT_KEY})")
    sig = sub.add_parser("sign", help="write and sign latest.json for an installer")
    sig.add_argument("installer")
    sig.add_argument("--version", help="defaults to the one in the file name")
    sig.add_argument("--mac", help="the Mac build's zip, to describe it too")
    sig.add_argument("--date", help="release date, YYYY-MM-DD (default today)")
    sig.add_argument("--out", default=str(ROOT / "release"))
    sig.add_argument("--key", help=f"signing key (default {DEFAULT_KEY} or ${KEY_ENV})")
    args = parser.parse_args()
    return keygen(args) if args.command == "keygen" else sign(args)


if __name__ == "__main__":
    sys.exit(main())
