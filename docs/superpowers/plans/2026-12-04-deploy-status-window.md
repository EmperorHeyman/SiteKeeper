# Deploy Status Window Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A window that lists, per on-commit folder, which commits the server doesn't have, with a one-click Deploy; a folder the server has no marker for is deployed by a full comparison that records HEAD when it finishes clean.

**Architecture:** The server's `.sitekeeper-deployed` marker says what it is at. A new lock-free worker read returns marker + lock; a pure module (`deploystatus.py`) turns that plus git into a `RuleStatus`; a dialog shows them; the Deploy button enters the existing `FileManagerTab._begin_deploy` pipeline. That pipeline's `FULL` branch is rebuilt so the comparison runs under the deploy lock as a tracked batch and the marker is written on a clean finish.

**Tech Stack:** Python 3.10, PyQt6 6.8, paramiko (not touched), git CLI, pytest 9 (new, dev only).

**Spec:** `docs/superpowers/specs/2026-12-04-deploy-status-design.md`

## Global Constraints

- Option A (chosen by the user): no marker -> Deploy compares the whole folder under the deploy lock and, on a clean finish, writes the marker at HEAD.
- "Clean" = every upload landed (nothing failed, kept, unsent, cancelled) AND no accepted removal left undone AND none declined AND `git status --porcelain -- <rule folder>` is empty (untracked included). Git unable to answer = not clean. A dirty deploy still runs; it only withholds the marker and says why.
- Never write a marker claiming more than the server has.
- Reading status never takes the deploy lock and never writes to the server.
- "Not deployed" counts only commits touching the rule's folder: `git log <marker>..HEAD -- <folder>`.
- No "deploy an older commit", no "deploy anyway" in the window. Plain "Sync now" and on-save sync are unchanged.
- Automatic commit deploys with no marker also do the full comparison, once per folder (design call 1).
- Entry point is the Sync button's menu ("Deploy status…"); the button text carries a count. No new status-bar widget.
- The deploy pipeline's production guard and removal confirmation still apply to deploys started from the window.
- Commits: only when the user has said to commit (they have not yet). Messages are plain subject + body.
- Run tests with `python -m pytest tests -q` from the repo root. Python is 3.10; do not use 3.11+ syntax.

## Review Focus

1. A rule whose folder is a subfolder of the repository: commits elsewhere in the repo must not count, and the folder must not show as behind because the repo moved. (Task 4 test.)
2. Non-ASCII commit subjects and paths with spaces (this repo's own history has Czech subjects). (Tasks 2 and 4 tests.)
3. No repository, or a repository with no commits yet: ERROR, Deploy disabled, nothing raised. (Task 4 test.)
4. The comparison fails to start, fails, or its connection drops while a deploy-driven scan is pending: the lock is released and nothing hangs; a late result for an abandoned deploy is ignored. (Task 5 tests.)
5. Two refreshes overlapping (Refresh clicked as a commit lands): a stale answer must not overwrite a newer one. (Task 7 test.)

---

## File structure

| File | Responsibility |
|---|---|
| `tests/conftest.py`, `tests/fakes.py`, `tests/gitrepo.py` (new) | pytest setup, in-memory server, temp git repos, a `MagicMock`-self helper for tab methods |
| `mysql_runner/transfer/githistory.py` (modify) | `commit_log(rev=)`, `working_tree_changes` |
| `mysql_runner/transfer/deploymarker.py` (modify) | `Status`, `peek_lock`, `read_status`; `decide` FIRST -> FULL |
| `mysql_runner/transfer/deploystatus.py` (new, no Qt) | `RuleStatus`, `compute_status` |
| `mysql_runner/ui/deploy_status_dialog.py` (new) | the window |
| `mysql_runner/transfer/worker.py` (modify) | `deploy_status` slot + `deploy_status_ready` signal |
| `mysql_runner/ui/file_manager_tab.py` (modify) | comparison-under-lock pipeline; window wiring; button count |
| `CHANGELOG.md` (modify) | Fixed + Added under Unreleased |

The crash fix itself (`expanded` replacing the shadowing `batch` loop variable in `TransferWorker._upload_groups`) is already in the working tree, uncommitted; Task 1 pins it with tests.

---

### Task 1: Test harness and crash regression

**Files:**
- Create: `tests/conftest.py`, `tests/fakes.py`, `tests/test_upload_groups.py`, `requirements-dev.txt`
- Modify: none (the fix in `mysql_runner/transfer/worker.py` is already present)

**Interfaces:**
- Produces (`tests/fakes.py`, used by every later task):
  - `class MemFS` - in-memory server: attrs `files: dict[str, bytes]`, `dirs: set[str]` (starts `{"/", "/site"}`); methods `join` (static, `RemoteFS.join`), `replace` (= `RemoteFS.replace`, non-atomic fallback), `supports(cap) -> False`, `makedirs`, `makedirs_many`, `mkdir` (raises `TransferError` if present), `listdir` (entries with `.name`, `.is_dir`; raises `TransferError` if missing), `stat`, `read_range`, `upload(local, remote, *a, **k)`, `remove`, `rmdir` (raises if not empty), `rename` (raises if target exists). Lift it from the scratch repro used to find the crash.
  - `class FakePool` - `submitted: list`, `clear_finished(keep_failed=False)`, `submit(jobs)`, `stats() -> {}`.
  - `def tab_stub(**attrs) -> MagicMock` - a `MagicMock` standing in for `self`; `def bind(stub, cls, *names)` sets `stub.<name> = functools.partial(cls.<name>, stub)` so real methods run against it.
- `tests/conftest.py`: sets `os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")` before any Qt import; session fixture `qapp` returning the `QApplication` instance.

- [ ] **Step 1:** Create `requirements-dev.txt` containing `-r requirements.txt` and `pytest>=8`. Create `conftest.py` and `fakes.py` per Interfaces.
- [ ] **Step 2: Write the failing tests** in `tests/test_upload_groups.py`. Each builds `w.TransferWorker()`, sets `worker._ensure_session = lambda: MemFS()` and `worker._ensure_pool = lambda: pool`, writes two real temp files, and calls `worker._upload_groups(([("/site", sources)], None, "git"), "/site", True, **kw)`:
  - `test_commit_deploy_registers_its_files_under_the_token`: `batch="tok1"` -> `list(worker._batches) == ["tok1"]` and `len(pool.submitted) == 2`.
  - `test_ordinary_upload_registers_no_batch`: no `batch` -> `worker._batches == {}` and 2 jobs submitted.
  - `test_finished_files_report_the_batch_once`: set each submitted item's `state = JobState.DONE` and call `worker._on_pool_item(item)`; a connected `deploy_batch_done` collected exactly one `("tok1", summary)` with `summary["done"] == 2` and empty `failed/kept/unsent`, `cancelled is False`, `error == ""`; `worker._batches` and `worker._batch_of` empty afterwards.
  - `test_a_failed_file_is_reported_in_the_batch`: one item `FAILED` with `error="boom"` -> `"boom" in summary["failed"][0]`.
- [ ] **Step 3: Verify they pin the bug.** `git stash push -- mysql_runner/transfer/worker.py`, run `python -m pytest tests/test_upload_groups.py -q` -> expect the first two to FAIL with `TypeError: unhashable type: 'list'`; `git stash pop`.
- [ ] **Step 4: Run with the fix:** `python -m pytest tests/test_upload_groups.py -q` -> `4 passed`.
- [ ] **Step 5: Commit** (only if the user has asked): `git add tests requirements-dev.txt mysql_runner/transfer/worker.py` -> message "Fix every upload crashing: batch loop variable shadowed the deploy token".

---

### Task 2: Git helpers

**Files:**
- Create: `tests/gitrepo.py`, `tests/test_githistory.py`
- Modify: `mysql_runner/transfer/githistory.py` (`commit_log`, plus one new function)

**Interfaces:**
- Produces:
  - `commit_log(repo: str, *, limit: int = DEFAULT_LIMIT, path: str = "", skip: int = 0, rev: str = "") -> list[Commit] | None` - `rev` (e.g. `"abc..HEAD"`) is passed to `git log` before the `--` pathspec; None when git fails (bad rev included).
  - `working_tree_changes(repo: str, folder: str) -> list[str] | None` - the `git status --porcelain --untracked-files=normal -- <folder>` lines; `[]` means clean; None when git cannot answer.
  - `tests/gitrepo.py`: `class Repo` with `path: str`, `commit(files: dict[str, str], message: str) -> str` (writes files, `git add -A`, commits with `-c user.name=test -c user.email=test@example.com`, returns the full sha), `head() -> str`; fixture `repo` in `conftest.py` returning `Repo(tmp_path / "repo")` after `git init`.

- [ ] **Step 1: Write the failing tests** in `tests/test_githistory.py`:
  - `test_rev_range_lists_only_commits_after_the_base`: three commits; `[c.subject for c in commit_log(repo.path, rev=f"{c1}..HEAD")] == ["third", "second"]`.
  - `test_rev_and_path_limit_the_log_to_one_folder`: commits touching `site/` and `other/` alternately; with `path=<absolute path of site>` only `site/` commits appear.
  - `test_czech_subjects_and_spaces_in_folder_names_survive`: folder `my site`, subject `Rezervace 1.1.2: PDF lístky`; the subject comes back unchanged.
  - `test_unknown_rev_gives_none`: `commit_log(repo.path, rev="f"*40 + "..HEAD") is None`.
  - `test_working_tree_changes`: clean -> `[]`; after editing a tracked file and adding an untracked one under the folder -> two lines; a change in a sibling folder is not listed; a plain temp dir with no repo -> `None`.
- [ ] **Step 2:** Run `python -m pytest tests/test_githistory.py -q` -> FAIL (`commit_log() got an unexpected keyword argument 'rev'`).
- [ ] **Step 3: Implement.** In `commit_log` add `rev` to the git args between the `--pretty` option and the `--` pathspec. Add `working_tree_changes` beside it using the module's `_run` (30 s timeout), splitting stdout into non-empty lines decoded as utf-8 with `errors="replace"`.
- [ ] **Step 4:** Run `python -m pytest tests/test_githistory.py -q` -> all pass.
- [ ] **Step 5: Commit** (only if asked): "githistory: log a revision range; list uncommitted changes under a folder".

---

### Task 3: Marker status read and the first-deploy decision

**Files:**
- Create: `tests/test_deploymarker.py`
- Modify: `mysql_runner/transfer/deploymarker.py`

**Interfaces:**
- Consumes: `tests/fakes.MemFS` (Task 1).
- Produces in `deploymarker`:
  - `@dataclass class Status`: `marker: DeployMarker | None = None`, `locked: bool = False`, `holder: LockInfo | None = None` (set when locked; `LockInfo()` when the owner file is missing), `error: str = ""`.
  - `peek_lock(fs: RemoteFS, root: str) -> LockInfo | None` - None when there is no lock folder.
  - `read_status(fs: RemoteFS, root: str) -> Status` - never raises; reads marker then lock; **never creates, writes or removes anything**; a marker that is there but unreadable gives `error` (as `open_gate` does) and nothing else.
  - `decide(how, *, marker, old, force=False)`: `FIRST` now returns `(FULL, "")` regardless of `old`. `UNGATED` and `NO_GIT` keep `(DEPLOY, old) if old else (FULL, "")`. Update the docstring's last comment accordingly.

- [ ] **Step 1: Write the failing tests** in `tests/test_deploymarker.py`:
  - Regression of the whole life (lifted from the scratch repro): `test_gate_then_close_writes_the_marker_and_releases_the_lock`, `test_a_second_deploy_is_refused_while_the_first_holds_the_lock` (holder `session == "s-one"`, `by == dm.who()`), `test_the_next_marker_replaces_the_old_one_through_the_base_replace` (no `.tmp-` leftovers).
  - `test_read_status_reports_the_marker_and_no_lock`; `test_read_status_reports_a_held_lock_and_its_holder` (holder fields round-trip); `test_read_status_with_unsigned_lock_gives_an_empty_holder` (lock dir, no owner file -> `holder == LockInfo()`); `test_read_status_reports_an_unreadable_marker_as_error` (MemFS subclass whose `read_range` raises `TransferError` while `stat` succeeds -> `"could not be read" in status.error`); `test_read_status_never_takes_the_lock` (`"/site/.sitekeeper-lock" not in fs.dirs` afterwards, `fs.files` unchanged).
  - `test_decide_first_deploy_compares_everything`: `decide(dm.FIRST, marker=None, old="abc1234") == (dm.FULL, "")`; `test_decide_ungated_keeps_the_diff_from_old`: `decide(dm.UNGATED, marker=None, old="abc1234") == (dm.DEPLOY, "abc1234")` and with `old=""` -> `(dm.FULL, "")`.
- [ ] **Step 2:** Run `python -m pytest tests/test_deploymarker.py -q` -> the `read_status`/`FIRST` tests FAIL, the three regression tests pass.
- [ ] **Step 3: Implement** per Interfaces. `peek_lock` is `listdir(lock_path)` succeeding = present, owner via `read_small(fs, owner_path(root))` parsed with `LockInfo.from_text`, a failed owner read giving `LockInfo()`.
- [ ] **Step 4:** Run `python -m pytest tests -q` -> all pass.
- [ ] **Step 5: Commit** (only if asked): "deploymarker: read marker and lock without taking it; first deploy compares the folder".

---

### Task 4: Status logic

**Files:**
- Create: `mysql_runner/transfer/deploystatus.py`, `tests/test_deploystatus.py`

**Interfaces:**
- Consumes: `deploymarker.Status/DeployMarker/LockInfo/block_reason/who`, `gitwatch.find_repo/git_dir/head_commit/commit_relation` and its constants, `githistory.commit_log/Commit` (Tasks 2, 3).
- Produces (`deploystatus.py`, no Qt):
  - state constants `NOT_RECORDED = "not_recorded"`, `UP_TO_DATE = "up_to_date"`, `BEHIND = "behind"`, `BLOCKED = "blocked"`, `LOCKED = "locked"`, `ERROR = "error"`.
  - `@dataclass(frozen=True) class RuleStatus`: `rule_id: str`, `name: str`, `local: str`, `remote: str`, `state: str`, `head: str = ""`, `marker: DeployMarker | None = None`, `commits: tuple[Commit, ...] = ()`, `reason: str = ""`, `breakable: bool = False`; property `can_deploy -> bool` = `state in (NOT_RECORDED, BEHIND) or (state == LOCKED and breakable)`.
  - `compute_status(*, rule_id: str, name: str, local: str, remote: str, repo: str, read: deploymarker.Status) -> RuleStatus` - blocking (runs git); callers use a thread. Order: `read.error` -> ERROR; no `repo` -> ERROR "not inside a git repository"; HEAD unresolvable -> ERROR "no commits yet"; `read.locked` -> LOCKED with `reason=(read.holder or LockInfo()).describe()` and `breakable = holder.stale() or holder.by == deploymarker.who()`; no marker -> NOT_RECORDED; else `commit_relation`: SAME -> UP_TO_DATE; FORWARD -> `commit_log(repo, rev=f"{marker.commit}..{head}", path=local, limit=500)` (None -> ERROR "git could not list the commits"; empty -> UP_TO_DATE with reason "nothing under this folder has changed since"; else BEHIND newest first); NO_GIT -> ERROR "git could not be run"; any other relation -> BLOCKED with `deploymarker.block_reason(relation, marker)`.

- [ ] **Step 1: Write the failing tests** (`tests/test_deploystatus.py`, using the `repo` fixture and `Status` values built by hand):
  - `test_no_marker_is_not_recorded_and_deployable` (`head == repo.head()`, `can_deploy`).
  - `test_marker_at_head_is_up_to_date`.
  - `test_marker_behind_head_lists_the_commits_newest_first` (`[c.subject ...] == ["third", "second"]`, state BEHIND, `can_deploy`).
  - `test_commits_elsewhere_in_the_repo_do_not_count` (rule folder `site/` inside the repo; commits only under `other/` since the marker -> UP_TO_DATE, reason contains "nothing under this folder").
  - `test_commits_in_the_folder_count_but_not_those_outside` (mixed -> only the `site/` ones).
  - `test_czech_subject_and_spaces_in_the_folder_path` (folder `my site`).
  - `test_server_ahead_of_this_copy_is_blocked` (marker = a later commit, HEAD reset to the earlier: `git reset --hard` in the temp repo -> BLOCKED, reason startswith "The server is already at a newer commit", not `can_deploy`).
  - `test_marker_unknown_to_this_repo_is_blocked` (`"f"*40` -> BLOCKED, reason contains "not in your copy").
  - `test_fresh_foreign_lock_is_locked_and_not_breakable`; `test_stale_lock_is_breakable` (holder `at` older than `STALE_AFTER`); `test_lock_taken_on_this_machine_is_breakable` (`holder.by == dm.who()`); `test_unsigned_lock_is_breakable`. Breakable ones have `can_deploy`.
  - `test_read_error_is_an_error`, `test_no_repository_is_an_error`, `test_repository_without_commits_is_an_error` (each: `state == ERROR`, `not can_deploy`, nothing raised).
- [ ] **Step 2:** Run -> FAIL (`ModuleNotFoundError: mysql_runner.transfer.deploystatus`).
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4:** Run `python -m pytest tests -q` -> all pass.
- [ ] **Step 5: Commit** (only if asked): "deploystatus: which commits a folder's server has not got".

---

### Task 5: The full comparison under the deploy lock

The biggest change. Today `_on_deploy_plan` answers `FULL` by releasing the lock and calling `_sync_now`, whose `_on_sync_scan` uploads untracked and never learns whether it landed. After this task a deploy that needs a comparison keeps its lock, runs the scan tagged with its token, sends the difference as the tracked batch, and marks only on a clean finish.

**Files:**
- Create: `tests/test_deploy_compare.py`
- Modify: `mysql_runner/ui/file_manager_tab.py` (`_Deploy`, `__init__`, `_sync_now`, `_plan_deploy`, `_on_deploy_plan`, `_send_deploy`, `_finish_deploy`, `_on_deploy_finished`, `_close_deploy`, `_abandon_deploys`, `_on_sync_scan`, `_on_sync_scan_failed`)

**Interfaces:**
- Consumes: `githistory.working_tree_changes`; `deploymarker.decide` (FIRST -> FULL, Task 3); `tests/fakes.tab_stub/bind` (Task 1).
- Produces:
  - `_Deploy` gains `markable: bool = True`, `unmarked: str = ""` (why the marker is withheld), `compared: bool = False`; `again()` resets all three to defaults.
  - `FileManagerTab._deploy_scans: dict[str, str]` (rule id -> deploy token), created in `__init__` beside `_deploys`.
  - `_sync_now(self, rule) -> bool` - True only when a scan was actually requested; every early return is False. Existing callers ignore the value.
  - `_plan_deploy`'s worker thread adds `"dirty": list[str] | None` to the plan dict: `githistory.working_tree_changes(repo, folder)` when the comparison will be needed (`action == FULL`, or `action == DEPLOY and changes is None`), else `[]`; `folder = rule.local` captured on the GUI thread.
  - `_on_deploy_plan`: for the comparison case set `deploy.markable = (dirty == [])` and `deploy.unmarked` to `f"there are uncommitted changes in {rule.local}; commit or stash them and deploy again"` (dirty non-empty) or `"git could not say whether the folder has uncommitted changes"` (None); then `self._compare_for_deploy(deploy, rule)`. The old "release the lock and `_sync_now`" branch is removed.
  - `_compare_for_deploy(self, deploy: _Deploy, rule: SyncRule) -> None` - sets `deploy.compared = True`, `_deploy_scans[rule.id] = deploy.token`, outcome "comparing the whole folder with the server…"; if `_sync_now(rule)` is False: drop the `_deploy_scans` entry and `_finish_deploy(deploy, "could not start the comparison", kind="failed")` (releases the lock).
  - `_report_targets(self, rule, report) -> tuple[list[str], list[str]]` - (local files to upload that exist, remote removals; `[]` when `not rule.delete_remote`), extracted from `_on_sync_scan` and used by it and by `_on_deploy_scan`.
  - `_on_deploy_scan(self, token: str, rule: SyncRule | None, report: object) -> None` - unknown token: return. `rule is None` or `report is None`: `_finish_deploy(deploy, "the comparison returned nothing", kind="failed")`. Else `self._send_targets(deploy, rule, *self._report_targets(rule, report))`.
  - `_send_targets(self, deploy, rule, uploads: list[str], removals: list[str]) -> None` - everything `_send_deploy` does after computing targets (nothing-to-send finish with `mark=True`, production guard, bulk-removal confirmation, log entries, `_deploy_upload_requested.emit`). `_send_deploy(deploy, rule, changes)` becomes: targets from `_commit_targets`, drop removals if `not rule.delete_remote`, call `_send_targets`. The nothing-to-send outcome reads "already in step with the server" when `deploy.compared`, else the existing "nothing in the commit touches this folder".
  - `_finish_deploy`: marker is built only `if mark and deploy.lock_held and deploy.markable`.
  - `_on_deploy_finished`: when `outcome is None`, no failures/error, and `deploy.lock_held and deploy.unmarked and not closed.marker_written`, outcome is `f"{sent} - not marked: {deploy.unmarked}"` with kind `"info"` (placed before the `not deploy.complete` branch).
  - `_on_sync_scan`: after discarding from `_sync_running`/`_sync_retries`, `token = self._deploy_scans.pop(rule_id, None)`; if set, `self._on_deploy_scan(token, rule, payload.get("report")); return` before the existing rule/report guard.
  - `_on_sync_scan_failed`: in the non-retry branch, a rule with a `_deploy_scans` entry pops it and finishes that deploy as failed with the message; the retry branch leaves the entry in place.
  - `_close_deploy` removes any `_deploy_scans` entry holding the closed token; `_abandon_deploys` clears `_deploy_scans`.

- [ ] **Step 1: Write the failing tests** in `tests/test_deploy_compare.py`. Each uses `tab_stub(...)` with the `_deploys`, `_deploy_scans`, `_activity()` etc. attributes it needs and `bind(...)` for the real methods under test; a small `make_deploy(**kw) -> _Deploy` and `make_rule()` build fixtures.
  - `test_first_deploy_runs_the_comparison_under_the_lock`: `_on_deploy_plan` with `{"action": "full", "how": "first", "dirty": [], ...}` -> `stub._compare_for_deploy` called once with `(deploy, rule)`, `stub._finish_deploy` not called, `deploy.markable is True`.
  - `test_dirty_tree_withholds_the_marker_but_still_compares`: `dirty=[" M a.php"]` -> `markable is False`, `"uncommitted" in deploy.unmarked`, compare still called.
  - `test_git_unable_to_say_withholds_the_marker`: `dirty=None` -> `markable is False`.
  - `test_failure_to_start_the_scan_releases_the_lock`: `_compare_for_deploy` with `stub._sync_now.return_value = False` -> `_finish_deploy` called with `kind="failed"`; `stub._deploy_scans == {}`.
  - `test_scan_report_with_files_goes_out_as_the_tracked_batch`: `_on_deploy_scan` with `_report_targets` returning `(["C:/x/a.php"], [])` -> `stub._deploy_upload_requested.emit` called with the deploy's token as first argument.
  - `test_nothing_to_send_after_a_comparison_marks_when_clean`: `_send_targets(deploy(compared=True), rule, [], [])` -> `_finish_deploy` called with `mark=True` and an outcome containing "already in step".
  - `test_marker_is_withheld_when_the_deploy_is_not_markable`: real `_finish_deploy(deploy(markable=False, lock_held=True, remote="/site"), None, mark=True)` -> the dict emitted on `_deploy_finish_requested` has `marker is None` and `release is True`.
  - `test_scan_failure_releases_the_deploy_lock`: `_on_sync_scan_failed("boom")` with `_sync_running={rid}`, `_deploy_scans={rid: token}`, `"boom"` not "busy" -> `_finish_deploy` called with `kind="failed"` and an outcome containing "boom".
  - `test_a_busy_scan_failure_keeps_the_deploy_waiting`: message "busy" -> `_deploy_scans` entry kept, `_finish_deploy` not called.
  - `test_late_scan_for_an_abandoned_deploy_is_ignored`: `_on_deploy_scan("gone", rule, report)` with `_deploys == {}` -> no `_send_targets` call, nothing emitted.
  - `test_abandoning_deploys_clears_pending_scans`.
- [ ] **Step 2:** Run `python -m pytest tests/test_deploy_compare.py -q` -> FAIL (`AttributeError` on the new methods).
- [ ] **Step 3: Implement** per Interfaces, working top to bottom through the list. Keep `_activity_events`/log-entry behavior: the deploy's own `deploy.entry` carries the whole story, so the comparison no longer hands its entry to `_activity_events`.
- [ ] **Step 4:** Run `python -m pytest tests -q` -> all pass; `python -m py_compile mysql_runner/ui/file_manager_tab.py` -> no output.
- [ ] **Step 5: Commit** (only if asked): "Commit deploys: a full comparison runs under the lock and marks when clean".

---

### Task 6: The window

**Files:**
- Create: `mysql_runner/ui/deploy_status_dialog.py`, `tests/test_deploy_status_dialog.py`

**Interfaces:**
- Consumes: `deploystatus.RuleStatus` and the state constants (Task 4); `mysql_runner.ui.theme` as `GitHistoryDialog` does (`objectName`s `"title"`, `"hint"`, `"primary"`).
- Produces `class DeployStatusDialog(QDialog)`:
  - signals `deploy_requested = pyqtSignal(str, bool)` (rule id, break_lock), `refresh_requested = pyqtSignal()`.
  - `__init__(self, dark: bool = False, parent=None)`; non-modal, titled "Deploy status".
  - `set_loading(self) -> None` - shows "Reading what the servers have…", all Deploy buttons disabled.
  - `set_statuses(self, statuses: list[RuleStatus]) -> None` - rebuilds one section per rule: heading `"{name} → {remote}"`; a state line; for BEHIND a small `QTreeWidget` of commits (short sha, subject, who, when); one Deploy button. Empty list -> "No folder is set to deploy on commit."
  - `set_deploying(self, rule_ids: set[str]) -> None` - those rules' buttons disabled and labelled "Deploying…".
  - Test seams: each state line has `objectName == f"state-{rule_id}"`, each button `f"deploy-{rule_id}"`, each commit list `f"commits-{rule_id}"`.
  - Button/line text: NOT_RECORDED -> line "No record of what this folder is at on the server. Deploying compares everything, then records {head[:8]}.", button "Deploy (compare the whole folder)", enabled. BEHIND -> line "Server is at {marker.describe()}. {n} commit(s) not deployed:", button "Deploy {n} commit(s)" ("Deploy 1 commit"), enabled. UP_TO_DATE -> "Up to date - {marker.describe()}" (or the reason when there is no marker), button disabled. LOCKED breakable -> button "Break the lock and deploy", enabled, line adds "Left by a deploy that did not finish, or another tab is deploying right now."; LOCKED not breakable, BLOCKED, ERROR -> line is `reason`, button "Deploy" disabled with `toolTip == reason`. Enabled buttons emit `deploy_requested(rule_id, break_lock=(state == LOCKED))`.

- [ ] **Step 1: Write the failing tests** (use the `qapp` fixture; build `RuleStatus` values directly):
  - `test_behind_row_lists_commits_and_offers_a_counted_deploy` (two commits -> `commits-r1` has 2 top-level items; button text "Deploy 2 commits", enabled).
  - `test_clicking_deploy_emits_the_rule_id` (`QSignalSpy`-free: connect a list, call `button.click()`, expect `[("r1", False)]`).
  - `test_not_recorded_offers_the_whole_folder_comparison`.
  - `test_up_to_date_blocked_and_error_have_a_disabled_button_with_the_reason_as_tooltip` (parametrize three states).
  - `test_breakable_lock_offers_break_and_deploy_and_emits_break_lock_true`; `test_foreign_fresh_lock_is_disabled`.
  - `test_set_deploying_disables_and_relabels`; `test_set_loading_disables_every_button`; `test_empty_list_says_no_folder_is_set_up`.
  - `test_one_commit_reads_singular` ("Deploy 1 commit").
- [ ] **Step 2:** Run -> FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement** per Interfaces; match `GitHistoryDialog`'s structure (non-modal, `QVBoxLayout`, Close button via `QDialogButtonBox`, a Refresh button emitting `refresh_requested`).
- [ ] **Step 4:** Run `python -m pytest tests -q` -> all pass.
- [ ] **Step 5: Commit** (only if asked): "Deploy status window".

---

### Task 7: Wiring - worker read, tab, entry point, count, refresh

**Files:**
- Modify: `mysql_runner/transfer/worker.py`, `mysql_runner/ui/file_manager_tab.py`, `CHANGELOG.md`
- Create: `tests/test_deploy_status_wiring.py`

**Interfaces:**
- Consumes: Tasks 3-6.
- Produces:
  - `TransferWorker.deploy_status_ready = pyqtSignal(str, object)` (token, `deploymarker.Status`) and slot `@pyqtSlot(str, object) deploy_status(self, token: str, request: object) -> None` - `request` is `{"root": str}`; mirrors `deploy_gate`: no connection or no root -> emits `Status(error=NOT_CONNECTED if root else "No folder.")`; otherwise `self._run_ops("deploy-status", job, on_error=...)` where `job(remote)` emits `deploymarker.read_status(remote, root)` and returns `""`.
  - Tab state, created in `__init__`: `_status_gen: int = 0`, `_status_rules: list[str]` (rule ids of the current refresh, in order), `_status_results: dict[str, RuleStatus]`, `_behind: int = 0`, `_status_timer: QTimer` (single shot, 1000 ms, timeout -> `_refresh_deploy_status`).
  - Tab signals: `_deploy_status_requested = pyqtSignal(str, object)` -> `self._worker.deploy_status` (add to the `outgoing` tuple); `self._worker.deploy_status_ready -> _on_deploy_status_read` (add to `incoming`); `_deploy_status_computed = pyqtSignal(int, object)` connected to `_on_deploy_status_computed` beside `_deploy_plan_ready`.
  - `_request_deploy_status(self) -> None` - restarts `_status_timer`.
  - `_refresh_deploy_status(self) -> None` - no-op unless connected and not closing; rules = `self._sync_rules()` with `rule.mode is SyncMode.ON_COMMIT`; none -> `_behind = 0`, window (if open) `set_statuses([])`, button text refreshed; else `_status_gen += 1`, `_status_rules`/`_status_results` reset, window `set_loading()`, and per rule emit `_deploy_status_requested` with token `f"{gen}:{rule.id}"` and `{"root": rule.remote}`.
  - `_on_deploy_status_read(self, token: str, status: object)` - parse `gen`, `rule_id`; ignore if `gen != _status_gen`, the rule is gone, or `status` is not a `deploymarker.Status`; otherwise run `deploystatus.compute_status(...)` on a daemon thread (repo = `find_repo(rule.local) or ""`) and emit `_deploy_status_computed(gen, result)`.
  - `_on_deploy_status_computed(self, gen: int, result: object)` - ignore stale `gen`; store by `result.rule_id`; when every id in `_status_rules` has answered: `_behind = sum(1 for s in results if s.can_deploy)`, refresh the button text, and `set_statuses` on the window in rule order.
  - `_sync_button_text(self, live: int, behind: int) -> str` - `(0,0)` -> `"Sync  ▾"`, `(3,0)` -> `"Sync (3)  ▾"`, `(3,2)` -> `"Sync (3) · 2 to deploy  ▾"`, `(0,1)` -> `"Sync · 1 to deploy  ▾"`. `_apply_sync_marks` uses it with `self._behind`.
  - `_open_deploy_status(self) -> None` - create/present `DeployStatusDialog` held in `self._dialogs["deploy_status"]` (same stale-widget handling as `_open_git_history`), connect `deploy_requested -> _deploy_from_status`, `refresh_requested -> _refresh_deploy_status`, then `_refresh_deploy_status()`.
  - `_deploy_from_status(self, rule_id: str, break_lock: bool) -> None` - needs `_require_connection()`; resolves the rule and repo (status line message and return when either is missing); `new = gitwatch.head_commit(gitwatch.git_dir(repo))` (message and return if empty); `self._begin_deploy(_Deploy(rule_id=rule.id, repo=repo, old="", new=new, branch=<head ref's last path part or "">, detail="deploy from the status window", break_lock=break_lock))`; then `window.set_deploying({rule.id})` if the window is open.
  - Refresh triggers (all via `_request_deploy_status`): end of `_on_connected`; end of `_close_deploy`; `_on_sync_commit`. Rule changes are covered by the window's Refresh button and the next trigger, by design.
  - `_fill_sync_menu`: `menu.addAction("Deploy status…", self._open_deploy_status)` right after "Git history…", enabled when any rule in `self._sync_rules()` is on-commit; tooltip "Which commits each on-commit folder's server has not got yet, with a one-click deploy".
  - `CHANGELOG.md`, under `## [Unreleased]`: a `### Fixed` section ("Every upload that went through the queue's group path - commit and on-save sync, Sync now, Compare's replace, folder pushes - crashed Sitekeeper since 1.15.0; a commit deploy also left its lock on the server.") and, in the existing `### Added`, a **Deploy status** bullet describing the window, Break the lock and deploy, and that a folder with no record is deployed by a full comparison that records the commit.

- [ ] **Step 1: Write the failing tests** (`tests/test_deploy_status_wiring.py`):
  - Worker: `test_deploy_status_slot_emits_the_status_and_takes_no_lock` (`worker._spec = object()`, `worker._run_ops = lambda label, job, **kw: job(fs)` with a `MemFS` holding a marker file; the connected `deploy_status_ready` got the token and a `Status` with that commit; `"/site/.sitekeeper-lock" not in fs.dirs`); `test_deploy_status_without_a_connection_reports_not_connected` (`_spec = None` -> `Status.error == NOT_CONNECTED`).
  - Tab (stub + `bind`): `test_sync_button_text` (the four cases above); `test_a_stale_generation_is_ignored` (`_status_gen = 2`, token `"1:r1"` -> no thread started / `_deploy_status_computed.emit` not called; and `_on_deploy_status_computed(1, result)` leaves `_status_results` unchanged); `test_the_window_updates_once_every_rule_has_answered` (two rules, first answer -> `set_statuses` not called, second -> called once with both in rule order, `_behind` counts those with `can_deploy`); `test_deploy_from_status_begins_a_deploy_for_head` (a `repo` fixture; `_begin_deploy` called with a `_Deploy` whose `new == repo.head()`, `old == ""`, `break_lock is False`; and `True` is passed through); `test_deploy_from_status_without_a_connection_does_nothing` (`_require_connection` returns False -> `_begin_deploy` not called).
- [ ] **Step 2:** Run `python -m pytest tests/test_deploy_status_wiring.py -q` -> FAIL.
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Full verification.**
  - `python -m pytest tests -q` -> everything passes (expect roughly 60 tests).
  - `python -m py_compile mysql_runner/ui/file_manager_tab.py mysql_runner/ui/deploy_status_dialog.py mysql_runner/transfer/deploystatus.py mysql_runner/transfer/worker.py mysql_runner/transfer/deploymarker.py mysql_runner/transfer/githistory.py` -> no output.
  - `QT_QPA_PLATFORM=offscreen python -c "import mysql_runner.ui.main_window"` -> exits 0 (the whole UI still imports).
- [ ] **Step 5: Manual check, by the user, on the real servers** (not automatable here): restart Sitekeeper from source; open **Sync ▾ ▸ Deploy status…**. Expect `a132_HR` to show a breakable lock ("<user> @ <computer>", this computer) and **Break the lock and deploy**. Clicking it should: break the lock, compare the folder, ask about removals as `Sync now` does, upload the difference, write `/subdomains/hr/.sitekeeper-deployed` at HEAD (only if `a132_HR` has no uncommitted changes), release the lock, and flip the row to "Up to date". Then make one small commit in `a132_HR` and confirm the window shows 1 commit not deployed until the automatic deploy lands, then "Up to date".
- [ ] **Step 6: Commit** (only if asked): "Deploy status: window, lock-free marker read, count on the Sync button".

---

## Self-review

- **Spec coverage:** per-rule status and one-click deploy (Tasks 4, 6, 7); option A including dirty-tree, declined removals, git-unavailable (Task 5, Global Constraints); calls 1-4 (Tasks 3, 5, 7, Global Constraints); the state table (Tasks 4, 6); non-goals respected (no older-commit or force path; `Sync now` untouched). Where the spec left the lock row open ("only where the existing notice offers it") the plan makes the window offer Break the lock under the notice's own condition, because with Deploy disabled the notice is otherwise unreachable.
- **Type consistency:** `RuleStatus.can_deploy/breakable`, `deploy_requested(str, bool)`, `_deploy_from_status(rule_id, break_lock)`, `deploymarker.Status`, `_sync_now -> bool`, `_Deploy.markable/unmarked/compared` are used with the same names in every task that touches them.
- **Known gap:** the comparison pipeline's behavior against a real SFTP server is covered only by an in-memory fake plus the manual check in Task 7 step 5.
