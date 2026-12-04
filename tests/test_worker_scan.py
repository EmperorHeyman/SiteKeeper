"""The tool channel: every scan answers, and says which folder it was for."""
import threading

from fakes import MemFS
from mysql_runner.transfer import deploymarker as dm
from mysql_runner.transfer import hashing
from mysql_runner.transfer import worker as w
from mysql_runner.transfer.base import TransferError


def wait(qapp, event, seconds=10.0):
    """Signals from the job's thread are queued to this thread: pump them."""
    import time

    end = time.time() + seconds
    while time.time() < end:
        qapp.processEvents()
        if event.wait(0.02):
            return True
    return False


def listen(worker):
    heard = {"failed": [], "result": []}
    event = threading.Event()

    def failed(kind, message):
        heard["failed"].append((kind, message))
        event.set()

    def result(kind, payload):
        heard["result"].append((kind, payload))
        event.set()

    worker.tool_failed.connect(failed)
    worker.tool_result.connect(result)
    return heard, event


def test_an_unexpected_exception_in_a_tool_job_is_still_reported(qapp):
    worker = w.TransferWorker()
    worker._tool_connection = lambda: object()
    heard, event = listen(worker)

    def job(fs):
        raise RuntimeError("kaput")

    worker._run_tool("sync_scan", job)
    assert wait(qapp, event), "a job that blew up never answered"
    assert heard["failed"] == [("sync_scan", "kaput")]
    assert worker._tool_busy == ""


def test_a_scan_that_fails_names_its_rule(qapp, monkeypatch):
    worker = w.TransferWorker()
    worker._tool_connection = lambda: object()

    def boom(*args, **kwargs):
        raise TransferError("server dropped")

    monkeypatch.setattr(hashing, "snapshot_local", boom)
    heard, event = listen(worker)
    worker.request_sync_scan("C:/local", "/remote", True, None, "r1")
    assert wait(qapp, event)
    assert heard["failed"] == []
    kind, payload = heard["result"][0]
    assert kind == "sync_scan"
    assert payload == {"rule_id": "r1", "error": "server dropped"}


def test_a_scan_refused_as_busy_names_its_rule(qapp):
    worker = w.TransferWorker()
    worker._tool_busy = "sync_scan"
    heard, _ = listen(worker)
    worker.request_sync_scan("C:/local", "/remote", True, None, "r2")
    assert heard["failed"] == []
    kind, payload = heard["result"][0]
    assert kind == "sync_scan" and payload["rule_id"] == "r2"
    assert payload["busy"] is True and "busy" in payload["error"].lower()


def test_deploy_gate_breaks_only_the_lock_that_was_seen(qapp):
    worker = w.TransferWorker()
    worker._spec = object()
    fs = MemFS()
    theirs = dm.LockInfo(by="colleague @ pc", at=dm.now_iso(), session="s-other", commit="c" * 40)
    dm.open_gate(fs, "/site", theirs)
    worker._run_ops = lambda label, job, **kw: job(fs)
    gates = []
    worker.deploy_gate_ready.connect(lambda token, gate: gates.append(gate))
    seen = dm.LockInfo(by="me @ pc", at="2020-01-01T00:00:00Z", session="s-old")
    worker.deploy_gate(
        "t", {"root": "/site", "lock": dm.my_lock("a" * 40), "break_lock": True, "break_expect": seen}
    )
    assert not gates[0].locked and gates[0].holder.by == "colleague @ pc"
    assert "/site/.sitekeeper-lock" in fs.dirs
