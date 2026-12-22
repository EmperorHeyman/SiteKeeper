# Changelog

All notable changes to Sitekeeper are documented here. This project follows
[Keep a Changelog](https://keepachangelog.com/) and
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.18.0] - 2026-12-22

### Added
- **An unexpected error no longer closes Sitekeeper.** One nobody had planned
  for, in a single row of a list or a click on a menu, used to end the whole
  program without a word, running transfers and unsaved work included. Now it
  is written to `errors.log` beside the settings, the status bar says so, and
  everything else carries on. A crash that cannot be survived, in Windows' or
  Qt's own code, leaves a trace in `crash.log`.

### Fixed
- **Closing Sitekeeper during a transfer could crash it**, and so could
  letting it close for an update. While Qt took its objects apart, a transfer
  thread that was just finishing could change the list being read: an access
  violation in `sip`, now and then. The transfers are now given two seconds to
  finish, and that last step is skipped. Closing is also quicker.
- **A server that was known could be reported as never connected to.** After
  every login the list of known servers was emptied and written again, and one
  of several connections logging in together could read it at that moment. That
  connection failed, and its session stayed open on the server. The list is
  now written only when a server is added to it, and in one step.
- **Measuring local folders stops when nobody needs it.** Every reload of the
  local side started another walk through everything in it, a whole home folder
  at times, and none of them ended with the tab. They slowed down the window
  and the transfers.
- **The window no longer freezes while a long queue runs.** Every change to a
  file counted its whole batch again. With 2,500 small files on a fast server
  the window did not answer for five to ten seconds at a time, and the drawing
  held the transfers back as well. The upload took 19 seconds and now takes
  2.5; the download took 37 and now takes 4.6.
- **An unexpected error in one file no longer leaves the queue running for
  ever.** That file fails and says why, and the rest go on.
- **A server that goes away for a moment no longer fails the whole queue.** A
  lost connection is asked for again with the same pauses as a failed file,
  where one refusal used to give up on everything still waiting. A login that
  was turned down is not repeated.
- **A tab that lost its connection could stay "Not connected."** When the
  first new login failed too, as it does while a server restarts, everything
  after it was refused until the tab was closed and opened again. The next
  click now tries again. And a connection cut while an upload was creating its
  folders no longer fails every file with *No such file*.
- **Closing a tab closes its connections.** A tab closed in the middle of a
  transfer could leave its session logged in on the server until Sitekeeper
  itself was closed, one for nearly every tab.
- **An upload the server refused partway could replace the live file with half
  of the new one, and be reported as done.** Over SFTP, a full disk or an
  account over its quota answers the write with an error, and Paramiko discards
  that answer when writes are sent ahead of their replies. Reproduced against
  OpenSSH with a 2 MB file and 1 MB of space: the queue said *done*, and the
  good file on the server had been swapped for the first 1,044,480 bytes. Every
  write is now answered for before the rename. The transfer fails and says how
  much was stored and why that may be, the live file is untouched, and the
  half-written scratch copy is removed. Undo and the deploy marker, which write
  the same way, are covered too. An upload picked up again after a lost
  connection carries on from the last byte the server confirmed, not from the
  size of what is there, which can have a hole in it.
- **A connection lost while the old version was being fetched cost the
  backup.** The retry replaced the file with nothing kept. It now fetches the
  old version again first, and replaces nothing until it has it. *Retry* on a
  failed upload keeps whatever is on the server by then, too.
- **A file saved during a long upload waited for it to finish** when that was
  the only transfer running. It now gets a connection of its own.
- **Empty files could not be uploaded over FTP.** Nothing was sent, and the
  rename that followed failed with *550 No such file*.
- **A server can no longer choose where a download lands.** A file name is
  whatever the server says it is, and on Windows one such as `..\..\x.bat` or
  `C:x` names a place outside the folder being downloaded to. Names like that
  are left out and listed with the reason, as are ones this computer cannot
  store (`what?.txt`, `nul`), a second file whose name differs only in
  capitals, which used to overwrite the first, and Windows' own short names:
  `IMPORT~1.PHP` used to replace `important-config.php`. The copies kept for
  *Undo* are held to the same rule.

### Changed
- **SFTP transfers wait far less.** Requests are now sent without waiting for
  the answer to the one before, for small files as well as large. Measured
  against OpenSSH with a 40 ms round trip and the default six connections:

  | | 1.17.1 | 1.18.0 |
  |---|---|---|
  | Upload 150 new files of 24 KB | 6.8 s | 3.5 s |
  | The same over existing files, keeping backups | 12.9 s | 5.6 s |
  | Download those 150 files | 6.8 s | 2.5 s |
  | Save one open file | 0.90 s | 0.12 s |
  | Work out what is in a folder of 67 folders | 10.9 s | 0.6 s |
  | 300 small files and one of 40 MB | 14.9 s | 7.0 s |

- **The last connection stays open for a minute** after the queue empties, so
  the next save does not log in again. The others close at once, as before.
  After a few seconds without work it is asked whether it is still there, so a
  changed network costs a new login rather than a long wait.
- **Files of 8 MB and over go first** in a batch, so that one is not left
  running alone at the end. *Transfer next* and dragging rows still decide.
- **Long queues cost nothing to work through.** Finding the next file meant
  looking at all of them: 6.8 seconds for 10,000 files, now 0.2. Reading a
  local folder before an upload is about five times faster on a network drive.
- **Downloaded files keep the server's date**, as uploads already did. The
  setting is now *Keep the modified date of files, uploading and downloading*,
  and over SFTP it no longer costs a round trip.
- **Ignored folders are not walked into** when planning a download.

## [1.17.1] - 2026-12-12

### Added
- **Macs update themselves.** The Mac app now checks for new versions the way
  the Windows one does: an *Update to x.y.z* button in the status bar, what is
  new, and *Update now* - which downloads the new Sitekeeper.app, checks it
  against the same signed release information, closes Sitekeeper, puts the new
  version in place of the old one and opens it again. No Gatekeeper prompt: the
  download is checked by its signed checksum, the app's own signature has to
  verify, and it must be Sitekeeper at exactly the promised version before
  anything is replaced. Sitekeeper has to sit in a folder this account can
  write to - Applications, normally; one opened straight from the disk image or
  the download gets the update shown in Finder instead. 1.17.1 itself is the
  last version to fetch by hand from the GitHub release page.
- **`run_query_via_web`: SQL on hosts that only give you files.** For an SFTP/FTP
  account with no shell, where neither `run_query` nor its `via=` can reach a
  database that listens on localhost. The tool puts a one-shot PHP file with a
  random name into a folder the agent chooses (`web_dir`), so a root `.htaccess`
  that refuses unknown scripts can be stepped around, and calls it once at
  `web_url`. The token and the SQL travel in the POST body, never the URL, and
  the SQL is base64-encoded so a hosting firewall does not take it for an attack.
  The file deletes itself as it answers and refuses anything after ten minutes;
  the tool deletes it again and checks that it is gone. The database login is
  read on the server from the site's own config (`.env`, `wp-config.php`,
  `.neon`, `.ini`, `DATABASE_URL`), so the password never travels, or comes from
  a stored MySQL/phpMyAdmin profile over HTTPS only. Output is mysql-client
  style, as `run_query` gives. A 403, a 404, a page of the site or PHP source
  coming back each get named, with the advice to try another folder. Needs
  *Upload files and create folders*; statements that change data also need
  *Run SQL that changes data*.

## [1.17.0] - 2026-12-08

### Added
- **Share one connection.** Right-click a connection ▸ *Export…* opens a list
  of every connection with just that one ticked (*File ▸ Export
  connections…* ticks all of them, a group heading ticks its group). Jump
  hosts a ticked connection goes through come along and are named.
  *Include passwords* is off by default: the file is then plain text with no
  password, key file path, local folder or password inside a phpMyAdmin
  address in it - the one to give a colleague. Ticked, the file is encrypted
  with a passphrase, asked for twice, exactly as before. Importing asks for a
  passphrase only when the file has one. Sitekeeper 1.16.5 and older cannot
  read the password-free file; encrypted files work everywhere.
- **Copy connection link.** On a connection's right-click menu: copies
  `sftp://user@host/path` without the password, which *File ▸ Add from a
  connection string…* turns back into a connection.
- **Letting go of a selection.** Esc in a listing unselects, and each pane
  shows *Clear* beside what is picked - a long listing has no empty row left
  to click into.

### Changed
- **The transfer queue opens by itself** for every transfer you start (it
  used to wait for two files or more), and folds away a few seconds after one
  that went through cleanly - unless you opened or closed it yourself.
  Uploads from saves in a synced folder only open it when one fails.
- **Watch is folded into synced folders.** The *Watch* switch, its *Changes*
  list and the *Upload files as soon as you save them* setting are gone:
  *Sync ▾ ▸ Keep in sync ▸ On save* does the same job and is remembered.
  *Mirror* moved from the bar to *Settings ▸ Behaviour*, and *Undo replace*
  is the first entry of the *History* menu when there is something to put
  back (Ctrl+Z still works).
- **A shorter Sync menu.** It lists only what applies: *Sync "folder" now*,
  *Compare*, and *Keep in sync* - Off, On save, On git commit (inside a
  repository), Include subfolders and Forget this folder. Git entries appear
  when there is a commit or a repository to act on, and the synced folders,
  *Sync all*, *Manage synced folders…* and *Sync activity…* share one
  submenu.
- **Right-click menus leave out what cannot apply** instead of greying it
  out. On the server side, Permissions, Link target, Digest, Archive, Unpack,
  Search, Disk usage, the shell and opening the folder in your editor over
  SSH sit under *On the server*.
- **A calmer main window.** Each file pane is one card - its name, back /
  forward / up, the path, the filter and refresh share a single row, and a
  footer says what is here and what is picked - instead of three strips of
  chrome. The pane you are working in has a blue edge and blue selected rows.
  Bar buttons are quiet, with line icons; the only filled button is the
  transfer on offer, which names where things will land (*Upload 2 to hr*).
  *Delete* moved into *More* (Del still works), and the status line shares the
  footer row - click it for the whole message when it is cut short. The
  connection state is a coloured dot rather than a pill.
- **Quieter listings.** 30 px rows; sizes and dates aligned right; dates read
  *Today 09:12*, *Yesterday 23:39*, *3 Dec 21:11* (the full timestamp is on
  hover); a folder shows a size only once it has been measured, instead of the
  4.0 KB every server reports for a directory. The comparison column appears
  with a comparison's verdicts, and permissions are hidden until you turn them
  on with a right-click on the column headings (remembered).
- **The connection list.** The protocol is a small badge at the right of each
  row instead of a suffix on the name, and a green dot marks connections with
  a tab open. Double-click or Enter connects; Edit, Delete, Test and the rest
  are on the right-click menu, which leaves *New connection*, Settings and
  Lock below the list.
- Small grey text is brighter (it fell short of 4.5:1 contrast), and the blue
  of the main action is a shade deeper so its white label reads at 4.6:1.

### Fixed
- **Importing your own export no longer duplicates connections' ids.**
  Imported connections get ids of their own (jump links inside the file are
  kept), so deleting the copy no longer deletes the original too.
- A password typed into a phpMyAdmin address (`https://user:secret@host/`)
  is no longer passed on by connection strings or the URL-list export when
  passwords are left out.

## [1.16.5] - 2026-12-07

### Changed
- **A commit deploy trusts a server that has no record.** When a folder's
  server has no `.sitekeeper-deployed` marker, the commit goes up on the
  understanding that the server holds everything up to the HEAD your copy was
  at before it: only that commit's files are sent, nothing is listed or
  compared, and the commit is recorded - so every deploy after it follows the
  marker. This replaces the whole-folder comparison of 1.16.2 and 1.16.3,
  which read every file on the server (on a server with no shell, a download
  of the whole site). The catch is that commits the server never got, from
  before this one, are not sent until a file in them changes again. To bring a
  server in line first, press *Deploy* in *Sync ▾ ▸ Deploy status…*: with no
  previous HEAD to trust, it lists the server's files (their sizes; nothing is
  downloaded), finds the commit whose files they are, sends what came after it
  and any file whose copy on the server is not the local one, and records it.
  When two commits look alike from the server's side the older is taken, so a
  file is sent again rather than skipped. If the sizes match no recent commit,
  or only the oldest one looked at, nothing is sent and Sitekeeper offers
  *Compare everything* (reads every file) or, where it knows the previous HEAD,
  *Assume it is at* it. The marker notes how its commit was found.

## [1.16.3] - 2026-12-07

### Changed
- **Mac builds are for Apple Silicon only.** Each release now carries one Mac
  disk image, `Sitekeeper-<version>-macOS-AppleSilicon.dmg`; the Intel one is
  gone. A Mac with an Intel processor can keep using 1.16.2, the last build
  made for it, but will not get this or later versions.

### Fixed
- **A first deploy no longer stops on folders the server made.** On a server
  read folder by folder (SFTP and FTP without a shell), comparing a folder
  with its server listed every folder on the server before applying the
  folder's ignore rules, so one the account may not read - a site's own
  `uploads/tablet`, made mode 0700 for `www-data` - ended the whole comparison
  with "[Errno 13] permission denied", even with `uploads/` in `.gitignore`. A
  deploy that has to compare, which is every first one (the server has no
  record of its commit), could then never finish: it recorded no commit, and
  Deploy status went on saying "No record of what this folder is at on the
  server", on Windows and Mac alike. Folders the rules leave out are no longer
  opened, a *files only* folder no longer opens a subfolder it never reads, and
  a folder that really cannot be listed is now named in the error. After
  updating, open *Sync ▾ ▸ Deploy status…* and press *Deploy* on a folder that
  says it has no record: it is compared once and its commit recorded, so later
  commits send only what changed.

### Notes
- The macOS workflow no longer runs any action on the deprecated Node 20
  runtime: `upload-artifact` is v7 and `download-artifact` v8 (both Node 24,
  as `checkout` v5 and `setup-python` v6 already were). It builds on one
  runner, `macos-15`, with no matrix.

## [1.16.2] - 2026-12-05

### Added
- **Deploy status.** *Sync ▾ ▸ Deploy status…* lists every folder set to
  deploy on commit, what commit its server is at, and which commits it has
  not got yet, with a **Deploy** button next to each that sends them the
  way a commit would (same lock, same rollback guard). The Sync button
  shows how many folders have something to deploy. A deploy lock left by a
  deploy that did not finish, or taken from this computer, can be broken
  there with **Break the lock and deploy** - always after asking, and only
  the lock that was shown.

### Changed
- **A first deploy compares the whole folder.** When the server has no
  record of what it is at, a commit deploy no longer sends only that
  commit's files: it compares the whole folder with the server, under the
  deploy lock, and records the commit once everything has arrived. Files
  only the server has (uploads, caches) can be kept, and the commit is
  recorded all the same, so the next commit does not compare and ask
  again. Uncommitted changes in the folder are uploaded but not recorded,
  and the log says why; files the folder's own ignore rules leave out do
  not count, and files git ignores but the folder does not are listed,
  because the comparison sends them.

### Fixed
- **A long deploy keeps its lock.** A deploy that took over ten minutes -
  a big upload, a slow server - looked abandoned, and a colleague was
  offered to break its lock while it was still running. A deploy now
  renews its lock for as long as it is getting somewhere. One whose lock
  is broken anyway still finishes its uploads, but no longer records the
  commit, removes files, or releases the lock now held by someone else.
- **Retrying no longer breaks someone else's lock.** After **Break the
  lock and deploy**, a deploy re-run once a dropped connection came back
  broke whatever lock was on the server by then - possibly a colleague's,
  mid-deploy.

## [1.16.1] - 2026-12-05

### Fixed
- **Uploads no longer close Sitekeeper.** Since 1.15.0, Sitekeeper closed
  the moment a commit deploy, an on-save sync, *Sync now*, a replace from
  Compare or an upload Claude made through the app had a file to send.
  Uploading selected files from the panes was not affected.

  The commits that went down with it never reached the server, and the next
  commit deploy does not always send them: where the server has no record
  of the commit that is live - and almost no deploy since 1.15.0 got far
  enough to write one - it sends only the new commit's files. After
  updating, commit or stash what you are working on, then run *Sync now*
  once on each folder that deploys on commit: it compares the whole folder
  with the server and sends whatever is missing.

  A deploy that crashed also left its lock on the server, so the next one
  stops and says the lock names you and this computer. Choose **Break the
  lock and deploy**.

### Added
- **A Mac build.** Sitekeeper for macOS, for Apple Silicon and for Intel,
  as disk images on the GitHub release page, starting with 1.16.0. It is
  built and tested on GitHub's own Macs whenever a version is tagged, so
  nobody has to build it on a Mac by hand. The app is not signed with an
  Apple certificate, so macOS stops it the first time; the release notes
  say how to let it through. On a Mac the vault always has a master
  password, there is no SQL Server console or WinSCP import, and the app
  does not update itself: the update check, *Tools ▸ Check for updates…*
  and the Updates settings are not there at all, since the update
  manifest names a Windows installer.

## [1.16.0] - 2026-12-03

### Added
- **Sitekeeper updates itself.** It looks for a new version a few seconds
  after it opens and then about once a day, and when there is one, an
  **Update to x.y.z** button appears at the right of the status bar. It
  shows what is new and offers **Update now**, **Skip this version** or
  **Later**. Update now downloads the installer, checks it, closes
  Sitekeeper, installs and opens it again - Windows asks for permission
  first, and saying no there leaves everything as it was. It waits while a
  transfer or a commit deploy is running rather than cutting it off.
  **Tools ▸ Check for updates…** asks straight away, and *Settings ▸
  General ▸ Updates* turns the automatic check off.

  The release information is signed with Sitekeeper's own release key, and
  the app trusts nothing else: an update whose signature does not verify,
  whose installer is anywhere but the Sitekeeper site over https, or whose
  version is not newer than the one running is ignored, and an installer
  whose size or SHA-256 does not match is deleted, not run. A copy that is
  not the installed one - run from source or from a build folder - is told
  about the update and offered the installer to run itself.

  This is the first version that can update itself, so it has to be
  installed by hand once; every release after it arrives on its own.

### Changed
- **The installer can run silently and start the app afterwards**, which is
  how updates use it. It also renames a running `sitekeeper-mcp.exe` out of
  the way instead of failing on it - Claude Code keeps the MCP server open.

## [1.15.0] - 2026-12-02

### Added
- **Two people can deploy one folder on commit without undoing each other.**
  Commit sync used to send "what changed between my last HEAD and my new
  one", read from the working tree, with no idea what was on the server. With
  two people that went wrong in two ways. Pulling a commit a colleague had
  already deployed sent it all again. Worse: committing on top of code you had
  not pulled sent your older copy of their files back over theirs, so the live
  site matched neither commit and nobody was told.

  Each commit deploy now leaves `.sitekeeper-deployed` in the synced folder on
  the server: the commit that is live, its branch, who deployed it and when.
  It is written only once every file has arrived and every removal has gone
  through. The next deploy reads it first:
  - **Same commit:** nothing is sent - "already live, deployed by A at 14:05".
  - **An older commit yours includes:** everything since *that* commit goes
    up. Commits made while Sitekeeper was closed are caught up this way too.
  - **A commit yours does not include** (you are behind, on another branch,
    or have not pulled): **not deployed**. The strip says why and offers
    **Deploy anyway…**, which asks once more before replacing what is live.

  A deploy also holds `.sitekeeper-lock` on the folder while it runs, so two
  commits in the same minute cannot both pass that check. The second one is
  told who is deploying and can try again; a lock older than ten minutes,
  most likely left by a crash, can be broken. A lock this tab left behind
  itself, after losing the connection mid-deploy, is taken back without
  asking; one naming you from another tab or an earlier run is offered.

  When the server cannot be checked - the marker is there but will not read,
  or the connection drops at that moment - nothing is deployed, and the strip
  offers **Try again** or **Deploy without checking**. A server that refuses
  to create the lock at all (some FTP servers reject names starting with a
  dot) deploys as before, without a marker, and the activity log says so.

  This covers armed folders, the "push this commit" offer, and commits made
  while the connection was down, which used to be caught up by uploading the
  whole working folder and now go through the same check.

### Changed
- **A failed upload no longer half-finishes a commit deploy.** Removals now
  wait until every upload has arrived, and if any file failed, nothing is
  removed and the server is not marked as being at that commit - the next
  commit sends it all again.
- **The deploy marker and lock are never synced.** They are left out of every
  upload, download, comparison and removal, whatever the ignore rules say,
  so a full sync with "delete on the server" cannot remove them and a
  download cannot bring a stale marker home.
- **Publishing files from git history** leaves the marker alone: it sends the
  files you pick, not a whole commit.

## [1.14.0] - 2026-11-25

### Added
- **SSH connections - a terminal, and nothing else.** Until now a shell was
  something a file-transfer connection offered on the side: to get a prompt on
  a server you saved it as SFTP and opened its terminal, which meant a file
  manager you did not want and, on a server with no SFTP subsystem, no
  connection at all. **SSH (terminal)** is now a type of its own in the
  Add/Edit dialog. Connect - or double-click - opens the shell straight away.

  It takes everything SFTP does for logging in: a private key, the keys in your
  SSH agent, a jump host, a ProxyCommand, the host-key check. It has one
  optional folder, where the shell starts. And it does not need SFTP: a
  server that gives the account a shell but runs no file transfer - a router,
  a switch, a locked-down box - opens like any other.

  SSH connections get their own heading in the connection list and a terminal
  icon, can be the jump host for another connection, open in PuTTY or your own
  terminal from the right-click menu, and have a **Test connection** that logs
  in and proves a command runs. `run_command` over MCP accepts them, and a
  hosting provider can hand one over with `"kind": "ssh"`.

### Changed
- **`ssh://` connection strings become SSH connections**, not SFTP ones. An
  `ssh://` address names a login; `scp://` and `sftp://` still open the file
  manager.
- **A terminal borrowed by an FTP or FTPS connection no longer needs SFTP** on
  the server, only a shell - which is all it ever used.

## [1.13.0] - 2026-09-16

### Added
- **Test connection, on every kind of connection.** Saving a connection used to
  be an act of faith: you typed six fields out of a hosting email, pressed OK,
  and found out whether any of them were right the next time you needed the
  server - at which point the host, the port, the password, the protocol and
  the folder were all suspect at once. The Add/Edit dialog now has a **Test
  connection** button that dials what is typed, before anything is saved, and
  the connection list has the same thing on its right-click menu for a
  connection already in the vault.

  What it proves depends on the kind, and it says which parts it proved:
  phpMyAdmin is fetched and logged in to (the real login form, token and all,
  or HTTP Basic if the server asks for it); MySQL and SQL Server are logged in
  to and asked their version; FTP, FTPS and SFTP are logged in to, the start
  folder is opened, and the answer says what that account is allowed to do.

  There are three outcomes rather than two, because the middle one is the
  useful one: it worked, it worked **but** something typed alongside the
  credentials is wrong - a start folder that does not exist, a page that is
  not phpMyAdmin - or it did not work, with the reason the server itself gave.
  An SSH server nobody has confirmed asks for its fingerprint here the same way
  it does when connecting, and carries on once you vouch for it. The test runs
  on a thread of its own, so a server that will never answer does not freeze
  the dialog, and nothing on the server is touched.

- **`test_connection` over MCP**, with the same answers. Read only, no grant
  beyond the connection being in scope: it connects, reports and disconnects,
  and an SSH host this machine has not confirmed is reported rather than
  trusted. Worth reaching for before concluding anything else is broken - it
  separates a wrong password from a server that is down from a start folder
  that does not exist.
- **Microsoft SQL Server connections, beside the MySQL ones.** A new connection
  type - *Microsoft SQL Server (SQL console)* - opens the same console tab
  against the server SSMS opens, on port 1433 or a named instance. It speaks
  T-SQL properly rather than MySQL with the labels changed: `GO` on its own
  line ends a batch (and `GO 5` runs it five times), `[brackets]` quote an
  identifier, `#temp` is a temporary table rather than the start of a comment,
  and a batch that returns several result sets prints all of them instead of
  the first.

  It connects through the Microsoft ODBC driver, which is what makes the
  awkward half of SSMS's login dialog work here too: **Windows
  Authentication** (no password stored anywhere - the server trusts the
  account you are signed in as), **named instances** such as
  `MACHINE\SQLEXPRESS` reached through the SQL Browser, and the encryption
  settings that driver 18 made mandatory. Trusting a self-signed certificate
  is on by default, because an in-house SQL Server almost always has one and
  driver 18 refuses to connect to it otherwise.

  Everything the MySQL console already had comes with it: the vault, groups
  and PRODUCTION marking, startup SQL, the transcript, and the connection
  string import/export (`mssql://user@host:1433/database`).

- **`open_console`, so Claude can ask for the tab rather than hope for one.**
  A query Claude ran already went through Sitekeeper's own console when one
  happened to be open on that connection, and opened an invisible connection
  of its own when none was - which meant whether you could see its work
  depended on what you had clicked earlier. It can now open the console
  itself, wait for it to connect, and then run everything in front of you.
  Changes nothing on the server, so it needs no new grant.

- **`run_query` reaches SQL Server too**, directly or - with `via` - through
  the server's own `sqlcmd`, the way it already did with `mysql` for a
  database that only listens on localhost. The password travels in
  `SQLCMDPASSWORD` rather than on the command line, where every other process
  on that machine could read it.

- **Tab completes in the SQL console**: the dialect's keywords plus the tables
  and schemas read from the catalogue when the connection opened. One match
  fills it in, several fill in as far as they agree, and past that it lists
  them the way a shell does.

### Fixed
- **Tab completion in the terminal, which had never once run.** The terminal
  has completed remote paths and command names since it was written, and
  pressing Tab moved the focus to the Send button instead: Qt answers Tab in
  `QWidget::event` and only calls `keyPressEvent` for the keys it did not
  claim, so the handler was unreachable. Both consoles now take the key before
  the focus chain sees it.
- **Pressing Test and closing the window before it answered killed the app.**
  Found by the test suite for the button itself, on the second most likely
  thing anyone will do with it. The thread woke up, reached for a worker that
  the teardown had already cleared, and an unhandled exception in a Qt slot
  ends the process.
- **Closing a console or terminal tab while it was still connecting could take
  the whole application down.** A driver dialling a host that never answers
  cannot be interrupted, the three-second wait ran out, and Qt's response to a
  QThread destroyed while running is to abort the process. A thread that will
  not stop in time is now retired instead of destroyed, and unwinds on its own
  (`ui/threadwatch.py`).

### Changed
- One module decides how a stored profile is dialled (`transfer/backends.py`).
  The app, the MCP server and the new connection test had three copies of that
  wiring between them, and the MCP copy had already drifted: it ignored a
  profile's SSH-agent, default-keys and proxy-command settings.

## [1.12.0] - 2026-09-15

### Added
- **Connections handed over by your hosting provider, in one click.** A customer
  who buys hosting gets six facts - host, port, username, password, protocol,
  directory - and retypes all six into a transfer client, usually wrongly. That
  is the first support ticket of most accounts' lives. Providers can now put an
  *Open in Sitekeeper* button in their control panel instead: clicking it opens
  Sitekeeper, which asks whether that host may add connections, shows exactly
  what is being offered, and saves it to the vault. Nothing is typed and nothing
  is pasted.

  The link itself carries no credential. It is a **claim ticket** -
  `sitekeeper://provision/v1?src=panel.example.com&t=<ticket>` - and the
  credentials come back over HTTPS from a fixed path on that host, once, in
  answer to the ticket. That indirection is the whole design: a URL handed to a
  shell handler lands in browser history, in the address bar, in the panel's
  access log, in the referrer header, in the clipboard the moment anyone copies
  the link, and on Windows in a process command line other processes can read.
  A ticket in all those places is worthless ten minutes later.

  The same ticket also travels as a **`.skc` file**, which the installer
  associates, for browsers that have got stricter about custom schemes and for
  panels that would rather mail it. Both land on the same code.

  What the app refuses is as much of the feature as what it accepts. Only HTTPS
  with a chain the system trusts; only a hostname, never an IP literal and never
  a name that resolves onto loopback or a private range, so a link cannot aim
  the app at your own network; at most two redirects and never off the host you
  were shown; a fixed endpoint path rather than a URL the link supplies, because
  a caller-chosen URL in a link anyone can send is exactly the hole this design
  closes. The payload goes through an allowlist: `proxy_command` (a local shell
  command on connect), `local_dir`, `startup_script`, `private_key_path`,
  `jump_profile_id`, `id` and `order` are dropped whatever a provider sends, and
  the review screen says which were dropped so you can tell them.

  Providers may ship an SSH key instead of a password; it is written into
  `%APPDATA%\Sitekeeper\keys` only after you accept, never before.

  There is no "always allow this provider" and there will not be one. The
  confirmation dialog is the entire security boundary on this machine.
  *File ▸ Add from a hosting provider link…*, or right-click the connection
  list, redeems a link by hand when the browser did not. The contract providers
  implement is in [HOSTING_PROVIDERS.md](HOSTING_PROVIDERS.md).

- **A second launch on a handover link joins the running app.** Opening one of
  these links while Sitekeeper is already up hands it to that window rather than
  starting a second copy with its own vault prompt - which was the wrong answer
  to "add this to the list I am already looking at". Only handover links are
  forwarded; launching the app twice on purpose still gives you two windows.

## [1.11.0] - 2026-09-02

### Added
- **A terminal on every connection, and one Claude can use.** The embedded SSH
  shell existed, but you could only reach it from inside a file-manager tab,
  through the *Server tools* menu - which hides itself on FTP, because FTP has
  no shell. So on half the saved connections there was no terminal anywhere in
  the app, and on the other half it was three clicks deep behind a menu named
  after something else.

  Both halves of that were wrong. A shell is a property of the server, not of
  the protocol you happen to be moving files with: a host reached over FTP is
  nearly always administered over SSH with the same account, which is how the
  files got there in the first place.

  - **From the connection list.** Right-click any file-transfer connection ▸
    *Open a terminal*, or `Ctrl+Shift+T`, and the shell opens without a file
    manager first. *Open in PuTTY / your terminal* is beside it, for the
    terminal program set in Settings.
  - **From a transfer tab.** A **Terminal** button that never hides, holding
    the embedded shell (`Ctrl+T`) and the external one. Both entries left
    *Server tools*, which is now what its name says: archives, search, disk
    usage, logs.
  - **On FTP and FTPS.** Those log in over SSH to the same host, as the same
    user, with the same password, on port 22. It asks once per connection
    before doing it - that password was saved for a different service, and
    sending it somewhere new is a decision rather than a detail - and
    remembers the port, which is also editable afterwards as *SSH port for the
    terminal* in the connection's own dialog. An unknown host key still stops
    and asks, exactly as it does for SFTP.
- **`run_command`: Claude can run commands on your servers.** A new MCP tool
  that runs one shell command and returns its output and exit status, gated by
  a new tick - **Run commands on the server** in *Tools ▸ Connect Claude* - and
  off until it is granted. It is deliberately its own permission rather than
  part of "upload" or "delete": one command can do everything those describe
  and a great deal they do not.

  It works on FTP and FTPS connections too, over SSH to the same host, the same
  way the app's own terminal does. Production connections stay behind their own
  per-connection grant, so a live site is not armed by switching the shell on
  for everything else.

  Like every other thing Claude does since 1.10.1, the command is handed to the
  running app when there is one: it runs on the connection that tab already
  has open - nothing logs in a second time, nothing re-answers a host key - and
  joins the command history you recall with `↑`. With the app closed, or on an
  FTP tab that has no shell to lend, the MCP server opens SSH itself and says
  which of the two it did.

- **`upload_files`: a batch of files in one call.** Claude had two ways to push
  files and both were wrong for the commonest job. `upload_file` sends one, so
  eleven edited files meant eleven calls, eleven queues and eleven waits;
  `upload_folder` sends everything in a directory, which is not what "these
  eleven files" means and drags a lot of other people's work along with it.

  The new tool takes the list an agent actually has - plain paths, or
  `{local, remote}` objects where a destination differs - and sends it as one
  queue: parents created in a single call, one transfer queue in the app
  instead of one per file, one summary at the end. Give it `base_dir` (the
  repository root, usually) and each file keeps its path relative to that
  under `remote_dir`, so a scattered subtree lands correctly without naming
  every destination.

  It is deliberate that no ignore rules apply here: naming a file *is* the
  decision, the same way it is when you select one in the app and press
  Upload. It is also deliberate that a path which is not a file uploads
  nothing at all and says which one - a list is an explicit request, and
  sending ten of eleven files leaves nobody able to say what is deployed. It
  needs the same **Upload files and create folders** tick as the other two,
  and carries up to 500 files per call.

- **Eleven more MCP tools, from one session's worth of dead ends.** An agent
  spent a session debugging a permissions bug through this server and wrote
  down everything it could not do. Most of it was not missing capability - the
  app has done all of this for years - it was capability that had never been
  exposed. So:

  - **Permissions are visible and changeable.** `list_remote_dir` now reports
    mode, `owner:group` and symlink targets rather than name/size/time, with
    ownership as names (one `ls -lA` on connections that have a shell, since
    SFTP itself gives numbers). `stat_remote` answers for named paths.
    `chmod_remote` and `chown_remote` change them. Octal modes only -
    symbolic ones like `g+w` are refused, so what is being set is never
    ambiguous.
  - **`check_remote_access` answers "why can PHP not write here".** That
    question used to be structurally unanswerable through this server: a
    listing gave three columns, none of them ownership, so the only way to
    find out was to deploy something and see what happened. It now reads the
    mode, owner and group of the path *and of every parent directory*, looks
    up the asked-about account's group memberships, works out which
    permission triad actually applies, and says so - including the case
    nobody checks, where a 0777 directory inside a 0700 one is reachable by
    nobody at all.
  - **`move_remote` and `copy_remote` keep the bytes on the server.**
    Consolidating thirteen attachments two directories across used to mean
    downloading 22 MB and uploading it again to achieve something the server
    could do locally in a second. `cp -a`/`mv` where there is a shell; on
    plain FTP a single file goes by way of this machine and the answer says
    so rather than pretending.
  - **`search_remote`** is `grep -rn` on the server, ripgrep where it is
    installed - the companion to `read_remote_file`, and the alternative to
    grepping a local copy and then having to prove the copy matches what is
    running.
  - **`read_remote_file` can read the end of a file.** `tail_lines` reads
    backwards from the end, so the last 200 lines of a 200 MB error log cost
    what a small file costs; `offset` takes a window from a byte position.
    Logs are a primary use of this server and reading them meant downloading
    them whole. The default size limit is now 1 MB rather than 256 KB, which
    was low enough to refuse a file the caller had written a moment earlier.
  - **`symlink_remote`** creates and repoints links. Sometimes the elegant
    fix is one link - `/var/www/uploads -> /var/www/private_data/uploads`
    repairs every broken path at once, with no code changed - and without it
    the alternative was patching seventeen files. It refuses to replace a
    real file or directory, and needs `replace=true` to move an existing
    link.
  - **`diff_remote`** compares a local path with a remote one by content
    digest, file or whole tree. This is the check worth making before
    overwriting production, and it used to take a download and a local diff -
    enough work that it gets skipped, which is how a deploy overwrites
    somebody's hotfix.
  - **The undo journal is visible.** Every write through Sitekeeper says it
    can be undone, and nothing could see or use those restore points from
    here - a safety net only the person at the keyboard could reach.
    `list_undo_history` lists them, `undo_remote_change` puts one back.
  - **`list_remote_dir` can recurse.** `depth` walks subdirectories in one
    call; mapping a host used to be one call per directory.

- **The batch uploads say what they will do before they do it.** `dry_run`
  reports which files are new, which would be overwritten and which are
  already byte-for-byte identical, and uploads nothing; `skip_identical`
  sends only what differs, leaving identical files and their timestamps
  alone. Both tools now report every file individually, so one failure in
  seventeen does not leave the caller guessing which sixteen went. Available
  on `upload_folder` as well as `upload_files`.

- **`run_query` can go through the server's own mysql client.** Pass
  `via=<an SFTP or FTP profile on that server>` and the statement runs there
  rather than over a database connection from here. Two things follow from
  that. A **phpMyAdmin profile becomes usable**: its username and password
  *are* MySQL's, and until now they sat in the vault next to a tool that
  refused to touch them - so somebody with two phpMyAdmin profiles for the
  exact database they needed still could not check which rows referenced
  which files. And a database that **only listens on localhost** - which is
  every shared host - becomes reachable at all.

  It needs "Run commands on the server" as well as the SQL grants, because
  running a command on that server is exactly what it does. The invocation
  carries the password in its environment rather than on the command line,
  and is never echoed back: a transcript quoting it would put a live
  credential into the conversation.

- **A warning when a connection's label lies about where it goes.** With
  twenty-one saved connections and write and delete granted, a label reading
  `emproduction__ftp@sftp.example.com` that actually logs in as
  `kioseku__1` is a foot-gun. `list_profiles` now compares the host and
  account a label *claims* against the ones it uses, and flags the
  difference. Quiet unless the label really does name a target, so "Live
  site" and "Client A - staging" never warn.

### Changed
- A file-transfer-only session used to end its status line with "this protocol
  has no shell, so the server-side tools are not available", which read as a
  statement about the server. It now names what is actually missing - archives,
  search, disk usage - and points at the Terminal button for the rest.

### Fixed
- **Every write tool now states its destructive semantics in its own
  description.** `upload_folder` did not say whether it mirrored, so an agent
  that could not rule out "deletes what is not local" declined to use it on
  production and made seventeen single-file calls instead. It says "MERGES;
  NEVER DELETES" now, `delete_remote` says a directory goes recursively, and
  the read-only tools say they are read-only. A tool description is the whole
  of the interface a model sees; leaving the dangerous reading possible costs
  more than a long sentence does.
- **A listing line beginning with "l" is no longer read as a symlink.** The
  parser that reads `ls -l` and FTP `LIST` output checked only the first
  character of the permission column, so `ls: cannot access '/x/y': No such
  file or directory` - nine fields, starting with an l - parsed as a symlink
  named "directory" owned by "access". The whole column is validated now,
  position by position.
- **The shell window could not ask about an unknown host key.** Only the file
  panes knew how to put that question, so a shell opened on a server nothing
  had confirmed reported "its identity has not been confirmed" and stopped,
  with no way forward. It now shows the fingerprint and asks, exactly as a
  connecting tab does. This was survivable while a shell could only be opened
  from a tab that had already answered; it is not, now that the terminal can
  be the first thing here ever to speak SSH to a host - which is every FTP
  connection that borrows it.
- **Opening PuTTY on an FTP connection dialled the FTP port.** The external
  terminal took the port from the profile, so `ssh` was pointed at port 21 and
  sat there until it gave up. It now asks where the *shell* is, in the app and
  in the desktop front end's sidecar alike.

## [1.10.1] - 2026-09-02

### Added
- **Everything Claude does now happens in the app.** The MCP server is a
  separate process, and it used to work on its own connection with direct
  calls - so nothing it did ever appeared in this window. Nothing uploaded
  had a queue row, a shadow backup to undo, the speed limit applied or an
  atomic write; nothing deleted could be put back, because the undo journal
  belongs to the app; no query left a trace anywhere. There was nothing to
  display, which is why nothing was displayed.

  All six operations now go to the running app over a loopback socket and are
  carried out by the tab that already holds that connection:

  - **Uploads and downloads** become ordinary transfer-queue rows -
    cancellable, reorderable, rate-limited, undoable with *Undo replace* -
    labelled **Claude** so "why is it transferring?" has an answer. A folder
    push goes as one queue rather than one per sub-directory.
  - **Deletes** run through the tab that owns the shadow-backup journal, so
    something Claude removed can be restored from *History* like anything
    else, and the pane re-lists itself afterwards. This is the one that
    mattered most: a delete done in the other process could not be undone.
  - **New folders** are made on the tab's connection and show up at once.
  - **Queries** run in the SQL console open on that connection, so the
    statement and its output land in the transcript you are already looking
    at, marked as Claude's rather than appearing unexplained.

  Every call blocks until the work is really finished, so Claude is told what
  happened - "3 of 4 uploaded, 1 failed: permission denied" - rather than that
  it submitted something. With the app closed, or with no suitable tab open,
  each operation falls back to doing the work itself exactly as before, and
  says which of the two it did.
- **Watch shows you what changed and lets you choose.** Ticking *Watch* used
  to do one of two things, and neither was what the checkbox implies: with
  auto-upload off - the default - it wrote a status line naming three files
  that the next message wiped, and with auto-upload on it sent everything the
  moment it settled, without ever asking. There is now a list under the panes
  that accumulates every save the watcher notices, with what happened to each
  file and when. Folders nest and are tri-state, so *push this directory and
  nothing else* is one click, and *Upload selected* sends only what is ticked.
  Files deleted locally are listed separately and are not sent: mirroring a
  removal onto a server belongs to a folder sync rule, which has a defined
  scope, not to a watch that follows whatever the local pane is showing.
  Auto-upload is still there in Settings for anyone who wants it.

### Changed
- **What Claude may do is set in Sitekeeper, not on a command line.** The
  permissions used to be `--allow-write` and friends in the MCP client's
  config, which was wrong in three ways at once. It was invisible - nothing in
  the app could tell you what Claude was currently allowed to do. It was
  per-project: Claude Code keeps a separate config per folder, so the same
  server was read-only in one and could delete in another, with no indication
  which one you were talking to, and a `--allow-production` added in one
  project did nothing everywhere else. And it could only be changed by
  restarting the server, which is what every refusal told you to go and do.
  *Tools ▸ Connect Claude* is now the control panel: the ticks are the
  permission, they are read on every tool call, and they take effect at once
  in every project. Production is granted one connection at a time, beside
  that connection, so deploying to one live site does not arm the rest.
  Refusals now name the box to tick instead of a flag. Existing registrations
  keep working - the old flags are accepted and ignored, with a note saying
  so - but everything starts read-only until it is granted in the app.

## [1.10.0] - 2026-09-01

### Added
- **Right-click ▸ Open in VS Code.** Two different things wear that name,
  because two different things are wanted from it. A *remote file* comes down
  as a scratch copy and opens in VS Code, and every save goes straight back to
  the server - the loop "Edit locally" has always run, except that it now opens
  the editor you actually work in rather than whatever Windows has registered
  for `.php`. A *remote folder* on SFTP is not downloaded at all: VS Code opens
  it on the server over its own SSH session, so its search, its git and its
  terminal are the server's and nothing is copied to this machine. That session
  is VS Code's own, so it asks for the key or the password itself rather than
  taking this connection's - a password handed over on a command line is
  visible to anything that can list processes, which is the same trade the
  PuTTY button makes explicit - and the status line says so rather than letting
  a prompt appear out of nowhere. On a production connection it asks first,
  because from that point the editor writes straight to the live box with
  nothing queued and nothing compared. FTP and FTPS get the file entry and, in
  place of the folder one, the reason: there is no FTP authority for VS Code to
  open, and a connection routed through a jump host cannot be described on a
  command line either. The local pane has the entry too, beside *Open in
  Explorer*, where it opens what is selected or the folder on show.
  Visual Studio Code, VS Code Insiders, Cursor, VSCodium and Windsurf are all
  looked for - they share one command line - and *Settings ▸ File transfer*
  picks between them when more than one is installed.

### Fixed
- **A greyed-out context-menu entry can now say why.** Qt hides action tooltips
  unless a menu is told to show them, and nothing ever told it - so the answer
  to "why can't I click this?" was written, attached to the right entry, and
  invisible. Both file-manager menus show them now, which is also how *Start
  here next time* got its explanation back.

## [1.9.1] - 2026-09-01

### Changed
- **A git sync says which commit it is.** The queue headline read
  "20:02 - 7 file(s) - git sync" for every commit of the afternoon, so the one
  question it exists to answer - *which* of them is this? - was the one it
  would not answer, and three syncs in a row were indistinguishable from each
  other. It now carries the commit's subject line, the same text every git
  client shows: "20:02 - 7 file(s) - git sync: fix the login form". A subject
  too long for the column is cut short and given whole on the tooltip.
  Publishing from history names its commit too, short sha and subject both.
- **Two commits in the same minute are two batches.** They used to fold into
  one headline, which was right when a single commit arrived as six
  submissions and wrong the moment the second commit was a different commit:
  the files of both ended up in one pile under one of their names.

## [1.9.0] - 2026-08-31

### Added
- **SSH agents work.** Sitekeeper connected with `allow_agent=False`, so anyone
  whose key lives in Pageant, in the ssh-agent built into Windows, or behind
  1Password could not connect at all - there was nothing to offer and no way to
  say so. Keys from every agent on the machine are now offered, including the
  Windows one, which listens on a named pipe that Paramiko cannot reach on its
  own and which this now speaks to directly. There is a switch per connection,
  plus an optional "also try the keys in ~/.ssh" that is off by default because
  a server with a low `MaxAuthTries` will refuse the key that would have worked
  after three that were never meant for it.
- **A server's identity is confirmed before the first connection.** SSH has no
  certificate authority; the host key is the only check there is, and
  Sitekeeper used to record whatever answered without a word - so the one
  moment the check exists for was the one moment nothing was checked. A server
  never seen before now shows its fingerprint, in both SHA-256 and MD5 form
  (control panels still print the old one), and says what to compare it
  against. Neither button is styled as the loud one and Enter presses "no". A
  *changed* key still refuses outright, and there is now a **Forget this
  server's host key** button for the case where a server was genuinely rekeyed
  - which used to mean finding the right line in `known_hosts` by hand.
- **Jump hosts and proxy commands.** A connection can be routed through another
  saved connection, so a server behind a bastion is reachable and the bastion's
  credentials are the ones already in the vault. `direct-tcpip` is what OpenSSH
  does for `-J`: the session to the real server is end to end, and the bastion
  never sees its traffic. For anything stranger there is an OpenSSH-style
  ProxyCommand with `%h`, `%p` and `%r`. One hop; chains are not followed, and
  a jump host that has since been deleted refuses the connection rather than
  quietly going direct.
- **The shell remembers what you typed.** Commands are kept per connection and
  survive closing the tab, the app and the machine. Per connection rather than
  globally: "the last thing I ran here" is a useful question, and mixing two
  servers' histories is how a command meant for staging is recalled on
  production. The quick command runner (Ctrl+P) shares the same memory, so the
  two places you can type a command no longer each forget what the other did.
- **The shell suggests as you type.** The rest of the most recent matching
  command appears in front of the cursor, greyed; Right or End takes it. It is
  drawn rather than inserted, so the text on the line is always the text you
  typed and Enter can never run something you did not.
- **Up walks what you started typing.** Type `git` and Up walks the git
  commands, not everything that happened to come before them.
- **Tab completes remote paths and command names.** Paths come from a real
  listing over the session's own SFTP channel - not a guess, and not a command
  written into your transcript that you did not type. Several matches fill in
  what they share and then list themselves, the way a shell does.
- **Ctrl+R searches backwards through the history.** Enter leaves the match on
  the line rather than running it; one more Enter runs it. Recalling a command
  and firing it at a server should not be the same keystroke.
- **A destructive command on a production server asks first.** `rm -rf`, `DROP
  DATABASE`, `chmod 777`, `git reset --hard`, `shutdown` and friends, named in
  plain English - "this would delete files and folders outright" - because a
  confirmation over a command line nobody re-reads is not a safeguard.
- **Two things are deliberately not remembered:** anything typed with a leading
  space, which is the convention every shell uses for "do this but do not write
  it down", and anything that looks like it carries a password on the command
  line. An application that keeps an encrypted vault has no business leaving
  `mysql -pSECRET` in a plain text file beside it.
- **A failed file is tried again before it is given up on.** A transfer that
  broke on a live connection used to fail outright, so a queue of four hundred
  ended in a scatter of red rows that all succeeded the moment somebody pressed
  *Retry failed*: a lock held by the request serving the page as the file went
  over it, a server momentarily at its session limit, a write that lost a race
  with a cron job. Each file now gets three attempts spaced a second, four
  seconds and ten apart. Errors that cannot come out differently - no such
  file, permission denied, disk full, read-only filesystem - still fail at
  once, so a hopeless queue costs no waiting.
- **An interrupted transfer carries on where it stopped.** A 400 MB download
  that broke at 380 used to start again from nothing. Where the protocol allows
  it - always over SFTP, and over FTP where the server advertises `REST` - the
  next attempt resumes from the mark, and the queue row says so. A partly
  downloaded file is kept on this machine so even a *Retry* pressed an hour
  later finishes in seconds; a partly uploaded one is not kept on the server,
  because a stray scratch file left on somebody's host is worse than re-sending.
- **A speed limit for the whole tab.** *Settings ▸ File transfer ▸ Limit speed
  to*. Six connections at full tilt is right for a deploy and wrong for an
  office at two in the afternoon. The ceiling is on everything the tab is
  transferring together rather than on each connection, so raising *Files at
  once* does not quietly raise it too, and it takes effect on the next chunk -
  including part-way through a file already going up.
- **The queue says how fast and how much longer.** The header now reads
  *"12 of 340 · 3 running · 48.0 MB of 1.2 GB · 41.0 MB/s · about 2 minutes
  left"*. The rate is measured across the queue rather than per file, because
  a queue is a stream of files and no single one of them can answer the
  question. Both the rate and the estimate are simply left out when there is
  nothing honest to say - a paused queue is not a slow one.

### Changed
- **Deleting a folder no longer holds up the window.** Removing a tree is one
  round trip per file plus one per directory, strictly in order, and it ran on
  the connection the file panes browse with - so the pane you were looking at
  stopped answering for as long as it took. Slow *writing* jobs now have a
  connection of their own, alongside the one the read-only tools already had:
  deletes, recursive chmod, and fetching a file to edit in place. Opening a
  40 MB log to look at the end of it no longer stops you browsing either.
- **Deleting a folder on a server with a shell is one command.** `rm -rf` does
  the whole tree in a single round trip and the server does the walking: a
  `node_modules` that measured 510 round trips now takes one. FTP, FTPS and
  SFTP-only accounts still walk it, but iteratively rather than recursively, so
  a deeply nested cache cannot exhaust Python's stack.
- **Deleting a selection re-lists the directory once, not once per file.**
  Thirty files used to cost thirty deletes *and* thirty full directory
  listings, in order. The listings were most of the wait and none of the work.
- **A tree push creates its directories in one call.** Where the account has a
  shell, a site of two hundred folders goes up as a single `mkdir -p` instead of
  two hundred round trips taken in turn before a byte of it moves. This applies
  to the app, to `upload_folder` over MCP, and to the FastAPI backend.
- **Deleting is written once instead of three times.** The file manager, the
  MCP server and the FastAPI backend had a recursive copy each; all three now
  use `transfer/removal.py` and get the shell fast path with it.

### Fixed
- **Editing a connection sent it back to the top of its group.** The dialog
  rebuilt the profile from its own fields, and the position a connection had
  been dragged to is not one of them - so every edit silently reset it. (The
  drag itself still does not persist; that is a separate bug, in the sidebar.)
- **A directory could be reported as a file over FTP.** `stat` asked `SIZE` and
  then `MDTM` and called the path a file if *either* answered, so a server
  willing to give a directory a size described that directory as a file - and a
  directory that refused both paid for two useless commands before falling back
  to reading the parent listing anyway. It now uses `MLST` where the server
  advertises it (one round trip, and it says outright what the path is) and the
  parent listing otherwise. Both are right about type, and both are fewer round
  trips than the pair of guesses they replace.
- **A folder that could not be read reported the wrong error.** A failed
  listing fell through to a bare `rmdir`, so "permission denied" arrived as
  "directory not empty", which describes nothing that happened.
- **Deleting a symlinked folder emptied what it pointed at.** A link to a
  directory lists as that directory, so the walk went into it and removed the
  contents, leaving the link behind pointing at the hole. The link now goes and
  its target is left alone.
- **Closing a tab could wait on a long job.** Closing took each background
  channel's lock, so a comparison of a large site - or now a big delete - held
  it up. Nothing waits any more: an idle channel is closed on the spot and a
  busy one closes its own session on the way out.
- **A file that vanished before a delete reached it is no longer an error.**
  A deploy or a cron job getting there first is not a delete that went wrong.

## [1.8.2] - 2026-08-29

### Added
- **The MCP server is now something an installed build can actually run.** It
  shipped as `python -m mysql_runner.mcp`, which needs a source checkout - so
  for anyone who installed Sitekeeper there was no working command at all, and
  the dialog offering it said as much. It could not simply point at the
  application either: that is built windowed, so it has no console and
  `sys.stdout` is None, and MCP is a protocol spoken over stdin and stdout.
  There is now a second console executable, `sitekeeper-mcp.exe`, installed
  beside the app and built by the same release script. It imports no Qt, so it
  costs 13 MB rather than repeating the 190 the application spends on WebEngine.
- **Tools ▸ Connect Claude picks the servers and writes the command.** Tick the
  connections Claude may reach and what it may do; the command updates as you
  tick and copies in one press. Scoping to particular servers was always
  possible - `--profiles "A,B"` - but you had to know the flag existed and type
  the labels exactly, so in practice every registration handed Claude the whole
  vault. It also warns when a PRODUCTION server is picked without the flag that
  lets anything act on it, and when nothing is ticked at all.

- **New file, on the server or on this machine.** *Shift+F4*, a button next to
  *New folder*, and an entry on both context menus. It creates the file empty
  and never touches one that is already there - creating a file is not the same
  request as emptying one, and a box that silently truncated a config would be a
  nasty way to discover the difference.
- **New folder takes a path.** Typing `releases/2026/08` now makes all three.
  It used to call mkdir once and fail on the missing parent, which reads like
  the feature is broken rather than like an instruction to do it three times.

### Fixed
- **`.env` could not be uploaded, and nothing said why.** `.env` is on the
  built-in ignore list - sensibly, since it usually holds secrets - but those
  rules were applied to hand-picked files exactly as they are to an automatic
  sync. Selecting it and pressing Upload filtered it out before a queue was
  built: no queue entry, no warning, no error, nothing on screen at all.
  Dragging it across did the same nothing. Anything you pick yourself is now
  checked first, and if the rules would drop it you are told which files and
  asked. *Send anyway* exempts those exact entries and nothing else - not
  nested files of the same name, not anything else the rules cover.
- **"0 file(s) transferred" was burying the reason.** A push filtered out
  entirely said why and then immediately overwrote it with a message that was
  true and useless. The reason goes last now, and names the files rather than
  counting them.
- **The MCP server could not start.** It was registered as
  `python -m mysql_runner.mcp` with no path to the package, so it failed with
  `ModuleNotFoundError` before the handshake and the client reported `-32000`.
  Fixed in the client configuration by setting `PYTHONPATH`; the server itself
  also stopped claiming to be version 1.5.2 - it reads the real one from the
  package now, via a new `mysql_runner.__version__`.

## [1.8.1] - 2026-08-29

### Fixed
- **A sync could leave the connection unable to do anything else.** After a
  commit-driven sync, uploads stopped working entirely and stayed that way:
  pressing *Upload* did nothing, dragging files across did nothing, nothing
  appeared in the queue, and no error was shown anywhere. The tab had to be
  reopened. The transfer pool announces "queue drained" from one of its own
  threads, and the refresh that followed was a direct call - so a pool thread
  ran a directory listing on the **navigation** connection while the worker
  thread was quite possibly using it as well. Two threads on one FTP control
  socket, or one paramiko SFTP channel, interleave their requests and the
  session does not recover: replies go to the wrong caller and the next
  operation waits for a response that is never coming. paramiko sets no read
  timeout, so that wait is permanent, and the worker thread never gets back to
  its event loop - every later upload, listing and drop simply queued up
  unread. A sync is what made it likely, because it sends one batch per
  sub-directory: the pool falls idle over and over while the worker thread is
  still busy with the next batch, or still walking a tree of removals on that
  same connection when *delete files removed locally* is on. The refresh is now
  handed back to the worker thread instead of being run wherever the pool
  happened to finish.

- **Selecting files, then having anything refresh the pane, unpicked them.**
  Rebuilding a pane's rows threw the selection away, so a background sync
  finishing left the transfer buttons dim and a drag begun a moment later never
  started. A re-listing of the directory already on show now keeps what is
  picked; navigating elsewhere still clears it, and a file that has since gone
  from the listing drops out rather than lingering.

- **Restoring a selection kept only one row of it.** Pick four files, let
  folder statistics land or click a column to sort, and three of them were
  quietly gone - `selectRow()` issues a *clear and select*, so each row undid
  the one before. All of them come back now.

### Changed
- **A tree push is one transfer queue, not one per folder.** Uploads and
  downloads are grouped by folder because each group lands somewhere
  different, and each group used to be handed over as its own queue. The pool
  therefore drained and restarted between every one: the queue panel's batch
  counter reset over and over, its history filled with batches nobody asked
  for, and each drain re-listed the server and made the tab reload its local
  pane. A sync of a twenty-folder site paid all of that twenty times. It is
  now a single queue with a single start, a single finish and one refresh at
  the end - which is also what removed the last of the churn behind the two
  fixes above.
- **The publisher is named in full: RAPL Group, s.r.o.** It shows in the file's
  Properties and in Add/Remove Programs. It does *not* change the "Unknown
  publisher" line in the elevation prompt: Windows reads that from the file's
  digital signature and from nowhere else, so only a code-signing certificate
  can change it. `sign.ps1` is now wired into both build scripts and signs (and
  timestamps) the app and the setup as soon as one is configured through
  `SITEKEEPER_SIGN_THUMBPRINT`; with no certificate it says so and the build
  carries on producing exactly what it produces today.
- **A silent SFTP server no longer hangs the tab.** paramiko sets no read
  timeout, so an SFTP session that stopped answering - a dropped link the TCP
  stack has not noticed, or a channel whose replies went astray - blocked its
  caller forever, and that caller is usually the thread serving the whole tab.
  The channel now gives up after two minutes of complete silence, which the
  session-revival path already knows how to recover from: it reports the
  connection dead and opens a new one. This is idle time, not total time, so a
  transfer of any size keeps resetting it.

## [1.8.0] - 2026-08-28

### Added
- **Git history, and publishing out of it.** *Sync ▾ → Git history…* (also on
  the local pane's context menu) reads the repository's log and lets you send
  any file as it was at any commit. Two views of a commit answer the two
  different questions: **what this commit changed**, for putting one file back
  the way it was before a bad change, and **every file at this commit**, for
  rolling a folder back to a known-good release. Nothing is checked out to get
  there - the old bytes are extracted to a scratch folder and uploaded from
  *that*, so HEAD never moves, your working copy is untouched, and there is
  nothing to put back afterwards. Files the commit deleted are listed but
  cannot be ticked; they have no contents to publish. Where the files land is
  the sync rule that owns the folder on the left, or the two panes when there
  is no rule, and the window says which before you press anything.
- **"Never deploy this" on the right-click menu.** Right-click a file or a
  folder in the local pane → *Never deploy* writes the matching rule into that
  folder's `.deployignore`, creating the file if it is not there. A folder's
  rule takes everything below it. Rules are anchored to the exact path, so
  excluding `/config/db.php` does not silence a `db.php` three folders down -
  and for a file there is a second entry that deliberately does the opposite
  ("every file named `.env`", anywhere). The rules are written to the folder
  whose `.deployignore` your transfers actually read - the sync rule's folder
  when one owns this one - and anything already watching re-reads them
  immediately, so the next save is filtered without re-arming anything.
  `.gitignore` is never written to: what you deploy is not what git tracks.
- **Connections can be dragged into the order you want.** The list was
  alphabetical and nothing else, so the three servers you touch daily sat
  wherever their names put them. Drag a connection to move it; drag it onto
  another heading to move it into that group, and onto a default heading
  ("phpMyAdmin", "MySQL", "Other (FTP/SFTP)") to take it out of a group
  altogether. A group nobody has dragged stays alphabetical, so arranging one
  does not scramble the rest. Headings cannot be dragged - a heading is a
  place, not a thing.
- **"Start here next time" on any folder.** Right-click a folder in either
  pane and this connection will open there from now on - the server side and
  your side are remembered separately. Every session with a server used to
  begin with the same four clicks to the same two folders.
- **The queue says what started a batch.** A headline now reads
  `14:32 - 7 file(s) · git sync`, so an upload nobody pressed a button for can
  be told from one you did. The trigger travels with the transfer: git sync,
  folder sync, watched save, edit in place, compare, published from git.

### Changed
- **Deploys of many files are about twice as fast, and can be made four times
  faster.** A deploy is not one big file, it is a thousand small ones, and the
  thing that had been quietly costing all the time was round trips rather than
  bandwidth. Measured over an emulated 100 Mbit/s link with a 40 ms round trip,
  150 files of 24 KB carry 0.29 seconds of data and took **12.8 seconds** -
  2.3% of the link. Each file was spending seven round trips: a stat, the open,
  the write, the close, a stat Paramiko adds to confirm the size, the rename
  that makes the upload atomic, and a utime to preserve the timestamp. Three
  things changed:
  - the default number of transfer connections went from **3 to 6**. The cost
    is latency, so it divides almost exactly by this number. A settings file
    still holding exactly the old default of three is treated as never having
    chosen and gets the new one - otherwise the people who already noticed
    this would be the only ones who never saw the fix. Any other value, three
    included once you set it deliberately, is left alone;
  - **Paramiko's confirming stat is gone** - it re-checked a size the write had
    already reported, and *Verify uploads* is there for anyone who wants the
    file genuinely read back and compared;
  - **preserving the modified time is now optional** (*Settings ▸ Transfers*).
    It was load-bearing while syncs compared timestamps; now that they compare
    content it only buys server dates that match yours, for a round trip per
    file.

  The same 150 files now take **5.5 seconds** by default, 4.5 with timestamps
  off, and 2.5 on twelve connections. On a **redeploy** the numbers are 24.2
  seconds before and 12.2 after - and 4.5 with shadow backups off, because
  keeping the previous version of a file means downloading it first, which is
  worth knowing before turning it off.
- **A refused connection could still fail transfers, or hang the queue.**
  Introduced with the connection-cap handling in this same release and found by
  stress-testing it. The cause was the order the worker did two things in: it
  claimed a file from the queue and *then* opened its connection. Ask a server
  that allows three sessions for sixteen and thirteen files were held hostage
  by workers waiting on a handshake - so the three workers that were connected
  saw an empty queue, retired, and closed the only working connections, and the
  thirteen then woke to find nothing left to hand their files back to and
  failed them. Two rounds of patching the symptom did not fix it; the order
  did. A worker now opens its connection before it claims anything, so one that
  cannot connect retires holding nothing, which is all "one connection too
  many" should ever mean. Just under two hundred randomised runs - caps of 0 to
  7, up to 16 workers, queues of 3 to 40 files - now come back clean, with an
  unreachable server still failing honestly rather than hanging.
- **Asking for more connections than a server allows no longer fails
  transfers.** Shared hosting commonly caps one account at four to ten
  simultaneous sessions. A refused connection used to be reported as a failed
  file, so raising the connection count on such a server produced a wall of
  failures; and if every worker was refused, whatever was left in the queue sat
  there forever, reporting nothing. A refused connection is now understood as
  one connection too many: the file goes back in the queue for a worker that is
  connected, the pool remembers the server's real ceiling and stops asking for
  more, and it says so once. If nothing can connect at all, the queue fails
  honestly instead of hanging.
- **Synced folders are compared by content, not by timestamp.** The old
  comparison trusted the local modified time, on the reasoning that uploads
  carry that timestamp over to the server, so equal timestamps mean equal
  bytes. That has one hole and it is a big one: a timestamp says when git
  *wrote* the file, not when its contents were written. After a clone, a pull
  or a checkout every file is stamped with the current time, so a colleague
  who pulls the very same commit gets timestamps hours newer than the
  identical bytes already on the server - and two people deploying one
  repository from two machines make the timestamps ping-pong forever. Every
  sync then re-uploads the whole tree, and nothing about it looks like a bug
  from the inside. Content is now the default. On a server with a shell the
  whole remote side is digested by one command; without one it does mean
  reading every remote file, which is still cheaper than the alternative,
  because a file that only *looks* changed costs an upload **and** the
  download that shadow backups make before replacing it. The old behaviour is
  a switch in *Settings → Transfers* ("Compare synced folders by content, not
  by timestamp"), and the status line now says which comparison is running
  before it starts.
- **The transfer queue is newest-first and grouped by the minute.** New
  batches arrive at the top instead of the bottom of an afternoon of finished
  ones, headlines show `14:32` rather than `14:32:05`, and two runs from the
  same trigger inside the same minute fold into one entry - a commit sync that
  touches six subfolders is one event, not six.
- **Compare is no longer a permanent button.** It was in the toolbar all the
  time for something you ask now and then. It lives on F9, in *Sync ▾*, and on
  both panes' context menus; nothing about the comparison itself changed.

- **The interface says which action it is for.** Sitekeeper's palette went
  monochrome a while back, and it took *actions* with it: the primary button
  was a grey, so a toolbar offered eight identical rectangles and nothing on
  screen said which one you came to press. People click the first word they
  recognise, which is how a new user's first act on a production server turned
  out to be *Compare*. Exactly one hue is allowed back in, spent only on the
  action a screen is for:
  - **Upload and Download are one question with one answer.** They stay in the
    same place, and whichever pane you are working in decides which of them is
    *the* action - that one is filled blue, the other is quiet. The loud one
    says what pressing it would do: "▲ Upload 12" with the destination folder
    named in the tooltip, or, when it cannot be pressed, why not ("Pick files
    on the left to upload"). A disabled primary keeps its place and its
    outline rather than vanishing, so the row never moves under anyone.
  - **The server pane carries the same colour as the button that feeds it**, so
    the loud control and the place it aims at are visibly one pair - and on a
    production connection that edge is red instead, because "which pane is
    live?" should not depend on reading anything.
  - **Destructive things look destructive before you hover them**, not after.
  - **A connection pill** sits in one fixed spot and is amber while connecting,
    green when connected, red when not. That state used to exist only in the
    status line, where the next message overwrote it.

  The test all of this has to pass is the one an ATM passes: cover the text and
  the screen should still tell you where to press.
- **"PRODUCTION" is a badge, not a banner.** It was a full-width red bar
  above everything, spending a whole row and a great deal of colour restating
  something that does not change while you look at it. It is now a small filled
  chip beside the connection state - the only filled red in the window - with
  what it means in the tooltip. On a SQL console or an SSH shell it sits beside
  the prompt instead, which is the spot you are looking at while typing the
  thing it is warning about, and costs no row at all. The red edge down the
  server pane already says the same thing a second way.
- **The window opens at a size that suits the monitor.** It was a fixed
  1200x800 - generous on the laptop it was written on, a postage stamp on the
  1440p and 4K screens it is actually used on, and this window has two file
  panes, a sidebar and a queue to fit. It now takes most of the available work
  area, keeps that floor for small displays, and opens centred.
- **A number field no longer hides its unit inside itself.** "Keep those copies
  for" was a box containing the words `30 days`, which raises a question nobody
  should have to ask: is `1 week` allowed? Is `7` enough, or does it need the
  word? The box now holds a number and only a number, with the unit printed
  beside it where it plainly cannot be typed into, and it is sized like a
  number rather than stretched across the dialog like somewhere to write a
  sentence. Spin boxes also have visible steppers again - hiding them was what
  made one look like a free-text field in the first place. Same treatment for
  *Files at once*, which now reads "6 connections".
- **The settings that were not self-explanatory now explain themselves.**
  *"While watching a folder, upload changes at once"* said what it was called
  and nothing about what it does; it is now *"Upload files as soon as you save
  them"*, with a paragraph saying that it applies to the **Watch** switch above
  the file panes, that Watch alone only tells you what changed, that the files
  go to the folder open on the right, and that off is the safer default.
  Mirroring and the two ignore-rule options gained explanations too.
- **The whole stylesheet was rewritten around three rules.** One radius scale
  (6px on anything you click or type into, 10px on anything that contains other
  things); colour as a signal rather than decoration; and state shown by weight
  on a box whose size never changes, so nothing under the pointer shifts. Mixed
  radii and eight-outlined-rectangles-per-row were most of why the window read
  as assembled rather than designed. In detail:
  - **Toolbar, footer and sidebar controls keep a surface but lose their
    outline** - still visibly pressable, no longer competing - so the one
    filled button is the only thing on screen with a hard edge.
  - **The sidebar was the least designed thing in the window** and is the first
    thing anyone sees: a bordered tree with cramped rows and a grey band for
    the selection. It is a list of places you go, so it is laid out like one -
    room to read, a rounded highlight that does not touch the edges, and group
    headings that look like headings rather than like the connections under
    them. Its six identical buttons said that opening a connection was exactly
    as important as locking the vault; **Connect** now leads and wears the
    action colour, **Delete** is red, and the three that need something
    selected go quiet and say so until it is.
  - **Tabs lost their little boxes.** A tab strip is a row of labels with one
    of them current; an underline says which.
  - **Tables lost their zebra striping**, which banded every row whether or not
    anything was happening in it and competed with the row actually selected.
    Rows gained height instead.
  - **A dialog's accept button is the action that dialog is for**, so it now
    takes the action colour automatically - scoped to the button box, because
    Qt hands plain buttons `autoDefault` inside a dialog and a looser rule
    painted whichever one Qt happened to pick.
  - **Focus is visible.** It was a grey among greys; on a form you need to see
    where the keyboard is without hunting for it.
  - **Labels and tick-boxes no longer paint a background.** The base rule
    applies to every widget, which includes them, so each one drew a band of
    window background across whatever it sat on - a stripe behind every row of
    a settings page.
  - The light theme gained a chip colour of its own, because `card` and `panel`
    are both white there and a chip painted in it was invisible.

### Fixed
- **Opening a phpMyAdmin tab no longer makes the whole window blink.** Your
  instinct was right - a web view really does start another process, and Qt
  gives it a native window handle by promoting every ancestor widget to a
  native window too, which recreates them and reads as the application
  restarting. The handle now stops at the view itself. The page also starts on
  the application's own background colour rather than Chromium's white, so the
  moment before phpMyAdmin paints is no longer a white flash the size of the
  tab.
- **Closing a tab while it was still connecting crashed the whole app.** The
  worker sits inside a blocking connect - a host that does not answer takes as
  long as the TCP timeout - so the quit posted to its event loop was not
  looked at until that returned, and the three-second wait gave up. What
  happened next was fatal rather than untidy: the worker thread is parented to
  the tab, so deleting the tab deleted a *running* `QThread`, which Qt answers
  by aborting the process. The stuck thread is now cut loose instead -
  reparented out of the widget and kept alive until it really does finish, at
  which point its connection is closed and both objects are dropped. The tab
  closes at once, the abandoned connect runs out its timeout on a thread
  nobody is waiting for, and nothing crashes.
- **A grey tab floated beside the selected connection.** Qt paints a tree
  row's selection across the expander column as a rectangle of its own, so the
  sidebar's rounded highlight arrived with a small detached block to its left,
  belonging to nothing. Styling that column would not stop it, and the
  highlight is meant to be one shape - so the column is gone. This list is two
  levels deep, its headings are unmistakably headings, and every connection
  carries an icon saying what it is.
- **Sorting by Modified now puts a real date on folders.** Folders stay above
  files, as they should, but they were ordered by a date worth nothing: a
  directory's own timestamp moves only when something is created or deleted
  directly inside it, so a file edited three levels down left every parent
  looking untouched, and folders whose date was unknown all piled up as though
  they were from 1970. Clicking *Modified* now asks for the folder walk that
  works out the newest thing below each folder - even where the automatic pass
  is switched off - and a folder whose date genuinely cannot be worked out
  sorts to the bottom of the folder block instead of pretending to be the
  oldest thing there.

## [1.7.0] - 2026-08-27

### Added
- **Either folder of a sync rule can be changed in place.** In *Synced
  folders*, double-click a **Folder** or **Server folder** cell - or use the
  two new buttons - to point an existing rule somewhere else. The server
  side opens the folder tree at the rule's current target, so the usual
  correction ("this is one level too deep") is a single click on the parent.
  Correcting a rule used to mean *Stop syncing* and arming it again, which
  throws away the trigger, the scope and the removal setting along with the
  mistake - and re-arming quietly kept the old server folder, so the obvious
  fix changed nothing. The local side refuses a folder another rule on the
  same connection already holds, since rules are found by their folder and
  two on one folder would be ambiguous.

### Changed
- **Arming a folder that is already synced now says which server folder it
  keeps.** Arming has never re-pointed an existing rule from the panes - a
  pane that happens to be somewhere else must not silently move a working
  target - but it never mentioned the difference either, so a rule whose
  server folder was wrong looked correctly armed. The status line now names
  the folder the rule keeps, the one the pane is showing, and where to change
  it.

## [1.6.1] - 2026-08-27

### Fixed
- **A sync no longer walks the remote pane off into one of the folders it
  just wrote to.** Every push is split into one batch per sub-directory,
  and each batch was adopted as "the directory the transfers landed in" -
  so when the queue drained, the pane was refreshed into whichever
  sub-directory happened to go up last. An `/admin` in the commit was
  enough to leave the pane sitting in `/admin`. That mattered because the
  destination of the next push is read off the pane: the commit offer
  pairs the two folders on show, and a watched folder uploads relative to
  the remote pane. So the push after that aimed inside the folder the
  previous one had wandered into - `/admin/admin/new_file` - and each one
  nested deeper. Uploads a trigger starts (a save, a commit, a folder
  comparison) now go up without moving the pane, exactly as an
  edit-in-place save already did; when the queue drains, the directory you
  are actually in is the one that gets refreshed. Folders a commit adds
  are still created before the files land, and a watched folder now reads
  its destination once, before the first file goes up, rather than once
  per batch.

## [1.6.0] - 2026-08-27

### Added
- **A Browse button on both path bars.** The local one opens Windows's own
  folder picker. The remote one opens a tree of the server's folders that
  expands a branch at a time and leaves the pane where it was until you press
  *Go here* - so reaching `/var/www/vhosts/example.com/httpdocs` is one dialog
  rather than six listings, each of which used to repaint the pane you were
  working in. The picker reads over a connection of its own, so it still opens
  while a comparison or a folder-size sweep is running.
- **A commit offer can be opened up.** Clicking the notice - or its *What goes
  where…* button, or *Sync ▸ What the last commit would send…* - lists every
  file the push would send with the full server path it lands on, the
  deletions it would carry out, and the files in the commit that are **not**
  going anywhere, each with the reason.

### Changed
- **The commit offer says where it is actually going.** It used to say only
  that it "would upload 3 file(s) under /some/folder", which left the pairing
  to be guessed and made it read as though the commit would go to whichever
  folder happened to be open. It now names both folders - the one it reads
  from and the one it writes to - says outright that the pair is the two panes,
  and counts the files in the commit that fall outside that folder instead of
  dropping them silently. Move either pane and the offer is worked out again
  for the new pair, so the folder named on the strip is always the folder the
  push uses. Accepting it now pushes the commit that is remembered rather than
  one captured when the strip was drawn.
- **The connection sidebar wastes less width.** Its tree used Qt's default
  indent, which is meant for trees that nest deeply; this one is two levels
  deep and every row carries an icon saying what it is, so a third of a narrow
  sidebar was empty space to the left of every connection. Tightened.

## [1.5.2] - 2026-08-27

### Fixed
- **The installer no longer starts a Sitekeeper that cannot see your network
  drives.** Installing needs administrator rights, and *Launch Sitekeeper* on
  the last page started the app from the installer itself - so it inherited
  that elevated token. Windows maps network drives per logon session and
  hides them from elevated programs, so the app came up blind to `Z:`, `Y:`
  and every other mapped share while Explorer still showed them, which reads
  exactly like the app breaking. The finish page now launches through
  Explorer, which runs as you, so the app starts with your own token like a
  Start-menu click does. Anything installed before this: close it and start
  it from the Start menu.
- **And if it happens anyway, the app says so.** Started as administrator by
  hand, the status bar says up front that Windows is hiding mapped drives
  from it, and a folder that cannot be reached for that reason explains it
  instead of reporting a bare "is not a directory" - naming the two ways out
  (start it normally, or use the `\\server\share` path, which works either
  way).

## [1.5.1] - 2026-08-27

### Fixed
- **Pushing a commit from the offer no longer crashes.** The handler still
  referred to a variable that had moved into a helper during 1.5.0's
  refactor, so accepting the offer raised `NameError` the moment the commit
  had anything to upload - which is every time it is worth accepting. The
  ignore rules are now read once and passed where they are needed, and the
  package is linted for undefined names so this class of mistake cannot ship
  again.
- **A dismissed commit offer is no longer lost.** The commit and what it
  touched are remembered, so *Sync ▸ Push the last commit* pushes it however
  long afterwards - previously, once the prompt was gone (or had crashed),
  that commit could not be deployed without a full folder sync.

### Changed
- **The commit offer is a strip above the panes, not a modal dialog.** A
  commit is noticed in the background, and background news must not seize the
  window mid-keystroke and demand an answer before anything else can happen.
  The offer now appears as a dismissible bar with *Push*, *Push every commit*
  and a *Don't ask again* box; browsing, transfers and everything else carry
  on around it, and the hovering tooltip lists the files it would send.
- **The production warning can switch itself off, per connection.** Deploying
  to the same live site all day meant answering the same question dozens of
  times, and a prompt answered by reflex has stopped being a safeguard. The
  warning now carries *Don't ask again for this connection*; other production
  connections keep asking, and turning *Ask before anything destructive on
  production* off and on again in Settings restores it everywhere.

## [1.5.0] - 2026-08-26

### Fixed
- **A commit-triggered sync sends the commit, not the site.** It used to
  re-scan the whole tree against the server on every commit - minutes on a
  large site, and its removal pass kept tripping over files that only ever
  existed on the server (logs, caches, uploads). Now git itself is asked what
  the commit changed (`git diff --name-status`), and exactly those files are
  uploaded - and, when removals are mirrored, exactly the files the commit
  deleted are removed. The full comparison remains the fallback when git
  cannot answer (git not installed, an unknown parent commit), and a
  checkout or reset that would remove more than 25 server files still asks
  first.
- **An expired session reconnects itself.** Idle FTP and SSH connections get
  dropped by servers and firewalls without a word, and the first click after
  a pause used to fail - and keep failing - until the tab was closed. Every
  connection (navigation, transfer pool, tool channel) now notices it has
  died, reconnects, and retries: a browse retries the listing, a queued file
  gets one fresh attempt on a new connection, and a sync scan reopens its
  channel.
- **Mirrored navigation stays alive.** Mirror anchored itself at the first
  pair of directories it ever saw and never re-anchored, so once you browsed
  elsewhere it silently did nothing. Ticking Mirror now anchors at the pair
  on screen, leaving the anchored tree follows you to the new pair, and a
  matching folder that does not exist on the other side says so in the
  status line instead of staying quiet.
- **Sorting no longer wrecks the column layout.** Every sort click re-fitted
  the columns to their content, collapsing whatever widths had been dragged
  out. Columns now hold their widths; the name column takes the remaining
  space.

### Changed
- **The palette is graphite now.** Every grey is a true neutral - the old
  panels had a blue cast - and the blue accent is gone entirely: focus,
  selection and primary actions read as brightness (light graphite on dark,
  dark graphite on light), the way GrapheneOS does it. The only colours left
  are the semantic ones - green, amber, red - plus a muted steel for the
  comparison marks and code-file icons, which used to borrow the accent.
- **Listings sort by modified time, newest first, by default.** On a live
  site "what changed?" is the question a listing answers; click a header for
  any other order, as before.
- **SFTP transfers are much faster on real latency**: the SSH channel window
  is raised from Paramiko's 2 MB default to 16 MB, so the link stays full
  instead of waiting on acknowledgements, and per-file overwrite checks cost
  one round trip instead of two.
- **Re-uploading an unchanged file no longer downloads it first.** The shadow
  backup exists so an overwrite can be undone - but when the server copy has
  the same size and timestamp as the file going up, nothing is lost by
  skipping it, and re-deploys stop paying a full download per file.

### Added
- **Connection icons.** Every connection now carries a glyph for what it is -
  a globe for phpMyAdmin, a database cylinder for MySQL, transfer arrows for
  FTP, and the same arrows with a green padlock for FTPS/SFTP - in the
  sidebar and on every tab. Painted like the rest of the app's icons, so
  they match both themes.
- **Tools → Connect Claude (MCP server)…** explains the Claude integration
  inside the app: the exact `claude mcp add` command with a Copy button,
  where to run it, and what each permission flag grants.
- **Commits offer themselves for pushing, sync rule or not.** The repository
  the local pane is browsing is watched even when no folder sync is set up;
  commit there and the app asks: *Push once*, *Push every commit* (which arms
  an on-commit sync on the spot), or *Not now* - with a "don't ask about this
  folder again" box that is remembered. The offer names exactly what the
  commit would upload and remove, mapped from the local pane to the remote
  one, and folders that already have any sync rule are never nagged.
- **Claude can drive your servers (MCP).** `python -m mysql_runner.mcp`
  starts a Model Context Protocol server - `claude mcp add sitekeeper --
  python -m mysql_runner.mcp` registers it - giving Claude Code and Claude
  Desktop tools to list profiles, browse and read remote files, download,
  upload files and folders (ignore rules honoured), and run MySQL queries
  with mysql-client-style output. It opens the same encrypted vault the app
  uses (Windows-sealed or keyring-cached key; `SITEKEEPER_MASTER_PASSWORD`
  as a fallback) and is read-only by default: uploads need `--allow-write`,
  deletions `--allow-delete`, data-changing SQL `--allow-sql-write`, and
  none of those touch a PROD-marked profile without `--allow-production`.
  `--profiles` restricts which connections it may use at all. See the README.
- **The mouse's Back and Forward buttons navigate the pane under them** -
  back through the visited-directory history (or up a folder when there is
  none), forward again the way a browser does.

## [1.4.0] - 2026-08-24

### Fixed
- **Parallel transfers no longer fail on the undo journal.** The shadow-backup
  journal was written with a fixed temporary name and no lock, so the pool's
  worker threads collided on it - and the collision (`Permission denied` /
  `being used by another process` on `journal.json.tmp`) failed the transfer
  itself. This is also why a commit-triggered sync appeared to upload only one
  file: the rest of the batch died on the journal, not on the server. The
  journal now takes one lock per journal file, every write goes to a uniquely
  named temp file, and even if a write still fails it becomes a note on the
  item instead of a failed transfer.
- **A commit-triggered sync waits out a busy tool channel.** Folder statistics
  on a large directory could hold the channel longer than the 20 seconds the
  sync was willing to retry, and the sync was silently dropped. It now retries
  for a minute.

### Changed
- **FTP transfers use 128 KB blocks** instead of ftplib's 8 KB default, in
  both directions - the same bytes in a sixteenth of the socket calls.

### Added
- **Remote files open for editing in place.** Double-click a remote file (or
  right-click → Edit locally): it is fetched to a scratch folder and opened
  with whatever that file type launches, and from then on every save is
  noticed and uploaded straight back - the download-edit-reupload-delete loop,
  removed. Saves are pushed only once their timestamp holds still, so an
  editor mid-write is never caught half-saved; a file over 20 MB asks first,
  and on a production connection the one question up front covers the saves
  that follow. Double-clicking a *local* file simply opens it, as Explorer
  would.
- **Type-to-filter in both panes** (Ctrl+F): show only names containing what
  you typed, Esc clears, and the filter resets when you change directory.
- **Failed transfers can be retried** - a "Retry failed" button appears in the
  queue whenever something has failed, and single rows retry from their
  right-click menu. Starting a new transfer no longer forgets failures, so
  they stay retryable until cleared.
- **The standard file-manager keys work**: F2 renames, F7 makes a folder, and
  Delete deletes - handled inside the listing itself, so pressing Delete
  while typing in a filter or path box can never mean "delete files".
- **Each pane counts itself**: "3 folder(s), 24 file(s)" beside the title,
  turning into "5 selected - 1.2 MB" while anything is selected.
- **A Sync activity window** (Sync menu → Sync activity…) answers the two
  questions a background sync leaves hanging: did it see my commit, and did
  everything actually go up? Every commit and save a watcher notices becomes
  an entry - the commit's branch, hash and subject line - with the files the
  comparison decided to send underneath, each one tracking its upload live:
  queued, uploading, uploaded, or failed with the reason. Removals, "already
  in step", "waiting for the connection" and the production guard all leave
  their trace too. Events are logged whether or not the window is open, so
  opening it after the fact still shows the whole session.
- **The transfer queue groups each run into a timestamped batch.** A new
  transfer folds the previous batches up into their headline -
  "14:32:05 - 7 file(s)" with "7/7 done" or "1 failed" alongside - so an
  afternoon of deploys stays one screen tall while every failure is still one
  click away. The pool also forgets its finished items when a new run starts,
  so the counters speak about the work at hand; old batches with nothing
  unfinished are dropped once enough newer ones exist.
- **The queue panel is now yours to shape**: its columns can be dragged into
  a different order and resized, and the panel itself sits on a splitter, so
  its height can be dragged down to a sliver instead of being fixed.
- **The path bar is now clickable breadcrumbs.** Each folder in the path is a
  button that jumps back to it; clicking the empty space to the right turns
  the bar back into the familiar line edit for typing or pasting (Enter
  navigates, Escape cancels). Very deep paths collapse their middle into a
  "…" menu.
- **Folder and file icons in both panes.** Painted like the navigation
  glyphs, so remote files - which have no real path for Windows to supply an
  icon for - look exactly like local ones: amber folders, and pages tinted by
  type (code, image, archive). Folders lost their `[brackets]`; the icon says
  it now.
- **Listings sort by any column.** Click Name, Size, Modified or Mode to
  sort, click again to reverse; folders stay above files and ".." stays on
  top either way.

## [1.3.0] - 2026-08-24

### Changed
- **MySQL Runner is now Sitekeeper.** It stopped being only about MySQL several
  releases ago - it manages phpMyAdmin sessions, a native SQL console, FTP/FTPS/
  SFTP transfers, server-side tooling over SSH and folders that deploy
  themselves - and a name that promised one of those was getting in the way. The
  window, the executable, the installer, the Start Menu entry and the data
  directory all follow.
  - **Nothing has to be moved by hand.** `%APPDATA%\MySQLRunner` - the vault,
    the connections, the settings, the sync rules, the known hosts and the
    shadow backups - is taken over on first launch: renamed where the volume
    allows it, copied where it does not, and left alone rather than risked if
    neither works.
  - The cached vault key is read from the old Credential Manager entry once and
    written back under the new name, so the rename costs no extra
    master-password prompt.
  - The **DPAPI entropy deliberately keeps the old string**. It is an input to
    the encryption rather than a label, so a vault sealed in *no master
    password* mode would become unreadable if it changed - there is nothing to
    fall back on. A comment in `crypto/dpapi.py` says so, for whoever tidies
    names next.
  - `.mrx` exports from MySQL Runner still import; new ones carry the new
    marker and both are accepted. `MYSQLRUNNER_NO_KEYRING` is still honoured
    beside the new `SITEKEEPER_NO_KEYRING`.
  - The installer offers to run MySQL Runner's uninstaller first, so a machine
    does not end up carrying both.

### Added
- **A synced folder can cover only the files in it**, instead of everything
  below it. That is what makes a site root syncable: the loose files at the top
  go up and stay up, while `assets/`, `includes/` and the rest are left to the
  rules that own them - or left alone entirely. Arming a folder that already has
  synced folders under it picks files-only by itself and says so, since a root
  over seven synced subfolders is never a request to upload all seven again.
  Toggle it with *Include subfolders* in the Sync menu or the **Subfolders**
  column in *Synced folders…*. The scope is honoured all the way down: the
  watcher does not walk the subfolders, the comparison does not read them, and a
  files-only rule will not remove anything it finds in them.
- **Dragging near a pane's top or bottom edge scrolls the listing**, at about a
  page every third of a second, with the drop target re-highlighted as the rows
  move under the pointer. Qt's own auto-scroll never ran because the panes
  handle their drag events themselves, which left long listings undroppable
  below the fold.

### Fixed
- ***Synced folders…* appeared to do nothing.** The window was opening behind the
  main window: a dialog shown while a popup menu is still closing loses the race
  with Windows re-activating the window underneath, and a dialog parented to a
  widget has no taskbar button to find it by. It is now raised on the next turn
  of the event loop, and reports what it found on the status line.

## [1.2.0] - 2026-08-24

Synced folders: pick a local folder, pick when it should go up - as you save,
or as you commit - and it keeps itself on the server from then on. Plus drag
and drop between the panes, and a connection list that is finally sorted by
what things are.

### Added
- **Synced folders** (`transfer/syncrules.py`, `transfer/gitwatch.py`). Right-click
  a local folder ▸ *Sync folder* and choose when it reconciles itself: **on save**
  (each file goes up as soon as its size and timestamp settle) or **on git commit**
  (the repository records a commit, and the whole folder is compared with the server
  and brought into step). A commit is the honest trigger for a deploy - it means
  "this tree is the one I want live" rather than "this one file changed" - and
  comparing everything catches drift a per-file watcher cannot.
  - Commits are noticed by reading git's own files - `HEAD`, the ref it points at,
    `packed-refs`, and `logs/HEAD` for the subject line - so no `git` binary has to
    be on PATH, no repository lock can block it, and it costs two small file reads a
    second. Any move of HEAD counts: commit, amend, merge, reset, or a checkout of
    another branch.
  - Rules are stored per connection in `sync_rules.json` (two paths and a mode; no
    credentials) and armed again when the tab is reopened. Synced folders are marked
    ⟳ in the local pane, the header button shows how many are live, and *Synced
    folders…* lists every rule with its trigger, its repository and whether it is
    watching. `Ctrl+Shift+S` reconciles the current folder once without arming it.
  - **Removals are mirrored, and fenced in.** A watched deletion is unambiguous, so
    it is mirrored at once; a full sync cannot tell "you deleted this" from "the
    server wrote this", so it lists what only the server has and asks once per
    folder. Either way every path a rule would delete is checked to be inside that
    rule's own remote folder first, missing directories are collapsed to their
    topmost parent, and `.deployignore` keeps `uploads/`, `logs/` and caches out of
    the comparison entirely.
  - Transfers go through the existing multi-connection pool, and a scan compares by
    size and timestamp wherever the server accepts a timestamp on upload (it does,
    over SFTP), falling back to hashes only where timestamps cannot be trusted -
    which is what keeps a commit-triggered sync of a large tree quick. Scans run on
    the read-only tool channel, so a sync never blocks browsing, and one that
    arrives while a comparison is running is re-queued rather than lost.
  - A trigger that fires while the connection is down is remembered and run when it
    comes back. On a production connection the guard asks first, and declining
    pauses the rule instead of dropping it.
- **Drag and drop between the panes.** Rows dragged from one pane to the other are
  uploaded or downloaded, and dropping them **on a folder row** puts them inside
  that folder rather than in whichever directory happens to be open - the row tints
  while a drag hovers over it, and dropping on `..` uses the parent. Local rows
  carry file URLs too, so they can be dragged out to Explorer or an editor; remote
  rows have no real files to offer and so stay in the app. Drops from outside now
  honour the folder they land on as well.
- **The connection list has categories.** Anything without a group of its own is
  filed by what it is - **phpMyAdmin**, **MySQL**, **Other (FTP/SFTP)** - with a
  count per heading, in a fixed order, entries sorted by name, and empty categories
  left undrawn; a connection with a group keeps it, and named groups sort after the
  defaults. One "Ungrouped" heading told you nothing: a phpMyAdmin login and an
  SFTP account are different tools. The search box now matches the target as well
  as the label, so a hostname finds a connection. Right-clicking the list connects,
  edits, duplicates (credentials and all) or deletes a connection, or moves it to a
  group.
- **The file manager grew up.** Everything in `ideas_for_ftp.md` is implemented,
  in a Qt-free core (`mysql_runner/transfer/`) that both front ends use.
  - **Multi-connection transfers** (`transfer/pool.py`). The queue runs on a
    configurable handful of separate connections, which is what turns a tree of
    small files from minutes into seconds. Three channels are kept apart on
    purpose: navigation, the transfer pool, and a third for slow read-only jobs -
    so a running queue never blocks browsing, and a comparison of ten thousand
    files never freezes a pane.
  - **A queue you can control.** Pause and resume *mid-file* (the pause is
    honoured inside the progress callback, not just between files), cancel one
    item or all of them, drag rows to reorder, or push one to the front.
  - **Atomic uploads.** Bytes go to a scratch name and are renamed into place,
    using OpenSSH's `posix-rename` where the server has it, so a live request can
    never be served a half-written file. The local file's timestamp is preserved
    afterwards, which is what keeps later comparisons meaningful.
  - **Shadow backups and undo** (`transfer/history.py`). Whatever a transfer is
    about to overwrite is copied into a local cache first and journalled;
    "Undo replace" (`Ctrl+Z`) and the History window put it back. Pruned by age,
    count and total size.
  - **Comparison by digest** (`transfer/hashing.py`). sha256 for every file with
    folder digests rolled up Merkle-style, so equal folder digests really do mean
    equal contents. Rows are marked `=`, `≠`, `→`, `←` in both panes, and the
    result window uploads or downloads exactly what you tick. On SFTP the whole
    tree is hashed by one remote command instead of thousands of round trips.
  - **Honest folder dates and sizes** (`transfer/treestat.py`). A directory's own
    mtime does not change when a file three levels down does, which made the
    Modified column misleading; folders now report the newest timestamp anywhere
    below them and their real total size.
  - **A deploy-ignore engine** (`transfer/ignore.py`) with full gitignore syntax
    plus a built-in list (`node_modules`, `vendor`, `.git`, caches, `.env`),
    applied to batch transfers, comparisons and the watcher.
  - **A local directory watcher** (`transfer/watcher.py`) that can upload each
    file as your editor saves it. A file is only sent once its size and timestamp
    have settled, so a half-written save never goes up. Polling, deliberately: it
    behaves the same on a local disk, a mapped drive and a NAS share.
  - **Per-pane navigation history** (`transfer/navhistory.py`) - Back, Forward and
    a recent list - plus **mirrored navigation** that keeps both sides on
    matching directories.
  - **Permissions** (`transfer/permissions.py`): presets, a checkbox grid and an
    octal box that stay in step, recursive with a files-only/folders-only scope,
    and a warning before anything world-writable or set-uid.
  - **Symlinks** are shown in italics with their target, are navigable, and can be
    retargeted from the context menu.
  - **Production guard**: on a connection marked production, uploads, deletes,
    symlink changes, commands and watcher syncs all confirm first.
  - **Server-side tools over SSH** (`transfer/remote_exec.py`): archive and unpack
    in place (`tar.gz`, `tar.bz2`, `tar`, `zip`), content search via ripgrep or
    grep, an ncdu-style disk-usage view, `tail -f` log streaming, recursive chmod,
    and one-off commands. Command lines are built with `shlex.quote`, never by
    interpolating input, and there are tests that prove a pattern or path cannot
    turn into a second command.
  - **An embedded SSH shell** (`ui/ssh_terminal_tab.py`) that opens in the
    directory you are looking at, and a **PuTTY / Windows Terminal / ssh.exe /
    WSL launcher** (`transfer/spawn.py`) for when you want the real thing.
  - **A snippet library** (`transfer/snippets.py`): parameterised commands with
    `{remote_dir}`, `{file}` and friends substituted *quoted*.
  - **WinSCP and connection-string import/export** (`transfer/connstr.py`).
    Reads `WinSCP.ini` including its obfuscated passwords, or a file of
    `sftp://user:pass@host:port/path` strings; writes either format back out.
    Session names ending in prod/staging/dev are tinted accordingly on import.
- **Capability flags** (`transfer/base.py`). Backends advertise what they can do
  (`exec`, `chmod`, `symlink`, `set_mtime`, `atomic_replace`) and the UI hides
  what a protocol cannot offer instead of failing at the point of use. SFTP
  probes once at connect time, so SFTP-only hosting accounts that refuse commands
  also get the server-side tools hidden rather than broken. FTP asks the server
  (`FEAT`, `SITE HELP`) about `MFMT` and `SITE CHMOD`.
- The web front end gained the same features: navigation history, sync markers,
  the queue panel, comparison, folder statistics, permissions, and a tools panel
  for search, disk usage, commands, snippets and logs. `backend/` exposes 30 new
  endpoints for them, and its transfer sessions now use the shared pool rather
  than a hand-rolled sequential loop.
- **A second front end: Tauri 2 shell + Svelte 5 UI over the existing Python
  core.** Structured the way RaplMail is - the Rust shell picks a free loopback
  port and a per-launch token, spawns the frozen Python backend as a sidecar,
  and hands both to the webview through one command. Nothing is duplicated: the
  vault, the statement splitter, the result formatter and the FTP/SFTP backends
  are the same modules the PyQt build uses.
  - `backend/` exposes them over HTTP: vault status/unlock/protection, profile
    CRUD with encrypted `.mrx` import/export, native MySQL sessions, and
    FTP/FTPS/SFTP sessions. Transfer progress is pushed over a `/events`
    WebSocket. Every request needs the shared-secret header, and endpoints that
    touch credentials answer 423 while the vault is locked.
  - `backend/app/services/` holds non-Qt session managers - the QObject workers
    reduced to plain threads and a queue.
  - `frontend/` is the UI: icon rail, grouped and searchable connection list,
    the `mysql>` console, the dual-pane transfer view, split panes, and the
    first-run/unlock gate.
- `dev-setup.ps1` and `build-sidecar.ps1`, which make the project buildable from
  the NAS share (see below) and freeze the backend into the sidecar binary.

### Changed
- **The window looks like one application.** Styling used to be scattered - three
  tabs each carrying their own dark-mode CSS, dialogs hard-coding grey hints, and
  no line anywhere between the toolbars and the content, so the window read as a
  single undifferentiated field. There is now one palette and one stylesheet
  (`ui/theme.py`) applied to the whole app, and the file manager is laid out as
  header / work area / footer with real borders between them.
  - The seven shell-only buttons collapsed into one **Server tools** menu (the row
    used to wrap, and on FTP most of it was hidden, leaving a ragged gap), and the
    rarely-used file actions into a **More** menu.
  - Navigation glyphs are painted rather than typed: "◀" and "⟳" are missing from
    some Windows UI fonts and were rendering blank or as a stray letter, and Qt's
    standard icons are a fixed dark grey that vanishes on a dark window.
  - Listings get banded rows, left-aligned headers and a permissions column;
    Fusion's red cross close button on tabs became a quiet ×.
- **Dark mode is the default now, and it is two settings rather than one.**
  "Dark app theme" (`Ctrl+Shift+D`) is the window, tabs, tables and dialogs;
  "Dark phpMyAdmin pages" (`Ctrl+Shift+W`) is the Dark Reader injection into the
  page itself. One switch could not express wanting a dark app around a light
  phpMyAdmin, or the reverse. A settings file written before the split had one
  shared flag defaulting to off, with no way to tell a deliberate "off" from an
  untouched default, so those files are treated as never having chosen and get
  the new dark default; anything saved afterwards sticks.
- **The project is one directory again.** The repo used to live in
  `Z:\MysqlRunner` while `Z:\python\mysql runner` held only the build spec,
  the installer and the frozen exes. Everything was merged into the latter and
  the old directory removed. That split had already caused the 1.0.3 crash - the
  exe was frozen from a tree whose source had gone missing - and left the build
  spec pointing at a `version_info.txt` that existed in only one of the two.
- `.gitignore` now covers the one-file build output, the packaged releases, and
  the front-end dependency and target trees. Roughly 970 MB of artifacts were a
  single `git add` away from being committed.

### Fixed
- **"Import from WinSCP" crashed.** The handler called a helper that was never
  defined, so the menu item was a guaranteed NameError - and PyQt turns an
  unhandled exception in a slot into an aborted process, which is what a crash
  looks like. Two things came out of it:
  - The import now looks where WinSCP actually keeps sessions. An installed
    WinSCP stores them in the registry under HKCU and only uses `WinSCP.ini`
    when told to, so the old code would have found nothing even without the
    crash. Registry first, then the ini locations, then a file picker.
  - There is a test that presses **every** control in the application - 125 menu
    items, buttons, checkboxes, context-menu entries and dialog buttons - and
    reports anything that raises. It would have caught this before shipping;
    nothing else would, because no test had ever pressed that button.
- The installer said 1.0.3 while the exe it wrapped said 1.1.0; both are 1.1.0 now.
- The release virtual environment had only PyQt and cryptography in it, so a build
  from it would have shipped an app whose SQL console and every SFTP feature
  reported a missing driver. The requirements are installed there now, and the
  README says to check it before a release.
- **Deleting a remote folder with anything in it failed.** `rmdir` only removes
  empty directories, so the app reported a bare "directory not empty" and left
  the folder there. Both front ends now walk it, deepest first, and unlink
  symlinked directories instead of following them. Local deletes of a folder
  behave the same way.
- **Cancel pressed while a directory tree was still being walked could be
  ignored.** With the queue built after the walk, a cancel arriving during the
  walk had nothing to stop and the transfers started anyway. The queue is now
  never submitted if a cancel arrived while it was being planned.
- `tar` was invoked as `tar --force-local czf …`, which GNU tar reads as a *file
  named* "czf" - a long option first switches off the old bundled-flags form.
  The dashed form is used now. (`--force-local` itself is there so a path with a
  colon in it is not mistaken for `host:path`.)
- `du` output is no longer matched to the requested path by string equality: a
  trailing slash, a resolved symlink or a relative argument all come back
  changed, which made the total row show up as a child of itself. The total is
  now recognised as the row every other row sits inside.
- **The shared core no longer drags in PyQt6.** `mysql_runner/__init__.py`
  re-exported the Qt entrypoint, so importing anything at all from the package -
  the vault, a model, an FTP client - imported PyQt6. That made the GUI-free
  sidecar impossible to freeze. The re-export is gone; use
  `from mysql_runner.app import run`.
  - A consequence worth knowing: that re-export also imported Qt WebEngine
    early, which Qt requires to happen before any QCoreApplication exists.
    `mysql_runner.app` still does this correctly, but any new GUI entrypoint has
    to do it too.
- The MySQL driver helpers (connect arguments, row cap, error formatting) moved
  from the Qt worker in `db/mysql_client.py` into a new Qt-free
  `db/driver.py`, which both front ends import. `mysql_client` re-exports them,
  so nothing that used it had to change.
- **A stale key in the OS keyring could stop the app starting.** The Data
  Encryption Key is cached in Windows Credential Manager under a fixed service
  name, so the entry is shared by anything on the machine using it - a second
  install, a portable copy, a test run - and is not tied to the vault file it
  came from. Both front ends trusted whatever was cached and then treated the
  resulting decryption failure as fatal: the Qt app reported "Vault error" and
  quit, and the backend raised during FastAPI's lifespan and exited.
  - `storage.store.opens_store()` now answers whether a key actually decrypts
    the store. The Qt flow validates the cached key, discards it if it does not
    fit, and falls through to the password prompt; the backend's auto-unlock is
    non-fatal and simply leaves the vault locked for the UI to handle.
  - `MYSQLRUNNER_NO_KEYRING=1` bypasses the credential store entirely, which
    also keeps test runs from overwriting a real user's cached key.
- **The frozen sidecar hung when launched without stdout/stderr.** Built with
  `console=False`, `sys.stdout` and `sys.stderr` are None unless the parent
  supplies pipes; uvicorn attaches a log handler to them at startup and the
  process then never finished binding its port. Tauri does pipe both streams,
  which is precisely why this stayed hidden until the binary was started any
  other way. The entrypoint now points missing streams at the null device.

### Notes
- The phpMyAdmin browser tab is not ported yet; in the web front end those
  connections open in the system browser for now. Per-tab session isolation is
  reproducible in Tauri (its webview context is keyed by `data_directory`), but
  HTTP Basic Auth is not - wry does not expose WebView2's
  `BasicAuthenticationRequested`.
- Building on the SMB share needs `dev-setup.ps1`: Samba creates files without
  the execute bit, so Windows refuses to launch an `.exe` or load a `.node` from
  it. The durable fix is a `create mask` on the share.

## [1.1.0] - 2026-08-23

### Added
- **Native MySQL console tabs.** A connection can now be a real `mysql>` prompt
  that talks straight to port 3306 instead of driving phpMyAdmin: bordered ASCII
  result tables, `Empty set` / `Query OK` summaries with timings, multi-line
  statements terminated with `;`, `\G` for vertical output, arrow-key history,
  and the `\c` / `\s` / `\r` / `\q` / `\?` backslash commands. The connection
  runs on a worker thread so a slow query never freezes the window, and result
  sets are capped at 5000 rows (with a note) instead of exhausting memory.
- **Dual-pane FTP / FTPS / SFTP file manager.** Transfer connections open a
  WinSCP-style two-pane view - local on the left, remote on the right - with
  recursive folder upload and download, directory creation, rename, delete, and
  a per-file progress bar that can be cancelled mid-queue. FTP and FTPS use the
  standard library (MLSD listings, with a LIST parser as fallback); SFTP uses
  Paramiko and records host keys in `%APPDATA%\Sitekeeper\known_hosts` on a
  trust-on-first-use basis, refusing a later key change for a known host.
  Symlinked directories are not followed, so a self-referential link cannot send
  a recursive transfer into an endless walk.
- **Split view** (`Ctrl+Alt+S`): two tab panes side by side, with `Ctrl+Alt+M` to
  move the current tab across and `Ctrl+Alt+Tab` to switch panes. Turning split
  view back off moves the tabs back rather than closing them.
- **Password protection can be turned off.** Settings now offers a vault
  protection mode. With it off there is no prompt at any point, and the Data
  Encryption Key is sealed with the Windows Data Protection API instead of being
  derived from a master password - so `servers.enc` stays encrypted and is
  useless on another account or machine. Switching either way re-seals the same
  key, leaving stored connections intact. The first-run dialog offers the choice
  too. Idle auto-lock turns itself off in this mode, where re-unlocking would be
  instant anyway.
- Connection profiles gained the fields the new types need (kind, host, port,
  database, remote/local starting directory, private key, passive mode) and the
  Add/Edit dialog now shows only the fields that apply to the chosen type.
  Vaults written by older versions load unchanged - every new field is optional.

### Changed
- **The sidebar collapses instead of just disappearing.** `Ctrl+B` now collapses
  it to a slim rail that keeps an expand button in reach; `Ctrl+Shift+B` still
  hides it completely. Its width is remembered across sessions, and dragging the
  divider almost shut snaps to the rail rather than losing the panel.
- The connection list marks non-phpMyAdmin entries with their protocol and its
  tooltip shows the resolved target (for example `mysql://root@db:3306/shop`).
- Dark mode now also themes the console and file-manager tabs, not just the
  embedded browser.
- Requires `PyMySQL` and `paramiko`; both are named in the PyInstaller spec's
  hidden imports, along with `keyring` (which the vault loads by name, where
  static analysis cannot see it).

### Fixed
- **Add / Edit no longer crashes the app.** `main_window` called `ServerDialog`
  without any module importing it, so both actions raised `NameError` and PyQt6
  aborted the process. This is the same defect the 1.0.3.1 hotfix patched into
  the shipped executable; the source tree still had it, so a fresh build would
  have reproduced the crash.
- Closing a console or transfer tab while it was still connecting could corrupt
  the heap: the worker's reply arrived on a half-deleted widget. Tabs now detach
  from their worker before tearing down, and stop worker threads when the window
  closes.
- `\c` cancels a half-typed statement in the console, as it does in the real
  mysql client, rather than being swallowed into the statement buffer.

## [1.0.3] - 2026-06-23

### Changed
- **Dark mode rewritten.** Dropped the full-page `invert(1) hue-rotate()` CSS
  filter - which only produced a washed-out grey negative and miscoloured
  images - in favour of the bundled [Dark Reader](https://darkreader.org)
  engine. It reads each element's computed colours at runtime and generates
  proper dark equivalents (text, backgrounds, borders, images), watching the
  DOM for changes, so there are no more white-on-white elements or smudged
  fonts. The library is vendored under `mysql_runner/web/vendor/` and bundled
  into the build so dark mode works offline and inside the packaged `.exe`.

### Fixed
- Fixed dark mode failing with `ReferenceError: __PLUS__ is not defined` /
  `DarkReader.enable is not a function`, caused by a broken upstream Dark Reader
  release (4.9.108). Pinned to the clean 4.9.109 build.

## [1.0.2] - earlier

- See the project git history for changes prior to 1.0.3.
