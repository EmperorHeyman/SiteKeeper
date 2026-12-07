"""Copy connection link: a URL that pastes back into the same connection."""
import pytest

from mysql_runner.storage.models import ConnectionKind, ServerProfile
from mysql_runner.transfer.connstr import parse_url, to_url


@pytest.mark.parametrize(
    "profile",
    [
        ServerProfile(label="a", kind=ConnectionKind.SFTP, host="h.example", port=2202,
                      username="deploy", password="pw", remote_dir="/var/www/shop"),
        ServerProfile(label="b", kind=ConnectionKind.SSH, host="h.example",
                      username="root", password="pw"),
        ServerProfile(label="c", kind=ConnectionKind.FTP, host="ftp.example",
                      username="web user", password="pw", remote_dir="/public_html"),
        ServerProfile(label="d", kind=ConnectionKind.FTPS, host="ftp.example",
                      username="u@domain", password="pw"),
        ServerProfile(label="e", kind=ConnectionKind.MYSQL, host="db", port=3307,
                      username="app", password="pw", database="shop"),
        ServerProfile(label="f", kind=ConnectionKind.MSSQL, host="sql", port=1433,
                      username="sa", password="pw", database="erp"),
    ],
    ids=lambda p: p.kind.value,
)
def test_the_link_round_trips_without_the_password(profile):
    link = to_url(profile)
    assert "pw" not in link
    back = parse_url(link)
    for name in ("kind", "host", "port", "username", "remote_dir", "database"):
        assert getattr(back, name) == getattr(profile, name), name
    assert back.password == ""


def test_a_phpmyadmin_address_typed_with_a_password_loses_it():
    profile = parse_url("https://admin:hunter2@db.example.com/pma/")
    assert profile.password == "hunter2"  # it was read, and is in the vault
    link = to_url(profile)
    assert link == "https://admin@db.example.com/pma/"
    assert to_url(profile, include_password=True) == profile.url
