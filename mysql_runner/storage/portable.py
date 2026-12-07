"""Portable export/import of server profiles.

Profiles normally live encrypted under the local Data Encryption Key, which never
leaves the machine. Two kinds of file carry them elsewhere, both ``.mrx``:

* **with passwords** - the selected profiles re-encrypted under a passphrase
  (PBKDF2-HMAC-SHA256 + Fernet). This is format version 1, unchanged since it
  was introduced, so any Sitekeeper can read it. For moving to another PC.
* **without passwords** - plain JSON, format version 2, with every secret and
  every path that only means something on this machine taken out. For handing
  a connection to someone else, who types the password in themselves.

Importing looks at the file first and asks for a passphrase only when the file
has one. Imported profiles always get new ids, so importing a file twice - or
importing your own export back - adds copies instead of colliding with what is
already in the vault.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from mysql_runner.storage.models import ServerProfile, url_without_password

_MAGIC = "sitekeeper-export"
#: Exports written before the rename. Still imported, of course.
_LEGACY_MAGIC = "mysql-runner-export"
#: The passphrase-encrypted bundle. Kept at 1 so older versions still read it.
_VERSION = 1
#: The plain bundle without secrets. Older versions cannot read it.
_PLAIN_VERSION = 2
_ITERATIONS = 480_000
_SALT_BYTES = 16


class PortableError(Exception):
    """Raised when an export bundle cannot be read or decrypted."""


@dataclass(frozen=True)
class BundleInfo:
    """What a file is, before anything is asked of the user."""

    encrypted: bool
    #: How many connections it holds; None when that is sealed inside it.
    count: int | None


def _derive_key(passphrase: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=_ITERATIONS,
    )
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))


# ----- writing ----------------------------------------------------------------
def export_profiles(
    profiles: list[ServerProfile], passphrase: str, path: str | Path
) -> None:
    """Encrypt ``profiles`` under ``passphrase`` and write them to ``path``."""
    if not passphrase:
        raise PortableError("A passphrase is required to export.")
    salt = os.urandom(_SALT_BYTES)
    key = _derive_key(passphrase, salt)
    payload = json.dumps([p.to_dict() for p in profiles]).encode("utf-8")
    token = Fernet(key).encrypt(payload)
    bundle = {
        "magic": _MAGIC,
        "version": _VERSION,
        "salt": base64.b64encode(salt).decode("ascii"),
        "data": base64.b64encode(token).decode("ascii"),
    }
    Path(path).write_text(json.dumps(bundle, indent=2), encoding="utf-8")


def share_copy(profile: ServerProfile) -> ServerProfile:
    """A copy of ``profile`` that is safe to give to someone else.

    The password goes, including one typed into a phpMyAdmin address. So do
    the key file and local folder: they are paths on this disk, which say
    something about this machine and nothing useful on anyone else's.
    """
    return dataclasses.replace(
        profile,
        password="",
        url=url_without_password(profile.url),
        private_key_path="",
        local_dir="",
    )


def export_shared(profiles: list[ServerProfile], path: str | Path) -> None:
    """Write ``profiles`` without secrets, as plain JSON anyone can import."""
    bundle = {
        "magic": _MAGIC,
        "version": _PLAIN_VERSION,
        "encrypted": False,
        "profiles": [share_copy(p).to_dict() for p in profiles],
    }
    Path(path).write_text(json.dumps(bundle, indent=2), encoding="utf-8")


def with_jump_hosts(
    picked: list[ServerProfile],
    lookup: Callable[[str], ServerProfile | None],
) -> tuple[list[ServerProfile], list[tuple[ServerProfile, ServerProfile]]]:
    """``picked`` plus every bastion it goes through, however deep.

    A connection that reaches its server through another one is useless
    without it, so exporting it alone would hand over something that cannot
    connect. Returns (everything to write, [(bastion added, needed by)]).
    """
    chosen = list(picked)
    seen = {p.id for p in chosen}
    added: list[tuple[ServerProfile, ServerProfile]] = []
    queue = list(chosen)
    while queue:
        profile = queue.pop(0)
        jump_id = profile.jump_profile_id
        if not jump_id or jump_id in seen:
            continue
        bastion = lookup(jump_id)
        if bastion is None:
            continue
        seen.add(bastion.id)
        chosen.append(bastion)
        added.append((bastion, profile))
        queue.append(bastion)
    return chosen, added


# ----- reading ----------------------------------------------------------------
def _read_bundle(path: str | Path) -> dict:
    try:
        bundle = json.loads(Path(path).read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        raise PortableError("The file is not a valid export bundle.") from exc
    if not isinstance(bundle, dict) or bundle.get("magic") not in (
        _MAGIC,
        _LEGACY_MAGIC,
    ):
        raise PortableError("The file is not a Sitekeeper export.")
    version = bundle.get("version", _VERSION)
    if not isinstance(version, int) or version > _PLAIN_VERSION:
        raise PortableError(
            "This file was made by a newer Sitekeeper. Update this one to "
            "import it."
        )
    return bundle


def _is_plain(bundle: dict) -> bool:
    return bundle.get("encrypted") is False


def inspect_bundle(path: str | Path) -> BundleInfo:
    """Say what a file is - whether it needs a passphrase - without opening it."""
    bundle = _read_bundle(path)
    if _is_plain(bundle):
        items = bundle.get("profiles")
        return BundleInfo(
            encrypted=False, count=len(items) if isinstance(items, list) else 0
        )
    return BundleInfo(encrypted=True, count=None)


def import_profiles(path: str | Path, passphrase: str = "") -> list[ServerProfile]:
    """Return the profiles stored in an export bundle.

    The passphrase is only used for an encrypted bundle. The profiles come
    back with the ids they were written with; ``fresh_ids`` is what makes
    them safe to add to a vault.
    """
    bundle = _read_bundle(path)
    if _is_plain(bundle):
        raw = bundle.get("profiles")
        if not isinstance(raw, list):
            raise PortableError("The export bundle is corrupted.")
    else:
        try:
            salt = base64.b64decode(bundle["salt"])
            token = base64.b64decode(bundle["data"])
        except (KeyError, ValueError) as exc:
            raise PortableError("The export bundle is corrupted.") from exc
        key = _derive_key(passphrase, salt)
        try:
            payload = Fernet(key).decrypt(token)
        except InvalidToken as exc:
            raise PortableError("Incorrect passphrase or corrupted file.") from exc
        raw = json.loads(payload.decode("utf-8"))
    try:
        return [ServerProfile.from_dict(item) for item in raw]
    except (KeyError, TypeError, ValueError) as exc:
        raise PortableError("The export bundle is corrupted.") from exc


def fresh_ids(profiles: list[ServerProfile]) -> list[ServerProfile]:
    """Give imported profiles ids of their own, keeping their jump links.

    The ids in a file are the exporter's. Kept as they are, importing your own
    export back gave two connections one id - and deleting either deleted
    both. A jump host named inside the file is re-pointed at its new id; one
    that is not in the file is dropped, since on this machine that id names
    nothing, or worse, something else.
    """
    renamed = {p.id: uuid.uuid4().hex for p in profiles}
    out = []
    for profile in profiles:
        out.append(
            dataclasses.replace(
                profile,
                id=renamed[profile.id],
                jump_profile_id=renamed.get(profile.jump_profile_id, ""),
            )
        )
    return out
