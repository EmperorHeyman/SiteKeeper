"""run_query_via_web: SQL through a one-shot PHP file on a host with no shell.

The pure parts (the request, the answer, the explanations) are tested on
their own. Where PHP is installed the file itself runs too, under PHP's
built-in server, driven through the real tool handler - everything except a
MySQL server, so those runs end at "could not connect", which is far enough
to prove the file was found, accepted the token, read the config, deleted
itself and was reported on without a password in sight.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import time
from types import SimpleNamespace

import pytest

from mysql_runner.mcp import tools, webbridge
from mysql_runner.mcp.policy import McpPolicy
from mysql_runner.storage.models import ConnectionKind, Environment, ServerProfile
from mysql_runner.transfer.base import Capability, RemoteFS, TransferError

PHP = shutil.which("php")
needs_php = pytest.mark.skipif(PHP is None, reason="php is not installed")
SECRET = "pw-SENTINEL-7f3a"


# ----- the request -------------------------------------------------------------
def test_the_file_carries_the_token_hash_never_the_token():
    token = webbridge.new_token()
    php = webbridge.render(token)
    assert token not in php
    assert webbridge.hashlib.sha256(token.encode()).hexdigest() in php
    assert "__TOKEN_HASH__" not in php and "__TTL__" not in php
    assert webbridge.SIGNATURE in php


def test_names_are_random_and_not_dotfiles():
    names = {webbridge.file_name() for _ in range(50)}
    assert len(names) == 50
    assert all(n.startswith("sk-") and n.endswith(".php") for n in names)


def test_no_sql_or_password_is_readable_in_the_body():
    body = webbridge.payload(
        "tok",
        ["SELECT * FROM users WHERE 1=1"],
        credentials={"user": "u", "pass": SECRET},
    )
    assert b"SELECT" not in body and SECRET.encode() not in body
    decoded = json.loads(base64.b64decode(body))
    assert decoded["statements"] == ["SELECT * FROM users WHERE 1=1"]
    assert decoded["credentials"]["pass"] == SECRET
    assert "config" not in decoded


@pytest.mark.parametrize(
    "web_dir, config, expected",
    [
        ("/subdomains/demo", "/subdomains/demo/.env", ".env"),
        ("/subdomains/demo/", ".env", ".env"),
        ("/site/www", "/site/.env", "../.env"),
        ("/site/www", "../app/config/local.neon", "../app/config/local.neon"),
        ("/", "/wp-config.php", "wp-config.php"),
    ],
)
def test_config_path_is_relative_to_the_folder(web_dir, config, expected):
    assert webbridge.config_path(web_dir, config) == expected


# ----- the answer --------------------------------------------------------------
def _wrapped(answer: dict) -> bytes:
    data = base64.b64encode(json.dumps(answer).encode()).decode()
    return f"<script>junk()</script>\nNotice: x\n{webbridge.MARKER}:{data}:{webbridge.MARKER}\n".encode()


def test_decode_finds_the_answer_among_whatever_the_host_adds():
    assert webbridge.decode(_wrapped({"ok": True, "results": []})) == {"ok": True, "results": []}
    assert webbridge.decode(b"<html>a page</html>") is None
    assert webbridge.decode(b"") is None


def test_results_are_printed_like_the_mysql_client():
    answer = {
        "ok": True,
        "results": [
            {"sets": [{"columns": ["id", "name"], "rows": [["1", "a"], ["2", None]], "more": True, "ms": 1.5}]},
            {"sets": [], "error": "ERROR 1146 (42S02): Table 'x.nope' doesn't exist"},
            {"sets": [{"affected": 3, "ms": 2}]},
        ],
    }
    blocks = webbridge.format_answer(
        ["SELECT id, name FROM t", "SELECT * FROM nope", "UPDATE t SET a=1", "SELECT 2"],
        answer,
        max_rows=2,
    )
    assert blocks[0].startswith("mysql> SELECT id, name FROM t\n+----+")
    assert "| 2  | NULL |" in blocks[0]
    assert "2 rows in set (0.002 sec)" in blocks[0]
    assert "only the first 2 rows" in blocks[0]
    assert "ERROR 1146" in blocks[1]
    assert "Query OK, 3 rows affected" in blocks[2]
    assert "not run" in blocks[3]


def test_credentials_note_names_keys_never_values():
    answer = {"used": {"host": "DB_HOST", "user": "DB_USERNAME", "pass": "DB_PASSWORD"}}
    note = webbridge.credentials_note(answer, "/s/.env")
    assert note == "credentials from /s/.env (host=DB_HOST, user=DB_USERNAME, password=DB_PASSWORD)"


@pytest.mark.parametrize(
    "status, body, says",
    [
        (404, b"<title>Not found</title>", "does not reach /s"),
        (403, b"Forbidden", "refused to run a .php"),
        (401, b"", "password protected"),
        (500, b"", "PHP failed to run"),
        (200, b"<?php /* Sitekeeper SQL bridge: one request */ secret", "sent the file back as text"),
        (200, b"<html><title>HR Portal &ndash; Login</title></html>", "“HR Portal – Login”"),
        (200, b"", "empty page"),
    ],
)
def test_failures_say_what_they_looked_like_without_quoting_the_page(status, body, says):
    reply = webbridge.HttpReply("https://x/sk-1.php", status, body)
    text = webbridge.explain_http(reply, web_dir="/s", htaccess=status in (403, 404))
    assert says in text
    assert b"secret" not in text.encode()
    if status in (403, 404):
        assert "/s/.htaccess exists" in text


def test_a_redirect_elsewhere_is_reported_not_followed():
    reply = webbridge.HttpReply("https://x/sk-1.php", 302, location="https://x/login")
    assert "redirected to https://x/login" in webbridge.explain_http(reply, web_dir="/s", htaccess=False)


def test_bridge_refusals_are_explained():
    assert "no key called 'APP_USER'" in webbridge.explain_answer(
        {"error": "no_key", "message": "APP_USER", "keys": ["DB_HOST"]}, config="/s/.env"
    )
    text = webbridge.explain_answer(
        {"error": "connect", "message": "1045: Access denied", "user": "bob", "host": "localhost", "database": "app"}
    )
    assert text.startswith("Could not connect to MySQL as bob@localhost/app: 1045")


# ----- the handler, with a stub vault ------------------------------------------------
class DiskFS:
    """A "server" that is a local folder, so PHP can serve what it holds."""

    def __init__(self, root: str):
        self.root = root
        self.uploads: list[str] = []
        self.chmods: list[tuple[str, int]] = []
        self.remove_fails = False

    def _local(self, path: str) -> str:
        return os.path.join(self.root, path.lstrip("/"))

    def stat(self, path):
        local = self._local(path)
        if not os.path.exists(local):
            raise TransferError(f"{path}: no such file")
        return SimpleNamespace(is_dir=os.path.isdir(local), size=os.path.getsize(local))

    def exists(self, path):
        return os.path.exists(self._local(path))

    def upload(self, local, remote, *a, **k):
        shutil.copyfile(local, self._local(remote))
        self.uploads.append(remote)

    def remove(self, path):
        if self.remove_fails or not os.path.exists(self._local(path)):
            raise TransferError(f"{path}: cannot remove")
        os.remove(self._local(path))

    def supports(self, capability):
        return capability == Capability.CHMOD

    def chmod(self, path, mode):
        self.chmods.append((path, mode))

    def alive(self):
        return True


class StubAccess(tools.AppAccess):
    def __init__(self, fs, policy, profiles):
        self._fs = fs
        self._stub_policy = policy
        self._stub_profiles = profiles

    @property
    def policy(self):
        return self._stub_policy

    def profiles(self):
        return self._stub_profiles

    def remote(self, profile):
        return self._fs


def _site(tmp_path):
    root = tmp_path / "server"
    (root / "site" / "www").mkdir(parents=True)
    (root / "site" / ".env").write_text(
        "APP_NAME=demo\nPORT=8080\nDB_HOST=127.0.0.1:1\n"
        f"DB_USERNAME=bob\nDB_PASSWORD='{SECRET}'\nDB_DATABASE=app\n",
        newline="\n",
    )
    return root


def _access(root, **grants):
    sftp = ServerProfile(label="site", kind=ConnectionKind.SFTP, host="h", username="u")
    db = ServerProfile(
        label="db", kind=ConnectionKind.MYSQL, host="127.0.0.1", port=1,
        username="dbuser", password=SECRET, database="app",
    )
    policy = McpPolicy(**grants)
    return StubAccess(DiskFS(str(root)), policy, [sftp, db])


@pytest.fixture
def php_server(tmp_path):
    root = _site(tmp_path)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = subprocess.Popen(
        [PHP, "-S", f"127.0.0.1:{port}", "-t", str(root / "site" / "www")],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield root, url
    server.terminate()
    server.wait(timeout=10)


def _args(url, **extra):
    args = {
        "profile": "site",
        "sql": "SELECT 1",
        "web_dir": "/site/www",
        "web_url": url,
        "config_file": "/site/.env",
        "timeout": 20,
    }
    args.update(extra)
    return args


@needs_php
def test_the_file_reads_the_config_and_is_gone_afterwards(php_server):
    root, url = php_server
    access = _access(root, allow_write=True)
    with pytest.raises(tools.ToolError) as caught:
        tools.run_query_via_web(access, _args(url))
    text = str(caught.value)
    # Got as far as MySQL itself: the config was read on the "server", with
    # DB_HOST's own :1 as the port rather than the app's PORT=8080.
    assert text.startswith("Could not connect to MySQL as bob@127.0.0.1:1/app")
    assert SECRET not in text
    assert len(access._fs.uploads) == 1
    assert access._fs.chmods == [(access._fs.uploads[0], 0o644)]
    assert os.listdir(root / "site" / "www") == []


@needs_php
def test_a_stored_profile_is_refused_over_plain_http(php_server):
    root, url = php_server
    access = _access(root, allow_write=True)
    with pytest.raises(tools.ToolError, match="plain http"):
        tools.run_query_via_web(access, _args(url, config_file="", db_profile="db"))
    assert access._fs.uploads == []


@needs_php
def test_a_missing_file_is_a_404_with_advice(php_server):
    root, url = php_server
    access = _access(root, allow_write=True)
    # The URL points somewhere the file is not: web_url and web_dir disagree.
    with pytest.raises(tools.ToolError, match="answered 404") as caught:
        tools.run_query_via_web(access, _args(url + "/elsewhere"))
    assert "Pick another folder" in str(caught.value)
    assert os.listdir(root / "site" / "www") == []


@pytest.mark.parametrize(
    "grants, extra, message",
    [
        ({}, {}, "Upload files and create folders"),
        ({"allow_write": True}, {"sql": "UPDATE t SET a = 1"}, "Run SQL that changes data"),
        ({"allow_write": True}, {"db_profile": "db"}, "one of"),
        ({"allow_write": True}, {"config_file": ""}, "one of"),
        ({"allow_write": True}, {"web_url": "ftp://x"}, "http:// or https://"),
        ({"allow_write": True}, {"config_keys": {"colour": "X"}}, "does not know 'colour'"),
        ({"allow_write": True}, {"web_dir": "/site/nope"}, "not there"),
    ],
)
def test_refusals_upload_nothing(tmp_path, grants, extra, message):
    root = _site(tmp_path)
    access = _access(root, **grants)
    with pytest.raises(tools.ToolError, match=message):
        tools.run_query_via_web(access, _args("https://example.invalid", **extra))
    assert access._fs.uploads == []


def test_production_needs_its_own_grant(tmp_path):
    root = _site(tmp_path)
    access = _access(root, allow_write=True)
    access._stub_profiles[0].environment = Environment.PROD
    with pytest.raises(tools.ToolError, match="PRODUCTION"):
        tools.run_query_via_web(access, _args("https://example.invalid"))
    assert access._fs.uploads == []


def test_a_file_that_will_not_go_away_is_reported(tmp_path):
    root = tmp_path
    (root / "w").mkdir()
    (root / "w" / "sk-1.php").write_text("x")
    fs = DiskFS(str(root))
    fs.remove_fails = True
    assert "WARNING: /w/sk-1.php could not be deleted" in tools._take_bridge_away(fs, "/w/sk-1.php")
    fs.remove_fails = False
    assert tools._take_bridge_away(fs, "/w/sk-1.php") == ""
    assert tools._take_bridge_away(fs, "/w/sk-1.php") == ""  # already gone


def test_run_query_without_a_shell_points_here():
    profile = ServerProfile(label="db", kind=ConnectionKind.MYSQL, username="u")
    host = ServerProfile(label="files", kind=ConnectionKind.FTP)

    class NoShell(StubAccess):
        def shell(self, p):
            raise tools.ToolError("files is a ftp profile, so there is no server to run a command on.")

    access = NoShell(None, McpPolicy(allow_exec=True), [profile, host])
    with pytest.raises(tools.ToolError, match="run_query_via_web"):
        tools._query_through_server(access, profile, "files", "SELECT 1", False, {})


# ----- the config reader, in PHP itself --------------------------------------------
def _parse(tmp_path, text: str) -> dict:
    """skb_vars + the field picking, run by the real PHP on one config."""
    php = webbridge.render("x")
    functions = php.split("$skb_age =")[0]
    picking = php.split("$skb_vars = skb_vars($skb_text);")[1].split("} else {\n    skb_fail('no_credentials');")[0]
    script = tmp_path / "parse.php"
    script.write_text(
        functions
        + "$skb_text = file_get_contents($argv[1]);\n"
        + "$skb_db = array('host' => '', 'port' => '', 'name' => '', 'user' => '', 'pass' => '', 'socket' => '');\n"
        + "$skb_used = array(); $skb_request = array();\n"
        + "$skb_vars = skb_vars($skb_text);"
        + picking
        + "echo json_encode(array('db' => $skb_db, 'used' => $skb_used));\n",
        newline="\n",
    )
    config = tmp_path / "config.txt"
    config.write_text(text, newline="\n")
    out = subprocess.run([PHP, str(script), str(config)], capture_output=True, text=True, check=True)
    marker = webbridge.decode(out.stdout.encode())
    return marker if marker is not None else json.loads(out.stdout)


@needs_php
@pytest.mark.parametrize(
    "text, db",
    [
        (
            "PORT=8080\nexport DB_HOST=db\nDB_USER='bob'\nDB_PASSWORD=\"a#b\\\"c\" # note\nDB_NAME=app # x\n",
            {"host": "db", "port": "", "user": "bob", "pass": 'a#b"c', "name": "app"},
        ),
        (
            "<?php\ndefine( 'DB_NAME', 'wp' );\ndefine('DB_USER', \"wpu\");\n"
            "define('DB_PASSWORD', 'it\\'s');\ndefine('DB_HOST', 'localhost:3307');\n",
            {"host": "localhost:3307", "user": "wpu", "pass": "it's", "name": "wp"},
        ),
        (
            "database:\n\tdsn: 'mysql:host=127.0.0.1;dbname=nette;port=3308'\n\tuser: nu\n"
            "\tpassword: \"p # w\"\nmail:\n\tuser: mailer\n",
            {"host": "127.0.0.1", "port": "3308", "user": "nu", "pass": "p # w", "name": "nette"},
        ),
        (
            "<?php return ['mysql' => ['host' => 'dbh', 'username' => 'au', 'password' => 'ap',"
            " 'database' => 'ad', 'port' => 3310], 'redis' => ['host' => 'redis']];\n",
            {"host": "dbh", "port": "3310", "user": "au", "pass": "ap", "name": "ad"},
        ),
        (
            'DATABASE_URL="mysql://u%40x:p%3Aw@dbh:3311/udb?serverVersion=8.0"\n',
            {"host": "dbh", "port": "3311", "user": "u@x", "pass": "p:w", "name": "udb"},
        ),
    ],
    ids=["env", "wp-config", "neon", "php-array", "database-url"],
)
def test_the_php_reads_the_usual_configs(tmp_path, text, db):
    found = _parse(tmp_path, text)["db"]
    for key, value in db.items():
        assert found[key] == value, key


@pytest.mark.parametrize(
    "current, location, hops, follow",
    [
        ("http://x/sk-1.php", "https://x/sk-1.php", 0, True),
        ("https://x/sk-1.php", "https://www.x/sk-1.php", 0, True),
        ("https://x/sk-1.php", "http://x/sk-1.php", 0, False),
        ("https://x/sk-1.php", "https://x/login", 0, False),
        ("https://x/sk-1.php", "https://x/sk-1.php", 0, False),
        ("https://x/sk-1.php", "ftp://x/sk-1.php", 0, False),
        ("http://x/sk-1.php", "https://x/sk-1.php", webbridge.MAX_REDIRECTS, False),
    ],
)
def test_redirects_are_followed_only_to_the_same_file_and_never_down_to_http(
    current, location, hops, follow
):
    assert webbridge.follows(current, location, "sk-1.php", hops) is follow
