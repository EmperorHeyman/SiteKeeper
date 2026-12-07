"""Exporting connections: what a file holds, who can read it, and importing it."""
import dataclasses
import json

import pytest

from mysql_runner.storage import portable
from mysql_runner.storage.models import ConnectionKind, ServerProfile
from mysql_runner.storage.portable import (
    PortableError,
    export_profiles,
    export_shared,
    fresh_ids,
    import_profiles,
    inspect_bundle,
    with_jump_hosts,
)

# Each str field that must not reach a shared file, and why.
_PRIVATE = {
    "password": "a secret",
    "private_key_path": "a path on this PC",
    "local_dir": "a path on this PC",
}


@pytest.fixture(autouse=True)
def fast_kdf(monkeypatch):
    # 480k PBKDF2 rounds per call is the point in real life and just slow here.
    monkeypatch.setattr(portable, "_ITERATIONS", 1000)


def _sentinel_profile() -> ServerProfile:
    """A profile with a distinct marker in every text field there is."""
    profile = ServerProfile(label="x", kind=ConnectionKind.PHPMYADMIN)
    values = {}
    for f in dataclasses.fields(ServerProfile):
        if f.type in ("str", str) and f.name != "id":
            values[f.name] = f"SENTINEL-{f.name}"
    values["url"] = "https://admin:SENTINEL-url-password@db.example.com/pma/"
    return dataclasses.replace(profile, **values)


def test_a_shared_file_carries_no_secret_in_any_field(tmp_path):
    profile = _sentinel_profile()
    path = tmp_path / "share.mrx"
    export_shared([profile], path)
    text = path.read_text(encoding="utf-8")

    survivors = {
        f.name
        for f in dataclasses.fields(ServerProfile)
        if f"SENTINEL-{f.name}" in text
    }
    expected = {
        f.name
        for f in dataclasses.fields(ServerProfile)
        if f.type in ("str", str) and f.name not in ("id", "url")
    } - set(_PRIVATE)
    # A new text field lands here and fails the test until someone decides
    # whether it may be shared - rather than leaking by default.
    assert survivors == expected
    assert "SENTINEL-url-password" not in text
    assert "https://admin@db.example.com/pma/" in text


def test_the_passphrase_file_is_still_the_version_every_release_reads(tmp_path):
    path = tmp_path / "all.mrx"
    export_profiles([ServerProfile(label="a", password="SENTINEL-PASSWORD")], "phrase", path)
    bundle = json.loads(path.read_text(encoding="utf-8"))
    assert set(bundle) == {"magic", "version", "salt", "data"}
    assert bundle["magic"] == "sitekeeper-export" and bundle["version"] == 1
    assert "SENTINEL-PASSWORD" not in path.read_text(encoding="utf-8")


def test_inspecting_says_whether_a_passphrase_is_needed(tmp_path):
    locked, shared = tmp_path / "locked.mrx", tmp_path / "shared.mrx"
    export_profiles([ServerProfile(label="a")], "phrase", locked)
    export_shared([ServerProfile(label="a"), ServerProfile(label="b")], shared)
    assert inspect_bundle(locked) == portable.BundleInfo(encrypted=True, count=None)
    assert inspect_bundle(shared) == portable.BundleInfo(encrypted=False, count=2)


def test_both_kinds_import(tmp_path):
    locked, shared = tmp_path / "locked.mrx", tmp_path / "shared.mrx"
    original = ServerProfile(
        label="shop", kind=ConnectionKind.SFTP, host="h", username="u", password="pw"
    )
    export_profiles([original], "phrase", locked)
    export_shared([original], shared)
    assert import_profiles(locked, "phrase")[0].password == "pw"
    got = import_profiles(shared)[0]
    assert (got.label, got.host, got.username, got.password) == ("shop", "h", "u", "")
    with pytest.raises(PortableError, match="passphrase"):
        import_profiles(locked, "wrong")


def test_a_file_from_a_newer_version_says_so(tmp_path):
    path = tmp_path / "future.mrx"
    path.write_text(json.dumps({"magic": "sitekeeper-export", "version": 9}), "utf-8")
    with pytest.raises(PortableError, match="newer"):
        inspect_bundle(path)


def test_importing_the_same_file_twice_never_shares_an_id(tmp_path):
    bastion = ServerProfile(label="bastion", kind=ConnectionKind.SSH, host="b")
    site = ServerProfile(
        label="site", kind=ConnectionKind.SFTP, host="s", jump_profile_id=bastion.id
    )
    path = tmp_path / "pair.mrx"
    export_shared([site, bastion], path)

    vault = [bastion, site]  # importing your own export back
    for _ in range(2):
        vault += fresh_ids(import_profiles(path))
    ids = [p.id for p in vault]
    assert len(set(ids)) == 6
    for batch in (vault[2:4], vault[4:6]):
        imported_site = next(p for p in batch if p.label == "site")
        imported_bastion = next(p for p in batch if p.label == "bastion")
        assert imported_site.jump_profile_id == imported_bastion.id


def test_a_jump_host_left_out_of_the_file_is_not_pointed_at(tmp_path):
    site = ServerProfile(label="site", jump_profile_id="not-in-this-file")
    assert fresh_ids([site])[0].jump_profile_id == ""


def test_exporting_a_connection_brings_its_jump_hosts_along():
    outer = ServerProfile(label="outer")
    inner = ServerProfile(label="inner", jump_profile_id=outer.id)
    site = ServerProfile(label="site", jump_profile_id=inner.id)
    other = ServerProfile(label="other")
    vault = {p.id: p for p in (outer, inner, site, other)}

    chosen, added = with_jump_hosts([site], vault.get)
    assert [p.label for p in chosen] == ["site", "inner", "outer"]
    assert [(a.label, b.label) for a, b in added] == [("inner", "site"), ("outer", "inner")]

    # Already ticked, or pointing in a circle: listed once, and it ends.
    outer.jump_profile_id = site.id
    chosen, added = with_jump_hosts([site, inner], vault.get)
    assert [p.label for p in chosen] == ["site", "inner", "outer"]
