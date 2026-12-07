"""Drive a REAL FileManagerTab + REAL TransferWorker through whole deploys.

Only the network edges are faked: the server (MemFS), the upload pool, and the
comparison scan. APPDATA is redirected so no user file is touched. Run by
test_deploy_e2e.py in its own process, because it must set APPDATA before the
app's modules are imported.

Usage: python -I e2e_deploy_script.py <project_root>
"""
import os, sys, tempfile, time, types, traceback

TMP = tempfile.mkdtemp(prefix="sk-e2e-")
os.environ["APPDATA"] = TMP
os.environ["LOCALAPPDATA"] = TMP
os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = sys.argv[1]
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]

from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QTimer
app = QApplication([])

from fakes import MemFS
from gitrepo import Repo
from mysql_runner.storage.models import ConnectionKind, ServerProfile
from mysql_runner.transfer import deploymarker as dm
from mysql_runner.transfer import deploystatus as ds
from mysql_runner.transfer.hashing import FileInfo, TreeSnapshot
from mysql_runner.transfer.pool import JobState
from mysql_runner.transfer.syncrules import SyncMode, SyncRule
from mysql_runner.ui import file_manager_tab as fmt
from mysql_runner.ui.deploy_status_dialog import DeployStatusDialog
from PyQt6.QtWidgets import QLabel, QMessageBox

fmt.FileManagerTab._connect_to_server = lambda self: None  # no real connection

FAILS = []
def check(label, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + label + (f"  [{detail}]" if detail and not ok else ""))
    if not ok: FAILS.append(label)

def pump(cond, timeout=25.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond(): return True
        time.sleep(0.02)
    return False

repo = Repo(os.path.join(TMP, "repo"))
repo.commit({"site/a.php": "1", "site/b.php": "1", "other/x.txt": "1"}, "first")
profile = ServerProfile(label="t", kind=ConnectionKind.SFTP, host="h", username="u")
tab = fmt.FileManagerTab(profile)
rule = tab._sync_store.put(SyncRule(profile_id=profile.id, local=repo.abs("site"),
                                    remote="/site", mode=SyncMode.ON_COMMIT))

fs = MemFS()
worker = tab._worker
worker._spec = object()
worker._ops_connection = lambda: fs
worker._ensure_session = lambda: fs

class CompletingPool:
    def __init__(self): self.submitted = []
    def clear_finished(self, keep_failed=False): pass
    def stats(self): return {}
    def submit(self, jobs):
        for job in jobs:
            self.submitted.append(job)
            job.state = JobState.DONE
            worker._on_pool_item(job)
pool = CompletingPool()
worker._ensure_pool = lambda: pool
tab._connected = True

class Tree: dirs = set()
class CutTree:
    dirs = set(); truncated = True; errors = []
class Report:
    compared_by = "fake"
    local = Tree(); remote = Tree()
    def __init__(self, rels, cut=False):
        self._rels = rels
        if cut: self.local = CutTree()
    def to_upload(self): return list(self._rels)
    def paths(self, status): return []

class SizeReport:
    """What a scan that reads sizes only gives: both sides as real snapshots."""
    compared_by = "size"
    statuses = {}
    def __init__(self):
        self.local = TreeSnapshot(root=repo.abs("site"))
        self.remote = TreeSnapshot(root="/site")
        base = repo.abs("site")
        for here, _dirs, names in os.walk(base):
            for name in names:
                full = os.path.join(here, name)
                rel = os.path.relpath(full, base).replace(os.sep, "/")
                self.local.files[rel] = FileInfo(rel=rel, size=os.path.getsize(full))
        for path, data in fs.files.items():
            if path.startswith("/site/") and "/.sitekeeper-" not in path:
                rel = path[len("/site/"):]
                self.remote.files[rel] = FileInfo(rel=rel, size=len(data))

# What a first deploy does about not knowing what the server holds. The older
# scenarios are about the whole-folder comparison, so they ask for it; the
# scenarios from L on leave it to the tab, which reads sizes and guesses.
FIRST = {"mode": "compare"}
_begin = tab._begin_deploy
def _begin_with_mode(deploy):
    deploy.first_mode = FIRST["mode"]
    _begin(deploy)
tab._begin_deploy = _begin_with_mode

scan_mode = {"mode": "ok", "files": ["a.php", "b.php"]}
hash_flags = []
def on_scan(local, remote, hashes, ignores, rule_id, recursive):
    hash_flags.append(hashes)
    def deliver():
        if not hashes:
            tab._on_sync_scan({"rule_id": rule_id, "report": SizeReport()})
            return
        mode = scan_mode["mode"]
        if mode == "fail":
            tab._on_sync_scan({"rule_id": rule_id, "error": "boom"})
            return
        if mode == "edit":      # somebody keeps typing while the deploy runs
            repo.write("site/a.php", "edited mid-deploy")
        if mode == "commit":    # and somebody commits meanwhile
            repo.commit({"site/b.php": "committed mid-deploy"}, "mid")
        if mode == "steal":     # a colleague breaks the lock and takes it meanwhile
            fs.files["/site/.sitekeeper-lock/owner.txt"] = dm.LockInfo(
                by="colleague @ pc", at=dm.now_iso(), session="s-colleague",
            ).to_text().encode()
        tab._on_sync_scan({"rule_id": rule_id, "report": Report(scan_mode["files"], cut=(mode == "cut"))})
    QTimer.singleShot(0, deliver)
tab._sync_scan_requested.disconnect()
tab._sync_scan_requested.connect(on_scan)

def marker():
    try: return dm.read_marker(fs, "/site")
    except Exception: return None
def lock(): return "/site/.sitekeeper-lock" in fs.dirs
def reset():
    for f in [f for f in fs.files if f.startswith("/site/")]: del fs.files[f]
    fs.dirs.discard("/site/.sitekeeper-lock"); pool.submitted.clear()
def run_deploy(break_lock=False):
    tab._deploy_from_status(rule.id, break_lock)
    ok = pump(lambda: not tab._deploys and not tab._deploy_waiting)
    app.processEvents()
    return ok

try:
    # A. clean tree, server has no marker: full comparison, marker at HEAD
    check("A: deploy finished", run_deploy())
    check("A: both files went through the tracked batch", len(pool.submitted) == 2, str(len(pool.submitted)))
    check("A: marker written at HEAD", marker() is not None and marker().commit == repo.head())
    check("A: lock released", not lock())

    # B. dirty tree: still deploys, but must NOT claim the commit
    reset(); repo.write("site/a.php", "edited, not committed")
    check("B: deploy finished", run_deploy())
    check("B: files still uploaded", len(pool.submitted) == 2)
    check("B: NO marker on a dirty tree", marker() is None)
    check("B: lock released", not lock())
    repo.git("checkout", "--", "site/a.php")

    # C. stale/own lock left by a dead deploy: refused, then broken on request
    reset(); fs.dirs.add("/site/.sitekeeper-lock")
    check("C: refused while locked", run_deploy())
    check("C: nothing uploaded, lock untouched", not pool.submitted and lock())
    check("C: no marker written", marker() is None)
    tab._refresh_deploy_status()
    check("C: status shows the dead deploy's lock as stale and breakable",
          pump(lambda: tab._status_results.get(rule.id) is not None
               and tab._status_results[rule.id].state == ds.LOCKED)
          and tab._status_results[rule.id].breakable and tab._status_results[rule.id].stale)
    asked = []
    def answer(value):
        def question(*a, **k):
            asked.append(a[1] if len(a) > 1 else "")
            return value
        QMessageBox.question = staticmethod(question)
    answer(QMessageBox.StandardButton.Yes)
    check("C: break the lock and deploy", run_deploy(break_lock=True))
    check("C: even a stale lock is broken only after asking", len(asked) == 1, str(asked))
    check("C: marker at HEAD after breaking", marker() is not None and marker().commit == repo.head())
    check("C: lock released", not lock())

    # C2. a FRESH lock of this machine may be a live deploy: the click asks first,
    #     and only breaks the lock that was seen
    reset()
    seen = dm.my_lock(repo.head(), session="s-live")
    def plant(info):
        fs.dirs.add("/site/.sitekeeper-lock")
        fs.files["/site/.sitekeeper-lock/owner.txt"] = info.to_text().encode()
    plant(seen)
    tab._refresh_deploy_status()
    check("C2: a fresh own lock shows as breakable but not stale",
          pump(lambda: tab._status_results.get(rule.id) is not None
               and tab._status_results[rule.id].state == ds.LOCKED)
          and tab._status_results[rule.id].breakable and not tab._status_results[rule.id].stale)
    asked.clear()
    answer(QMessageBox.StandardButton.No)
    tab._deploy_from_status(rule.id, True)
    app.processEvents()
    check("C2: asked, and 'No' started nothing", len(asked) == 1 and not tab._deploys and lock())
    answer(QMessageBox.StandardButton.Yes)
    plant(dm.LockInfo(by="colleague @ pc", at=dm.now_iso(), session="s-colleague", commit=repo.head()))
    check("C2: deploy ended", run_deploy(break_lock=True))
    check("C2: a lock taken since was NOT broken", lock() and b"colleague" in fs.files["/site/.sitekeeper-lock/owner.txt"])
    check("C2: nothing uploaded, no marker", not pool.submitted and marker() is None)
    plant(seen)
    check("C2: the lock that was seen is broken on request", run_deploy(break_lock=True))
    check("C2: ...and the deploy completes", marker() is not None and not lock())

    # G. the tree is edited while the deploy runs: it uploads, but must not mark
    reset(); scan_mode["mode"] = "edit"
    check("G: deploy ended", run_deploy())
    check("G: NO marker after an edit mid-deploy", marker() is None)
    check("G: lock released", not lock())
    repo.git("checkout", "--", "site/a.php")

    # H. a commit lands while the deploy runs: the files sent are not the commit it holds
    reset(); scan_mode["mode"] = "commit"
    check("H: deploy ended", run_deploy())
    check("H: NO marker when HEAD moved mid-deploy", marker() is None)
    check("H: lock released", not lock())

    # I. the comparison could not see every file: it must not mark
    reset(); scan_mode["mode"] = "cut"
    check("I: deploy ended", run_deploy())
    check("I: NO marker after a cut-short comparison", marker() is None)
    check("I: lock released", not lock())
    scan_mode["mode"] = "ok"

    # K. the lock is broken and taken by a colleague mid-deploy: the files that
    #    were on their way still land, but nothing is marked, and the
    #    colleague's lock is not released out from under them
    reset(); scan_mode["mode"] = "steal"
    check("K: deploy ended", run_deploy())
    check("K: NO marker once the lock was lost", marker() is None)
    check("K: the colleague's lock is left alone",
          lock() and b"colleague" in fs.files.get("/site/.sitekeeper-lock/owner.txt", b""))
    fs.files.pop("/site/.sitekeeper-lock/owner.txt", None)
    scan_mode["mode"] = "ok"

    # D. marker behind HEAD: only the commit's files go up (the diff path), not a comparison
    reset(); scan_mode["mode"] = "ok"
    check("D0: a clean deploy puts a marker on the server", run_deploy()
          and marker() is not None and marker().commit == repo.head())
    old_head = repo.head()
    repo.commit({"site/b.php": "2"}, "second")
    pool.submitted.clear()
    scan_mode["mode"] = "ok"
    scans = []
    tab._sync_scan_requested.connect(lambda *a: scans.append(a))
    check("D: deploy finished", run_deploy())
    names = sorted(os.path.basename(j.local) for j in pool.submitted if hasattr(j, "local"))
    check("D: only the changed file uploaded", names == ["b.php"], str(names))
    check("D: no whole-folder comparison was needed", not scans)
    check("D: marker advanced", marker().commit == repo.head())

    # J. a one-off push of one commit into a folder nothing is armed for stays that commit
    other = tab._sync_store.put(SyncRule(profile_id=profile.id, local=repo.abs("other"),
                                         remote="/other", mode=SyncMode.OFF))
    before = repo.head()
    pushed = repo.commit({"other/x.txt": "2"}, "other change")
    pool.submitted.clear(); scans.clear()
    tab._begin_deploy(fmt._Deploy(rule_id=other.id, repo=repo.path, old=before, new=pushed))
    check("J: push finished", pump(lambda: not tab._deploys and not tab._deploy_waiting))
    names = sorted(os.path.basename(j.local) for j in pool.submitted if hasattr(j, "local"))
    check("J: only that commit's file went up", names == ["x.txt"], str(names))
    check("J: no whole-folder comparison", not scans)

    # E. comparison fails: lock released, no marker
    reset(); scan_mode["mode"] = "fail"
    check("E: deploy ended", run_deploy())
    check("E: lock released after a failed comparison", not lock())
    check("E: no marker", marker() is None)
    scan_mode["mode"] = "ok"

    # F. status window against the live fake server
    reset()
    check("F: deploy to a clean slate", run_deploy())
    tab._open_deploy_status()
    window = tab._dialogs["deploy_status"]
    texts = lambda: " | ".join(l.text() for l in window.findChildren(QLabel))
    check("F: window filled in", pump(lambda: "Up to date" in texts()), texts())
    check("F: Sync button count is zero", tab._behind == 0 and "to deploy" not in tab._sync_btn.text(), tab._sync_btn.text())
    repo.commit({"site/a.php": "3"}, "third")
    tab._refresh_deploy_status()
    check("F: a new commit shows up as not deployed", pump(lambda: "1 commit not deployed" in texts()), texts())
    check("F: Sync button counts it", "1 to deploy" in tab._sync_btn.text(), tab._sync_btn.text())
    window.close()

    # L. no marker, nothing said about how to go on: the server's file sizes say
    #    which commit it holds, and only what came after goes up - nothing is read
    FIRST["mode"] = ""
    import subprocess
    def blob(rev, rel):
        return subprocess.run(["git", "-C", repo.path, "show", f"{rev}:site/{rel}"],
                              capture_output=True).stdout
    def put_tree(rev):
        listing = subprocess.run(["git", "-C", repo.path, "ls-tree", "-r", "--name-only", rev, "site/"],
                                 capture_output=True, text=True).stdout.split()
        for name in listing:
            fs.files["/site/" + name[len("site/"):]] = blob(rev, name[len("site/"):])
    repo.commit({"site/l.php": "l"}, "l1")
    held = repo.head()
    repo.commit({"site/l.php": "ll", "site/m.php": "m"}, "l2")
    reset(); put_tree(held); hash_flags.clear(); pool.submitted.clear()
    check("L: deploy finished", run_deploy())
    names = sorted(os.path.basename(j.local) for j in pool.submitted if hasattr(j, "local"))
    check("L: only what came after the commit the server holds went up", names == ["l.php", "m.php"], str(names))
    check("L: the scan read sizes, not content", hash_flags == [False], str(hash_flags))
    check("L: marker at HEAD", marker() is not None and marker().commit == repo.head())
    check("L: the marker says how its commit was found", marker() is not None and "by size" in marker().note,
          marker().note if marker() else "")
    check("L: lock released", not lock())

    # L2. the server already holds HEAD: nothing to send, and the marker is written
    reset(); put_tree(repo.head()); pool.submitted.clear()
    check("L2: deploy finished", run_deploy())
    check("L2: nothing uploaded", not pool.submitted, str(len(pool.submitted)))
    check("L2: marker at HEAD", marker() is not None and marker().commit == repo.head())
    check("L2: lock released", not lock())

    # L3. a file edited on the server outside every commit is put right
    reset(); put_tree(repo.head()); pool.submitted.clear()
    fs.files["/site/a.php"] = b"a hot-fix made on the server"
    check("L3: deploy finished", run_deploy())
    names = sorted(os.path.basename(j.local) for j in pool.submitted if hasattr(j, "local"))
    check("L3: the drifted file went up again", names == ["a.php"], str(names))
    check("L3: marker at HEAD", marker() is not None and marker().commit == repo.head())

    # L4. sizes that match no commit: nothing is sent, the lock is let go, no marker,
    #     and the user is asked instead of the whole server being read
    reset(); put_tree(repo.head()); pool.submitted.clear()
    for path in [p for p in fs.files if p.startswith("/site/")]:
        fs.files[path] = b"x" * 977
    check("L4: deploy ended", run_deploy())
    check("L4: nothing was sent", not pool.submitted, str(len(pool.submitted)))
    check("L4: no marker", marker() is None)
    check("L4: lock released", not lock())

    # M. a commit is pushed to a server that has no marker: the server is trusted to
    #    hold everything up to the HEAD before it, so only that commit goes up -
    #    nothing is scanned, nothing is read, and the commit is recorded
    reset(); pool.submitted.clear(); hash_flags.clear(); scans.clear()
    repo.commit({"site/m1.php": "m1"}, "m1")
    before = repo.head()
    put_tree(before)
    pushed = repo.commit({"site/m1.php": "m1 changed", "site/m2.php": "m2"}, "m2")
    tab._begin_deploy(fmt._Deploy(rule_id=rule.id, repo=repo.path, old=before, new=pushed))
    check("M: push finished", pump(lambda: not tab._deploys and not tab._deploy_waiting))
    names = sorted(os.path.basename(j.local) for j in pool.submitted if hasattr(j, "local"))
    check("M: only that commit's files went up", names == ["m1.php", "m2.php"], str(names))
    check("M: the folder was not scanned at all", not hash_flags and not scans, f"{hash_flags} {len(scans)}")
    check("M: marker at the pushed commit", marker() is not None and marker().commit == pushed)
    check("M: the marker says the server was trusted",
          marker() is not None and "taken to be at" in marker().note, marker().note if marker() else "")
    check("M: lock released", not lock())

    # M2. the same commit pushed when the previous HEAD is not known (Deploy status
    #     has none): the sizes are read, as in L
    reset(); pool.submitted.clear(); hash_flags.clear()
    put_tree(before)
    tab._begin_deploy(fmt._Deploy(rule_id=rule.id, repo=repo.path, old="", new=pushed))
    check("M2: finished", pump(lambda: not tab._deploys and not tab._deploy_waiting))
    check("M2: sizes were read, no content", hash_flags == [False], str(hash_flags))
    check("M2: marker at the pushed commit", marker() is not None and marker().commit == pushed)
except Exception:
    traceback.print_exc()
    FAILS.append("exception")

print()
print("ALL PASS" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
sys.stdout.flush()
os._exit(1 if FAILS else 0)
