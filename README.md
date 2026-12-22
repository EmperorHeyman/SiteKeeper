# Sitekeeper

> Keeps your sites in order. Save a server once, then open it as an
> auto-logging-in **phpMyAdmin** tab, a native **MySQL** or **SQL Server**
> console, an **SSH** terminal, or a
> WinSCP-style **FTP / FTPS / SFTP** pane that can keep a folder deployed on
> every save - or every git commit.

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/python-3.10%2B-blue?logo=python&logoColor=white">
  <img alt="PyQt6" src="https://img.shields.io/badge/GUI-PyQt6-41cd52?logo=qt&logoColor=white">
  <img alt="Platform" src="https://img.shields.io/badge/platform-Windows-0078D6?logo=windows&logoColor=white">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-green">
</p>

Save a connection's address, username and password once - encrypted locally - then
double-click it to open. What opens depends on the connection type you picked:

| Type | What you get |
| ---- | ------------ |
| **phpMyAdmin** | A browser tab that fills in the login form for you and keeps its own isolated session. |
| **MySQL** | A real `mysql>` prompt talking straight to port 3306: ASCII result tables, multi-line statements, history, `\G` vertical output. No phpMyAdmin involved. |
| **Microsoft SQL Server** | The same console against the server SSMS opens, on 1433 or a named instance. T-SQL as it is actually written: `GO` ends a batch, `[brackets]` quote an identifier, `#temp` is a table. Windows Authentication, named instances and driver 18's encryption settings are all on the form. |
| **SFTP / FTP / FTPS** | A dual-pane file manager - local on the left, remote on the right - with recursive upload/download, drag and drop between the panes, hash comparison, and folders that keep themselves deployed on every save or every git commit. |
| **SSH** | A terminal and nothing else: double-click and you are at the server's prompt. Keys, your SSH agent, jump hosts and ProxyCommand work as they do for SFTP, and a server that runs no SFTP at all - a router, a locked-down box - still opens. |

Open as many as you like at once, in tabs, and put two of them side by side.

<sub>Formerly **MySQL Runner**. It stopped being only about MySQL a few releases
ago; the name caught up in 1.3.0. Your saved connections come across on first
launch - see [Upgrading from MySQL Runner](#upgrading-from-mysql-runner).</sub>

---

## Features

- **Encrypted credential vault** - a random Data Encryption Key protects every credential.
  The key is derived from your **master password** (PBKDF2-HMAC-SHA256) and cached in the
  **Windows Credential Manager**, so you rarely have to retype it. Nothing is ever written
  to disk in plaintext.
- **Connection list with real categories** - connections are filed by what they are:
  **phpMyAdmin**, **MySQL**, **SQL Server**, **SSH** and **Other (FTP/SFTP)**, each heading carrying
  its count, and
  empty categories are never drawn. Give a connection a group of its own (Production,
  Client A...) and that wins instead; *Move to a group* on the right-click menu offers the
  groups you already use. The search box matches hostnames as well as labels, so
  `webhosting.cloudcore.cz` finds the account without your remembering what you called it.
  Right-click also connects, edits, duplicates (credentials and all) and deletes.
- **Auto-login** - fills and submits the phpMyAdmin cookie login form and answers HTTP
  Basic Auth prompts. Auth mode is auto-detected or can be forced per server.
- **Per-tab session isolation** - each tab gets its own in-memory cookie jar, so the same
  server can be open in two tabs without sharing a session. Closing a tab discards its cookies.
- **Session cloning** (`Ctrl+D`) - duplicate the current tab to get a second view into the
  **same** logged-in session (shared cookie jar) - inspect a table in one tab while you run a
  query in another.
- **Dark mode, twice over** - the app is dark by default, and the two meanings are separate
  switches because they are separate things:
  - **Dark app theme** (`Ctrl+Shift+D`) - the window, tabs, tables, toolbars and dialogs, from
    one palette in `ui/theme.py`.
  - **Dark phpMyAdmin pages** (`Ctrl+Shift+W`) - themes the phpMyAdmin page itself with the
    bundled [Dark Reader](https://darkreader.org) engine, which computes proper dark colours
    per element (text, backgrounds, borders, images) instead of a flat invert filter.
- **Environment badges** - mark servers as Dev / Staging / **Production**; production tabs
  get a red dot and tint so you never run a destructive query on the wrong server.
- **Startup SQL** - optionally run a query automatically after login (e.g. `SET NAMES utf8;`).
- **Keyboard-driven "Zen Mode"** - hide the sidebar and drive everything from the keyboard.
- **Auto-lock on idle** - after 15 minutes of inactivity (configurable) the key is wiped
  from memory and the keyring cache is cleared. Step away safely.
- **Portable export / import** - export your connections to an encrypted `.mrx` file
  protected by a passphrase, and import them on another PC. Adopting a whole machine's
  worth of sessions is separate: Sitekeeper reads a `WinSCP.ini` or a plain list of
  connection strings.
- **Straight from your hosting provider** - a host can put an *Open in Sitekeeper*
  button next to an account in their control panel. Clicking it opens Sitekeeper,
  which asks whether that host may add connections, shows exactly what is on offer -
  right host, right port, right protocol, opening in the document root, tinted red if
  it is production - and saves it to the vault. Nothing is typed and nothing is pasted.

  The link carries a single-use **ticket**, never a credential; the details come back
  over HTTPS from the provider, once, in answer to it. Only HTTPS with a valid
  certificate, only a hostname (never an IP, never one resolving to your own network),
  a fixed endpoint rather than one the link picks, and an allowlist that drops
  `proxy_command`, `startup_script` and `local_dir` whatever a provider sends. There is
  no "always allow this provider": the confirmation appears every time. Providers
  implement the contract in [HOSTING_PROVIDERS.md](HOSTING_PROVIDERS.md); the same
  ticket also works as a downloaded `.skc` file.
- **Test connection, before you save it** - the Add/Edit dialog has a **Test connection**
  button, and the connection list has the same on its right-click menu. It dials what is
  typed rather than what is saved, and says which parts it proved: phpMyAdmin is fetched
  and logged in to, MySQL and SQL Server are asked their version, FTP/FTPS/SFTP are logged
  in to and the start folder opened. Three answers, not two - **Works**, **Almost** (the
  login is fine and a start folder or a URL is not) and **Failed**, with the reason the
  server gave. Nothing is written and nothing on the server is touched.
- **Native SQL console** - connect straight to MySQL (port 3306) or Microsoft SQL Server
  (1433, or a named instance through the SQL Browser) and get the command-line client's
  behaviour inside a tab: bordered result tables, `Empty set` / `Query OK` summaries
  with timings, multi-line statements ending in `;`, `\G` for vertical output, arrow-key
  history, **Tab completion** over the dialect's keywords and the tables in the schema,
  and the `\c` / `\s` / `\r` / `\q` backslash commands. SQL Server tabs take T-SQL and
  end a batch with `GO`; they connect through the Microsoft ODBC driver, so Windows
  Authentication works without a password being stored anywhere. Queries run on a worker
  thread so the window never freezes, and oversized result sets are capped rather than
  swallowing your memory.
- **Dual-pane file transfers** - SFTP, FTP and FTPS connections open a WinSCP-style two-pane
  view. Browse both sides, transfer whole folders in either direction (recursively), create
  directories, rename and delete, and watch a per-file progress bar you can cancel. SFTP
  checks host keys on a trust-on-first-use basis. In detail:
  - **Several files at once** - the queue runs on six separate connections by default
    (configurable, up to 16), which is the difference between minutes and seconds on a tree
    of small files. A deploy of small files is limited by *round trips*, not bandwidth -
    each file costs an open, a write, a close and a rename however small it is - so the time
    divides almost exactly by the number of connections. Ask for more than the server
    allows and Sitekeeper finds the ceiling and settles there instead of failing the
    transfers into it. Browsing keeps its own connection, so a running queue never blocks
    the panes.
  - **One obvious action at a time** - Upload and Download sit in the same place always,
    and whichever pane you are working in decides which of them is *the* action: that one
    is filled blue and says what pressing it would do ("Upload 12 to shop", naming the
    folder things land in), the other stays quiet. The pane you are working in carries the
    same blue on its edge and on its selected rows, so the button and what it acts on are
    visibly a pair; a production server's path is edged in red. A dot in the corner is
    amber while connecting, green when connected, red when not.
  - **Quiet columns** - Size and Modified line up on the right, dates read "Today 09:12" or
    "3 Dec 21:11" (the full timestamp is on hover), and a folder shows a size only once it
    has been measured. The comparison column appears with a comparison's verdicts, and
    permissions are a right-click on the column headings away.
  - **"Start here next time"** - right-click any folder in either pane to make it where
    this connection opens. The two sides are remembered separately.
  - **A controllable queue** - pause and resume mid-file, cancel one item or all of them,
    drag rows into the order you want, or push one to the front.
  - **Safe deploys** - uploads land on a scratch name and are renamed into place (atomically,
    where the server supports `posix-rename`), so a live request never sees a half-written
    file. Files keep their modified date in both directions, which can be switched off in
    *Settings ▸ Transfers* - over FTP it costs a round trip per uploaded file, and syncs
    compare content rather than timestamps now, so it is only about how the dates read.
  - **Undo an overwrite** - whatever a transfer is about to replace is copied into a local
    cache first, and "Undo replace" (`Ctrl+Z`) puts it back. The History window lists
    everything that was overwritten, with a Restore button per entry. Keeping the previous
    version means *downloading* it before the new one goes up, which roughly doubles the
    time a redeploy takes; it is worth having, and worth knowing about before a large one
    (*Settings ▸ Transfers*).
  - **Compare by hash** (`F9`, *Sync ▾*, or either pane's context menu) - digests both
    sides, rolls folders up from their contents, and marks every row `=`, `≠`, `→` or `←`.
    The result window can upload or download exactly the files you tick. On SFTP the
    hashing happens on the server.
  - **Honest folder dates and sizes** - a folder shows the newest timestamp anywhere below it
    and the real total size, instead of the server's own (meaningless) directory mtime.
    Sorting by *Modified* asks for that walk even where the automatic pass is off, so
    folders - which stay above files - are ordered by a date worth ordering by.
  - **Deploy-ignore rules** - `.deployignore` or `.gitignore`, full gitignore syntax, plus a
    built-in list (`node_modules`, `vendor`, `.git`, caches, `.env`). Applied to batch
    transfers, comparisons and the watcher. Right-click a file or folder ▸ *Never deploy*
    writes the rule for you, anchored to that exact path (a folder's rule takes everything
    below it), into the `.deployignore` your transfers actually read - and anything already
    watching re-reads it at once. `.gitignore` is never written to: what you deploy is not
    what git tracks.
  - **Open in VS Code** - right-click a remote file and it comes down as a scratch copy,
    opens in VS Code, and every save goes back to the server while the tab is open.
    Right-click a remote *folder* on SFTP and VS Code opens it on the server itself over
    Remote-SSH: nothing is downloaded, and its search, git and terminal are the server's.
    VS Code makes that connection itself, so it asks for the key or password rather than
    taking this app's; on a production connection Sitekeeper asks first, because from then
    on the editor writes straight to the live box. Insiders, Cursor, VSCodium and Windsurf
    work too (*Settings ▸ File transfer* picks between them), and the local pane has the
    same entry beside *Open in Explorer*.
  - **Watch a folder** - the tab notices files as your editor saves them, and can upload each
    one straight away. A file is only sent once its size and timestamp have settled, so a
    half-written save never goes up.
  - **Synced folders** - right-click a local folder ▸ *Sync folder* and pick when it should
    reconcile itself: **on save**, so every file goes up as your editor writes it, or
    **on git commit**, where the folder waits for the repository to record a commit and then
    uploads what changed since the commit the server is at. A commit is the honest
    signal for a deploy: it means "this tree is the one I want live", not "this one file
    changed". The server keeps a `.sitekeeper-deployed` marker naming the commit that is
    live, so two people syncing one folder never deploy a commit twice, and a commit that
    does not include what is live - you are behind, or on another branch - is refused rather
    than rolling a colleague's work back (*Deploy anyway…* overrides it). The first deploy
    into a folder has no marker to go by: it trusts the server to hold everything up to
    the commit before this one, sends only this commit, and records it - nothing is read
    from the server. (*Deploy status ▸ Deploy* instead matches the sizes of the server's
    files against your recent commits to find the one it holds, for a server that may be
    behind.) A short-lived
    `.sitekeeper-lock` stops two deploys running at once. Rules are remembered per connection and armed again next time you open the tab,
    synced folders are marked ⟳ in the pane, and *Synced folders…* lists everything with its
    trigger. `Ctrl+Shift+S` syncs the folder you are looking at once, without arming it.
    A rule can cover the folder **with its subfolders**, or **only the files sitting in
    it** - which is how a site root gets synced without dragging every subfolder up with
    it. Sync the root that way and the loose files at the top (`index.php`, `.env`) are
    kept up to date while `assets/`, `includes/` and the rest are left to their own rules;
    arm a folder that already has synced folders under it and it picks files-only by
    itself. Toggle *Include subfolders* in the Sync menu, or the **Subfolders** column in
    *Synced folders…*.
    Removals are mirrored - deleting a file locally deletes it on the server - but only ever
    inside a folder that has a rule, and never below its scope, and a full sync shows you
    what only the server has before touching it (put `uploads/`, `logs/` and the like in `.deployignore` and no sync
    will go near them). A comparison is by **content**, not by timestamp: a modified time
    says when git wrote the file, not when its contents were written, so after a clone, a
    pull or a checkout - or with two people deploying one repository from two machines -
    identical files look newer than the copies already on the server and every sync
    re-uploads the whole tree. On a server with a shell the whole remote side is hashed by
    one command. *Settings ▸ Transfers* has the old size-and-timestamp behaviour for the
    case where hashing is too slow and the timestamps can be trusted.
  - **Publish from git history** - *Sync ▾ ▸ Git history…* reads the repository's log and
    sends any file **as it was at any commit**: what one commit changed, for putting a
    single file back the way it was before a bad change, or every file at that commit, for
    rolling a folder back to a known-good release. Nothing is checked out to do it - the
    old bytes are extracted to a scratch folder and uploaded from there, so HEAD never
    moves and your working copy is untouched.
  - **Drag and drop, both ways** - drag rows from one pane to the other to copy them, and drop
    them **on a folder** to land inside it rather than in whichever directory is open; the
    target folder tints as you hover. Hold a drag near the top or bottom edge and the
    listing scrolls itself, so the folder you want does not have to be on screen when you
    pick the files up. Local files can also be dragged out to Explorer or an editor, and
    dropped in from either.
  - **Back, Forward and a recent list** per pane, plus **mirrored navigation** that keeps
    both sides on matching directories.
  - **Permissions** - presets (755 / 644 / 400 / 775 …), a checkbox grid and an octal box that
    stay in step, recursive with a files-only or folders-only scope, and a warning before
    anything world-writable.
  - **Symlinks** - shown in italics with their target, navigable, and retargetable from the
    context menu (which is how you switch which release is live).
  - **Production guard** - on a connection marked production, uploads, deletes, symlink
    changes, commands and watcher syncs all ask first.
- **A terminal on any connection** - right-click a connection in the list ▸ *Open a
  terminal* (or `Ctrl+Shift+T`) and you get a shell on that server without opening the file
  manager first; inside a transfer tab the **Terminal** button and `Ctrl+T` do the same,
  starting in the directory you are looking at. It is line-oriented on purpose, which is
  what lets it remember your commands per server, suggest and complete them, `Ctrl+R` back
  through them and ask before something destructive on a production box. The same menu
  hands the connection to PuTTY, Windows Terminal, ssh.exe or WSL instead.

  **FTP and FTPS connections get one too.** FTP has no shell, but the server almost always
  answers on SSH with the same account, so that is what the terminal opens - the same host,
  username and password, port 22 unless you say otherwise. It asks once per connection
  before doing it, because that does send the saved password to a different service, and
  remembers the port you settle on (*Edit ▸ SSH port for the terminal*).
- **Server-side tools (SFTP)** - anything that would mean downloading a codebase is done on
  the server instead. Archives (`tar.gz`, `tar.bz2`, `tar`, `zip`) created and unpacked in
  place; content search via ripgrep or grep; an ncdu-style disk-usage view you can walk into;
  a `tail -f` log viewer with a filter; a one-command runner (`Ctrl+P`); a library of
  parameterised snippets; and a button that hands the directory you are looking at to VS
  Code over Remote-SSH. The app probes once at connect time, so accounts that are SFTP-only
  simply do not show these buttons rather than failing when pressed - the Terminal button
  stays, because a shell is a property of the server rather than of the protocol.
- **Adopt an existing WinSCP install** - File ▸ *Import from WinSCP or a URL list* finds your
  sessions where WinSCP actually keeps them: the registry for an installed copy, or
  `WinSCP.ini` for a portable one, decoding the stored passwords either way. If neither is
  there it asks for a file, which can also be a plain list of
  `sftp://user:pass@host:port/path` strings. *Add from a connection string* takes one pasted
  URL; *Export for WinSCP* writes either format back out.
- **Split view** (`Ctrl+Alt+S`) - two tab panes side by side, so you can watch a query in one
  and a file listing in the other. `Ctrl+Alt+M` throws the current tab to the other pane.
- **Collapsible sidebar** (`Ctrl+B`) - collapse it to a slim rail that keeps an expand button
  in reach, or hide it outright with `Ctrl+Shift+B`. Its width is remembered, and dragging the
  divider almost shut snaps it to the rail.
- **Optional master password** - prefer no prompt at all? Turn password protection off in
  Settings and the encryption key is sealed to your Windows account with DPAPI instead. Your
  connections stay encrypted on disk; you just stop being asked. Switch back whenever you
  like - the stored servers survive either way.
- **Tabbed multi-server workflow** - work with many servers at the same time.

---

## Keyboard shortcuts

| Shortcut            | Action                          |
| ------------------- | ------------------------------- |
| `Ctrl+B`            | Collapse / expand the sidebar   |
| `Ctrl+Shift+B`      | Hide the sidebar entirely       |
| `Ctrl+Alt+S`        | Toggle split view               |
| `Ctrl+Alt+M`        | Move the tab to the other pane  |
| `Ctrl+Alt+Tab`      | Switch to the other pane        |
| `Ctrl+Shift+D`      | Toggle the dark app theme       |
| `Ctrl+Shift+W`      | Toggle dark phpMyAdmin pages    |
| `Ctrl+W`            | Close the current tab           |
| `Ctrl+D`            | Clone the current tab (session) |
| `Ctrl+Tab`          | Next tab                        |
| `Ctrl+Shift+Tab`    | Previous tab                    |
| `Ctrl+1` … `Ctrl+9` | Jump to tab 1–9                 |
| `Ctrl+Shift+T`      | Terminal on the selected server |
| `Ctrl+L`            | Clear the SQL console screen     |

In a file-transfer tab:

| Shortcut         | Action                                    |
| ---------------- | ----------------------------------------- |
| `Alt+←` / `Alt+→`| Back / Forward in that pane's history     |
| `Alt+↑`          | Parent directory                          |
| `F5`             | Refresh the active pane                   |
| `F9`             | Compare both sides by hash                |
| `Ctrl+Z`         | Undo the last overwrite                   |
| `Ctrl+Shift+Q`   | Show / hide the transfer queue            |
| `Ctrl+Shift+S`   | Sync this local folder with the server     |
| `Ctrl+T`         | Open a shell here (any connection)        |
| `Ctrl+P`         | Run one command here (SFTP)               |
| `Ctrl+Shift+F`   | Search file contents on the server (SFTP) |

---

## Getting started

Requires **Windows** and **Python 3.10+**.

```powershell
git clone https://github.com/<your-username>/mysql-runner.git
cd mysql-runner
python -m pip install -r requirements.txt
python main.py
```

On first launch you choose a **master password** - or tick *Don't use a master password*
to have the key sealed to your Windows account instead. Then:

1. Click **Add**, pick the connection **type** (phpMyAdmin, MySQL, Microsoft SQL Server,
   SFTP, FTP, FTPS) and
   fill in the fields it asks for. Optionally set a group, environment level and startup SQL.
2. Double-click the connection (or select it and press **Enter**) to open it. Edit,
   Delete, Test and the rest are on its right-click menu.
3. Use **File → Export / Import** to move your connections between machines.

---

## Letting Claude use your servers (MCP)

Sitekeeper ships an [MCP](https://modelcontextprotocol.io/) server, so Claude Code and
Claude Desktop can browse, deploy to and query the same servers the app manages -
against the same encrypted vault, with nothing re-configured. Register it once, with
nothing on the line but the program:

```powershell
cd mysql-runner
claude mcp add sitekeeper -- python -m mysql_runner.mcp
```

### The tools

Read-only, always available:

| Tool | What it answers |
| --- | --- |
| `list_profiles` | Which connections are in scope, and a warning when a label names a target the connection does not actually use |
| `list_remote_dir` | A listing with **permissions, owner:group**, size, time and symlink targets; `depth` walks subdirectories in one call instead of one call per directory |
| `stat_remote` | What one or more paths are: type, size, mode, ownership, link target |
| `check_remote_access` | **Whether a given user - `www-data` by default - can read, write and traverse these paths**, and what is in the way. Reads the mode, owner and group of the path *and every parent*, looks up that account's groups, and works out which triad applies |
| `read_remote_file` | File contents - `tail_lines` reads the **end** of a log, `offset` a window, so a 200 MB error log costs what a small one does |
| `search_remote` | `grep -rn` on the server (ripgrep where installed) |
| `diff_remote` | Whether a local path matches a remote one, by content digest, file or whole tree |
| `download_file` | One file, fetched |
| `list_undo_history` | The restore points Sitekeeper kept, with the ids `undo_remote_change` takes |
| `test_connection` | Connects, reports what answered, disconnects. Every kind: the phpMyAdmin login, the database version, the FTP/SFTP start folder and what the account may do. Separates a wrong password from a server that is down from a folder that does not exist |
| `run_query` | SQL on a MySQL or SQL Server profile, `mysql`-client-style output. Runs in the app's own console tab when one is open on that connection, so the statement lands in the transcript you are watching. `via=<an SFTP/FTP profile on that server>` runs it through the server's **own** `mysql` or `sqlcmd` instead - which is what makes a **phpMyAdmin profile usable** (its username and password *are* MySQL's) and the only way into a database that listens on localhost only. Also needs **Run commands on the server** |
| `open_console` | Opens a SQL console tab in the running app for a MySQL or SQL Server connection and waits until it has connected, so everything `run_query` does afterwards happens where you can see it. Connects; changes nothing |

Writing, once **Upload files and create folders** is ticked:

| Tool | Notes |
| --- | --- |
| `upload_files` | **A named list of files in one call** - plain paths, or `{local, remote}` where a destination differs. `base_dir` keeps each file's path relative to a local root, which mirrors a scattered subtree without naming every destination. `dry_run` reports new / would-overwrite / already-identical and sends nothing; `skip_identical` sends only what differs. Reports every file individually |
| `upload_folder` | A whole directory, `.deployignore`/`.gitignore` honoured. **Merges; never deletes** anything on the server. Takes the same `dry_run` and `skip_identical` |
| `upload_file` | One file |
| `make_remote_dir` | Parents included; does nothing to a directory that exists |
| `chmod_remote` | Octal only, symbolic modes refused; `recursive` with `scope` of `files` or `dirs` |
| `chown_remote` | Owner and/or group; needs a shell, and root for an owner change |
| `move_remote` | Rename or move **on the server** - falls back to `mv` across filesystems |
| `copy_remote` | `cp -a` on the server; on plain FTP a single file goes by way of this machine and the answer says so |
| `symlink_remote` | Point a name at another path - often the whole of a fix. SFTP only; refuses to replace a real file |
| `undo_remote_change` | Put one file back from a restore point |
| `run_query_via_web` | **SQL on a host with files and no shell.** Puts a one-shot PHP file with a random name in a folder *the agent picks* (`web_dir`, so a root `.htaccess` that blocks unknown scripts can be stepped around), calls it once at `web_url` with the token and the SQL in the POST body, and the file deletes itself as it answers - the tool deletes it too and checks. The login comes from the site's own config (`config_file`: `.env`, `wp-config.php`, `.neon`, `.ini`, read by PHP on the server, so the password never travels) or a stored MySQL/phpMyAdmin profile (`db_profile`, https only). A 403, a 404, a page of the site or PHP source coming back each get named, with the advice to try another folder. Statements that change data also need **Run SQL that changes data** |
| `run_command` | One shell command, its output and exit status (its own tick: **Run commands on the server**) |
| `delete_remote` | The destructive one: a directory goes recursively (its own tick: **Delete files and folders**) |

Every description states what the tool does to the server - "read only", "merges; never
deletes", "a directory goes recursively" - because a tool description is the whole of the
interface a model sees, and a caller who cannot rule out the destructive reading will do
the job by hand instead.

The credentials never leave the vault in any of this: `via` builds the `mysql`
invocation on the server with the password in its environment, and the command line is
never echoed back into the conversation.

Two of these deserve a note. **`check_remote_access`** exists because "why can PHP not
write here" used to be structurally unanswerable through this server: a listing gave name,
size and time, so the only way to find out was to deploy something and watch what
happened. And **`upload_files`** exists because an agent that has just edited eleven files
across a tree wants neither eleven calls nor the three hundred files in the folder they
live in.

### What Claude may do is set in the app

Open **Tools → Connect Claude**. The ticks *are* the permission: they are read on every
tool call, so they take effect at once, in every project, with nothing restarted.

| Ticked | Grants |
| --- | --- |
| *(nothing)* | listings with permissions, stats, access reports, file reads, remote search, diffs, downloads, restore-point list, `SELECT`-style SQL |
| Upload files and create folders | uploads (single, batched or a whole folder), mkdir, chmod, chown, move, copy, symlink, and restoring from a restore point |
| Delete files and folders | deleting remote files and directories |
| Run SQL that changes data | anything past `SELECT`/`SHOW`/`DESCRIBE`/`EXPLAIN` |
| Run commands on the server | `run_command`: one shell command per call, with its output and exit status |

Connections marked **PROD** are granted one at a time, beside that connection, so
deploying to one live site does not arm the rest. The same window limits which
connections Claude can see at all.

This used to be `--allow-*` flags on the registration. Those are still accepted and
ignored, with a note on stderr, so existing registrations keep starting - but they no
longer decide anything, and everything begins read-only until it is granted in the app.
The flags were per-project (Claude Code keeps a config per folder, so the same server
was read-only in one and could delete in another), invisible from the app, and
changeable only by restarting the server.

### Claude's work happens in the app

While Sitekeeper is running, everything Claude does to a server is carried out by the
tab that already holds that connection, over a loopback socket:

- **uploads and downloads** become transfer-queue rows - cancellable, rate-limited, and
  undoable with **Undo replace**;
- **deletes** go through the tab that owns the shadow-backup journal, so they can be
  restored from **History**;
- **queries** run in the SQL console open on that connection, statement and output
  landing in the transcript, marked as Claude's;
- **commands** run on the connection that tab already has open, so nothing logs in a
  second time and what Claude ran joins the command history you recall with `↑`.

Each call waits for the work to really finish, so Claude reports what happened rather
than that it submitted something. With the app closed, or with no suitable tab open,
the server does the work itself as before and says which of the two it did.

The vault unlocks the way the app does: a password-free vault opens via Windows data
protection, a password vault via the key cached at your last unlock (or the
`SITEKEEPER_MASTER_PASSWORD` environment variable as a last resort). Credentials are
never exposed through the tools.

---

## Building a standalone `.exe`

A [PyInstaller](https://pyinstaller.org/) spec is included that bundles the Qt WebEngine
runtime:

```powershell
python -m pip install -r requirements.txt
pyinstaller Sitekeeper.spec
```

The executable is produced at `dist/Sitekeeper.exe` - one file, Qt WebEngine and
all. For the release build (UPX-compressed, zipped, wrapped in an installer) see
below.

### Release build and installer

**Bump the version first.** Two builds carrying the same version cannot be told apart
once they are installed - Add/Remove Programs, the exe properties and the setup
filename all read the same. New features take a minor bump, fixes a patch. Four
places carry it:

| File | What to change |
| --- | --- |
| `version_info.txt` | `filevers`, `prodvers`, `FileVersion`, `ProductVersion` |
| `installer\Sitekeeper.nsi` | `APP_VERSION` and `VIProductVersion` |
| `frontend\package.json`, `package-lock.json`, `src-tauri\tauri.conf.json` | the web front end's `version` |
| `CHANGELOG.md` | close `## [Unreleased]` as the new version, with the date |

`installer\build.ps1` reads `APP_VERSION` out of the `.nsi`, so the setup filename
follows on its own - it used to be typed out separately, which is how a 1.0.3
installer once ended up wrapping a 1.1.0 exe.

`build_release.ps1` produces the one-file, UPX-compressed exe and a zip beside it, and
`installer\build.ps1` wraps that exe into an NSIS setup:

```powershell
.\build_release.ps1                  # -> dist_onefile_upx\Sitekeeper.exe + release\*.zip
powershell -ExecutionPolicy Bypass -File installer\build.ps1
                                     # -> installer\Sitekeeper-1.18.0-Setup.exe
```

It builds from the virtual environment at `%USERPROFILE%\.venvs\mysqlrunner`, which needs
**every** runtime dependency, not just PyQt: a venv missing `PyMySQL`, `paramiko` or
`keyring` builds happily and ships an app whose SQL console and SFTP tabs report a
missing driver. `pip install -r requirements.txt` into that venv is the check worth
doing before a release. UPX (`winget install UPX.UPX`) and NSIS are both needed; the
installer script also looks for the NSIS that ships with Tauri.

### macOS build

PyInstaller cannot cross-compile, so the Mac app is built on a GitHub Mac by
`.github/workflows/macos.yml`, from `SitekeeperMac.spec`: one Apple Silicon `.app`
wrapped in a disk image (there is no Intel build; the last one is 1.16.2). It runs on
every version tag pushed, on pushes to the `mac-build` branch, and by hand from the
Actions tab. The build is smoke-tested from source (`.github/scripts/mac_smoke.py`)
and as the finished app, and only when both pass is the image attached to the
GitHub release for the version in `mysql_runner/__init__.py` - creating that
release, with the notes from `.github/scripts/release_notes.py`, if there is none
yet.

The app is signed ad hoc only, not with an Apple developer certificate, so macOS
stops it on first open; the release notes give the way through (*Privacy & Security ▸
Open Anyway*, or `xattr -dr com.apple.quarantine /Applications/Sitekeeper.app`).

### Updates

Installed copies check `https://sitekeeper.em-production.eu/latest.json` at start and
about once a day, and offer a newer version from a button in the status bar. The
manifest names the installer, its size and its SHA-256, and is signed with an Ed25519
release key; the app holds the public half (`mysql_runner/updater.py`) and ignores any
manifest that does not verify, any installer that is not on that site over https, and
any version that is not newer than the one running. Updating downloads the installer to
the local temp folder, checks it, runs it elevated with `/S /RELAUNCH /WAITPID=<pid>`,
and quits; the installer waits for that exit, installs and starts the app again.

`installer\build.ps1` writes `release\latest.json` and `release\latest.json.sig` after
every build (`make_update_manifest.py sign`), with the CHANGELOG headlines as the notes.
The private key is created once with `make_update_manifest.py keygen` and lives in
`%USERPROFILE%\.sitekeeper-release\` - never in the repository. **Back it up**: installed
copies trust only that key, and losing it means every user reinstalling by hand.

To publish a release, upload in this order: the installer and the Mac `.dmg` and `.zip`
to `download/`, then the pages, then `latest.json` and `latest.json.sig` from `release\` - last, so no copy is
told about an installer that is not there yet, and exactly as written, since the
signature covers the bytes.

---

## Project layout

```
main.py                          Entry point
Sitekeeper.spec                 PyInstaller build spec
mysql_runner/
  app.py                         Bootstrap: unlock vault -> main window, idle auto-lock
  paths.py                       Per-user AppData file locations
  crypto/vault.py                DEK/KEK, keyring + master-password, Fernet
  storage/models.py              ServerProfile (groups, environment, startup SQL)
  storage/store.py               Encrypted load/save of profiles
  storage/settings.py            Plain-JSON UI preferences
  storage/portable.py            Passphrase-encrypted export/import (.mrx)
  storage/provisioning.py        Claim tickets from a hosting provider (sitekeeper://, .skc)
  crypto/dpapi.py                Windows DPAPI sealing for the password-free mode
  ui/main_window.py              Sidebar + rail, split panes, tabs, menus, shortcuts
  ui/server_dialog.py            Add/edit connection (fields follow the chosen type)
  ui/provision_dialog.py         Ask, fetch, review: the handover confirmation
  ui/master_password_dialog.py   Set / unlock / change dialogs
  ui/settings_dialog.py          Appearance, split view, vault protection
  ui/idle_watcher.py             Global idle auto-lock timer
  ui/sql_console_tab.py          The mysql> console tab
  ui/file_manager_tab.py         Dual-pane transfer tab
  ui/transfer_queue_panel.py     The queue: pause, reorder, cancel per item
  ui/compare_dialog.py           What differs, and sending it either way
  ui/git_history_dialog.py       The commit log, and publishing out of it
  ui/history_dialog.py           Overwrites, and restoring one
  ui/sync_dialog.py              Synced folders: trigger, scope, removals
  ui/permissions_dialog.py       chmod presets, checkbox grid, octal box
  ui/remote_tools.py             Search, disk usage, archives, commands, snippets
  ui/ssh_terminal_tab.py         Embedded SSH shell, opened in the current directory
  ui/shell_target_dialog.py      Asks once before an FTP connection borrows SSH
  ui/log_viewer.py               Live remote log viewer (tail -f)
  connectiontest.py              Tries a connection of any kind and says what answered
  ui/testrunner.py               Runs one of those off the GUI thread, and cleans up
  ui/threadwatch.py              Retires a worker thread that will not stop in time
  transfer/backends.py           The one place a profile becomes a live backend
  db/mysql_client.py             The console's connection, driven on a worker thread
  db/engines.py                  What differs between MySQL and SQL Server, in one place
  db/driver.py                   PyMySQL: import, connect arguments, error text
  db/mssql_driver.py             pyodbc: ODBC driver discovery, connection strings
  db/sqlsplit.py                 Statement splitting, per dialect (quote- and comment-aware)
  db/resultformat.py             ASCII result tables, vertical layout, summaries
  transfer/base.py               RemoteFS interface + capability flags
  transfer/ftp_client.py         FTP / FTPS via ftplib (MLSD, LIST fallback)
  transfer/sftp_client.py        SFTP via Paramiko, trust-on-first-use host keys
  transfer/worker.py             Qt bridge: navigation, queue and tool channels
  transfer/pool.py               Multi-connection transfer queue, atomic uploads
  transfer/hashing.py            File and folder digests, two-sided comparison
  transfer/treestat.py           Recursive folder size and newest-content date
  transfer/ignore.py             .deployignore / .gitignore engine
  transfer/history.py            Shadow backups and the undo journal
  transfer/navhistory.py         Back / forward memory, mirrored navigation
  transfer/remote_exec.py        Server-side archives, grep, du, tail, chmod
  transfer/permissions.py        Octal helpers and the chmod presets
  transfer/snippets.py           Saved snippet library
  transfer/watcher.py            Polling watcher for local edits
  transfer/syncrules.py          Synced folders: local/remote pairs and triggers
  transfer/gitwatch.py           Commit detection from HEAD, refs and the reflog
  transfer/githistory.py         Reading the log, and a file as it was at a commit
  transfer/connstr.py            Connection strings and WinSCP.ini import/export
  transfer/spawn.py              PuTTY / Windows Terminal / ssh.exe launcher
  transfer/shellaccess.py        Where a connection's shell is (FTP borrows SSH)
  transfer/longlist.py           The ls -l / FTP LIST parser: mode, owner, group
  transfer/editors.py            VS Code family: discovery, ssh-remote+ authority
  web/profile_factory.py         Isolated in-memory profile per tab
  web/browser_tab.py             QWebEngineView + auto-login + dark mode + startup SQL
  web/autologin.py               phpMyAdmin login / dark-mode / startup JavaScript
```

---

## Two front ends, one core

The application logic lives in `mysql_runner/` and is driven by either of two
shells:

| | stack | status |
| --- | --- | --- |
| **Desktop (Qt)** | PyQt6 + Qt WebEngine, `python main.py` | complete, ships today |
| **Desktop (web)** | Tauri 2 shell + Svelte 5 UI + the same Python core as a FastAPI sidecar | in progress |

The web front end follows the same shape as RaplMail: the Rust shell picks a
free loopback port and a per-launch token, spawns the frozen Python backend as
a sidecar, and hands both to the webview. Nothing is duplicated - the vault,
the MySQL console, and the FTP/SFTP backends are the same modules the Qt build
uses, exposed over HTTP instead of driven by widgets.

```
mysql_runner/          shared core (vault, models, db/, transfer/)
backend/app/
  main.py              FastAPI app, /health, /events WebSocket
  api/                 vault, servers, sql, transfer routers
  core/                config, vault state, event hub
  services/            non-Qt MySQL + transfer session managers
frontend/
  src/                 Svelte 5 UI (rail, sidebar, console, dual pane)
  src-tauri/           Rust shell: port + token, sidecar spawn, single instance
```

Run the pieces separately while developing:

```powershell
python backend\run.py --port 8766      # API on http://127.0.0.1:8766
cd frontend; npm run dev                # Vite on http://localhost:5173
cd frontend; npm run tauri dev          # the real desktop window
```

`npm run dev` talks to `127.0.0.1:8766` with no token, so the UI can be worked
on without building the Rust side at all.

### What is not ported yet

Synced folders and pane-to-pane drag and drop are Qt-only so far. The engines
behind them (`transfer/syncrules.py`, `transfer/gitwatch.py`) are Qt-free like
the rest of the core, so the web front end needs endpoints and a UI rather than
any new logic.

The phpMyAdmin browser tab. In the Qt build each tab gets its own off-the-record
`QWebEngineProfile`, which is what makes two independent sessions to the same
server possible. Tauri can match that - it keys its webview context by
`data_directory`, so a unique directory per tab gives a separate cookie jar and
a shared one reproduces the `Ctrl+D` clone - but the shell does not create those
webviews yet, so for now a phpMyAdmin connection opens in your default browser.
HTTP Basic Auth has no equivalent at all: wry does not expose WebView2's
`BasicAuthenticationRequested`, so those profiles will keep going out to the
system browser.

---

## Developing from the NAS share

This checkout normally lives on an SMB share. Samba creates files there without
the execute bit, so Windows refuses to launch an `.exe` or load a `.node`/`.dll`
from it - which breaks `npm install` and `vite build` with *Access is denied* or
`ERR_DLOPEN_FAILED`. One command sorts it out:

```powershell
.\dev-setup.ps1 -Verify
```

It installs with `--ignore-scripts` (the postinstall would try to run a binary
that is not yet executable), grants `RX` to each native binary **one file at a
time** - the recursive `icacls /T` form reports success but does not stick on
this share - and points `CARGO_TARGET_DIR` at local disk, because a cargo target
tree on SMB is unbearably slow. Re-run it after any `npm install`.

The durable fix belongs on the NAS. Give the share a create mask that keeps the
execute bit, in `smb.conf`:

```ini
create mask    = 0775
directory mask = 0775
```

With that in place plain `npm install` works and the permission step becomes
unnecessary. The Qt build never needed any of this - Python is interpreted and
never asks for the execute bit.

To produce the sidecar binary the desktop shell spawns:

```powershell
.\build-sidecar.ps1
```

That freezes `backend/` with PyInstaller (on local disk), smoke-tests the
result against `/health`, and copies it to
`frontend/src-tauri/binaries/mysqlrunner-backend-x86_64-pc-windows-msvc.exe`.

---

## Upgrading from MySQL Runner

Nothing to do: launch Sitekeeper once and it takes over what MySQL Runner had.

| What | What happens |
| --- | --- |
| `%APPDATA%\MySQLRunner` (vault, connections, settings, sync rules, known hosts, shadow backups) | Moved to `%APPDATA%\Sitekeeper` the first time it is needed. A rename where the volume allows it, a copy where it does not - in which case the old directory is left where it is rather than risked. |
| The cached vault key in Windows Credential Manager | Read from the old entry once, then written back under the new name. No extra master-password prompt. |
| A vault sealed with DPAPI (*no master password* mode) | Opens unchanged. The DPAPI entropy is part of the encryption, not a label, so it deliberately keeps the old string - changing it would make those vaults unreadable with nothing to fall back on. |
| `.mrx` exports written by MySQL Runner | Still import. New exports carry the new marker; both are accepted. |
| The old install in Add/Remove Programs | The Sitekeeper installer offers to run MySQL Runner's uninstaller first, so you do not end up with both. |

`MYSQLRUNNER_NO_KEYRING` still works alongside the new `SITEKEEPER_NO_KEYRING`;
scripts that set it were protecting a real vault.

---

## Security notes

- Files live under `%APPDATA%\Sitekeeper\` (`vault.json`, `servers.enc`, `settings.json`,
  plus `known_hosts` once you use SFTP).
- Credentials are stored encrypted; the key lives in memory only while the app runs and is
  wiped on **Lock** or idle auto-lock.
- With password protection **on**, the key is derived from your master password and cannot be
  recovered from the files alone. With it **off**, the key is sealed using Windows DPAPI: the
  files stay encrypted and are useless on another account or machine, but anyone who can run
  code as you on this machine can open them. Auto-lock is disabled in that mode, since
  re-unlocking would be instant.
- Exported `.mrx` files are encrypted with a passphrase you choose - keep that passphrase safe.
- SFTP host keys are recorded in `known_hosts` the first time you connect. If the key for a
  known host later changes, the connection is refused rather than trusted; when a server has
  genuinely been rekeyed, delete its line from that file.

---

## License

Released under the MIT License. See [LICENSE](LICENSE).
