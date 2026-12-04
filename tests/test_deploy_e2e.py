"""Whole commit deploys through the real tab and worker, in a clean process.

Covers what the stub-based tests cannot: the signals between the tab and the
worker thread, the deploy lock and marker on a fake server, real git, and the
Deploy status window reading all of it back. See e2e_deploy_script.py.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def test_whole_deploys_through_the_real_tab_and_worker():
    done = subprocess.run(
        [sys.executable, "-I", os.path.join(HERE, "e2e_deploy_script.py"), ROOT],
        capture_output=True, text=True, timeout=240,
    )
    report = done.stdout + done.stderr
    assert done.returncode == 0, report
    assert "ALL PASS" in done.stdout, report
    assert "FAIL" not in done.stdout, report
