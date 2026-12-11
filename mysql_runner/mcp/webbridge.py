"""SQL on a host that gives you files and nothing else.

Plenty of hosting sells SFTP or FTP without a shell, and keeps MySQL on
localhost where nothing outside the machine can reach it. ``run_query`` has no
way in there: no driver can connect, and ``via`` needs a shell to run the
server's own client. The one thing such a host does run is PHP, so this puts a
PHP file on it for exactly one request:

* the name is random and the file holds only a hash of a one-time token, so
  finding it is not enough and reading it gives nothing away,
* the token and the SQL travel in the POST body - never the URL, which ends up
  in access logs - base64-encoded, so a firewall scanning requests for SQL
  does not take the query for an attack on the site and refuse it,
* the credentials are read on the server, from the site's own config (a
  ``.env``, ``wp-config.php``, a ``.neon``), so they never cross the wire; a
  stored database profile is the alternative, and its password is then only
  ever sent over HTTPS,
* the file deletes itself as it answers and refuses everything once it is a
  few minutes old, and the tool deletes it again afterwards and checks that it
  is gone.

Which folder it goes in is the caller's choice, and has to be. A site's
.htaccess can refuse every .php but its own front controller, route every
address through index.php, or switch PHP off in an uploads folder - and which
folder escapes all of that is something only whoever is looking at that site
can tell. A failure therefore says which of those it looked like, so the next
attempt can go somewhere else.

Nothing here is Qt, and nothing here touches the vault: the handler in
``tools.py`` does the guarding and the file transfer, this does the PHP, the
HTTP and the reading of the answer.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import posixpath
import re
import secrets
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

#: Seconds the uploaded file will answer for, counted from its modification
#: time. A backstop only - the file is gone after its one request - but if
#: deleting it fails it must not stay usable, and it has to allow for the web
#: server's clock disagreeing with the file server's.
TTL_SECONDS = 600
#: Wraps the answer so it can be found in whatever else the host adds to a
#: page: some inject analytics, some print notices before the script runs.
MARKER = "SKBRIDGE1"
#: Seconds a call may run for, and the ceiling a caller may raise that to.
DEFAULT_TIMEOUT = 60.0
MAX_TIMEOUT = 600.0
#: Redirects followed while looking for the file - http to https, a bare
#: domain to www. - each one re-sent as a POST with its body.
MAX_REDIRECTS = 3
#: The most of an answer read into memory.
MAX_BODY = 16 * 1024 * 1024
#: Comment at the top of the PHP, and how a reply that is the source rather
#: than its output is recognised.
SIGNATURE = "Sitekeeper SQL bridge"

PHP_TEMPLATE = r"""<?php
/* Sitekeeper SQL bridge: one request, then gone.
 *
 * Put here by Sitekeeper to run SQL for its owner on a host that offers files
 * but no shell. It answers one request carrying the token whose SHA-256 is
 * below, deletes itself as it answers, and refuses everything once it is
 * __TTL__ seconds old. The token itself is not in this file. */
error_reporting(0);
/* Since PHP 8 a function listed in disable_functions is simply undefined, and
 * calling one is fatal whatever @ says - so every one a host might switch off
 * is asked for first. */
if (function_exists('ini_set')) {
    @ini_set('display_errors', '0');
}
@header('Content-Type: text/plain; charset=utf-8');
@header('Cache-Control: no-store');
@header('X-Robots-Tag: noindex, nofollow');

function skb_reply($data)
{
    $json = json_encode($data);
    if ($json === false) {
        $json = json_encode(array('ok' => false, 'error' => 'encode',
            'message' => 'The answer could not be encoded as JSON.'));
    }
    echo "\n__MARKER__:" . base64_encode($json) . ":__MARKER__\n";
    exit;
}

function skb_fail($code, $message = '', $extra = array())
{
    skb_reply(array_merge($extra, array('ok' => false, 'error' => $code,
        'message' => skb_text($message))));
}

function skb_text($text)
{
    $text = (string)$text;
    return preg_match('//u', $text) ? $text : preg_replace('/[\x80-\xFF]/', '?', $text);
}

function skb_cell($value)
{
    if ($value === null || is_int($value) || is_float($value) || is_bool($value)) {
        return $value;
    }
    $value = (string)$value;
    if (preg_match('//u', $value)) {
        return $value;
    }
    $hex = '0x' . strtoupper(bin2hex(substr($value, 0, 512)));
    return strlen($value) > 512 ? $hex . '...' : $hex;
}

function skb_gone()
{
    if (function_exists('unlink')) {
        @unlink(__FILE__);
    }
}

function skb_ms($start)
{
    return round((microtime(true) - $start) * 1000, 3);
}

function skb_unquote($value)
{
    $value = trim($value);
    if ($value === '' || $value[0] === '#') {
        return '';
    }
    $quote = $value[0];
    if ($quote === '"' || $quote === "'") {
        $end = strpos($value, $quote, 1);
        while ($end !== false && $quote === '"' && $value[$end - 1] === '\\') {
            $end = strpos($value, $quote, $end + 1);
        }
        if ($end === false) {
            return substr($value, 1);
        }
        $inner = substr($value, 1, $end - 1);
        return $quote === '"' ? str_replace(array('\\"', '\\\\'), array('"', '\\'), $inner) : $inner;
    }
    $hash = strpos($value, ' #');
    if ($hash !== false) {
        $value = substr($value, 0, $hash);
    }
    return rtrim($value);
}

function skb_literal($m)
{
    if (isset($m[4]) && $m[4] !== '') {
        return $m[4];
    }
    if (isset($m[3]) && $m[3] !== '') {
        return stripcslashes($m[3]);
    }
    return isset($m[2]) ? str_replace(array("\\'", '\\\\'), array("'", '\\'), $m[2]) : '';
}

/* Every KEY -> value the file spells out literally: .env and .ini lines,
 * define() calls, 'key' => 'value' pairs and key: value lines, keys upper-
 * cased. Nothing is executed - a config that computes its values is read for
 * the ones it states. */
function skb_vars($text)
{
    $env = array();
    $yaml = array();
    foreach (preg_split('/\r\n|\r|\n/', $text) as $line) {
        $line = trim($line);
        if ($line === '' || $line[0] === '#' || $line[0] === ';') {
            continue;
        }
        if (strncmp($line, 'export ', 7) === 0) {
            $line = ltrim(substr($line, 7));
        }
        if (preg_match('/^([A-Za-z_][A-Za-z0-9_.]*)\s*=\s*(.*)$/', $line, $m)) {
            $env[strtoupper($m[1])] = skb_unquote($m[2]);
        } elseif (preg_match('/^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.+)$/', $line, $m)) {
            $key = strtoupper($m[1]);
            if (!isset($yaml[$key])) {
                $yaml[$key] = skb_unquote($m[2]);
            }
        }
    }
    $name = <<<'RE'
['"]([A-Za-z_][A-Za-z0-9_]*)['"]
RE;
    $value = <<<'RE'
\s*(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)"|(\d+))
RE;
    $defines = array();
    if (preg_match_all('~define\s*\(\s*' . $name . '\s*,' . $value . '~', $text, $found, PREG_SET_ORDER)) {
        foreach ($found as $m) {
            $key = strtoupper($m[1]);
            if (!isset($defines[$key])) {
                $defines[$key] = skb_literal($m);
            }
        }
    }
    $pairs = array();
    if (preg_match_all('~' . $name . '\s*=>' . $value . '~', $text, $found, PREG_SET_ORDER)) {
        foreach ($found as $m) {
            $key = strtoupper($m[1]);
            if (!isset($pairs[$key])) {
                $pairs[$key] = skb_literal($m);
            }
        }
    }
    return $defines + $env + $pairs + $yaml;
}

function skb_pick($vars, $names, $wanted, &$used, $field)
{
    if ($wanted !== '' && $wanted !== null) {
        $key = strtoupper($wanted);
        if (!array_key_exists($key, $vars)) {
            skb_fail('no_key', $wanted, array('keys' => array_slice(array_keys($vars), 0, 80)));
        }
        $used[$field] = $wanted;
        return $vars[$key];
    }
    foreach ($names as $key) {
        if (array_key_exists($key, $vars) && ($vars[$key] !== '' || $field === 'pass')) {
            $used[$field] = $key;
            return $vars[$key];
        }
    }
    return '';
}

function skb_url($url)
{
    $out = array();
    if (preg_match('~^(mysql|mysqli|mysql2|mariadb|pdo-mysql|pdo_mysql)://~i', $url)) {
        $parts = parse_url($url);
        if (is_array($parts)) {
            $map = array('host' => 'host', 'port' => 'port', 'user' => 'user', 'pass' => 'pass');
            foreach ($map as $from => $to) {
                if (isset($parts[$from])) {
                    $out[$to] = rawurldecode((string)$parts[$from]);
                }
            }
            if (isset($parts['path']) && trim($parts['path'], '/') !== '') {
                $out['name'] = rawurldecode(trim($parts['path'], '/'));
            }
        }
    } elseif (stripos($url, 'mysql:') === 0) {
        foreach (explode(';', substr($url, 6)) as $part) {
            $kv = explode('=', $part, 2);
            if (count($kv) !== 2) {
                continue;
            }
            $k = strtolower(trim($kv[0]));
            $map = array('host' => 'host', 'port' => 'port', 'dbname' => 'name', 'unix_socket' => 'socket');
            if (isset($map[$k])) {
                $out[$map[$k]] = trim($kv[1]);
            }
        }
    }
    return $out;
}

function skb_mysqli_error($link)
{
    return 'ERROR ' . $link->errno . ' (' . $link->sqlstate . '): ' . skb_text($link->error);
}

$skb_age = time() - (int)@filemtime(__FILE__);
if ($skb_age > __TTL__ || $skb_age < -__TTL__) {
    skb_gone();
    skb_fail('expired');
}
$skb_request = json_decode((string)base64_decode((string)file_get_contents('php://input'), true), true);
if (!is_array($skb_request) || !isset($skb_request['token']) || !is_string($skb_request['token'])
    || !hash_equals('__TOKEN_HASH__', hash('sha256', $skb_request['token']))) {
    skb_fail('refused');
}
skb_gone();
if (function_exists('set_time_limit')) {
    @set_time_limit((isset($skb_request['timeout']) ? (int)$skb_request['timeout'] : 60) + 30);
}
$skb_max = isset($skb_request['max_rows']) ? max(1, (int)$skb_request['max_rows']) : 200;
$skb_statements = isset($skb_request['statements']) && is_array($skb_request['statements'])
    ? $skb_request['statements'] : array();

$skb_db = array('host' => '', 'port' => '', 'name' => '', 'user' => '', 'pass' => '', 'socket' => '');
$skb_used = array();
if (isset($skb_request['credentials']) && is_array($skb_request['credentials'])) {
    foreach (array_keys($skb_db) as $skb_field) {
        if (isset($skb_request['credentials'][$skb_field])) {
            $skb_db[$skb_field] = (string)$skb_request['credentials'][$skb_field];
        }
    }
} elseif (isset($skb_request['config']) && is_string($skb_request['config'])) {
    $skb_text = @file_get_contents(__DIR__ . '/' . $skb_request['config']);
    if ($skb_text === false) {
        skb_fail('config_unreadable', __DIR__ . '/' . $skb_request['config']);
    }
    $skb_vars = skb_vars($skb_text);
    $skb_keys = isset($skb_request['keys']) && is_array($skb_request['keys']) ? $skb_request['keys'] : array();
    /* Names that can only mean the database, then the bare ones a .neon or
     * a PHP array uses. The bare ones are a second pass only, taken when no
     * database-specific name matched at all: a .env with DB_HOST and no
     * DB_PORT must not have its app's PORT=8080 taken for MySQL's. */
    $skb_specific = array(
        'url' => array('DATABASE_URL', 'DB_URL', 'MYSQL_URL', 'DB_DSN', 'DATABASE_DSN'),
        'host' => array('DB_HOST', 'DB_HOSTNAME', 'DB_SERVER', 'DATABASE_HOST', 'MYSQL_HOST'),
        'port' => array('DB_PORT', 'DATABASE_PORT', 'MYSQL_PORT'),
        'name' => array('DB_DATABASE', 'DB_NAME', 'DB_DBNAME', 'DATABASE_NAME', 'MYSQL_DATABASE'),
        'user' => array('DB_USERNAME', 'DB_USER', 'DATABASE_USER', 'DATABASE_USERNAME', 'MYSQL_USER'),
        'pass' => array('DB_PASSWORD', 'DB_PASS', 'DB_PASSWD', 'DATABASE_PASSWORD', 'MYSQL_PASSWORD'),
    );
    $skb_generic = array(
        'url' => array('DSN'),
        'host' => array('HOST', 'HOSTNAME', 'SERVER'),
        'port' => array('PORT'),
        'name' => array('DBNAME', 'DATABASE'),
        'user' => array('USERNAME', 'USER'),
        'pass' => array('PASSWORD', 'PASS', 'PASSWD'),
    );
    $skb_found = array();
    foreach ($skb_specific as $skb_field => $skb_list) {
        $skb_wanted = isset($skb_keys[$skb_field]) ? (string)$skb_keys[$skb_field] : '';
        $skb_found[$skb_field] = skb_pick($skb_vars, $skb_list, $skb_wanted, $skb_used, $skb_field);
    }
    $skb_named = array_diff_key($skb_used, $skb_keys);
    if (!$skb_named) {
        foreach ($skb_generic as $skb_field => $skb_list) {
            if (!isset($skb_used[$skb_field])) {
                $skb_found[$skb_field] = skb_pick($skb_vars, $skb_list, '', $skb_used, $skb_field);
            }
        }
    }
    $skb_url = $skb_found['url'];
    foreach (array('host', 'port', 'name', 'user', 'pass') as $skb_field) {
        $skb_db[$skb_field] = $skb_found[$skb_field];
    }
    if ($skb_url !== '') {
        foreach (skb_url($skb_url) as $skb_field => $skb_found) {
            if ($skb_db[$skb_field] === '') {
                $skb_db[$skb_field] = $skb_found;
                $skb_used[$skb_field] = $skb_used['url'];
            }
        }
    }
    unset($skb_used['url']);
    if ($skb_db['user'] === '') {
        skb_fail('no_user', '', array('used' => $skb_used,
            'keys' => array_slice(array_keys($skb_vars), 0, 80)));
    }
} else {
    skb_fail('no_credentials');
}
if (isset($skb_request['database']) && (string)$skb_request['database'] !== '') {
    $skb_db['name'] = (string)$skb_request['database'];
    $skb_used['name'] = 'database argument';
}
if (isset($skb_request['host']) && (string)$skb_request['host'] !== '') {
    $skb_db['host'] = (string)$skb_request['host'];
    $skb_used['host'] = 'db_host argument';
}
$skb_host = $skb_db['host'] !== '' ? $skb_db['host'] : 'localhost';
if ($skb_db['socket'] === '' && substr_count($skb_host, ':') === 1) {
    $skb_split = explode(':', $skb_host, 2);
    if (preg_match('/^\d+$/', $skb_split[1])) {
        $skb_host = $skb_split[0];
        if ($skb_db['port'] === '') {
            $skb_db['port'] = $skb_split[1];
        }
    } elseif ($skb_split[1] !== '' && $skb_split[1][0] === '/') {
        $skb_host = $skb_split[0];
        $skb_db['socket'] = $skb_split[1];
    }
}
$skb_port = preg_match('/^\d+$/', (string)$skb_db['port']) ? (int)$skb_db['port'] : 0;
$skb_answer = array('ok' => true, 'used' => $skb_used, 'host' => $skb_host, 'port' => $skb_port,
    'database' => $skb_db['name'], 'user' => $skb_db['user'], 'php' => PHP_VERSION,
    'results' => array());

if (class_exists('mysqli')) {
    $skb_answer['driver'] = 'mysqli';
    if (function_exists('mysqli_report')) {
        mysqli_report(MYSQLI_REPORT_OFF);
    }
    $skb_link = mysqli_init();
    @$skb_link->options(MYSQLI_OPT_CONNECT_TIMEOUT, 10);
    if (defined('MYSQLI_OPT_INT_AND_FLOAT_NATIVE')) {
        /* Numbers as numbers, so they line up on the right like mysql's. */
        @$skb_link->options(MYSQLI_OPT_INT_AND_FLOAT_NATIVE, 1);
    }
    $skb_ok = false;
    try {
        $skb_ok = @$skb_link->real_connect($skb_host, $skb_db['user'], $skb_db['pass'],
            $skb_db['name'] !== '' ? $skb_db['name'] : null, $skb_port ? $skb_port : null,
            $skb_db['socket'] !== '' ? $skb_db['socket'] : null);
    } catch (Exception $skb_e) {
        skb_fail('connect', $skb_e->getMessage(), $skb_answer);
    }
    if (!$skb_ok) {
        skb_fail('connect', $skb_link->connect_errno . ': ' . $skb_link->connect_error, $skb_answer);
    }
    @$skb_link->set_charset('utf8mb4');
    $skb_answer['server'] = $skb_link->server_info;
    foreach ($skb_statements as $skb_sql) {
        $skb_item = array('sets' => array());
        $skb_start = microtime(true);
        if (!$skb_link->multi_query((string)$skb_sql)) {
            $skb_item['error'] = skb_mysqli_error($skb_link);
            $skb_answer['results'][] = $skb_item;
            continue;
        }
        do {
            $skb_result = $skb_link->use_result();
            if ($skb_result) {
                $skb_columns = array();
                foreach ($skb_result->fetch_fields() as $skb_meta) {
                    $skb_columns[] = skb_text($skb_meta->name);
                }
                $skb_rows = array();
                $skb_more = false;
                while ($skb_row = $skb_result->fetch_row()) {
                    if (count($skb_rows) >= $skb_max) {
                        $skb_more = true;
                        break;
                    }
                    $skb_rows[] = array_map('skb_cell', $skb_row);
                }
                $skb_result->free();
                $skb_item['sets'][] = array('columns' => $skb_columns, 'rows' => $skb_rows,
                    'more' => $skb_more, 'ms' => skb_ms($skb_start));
            } elseif ($skb_link->errno) {
                break;
            } else {
                $skb_item['sets'][] = array('affected' => $skb_link->affected_rows,
                    'ms' => skb_ms($skb_start));
            }
            $skb_start = microtime(true);
        } while ($skb_link->more_results() && $skb_link->next_result());
        if ($skb_link->errno) {
            $skb_item['error'] = skb_mysqli_error($skb_link);
        }
        $skb_answer['results'][] = $skb_item;
    }
    $skb_link->close();
} elseif (class_exists('PDO') && in_array('mysql', PDO::getAvailableDrivers(), true)) {
    $skb_answer['driver'] = 'pdo_mysql';
    $skb_dsn = 'mysql:' . ($skb_db['socket'] !== '' ? 'unix_socket=' . $skb_db['socket']
        : 'host=' . $skb_host . ($skb_port ? ';port=' . $skb_port : ''))
        . ';charset=utf8mb4' . ($skb_db['name'] !== '' ? ';dbname=' . $skb_db['name'] : '');
    try {
        $skb_pdo = new PDO($skb_dsn, $skb_db['user'], $skb_db['pass'],
            array(PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION, PDO::ATTR_TIMEOUT => 10));
    } catch (Exception $skb_e) {
        skb_fail('connect', $skb_e->getMessage(), $skb_answer);
    }
    @$skb_pdo->setAttribute(PDO::MYSQL_ATTR_USE_BUFFERED_QUERY, false);
    $skb_answer['server'] = (string)@$skb_pdo->getAttribute(PDO::ATTR_SERVER_VERSION);
    foreach ($skb_statements as $skb_sql) {
        $skb_item = array('sets' => array());
        $skb_start = microtime(true);
        try {
            $skb_statement = $skb_pdo->query((string)$skb_sql);
            do {
                $skb_count = $skb_statement->columnCount();
                if ($skb_count > 0) {
                    $skb_columns = array();
                    for ($skb_i = 0; $skb_i < $skb_count; $skb_i++) {
                        $skb_meta = $skb_statement->getColumnMeta($skb_i);
                        $skb_columns[] = skb_text(isset($skb_meta['name']) ? $skb_meta['name'] : '?');
                    }
                    $skb_rows = array();
                    $skb_more = false;
                    while (($skb_row = $skb_statement->fetch(PDO::FETCH_NUM)) !== false) {
                        if (count($skb_rows) >= $skb_max) {
                            $skb_more = true;
                            break;
                        }
                        $skb_rows[] = array_map('skb_cell', $skb_row);
                    }
                    $skb_item['sets'][] = array('columns' => $skb_columns, 'rows' => $skb_rows,
                        'more' => $skb_more, 'ms' => skb_ms($skb_start));
                } else {
                    $skb_item['sets'][] = array('affected' => $skb_statement->rowCount(),
                        'ms' => skb_ms($skb_start));
                }
                $skb_start = microtime(true);
                try {
                    $skb_next = $skb_statement->nextRowset();
                } catch (Exception $skb_e) {
                    $skb_next = false;
                }
            } while ($skb_next);
            $skb_statement->closeCursor();
        } catch (Exception $skb_e) {
            $skb_item['error'] = skb_text($skb_e->getMessage());
        }
        $skb_answer['results'][] = $skb_item;
    }
} else {
    skb_fail('no_driver', PHP_VERSION);
}
skb_reply($skb_answer);
"""


class BridgeError(Exception):
    """A failure whose text is fit to hand straight back to the caller."""


def new_token() -> str:
    return secrets.token_urlsafe(32)


def file_name() -> str:
    """Random, and with no leading dot: plenty of sites refuse dotfiles."""
    return f"sk-{secrets.token_hex(8)}.php"


def render(token: str, ttl: int = TTL_SECONDS) -> str:
    """The PHP for one call. It carries the token's hash, never the token."""
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return (
        PHP_TEMPLATE.replace("__TOKEN_HASH__", digest)
        .replace("__TTL__", str(int(ttl)))
        .replace("__MARKER__", MARKER)
    )


def config_path(web_dir: str, config_file: str) -> str:
    """Where the config is, relative to the folder the PHP runs in.

    Relative because the paths the file transfer shows are not the paths PHP
    sees: an SFTP account is usually jailed, so its /subdomains/demo is
    /var/www/clients/.../subdomains/demo to PHP. The step from one folder to
    the other is the same on both sides, and that is all the PHP needs.
    """
    web_dir = posixpath.normpath("/" + web_dir.strip().lstrip("/"))
    config_file = config_file.strip()
    if not config_file.startswith("/"):
        config_file = posixpath.join(web_dir, config_file)
    return posixpath.relpath(posixpath.normpath(config_file), web_dir)


def payload(
    token: str,
    statements: list[str],
    *,
    config: str = "",
    keys: dict | None = None,
    credentials: dict | None = None,
    database: str = "",
    host: str = "",
    max_rows: int = 200,
    timeout: float = DEFAULT_TIMEOUT,
) -> bytes:
    """The request body: base64 of a JSON object, so no SQL is visible in it."""
    body: dict = {
        "token": token,
        "statements": list(statements),
        "max_rows": int(max_rows),
        "timeout": int(timeout),
    }
    if credentials is not None:
        body["credentials"] = {k: str(v) for k, v in credentials.items() if v not in (None, "")}
    else:
        body["config"] = config
        if keys:
            body["keys"] = {str(k): str(v) for k, v in keys.items() if v}
    if database:
        body["database"] = database
    if host:
        body["host"] = host
    return base64.b64encode(json.dumps(body).encode("utf-8"))


@dataclass
class HttpReply:
    url: str
    status: int
    body: bytes = b""
    #: Where a redirect pointed, when one was not followed.
    location: str = ""
    #: Addresses it was redirected through before landing on ``url``.
    redirects: list[str] = field(default_factory=list)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would follow a redirect as a GET and drop the body."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _user_agent() -> str:
    try:
        from mysql_runner import __version__
    except Exception:  # pragma: no cover - always importable in the app
        __version__ = "0"
    # Browser-shaped on purpose: plenty of hosting firewalls refuse
    # "Python-urllib" outright, and the request is no less what it says.
    return f"Mozilla/5.0 (compatible; Sitekeeper/{__version__}; sql-bridge)"


def follows(current: str, location: str, name: str, hops: int) -> bool:
    """Whether a redirect is one to re-send the POST to.

    Only to the same file - anywhere else is the site turning the request
    away - and never from https down to http: the body can carry a stored
    password, and that is the one promise this makes about it. A move to
    another https host is fine; its certificate is checked like the first.
    """
    if not location or location == current or hops >= MAX_REDIRECTS:
        return False
    target = urllib.parse.urlsplit(location)
    if target.scheme not in ("http", "https"):
        return False
    if urllib.parse.urlsplit(current).scheme == "https" and target.scheme != "https":
        return False
    return posixpath.basename(target.path) == name


def post(url: str, body: bytes, *, timeout: float, verify_tls: bool = True) -> HttpReply:
    """POST the body, following redirects that still lead to the same file."""
    context = ssl.create_default_context()
    if not verify_tls:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=context), _NoRedirect()
    )
    name = posixpath.basename(urllib.parse.urlsplit(url).path)
    hops: list[str] = []
    while True:
        request = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "text/plain",
                "User-Agent": _user_agent(),
                "Accept": "text/plain, */*",
            },
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                return HttpReply(url, response.status, response.read(MAX_BODY), redirects=hops)
        except urllib.error.HTTPError as exc:
            status = exc.code
            if status in (301, 302, 303, 307, 308):
                location = urllib.parse.urljoin(url, exc.headers.get("Location", "") or "")
                if follows(url, location, name, len(hops)):
                    hops.append(location)
                    url = location
                    continue
                return HttpReply(url, status, b"", location=location, redirects=hops)
            try:
                data = exc.read(MAX_BODY)
            except Exception:
                data = b""
            return HttpReply(url, status, data, redirects=hops)
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise BridgeError(
                    f"{_host(url)}'s certificate could not be verified "
                    f"({reason.verify_message or reason}). If that site is known "
                    "to use a self-signed or expired certificate, call again with "
                    "verify_tls=false."
                ) from exc
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise BridgeError(_timed_out(url, timeout)) from exc
            raise BridgeError(f"Could not reach {_host(url)}: {reason}") from exc
        except (socket.timeout, TimeoutError) as exc:
            raise BridgeError(_timed_out(url, timeout)) from exc
        except (ConnectionError, OSError) as exc:
            raise BridgeError(f"Could not reach {_host(url)}: {exc}") from exc


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc or url


def _timed_out(url: str, timeout: float) -> str:
    return (
        f"{_host(url)} did not answer within {timeout:.0f} s. The SQL may "
        "still be running on the server - check before running it again if "
        "it changes data. Raise timeout for a long statement."
    )


def decode(body: bytes) -> dict | None:
    """The bridge's answer out of a page, or None if it is not in there."""
    match = re.search(
        rb"%s:([A-Za-z0-9+/=]+):%s" % (MARKER.encode(), MARKER.encode()), body or b""
    )
    if not match:
        return None
    try:
        answer = json.loads(base64.b64decode(match.group(1)).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return answer if isinstance(answer, dict) else None


def _title(body: bytes) -> str:
    match = re.search(rb"<title[^>]*>(.*?)</title>", body or b"", re.I | re.S)
    if not match:
        return ""
    text = html.unescape(match.group(1).decode("utf-8", errors="replace"))
    return " ".join(text.split())[:80]


def explain_http(reply: HttpReply, *, web_dir: str, htaccess: bool) -> str:
    """Why the file did not answer, from what came back instead.

    Never quotes the body: when PHP is not running the body is the file
    itself, and in general it is a page from someone else's site.
    """
    folder_hint = (
        f" {web_dir}/.htaccess exists and is the likely cause." if htaccess else ""
    )
    move = (
        "Pick another folder that the site serves and runs PHP in - the "
        "docroot next to its index.php, or a subfolder that holds .php files "
        "of its own - and pass its URL as web_url."
    )
    status = reply.status
    via = f" (after redirects to {', '.join(reply.redirects)})" if reply.redirects else ""
    if status in (301, 302, 303, 307, 308):
        return (
            f"{reply.url} redirected to {reply.location or 'nowhere'} instead of "
            "running the file - the site sends unknown addresses elsewhere, or "
            f"web_url is not the address of {web_dir}.{folder_hint} {move}"
        )
    if status == 404:
        return (
            f"{reply.url}{via} answered 404: that address does not reach "
            f"{web_dir}. Check that web_url is the public address of exactly "
            "that folder (a site whose docroot is a www/ or public/ subfolder "
            "serves that subfolder, not its parent), or that the site is not "
            f"routing every address through its own index.php.{folder_hint} "
            f"{move}"
        )
    if status in (401, 407):
        return (
            f"{reply.url} asked for a login (HTTP {status}): the folder is "
            f"password protected.{folder_hint} {move}"
        )
    if status == 403:
        return (
            f"{reply.url}{via} answered 403: the server refused to run a .php "
            "file from that folder - usually .htaccess rules that allow only "
            f"the site's own scripts, or a hosting firewall.{folder_hint} {move}"
        )
    if status in (406, 418, 429, 503) and SIGNATURE.encode() not in reply.body:
        return (
            f"{reply.url} answered {status}: a firewall in front of the site "
            "refused the request. Try again in a minute, or from a folder the "
            "firewall leaves alone."
        )
    if status >= 500:
        return (
            f"{reply.url}{via} answered {status}: PHP failed to run the file - "
            "an .htaccess directive PHP does not accept there, or PHP older "
            f"than 5.6.{folder_hint} {move}"
        )
    if SIGNATURE.encode() in reply.body or reply.body.lstrip().startswith(b"<?php"):
        return (
            f"{reply.url} sent the file back as text instead of running it: "
            f"PHP is switched off in {web_dir} (uploads folders often are). "
            f"{move}"
        )
    title = _title(reply.body)
    if not reply.body.strip():
        return (
            f"{reply.url}{via} answered {status} with an empty page - PHP ran "
            "something, but not to the end. A host-wide prepend or a PHP "
            f"error is the likely cause.{folder_hint} {move}"
        )
    return (
        f"{reply.url}{via} answered {status} with a page of the site"
        + (f" (“{title}”)" if title else "")
        + " rather than the file: the address is routed to the site's own "
        f"scripts, so web_url does not map onto {web_dir}.{folder_hint} {move}"
    )


def explain_answer(answer: dict, *, config: str = "") -> str:
    """A refusal the bridge itself sent back, as something to act on."""
    code = str(answer.get("error", ""))
    message = str(answer.get("message", "") or "")
    keys = [str(k) for k in answer.get("keys", []) or []]
    used = answer.get("used") or {}
    if code == "refused":
        return (
            "The file ran but did not accept the request's token - something "
            "between here and PHP rewrote the request body (a proxy or "
            "firewall). Try a different folder or address."
        )
    if code == "expired":
        return (
            "The file ran but considered itself too old to answer - the web "
            "server's clock is far from the file server's. Nothing was run."
        )
    if code == "config_unreadable":
        return (
            f"PHP could not read {config or 'the config file'} (it looked at "
            f"{message or 'the path given'}). Either it is not there as PHP "
            "sees the disk, or the user PHP runs as may not read it. Nothing "
            "was run."
        )
    if code == "no_key":
        return (
            f"{config or 'The config'} has no key called {message!r}. Keys it "
            f"does have: {', '.join(keys) or '(none found)'}. Nothing was run."
        )
    if code == "no_user":
        found = ", ".join(f"{k} from {v}" for k, v in used.items()) or "nothing"
        return (
            f"No database user found in {config or 'the config'} (found: "
            f"{found}). Keys it does have: {', '.join(keys) or '(none found)'}. "
            "Name the right ones with config_keys, e.g. "
            '{"user": "APP_DB_USER", "pass": "APP_DB_PASS"}. Nothing was run.'
        )
    if code == "connect":
        return (
            f"Could not connect to MySQL as {where(answer)}: {message}. "
            "Nothing was run."
        )
    if code == "no_driver":
        return (
            f"This PHP ({message or 'unknown version'}) has neither mysqli nor "
            "PDO MySQL, so it cannot reach a MySQL server at all."
        )
    return f"The file answered with an error: {code} {message}".strip()


def where(answer: dict) -> str:
    """user@host:port/database, as far as the answer says."""
    user = answer.get("user") or "?"
    host = answer.get("host") or "localhost"
    port = answer.get("port") or 0
    database = answer.get("database") or ""
    login = f"{user}@{host}" + (f":{port}" if port else "")
    return login + (f"/{database}" if database else "")


def credentials_note(answer: dict, config: str) -> str:
    """Which keys the credentials came from - names only, never values."""
    used = answer.get("used") or {}
    if not config:
        return "credentials from the stored profile"
    if not used:
        return f"credentials from {config}"
    labels = {"host": "host", "port": "port", "name": "database", "user": "user", "pass": "password"}
    parts = [f"{labels.get(k, k)}={v}" for k, v in used.items()]
    return f"credentials from {config} ({', '.join(parts)})"


def format_answer(statements: list[str], answer: dict, *, max_rows: int) -> list[str]:
    """One block per statement, as the mysql client would have printed it."""
    from mysql_runner.db.resultformat import format_summary, format_table

    blocks: list[str] = []
    results = answer.get("results") or []
    for index, sql in enumerate(statements):
        head = f"mysql> {sql.strip()}"
        if index >= len(results):
            blocks.append(f"{head}\n(not run - the file stopped before reaching it)")
            continue
        item = results[index] or {}
        parts: list[str] = []
        for result in item.get("sets") or []:
            ms = float(result.get("ms") or 0)
            if "columns" in result:
                columns = [str(c) for c in result.get("columns") or []]
                rows = [tuple(row) for row in result.get("rows") or []]
                block = format_table(columns, rows)
                block += "\n" + format_summary(len(rows), ms, True)
                if result.get("more"):
                    block += f"\n(only the first {max_rows} rows are shown)"
            else:
                affected = int(result.get("affected") or 0)
                block = format_summary(affected, ms, False)
            parts.append(block)
        if item.get("error"):
            parts.append(str(item["error"]))
        blocks.append(head + "\n" + ("\n".join(parts) if parts else "(no output)"))
    return blocks
