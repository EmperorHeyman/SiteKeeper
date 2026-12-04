# Deploy status window - design

Status: approved by the user ("go with A") on 2026-12-04. Size: a small change
(one dialog, one worker read, one pipeline branch).

## Why

Commit-triggered sync can silently leave a server behind. From 1.15.0 every
on-commit deploy with files crashed before uploading (fixed separately, the
`batch` shadowing in `TransferWorker._upload_groups`), and nothing told the user
which commits never arrived. Even without a crash, "is the server at my latest
commit?" has no answer anywhere in the app. The user wants one window that says
which commits are not deployed, with a one-click deploy.

## Goals

- Per on-commit folder (sync rule): what commit the server is at, which commits
  since then are not deployed, and a **Deploy** button.
- One click deploys through the existing commit-deploy pipeline, so the lock,
  the rollback guard and the marker all behave as they do for an automatic
  commit deploy.
- After the first deploy of a folder the list is exact, because the server then
  has a `.sitekeeper-deployed` marker.

## Non-goals / anti-goals

- No "deploy this older commit" and no "deploy anyway". Putting old versions back
  stays in the Git History window; forcing a blocked deploy stays on the existing
  "not deployed" notice.
- Never write a marker that claims more than the server has. A marker that is
  wrong is worse than none.
- Reading status never takes the deploy lock and never writes to the server.
- No change to on-save sync, and none to plain "Sync now" (it stays a
  comparison that writes no marker).

## Decision: option A for a folder with no marker

Chosen by the user. With no marker the server's state is unknown, so **Deploy
compares the whole folder with the server, under the deploy lock, uploads the
difference as one tracked batch, and on a clean finish writes the marker at
HEAD.** "Clean" means all of:

- every upload landed (nothing failed, kept by the overwrite setting, unsent or
  cancelled);
- every removal the user accepted was done, and none were declined;
- the working tree has no uncommitted changes under the rule's folder
  (`git status --porcelain -- <folder>` is empty, untracked files included).
  A comparison uploads what is on disk, so a dirty tree puts content on the
  server that is not at any commit. The deploy still runs; it just does not
  mark, and says why ("commit or stash, then Deploy again").

If git cannot run, the tree cannot be shown clean, so the deploy runs unmarked.

## Calls I made (the user has not seen these as decisions)

1. **Automatic commit deploys with no marker also do the full comparison, once
   per folder.** Today they diff "my previous HEAD to this commit", which says
   nothing about what the server has; after a failed deploy it silently skips
   the missed files, and a later commit that touches nothing in the folder would
   write a marker over a server that is still behind. Cost: one slow first
   deploy per folder, which is what the user chose for the button anyway.
2. **The entry point is the Sync button's menu** ("Deploy status…"), and the
   button's text carries a count when any folder is behind. No new status-bar
   widget.
3. **"Not deployed" counts only commits touching the rule's folder**
   (`git log <marker>..HEAD -- <folder>`).
4. The window is per tab, like Git History, and refreshes on connect, after any
   deploy finishes, when HEAD moves, and on a Refresh button.

## What the window shows, per rule

| Server vs this copy | Shown | Deploy |
|---|---|---|
| no marker | "No record of what this folder is at", the commit that would be recorded | enabled: full comparison (option A) |
| marker == HEAD | "Up to date at abc1234, deployed by X on <date>" | disabled |
| marker is an ancestor of HEAD | the commits since, newest first (short sha, subject, author, date) | enabled: deploys marker..HEAD |
| marker is ahead / diverged / unknown to this repo | the reason, in the words `deploymarker.block_reason` already uses | disabled |
| lock held by someone | who, how long | disabled until it clears; "Break the lock" only where the existing notice offers it (stale, or taken by this machine) |
| not connected / marker unreadable | the error | disabled |

## How it fits the code

- New worker slot beside `deploy_gate` that reads the marker (and peeks at the
  lock) on the operations connection, **without** taking the lock; result
  signalled back like `deploy_gate_ready`.
- `githistory.commit_log` gains a revision range, so `marker..HEAD -- folder` is
  a log call, not a new parser. `gitwatch.commit_relation` already classifies
  marker vs HEAD.
- The window is a new dialog in `mysql_runner/ui/`, held in `self._dialogs` and
  presented with `self._present`, like `GitHistoryDialog`.
- Deploy button -> `FileManagerTab._begin_deploy(_Deploy(...))`, the same entry
  point the commit watcher uses.
- The full-comparison branch: today `_on_deploy_plan` answers `FULL` by releasing
  the lock and calling `_sync_now`, and `_on_sync_scan` then uploads untracked
  and cannot tell when it is done. Instead, a deploy that needs a comparison
  keeps its lock, requests the scan tagged with its token, and routes the report
  back into the deploy: uploads go out through `deploy_upload` (the tracked
  batch), accepted removals go through `deploy_finish`, and `_finish_deploy`
  writes the marker only when the clean conditions above hold. `_send_deploy`
  splits in two (targets from git's changes / targets from a report) so both
  share the guard questions, the log entries and the finish.

## Left to the builder

Layout and wording of the window, the exact label on the Sync button, how the
dirty-tree check is run (off the GUI thread, like the other git calls), and the
tests. There is no test suite in the repo yet; the two scratch repros used to
find the crash (fake `RemoteFS`, real `TransferWorker`) are a good seed for one.
