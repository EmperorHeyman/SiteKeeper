"""A commit deploy's token must survive TransferWorker._upload_groups.

Regression: a loop variable named ``batch`` shadowed the deploy token
parameter, so every upload through the group path raised
``TypeError: unhashable type: 'list'`` and, as an unhandled exception in a
Qt slot, aborted the whole app.
"""
import os

import pytest

from fakes import FakePool, MemFS
from mysql_runner.transfer import worker as w
from mysql_runner.transfer.pool import JobState


@pytest.fixture
def submit(qapp, tmp_path):
    """Run _upload_groups for two real files; returns (worker, pool, done)."""

    def run(**kw):
        worker = w.TransferWorker()
        pool = FakePool()
        done = []
        worker.deploy_batch_done.connect(lambda token, summary: done.append((token, summary)))
        worker._ensure_session = lambda: MemFS()
        worker._ensure_pool = lambda: pool
        sources = []
        for name in ("a.php", "b.php"):
            path = os.path.join(str(tmp_path), name)
            with open(path, "w") as handle:
                handle.write("x")
            sources.append((path, False))
        worker._upload_groups(([("/site", sources)], None, "git"), "/site", True, **kw)
        return worker, pool, done

    return run


def test_commit_deploy_registers_its_files_under_the_token(submit):
    worker, pool, _ = submit(batch="tok1")
    assert list(worker._batches) == ["tok1"]
    assert len(pool.submitted) == 2


def test_ordinary_upload_registers_no_batch(submit):
    worker, pool, _ = submit()
    assert worker._batches == {}
    assert len(pool.submitted) == 2


def test_finished_files_report_the_batch_once(submit):
    worker, pool, done = submit(batch="tok1")
    for item in pool.submitted:
        item.state = JobState.DONE
        worker._on_pool_item(item)
    assert len(done) == 1 and done[0][0] == "tok1"
    summary = done[0][1]
    assert summary["done"] == 2
    assert not summary["failed"] and not summary["kept"] and not summary["unsent"]
    assert summary["cancelled"] is False
    assert summary["error"] == ""
    assert worker._batches == {} and worker._batch_of == {}


def test_a_failed_file_is_reported_in_the_batch(submit):
    worker, pool, done = submit(batch="tok2")
    first, second = pool.submitted
    first.state, first.error = JobState.FAILED, "boom"
    worker._on_pool_item(first)
    second.state = JobState.DONE
    worker._on_pool_item(second)
    assert "boom" in done[0][1]["failed"][0]
