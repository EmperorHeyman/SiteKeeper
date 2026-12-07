"""Data models for stored server profiles."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, asdict
from enum import Enum
from urllib.parse import urlsplit, urlunsplit


class ConnectionKind(str, Enum):
    """What kind of session a profile opens."""

    PHPMYADMIN = "phpmyadmin"  # Embedded browser tab with auto-login.
    MYSQL = "mysql"            # Native MySQL connection, CLI console tab.
    MSSQL = "mssql"            # Microsoft SQL Server, the one SSMS opens.
    FTP = "ftp"                # Plain FTP file transfer.
    FTPS = "ftps"              # FTP over explicit TLS.
    SFTP = "sftp"              # SFTP over SSH.
    SSH = "ssh"                # An SSH login: a terminal, no file manager.

    @property
    def is_transfer(self) -> bool:
        """Whether this kind opens the dual-pane file manager."""
        return self in (ConnectionKind.FTP, ConnectionKind.FTPS, ConnectionKind.SFTP)

    @property
    def speaks_ssh(self) -> bool:
        """Whether this kind logs in over SSH itself.

        These are the kinds with a private key, an agent, a jump host and a
        host key of their own - and the only ones another connection can
        tunnel through.
        """
        return self in (ConnectionKind.SFTP, ConnectionKind.SSH)

    @property
    def is_sql(self) -> bool:
        """Whether this kind opens a SQL console on a database server.

        Asked instead of ``== MYSQL`` everywhere, because every one of those
        comparisons was really asking this - and each one left behind was a
        place SQL Server silently did not work.
        """
        return self in (ConnectionKind.MYSQL, ConnectionKind.MSSQL)


class AuthType(str, Enum):
    """How a phpMyAdmin server expects credentials."""

    AUTO = "auto"          # Detect at runtime (cookie form, then HTTP basic).
    COOKIE = "cookie"      # phpMyAdmin cookie login form.
    HTTP_BASIC = "basic"   # HTTP Basic Authentication popup.


class Environment(str, Enum):
    """Environment level used for tab tinting / safety indicators."""

    NONE = "none"
    DEV = "dev"
    STAGING = "staging"
    PROD = "prod"


def url_without_password(url: str) -> str:
    """``url`` with any ``user:secret@`` cut down to ``user@``.

    A phpMyAdmin address pasted as https://user:secret@host/ is stored as
    typed, so anything that hands a URL to someone else has to go through
    this first.
    """
    if not url or "@" not in url:
        return url
    try:
        parts = urlsplit(url)
        password = parts.password
    except ValueError:
        return url
    if password is None:
        return url
    userinfo, _, host = parts.netloc.rpartition("@")
    user = userinfo.split(":", 1)[0]
    netloc = f"{user}@{host}" if user else host
    return urlunsplit(parts._replace(netloc=netloc))


#: Port used when a profile leaves the port field at 0.
DEFAULT_PORTS = {
    ConnectionKind.MYSQL: 3306,
    ConnectionKind.MSSQL: 1433,
    ConnectionKind.FTP: 21,
    ConnectionKind.FTPS: 21,
    ConnectionKind.SFTP: 22,
    ConnectionKind.SSH: 22,
}


@dataclass
class ServerProfile:
    """A saved connection: phpMyAdmin, a SQL console, FTP/SFTP, or SSH."""

    label: str
    url: str = ""
    username: str = ""
    password: str = ""
    auth_type: AuthType = AuthType.AUTO
    group: str = ""
    environment: Environment = Environment.NONE
    startup_script: str = ""
    kind: ConnectionKind = ConnectionKind.PHPMYADMIN
    # Host-based kinds (MySQL / FTP / SFTP). Port 0 means "use the default".
    host: str = ""
    port: int = 0
    database: str = ""
    # Transfer kinds: where each pane starts, plus protocol specifics.
    remote_dir: str = ""
    local_dir: str = ""
    private_key_path: str = ""   # SFTP key-based auth (optional).
    passive: bool = True         # FTP/FTPS passive mode.
    #: SQL Server only. A named instance - "SQLEXPRESS" - reached through the
    #: SQL Browser service, which is how a development SQL Server is usually
    #: addressed: SSMS shows it as MACHINE\SQLEXPRESS and there is no port to
    #: type. Leave it empty for a default instance on a port.
    mssql_instance: str = ""
    #: Log in as the Windows account this app is running as, the way SSMS's
    #: "Windows Authentication" does, instead of a SQL login and password.
    mssql_windows_auth: bool = False
    #: Encrypt the connection. ODBC Driver 18 does this by default and the
    #: two below are what make that workable on a server with its own
    #: certificate rather than a bought one.
    mssql_encrypt: bool = True
    #: Accept the server's certificate without checking who signed it. On by
    #: default because an in-house SQL Server almost always presents a
    #: self-signed certificate, and driver 18 refuses those outright - the
    #: alternative is a connection nobody can make at all.
    mssql_trust_cert: bool = True
    #: Which installed ODBC driver to use. Empty means the newest one found,
    #: which is what anyone who has not been told otherwise wants.
    mssql_odbc_driver: str = ""
    #: Where this server's shell is, for the terminal and for server-side
    #: commands. FTP and FTPS have no shell of their own, so both borrow SSH
    #: on the same host with the same credentials. Zero means nobody has
    #: decided yet, which is what lets the app ask once - handing an FTP
    #: password to a different service is a decision, not a detail - and
    #: never ask again. SFTP and SSH ignore this and use their own port.
    ssh_port: int = 0
    #: Offer the keys held by an SSH agent - Pageant, Windows' own ssh-agent,
    #: 1Password. On by default: plenty of accounts have no password at all
    #: and no key file to point at, and without this they cannot connect.
    use_agent: bool = True
    #: Also offer whatever is sitting in ~/.ssh. Off by default, because a
    #: server with a low MaxAuthTries can refuse the key that would have
    #: worked after three that were never meant for it.
    use_default_keys: bool = False
    #: Reach this server through another stored connection (its id). The
    #: bastion's credentials are the ones already in the vault, which is the
    #: whole reason for naming a profile rather than repeating a host here.
    jump_profile_id: str = ""
    #: Anything stranger: an OpenSSH-style ProxyCommand. %h, %p and %r are
    #: replaced with the host, port and username.
    proxy_command: str = ""
    #: Where this sits in its group when the list has been arranged by hand.
    #: Zero means "never dragged", and a group whose members are all zero is
    #: still listed alphabetically - so arranging one group by hand does not
    #: scramble the order of every other one.
    order: int = 0
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    @property
    def effective_port(self) -> int:
        """The port to dial, falling back to the protocol default."""
        return self.port or DEFAULT_PORTS.get(self.kind, 0)

    def describe_target(self) -> str:
        """Short human-readable destination, for tooltips and status lines."""
        if self.kind == ConnectionKind.PHPMYADMIN:
            return self.url
        target = f"{self.host}:{self.effective_port}"
        if self.kind == ConnectionKind.MYSQL:
            user = self.username or "?"
            suffix = f"/{self.database}" if self.database else ""
            return f"mysql://{user}@{target}{suffix}"
        if self.kind == ConnectionKind.MSSQL:
            # Named instances are how SSMS shows these, so that is how they
            # are written back: MACHINE\SQLEXPRESS, no port in sight.
            where = (
                f"{self.host}\\{self.mssql_instance}"
                if self.mssql_instance
                else target
            )
            user = "windows-auth" if self.mssql_windows_auth else (
                self.username or "?"
            )
            suffix = f"/{self.database}" if self.database else ""
            return f"mssql://{user}@{where}{suffix}"
        return f"{self.kind.value}://{self.username or 'anonymous'}@{target}"

    def to_dict(self) -> dict:
        data = asdict(self)
        data["auth_type"] = self.auth_type.value
        data["environment"] = self.environment.value
        data["kind"] = self.kind.value
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "ServerProfile":
        # Every field beyond the original phpMyAdmin set is optional so that
        # vaults written by older versions load unchanged.
        return cls(
            id=data.get("id", uuid.uuid4().hex),
            label=data["label"],
            url=data.get("url", ""),
            username=data.get("username", ""),
            password=data.get("password", ""),
            auth_type=AuthType(data.get("auth_type", AuthType.AUTO.value)),
            group=data.get("group", ""),
            environment=Environment(data.get("environment", Environment.NONE.value)),
            startup_script=data.get("startup_script", ""),
            kind=ConnectionKind(data.get("kind", ConnectionKind.PHPMYADMIN.value)),
            host=data.get("host", ""),
            port=int(data.get("port", 0) or 0),
            database=data.get("database", ""),
            remote_dir=data.get("remote_dir", ""),
            local_dir=data.get("local_dir", ""),
            private_key_path=data.get("private_key_path", ""),
            passive=bool(data.get("passive", True)),
            mssql_instance=str(data.get("mssql_instance", "") or ""),
            mssql_windows_auth=bool(data.get("mssql_windows_auth", False)),
            mssql_encrypt=bool(data.get("mssql_encrypt", True)),
            mssql_trust_cert=bool(data.get("mssql_trust_cert", True)),
            mssql_odbc_driver=str(data.get("mssql_odbc_driver", "") or ""),
            ssh_port=int(data.get("ssh_port", 0) or 0),
            use_agent=bool(data.get("use_agent", True)),
            use_default_keys=bool(data.get("use_default_keys", False)),
            jump_profile_id=str(data.get("jump_profile_id", "") or ""),
            proxy_command=str(data.get("proxy_command", "") or ""),
            order=int(data.get("order", 0) or 0),
        )
