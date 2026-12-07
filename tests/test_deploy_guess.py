"""A server with no deploy marker is matched to a commit by its file sizes.

The server is a dict of path -> size, what a listing gives and a download never
needs; the repository is a real one. Each commit's files are kept here too, so a
test can say "the server holds exactly what commit N had" without a server.
"""
import os

import pytest

from mysql_runner.transfer import deployguess
from mysql_runner.transfer.deployguess import FOUND, INCONCLUSIVE, NO_GIT, guess_base
from mysql_runner.transfer.ignore import IgnoreRules

from gitrepo import Repo


class Site:
    """A repository whose commits are recorded as {path: bytes}, sizes exact."""

    def __init__(self, path, subfolder=""):
        self.repo = Repo(str(path))
        self.repo.git("config", "core.autocrlf", "false")
        self.subfolder = subfolder
        self.files: dict[str, bytes] = {}
        self.history: list[tuple[str, dict[str, bytes]]] = []

    def commit(self, changes: dict[str, bytes | None]) -> str:
        for rel, data in changes.items():
            full = self.repo.abs(self.prefix + rel)
            if data is None:
                self.files.pop(rel, None)
                if os.path.exists(full):
                    os.remove(full)
                continue
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as handle:
                handle.write(data)
            self.files[rel] = data
        self.repo.git("add", "-A")
        self.repo.git("commit", "-q", "--allow-empty", "-m", f"c{len(self.history) + 1}")
        sha = self.repo.head()
        self.history.append((sha, dict(self.files)))
        return sha

    @property
    def prefix(self) -> str:
        return self.subfolder + "/" if self.subfolder else ""

    @property
    def folder(self) -> str:
        return self.repo.abs(self.subfolder) if self.subfolder else self.repo.path

    def sizes_at(self, sha: str, *, crlf: bool = False) -> dict[str, int]:
        for known, files in self.history:
            if known == sha:
                return {
                    rel: len(data.replace(b"\n", b"\r\n") if crlf else data)
                    for rel, data in files.items()
                }
        raise KeyError(sha)

    def local(self) -> dict[str, int]:
        return {rel: len(data) for rel, data in self.files.items()}

    def guess(self, server, rules=None, **kwargs):
        head = self.repo.head()
        return guess_base(
            self.repo.path, self.folder, head, server, self.local(), rules, **kwargs
        )


def five_commits(tmp_path, subfolder=""):
    site = Site(tmp_path, subfolder)
    commits = [
        site.commit({"index.php": b"<?php // one\n", "lang/en.php": b"en1\n", "a.txt": b"aaaa\n"}),
        site.commit({"index.php": b"<?php // one, then two\n"}),
        site.commit({"lang/en.php": b"en1\nen2\n", "new/page.php": b"page\n"}),
        site.commit({"a.txt": None, "api.php": b"<?php api();\n"}),
        site.commit({"index.php": b"<?php // one, then two, then three\n"}),
    ]
    return site, commits


def test_the_server_is_matched_to_the_commit_it_holds(tmp_path):
    site, c = five_commits(tmp_path)
    guess = site.guess(site.sizes_at(c[2]))
    assert guess.state == FOUND and guess.base == c[2]
    assert guess.stray == 0


def test_the_drift_is_only_what_changed_since_that_commit(tmp_path):
    site, c = five_commits(tmp_path)
    guess = site.guess(site.sizes_at(c[2]))
    # What differs from the local files is exactly what commits 4 and 5 touched.
    assert set(guess.drift) == {"index.php", "api.php"}


def test_a_server_already_at_head_has_nothing_to_send(tmp_path):
    site, c = five_commits(tmp_path)
    guess = site.guess(site.sizes_at(c[4]))
    assert guess.state == FOUND and guess.base == c[4]
    assert guess.drift == []


def test_a_server_that_was_uploaded_from_windows_still_matches(tmp_path):
    # Git's sizes are the LF ones; the server holds CRLF when a Windows checkout
    # uploaded it. Every text file would disagree without the allowance.
    site, c = five_commits(tmp_path)
    guess = site.guess(site.sizes_at(c[2], crlf=True))
    assert guess.state == FOUND and guess.base == c[2]
    assert guess.stray == 0


def test_a_mac_and_a_windows_upload_mixed_still_match(tmp_path):
    site, c = five_commits(tmp_path)
    server = site.sizes_at(c[2])
    server["lang/en.php"] = site.sizes_at(c[2], crlf=True)["lang/en.php"]
    guess = site.guess(server)
    assert guess.state == FOUND and guess.base == c[2]


def test_a_same_size_edit_goes_to_the_older_commit(tmp_path):
    # Commit 2 changes a file without changing its size, so the server cannot
    # say whether it has commit 1 or 2. Taking the older sends commit 2's edit
    # again; taking the newer would skip it for good.
    site = Site(tmp_path)
    first = site.commit({"a.txt": b"aaaa\n", "b.txt": b"b1\n"})
    site.commit({"a.txt": b"bbbb\n"})
    site.commit({"c.txt": b"c1\n"})
    guess = site.guess({"a.txt": 5, "b.txt": 3})
    assert guess.state == FOUND and guess.base == first


def test_files_only_the_server_has_do_not_matter(tmp_path):
    site, c = five_commits(tmp_path)
    server = site.sizes_at(c[2])
    server.update({"downloads/setup.exe": 3_700_000, "temp_err.txt": 0, "qfix.php": 2800})
    guess = site.guess(server)
    assert guess.state == FOUND and guess.base == c[2]


def test_a_file_that_drifted_outside_the_commits_is_sent_again(tmp_path):
    site, c = five_commits(tmp_path)
    for extra in range(3):
        site.commit({"lang/en.php": b"en1\n" + b"x" * (extra + 1)})
    site.commit({"index.php": b"<?php // four\n"})
    head_sizes = site.sizes_at(site.repo.head())
    server = dict(head_sizes)
    # Not touched by the last 3 commits; the server's copy is a hot-fix.
    server["api.php"] = head_sizes["api.php"] + 40
    guess = site.guess(server, window=3)
    assert guess.state == FOUND and guess.base == site.repo.head()
    assert guess.drift == ["api.php"]


def test_a_file_the_server_lacks_is_sent(tmp_path):
    site, c = five_commits(tmp_path)
    server = site.sizes_at(c[4])
    del server["new/page.php"]
    guess = site.guess(server)
    assert guess.state == FOUND
    assert "new/page.php" in guess.drift


def test_the_folder_may_sit_inside_the_repository(tmp_path):
    site, c = five_commits(tmp_path, subfolder="hr")
    # An unrelated file outside the folder changes too, and must not count.
    site.repo.write("README.md", "outside\n")
    site.repo.git("add", "-A")
    site.repo.git("commit", "-q", "-m", "outside")
    head = site.repo.head()
    site.history.append((head, dict(site.files)))
    guess = site.guess(site.sizes_at(c[2]))
    assert guess.state == FOUND and guess.base == c[2]
    assert set(guess.drift) == {"hr/index.php", "hr/api.php"}


def test_ignored_files_are_left_out_of_the_score(tmp_path):
    site = Site(tmp_path)
    first = site.commit({"index.php": b"v1\n", "logs/app.log": b"l\n"})
    site.commit({"index.php": b"version two\n", "logs/app.log": b"longer log\n"})
    # The server's log is nothing like the commit's, and the rules ignore logs/.
    server = {"index.php": len(b"v1\n")}
    guess = site.guess(server, IgnoreRules.from_text("logs/\n"))
    assert guess.state == FOUND and guess.base == first


def test_a_server_that_matches_nothing_is_not_guessed_about(tmp_path):
    site, _ = five_commits(tmp_path)
    server = {rel: size + 777 for rel, size in site.local().items()}
    guess = site.guess(server)
    assert guess.state == INCONCLUSIVE
    assert "match none" in guess.why


def test_a_server_as_old_as_the_window_may_be_older_still(tmp_path):
    site, c = five_commits(tmp_path)
    for n in range(4):
        site.commit({"index.php": b"x" * (50 + n)})
    # The server holds the oldest commit the window covers; there is more history
    # behind it, so "this one" may really be "something older".
    oldest_in_window = site.history[-3][0]
    guess = site.guess(site.sizes_at(oldest_in_window), window=3)
    assert guess.state == INCONCLUSIVE
    assert "older" in guess.why


def test_a_server_from_the_first_commit_of_a_short_history_is_found(tmp_path):
    site, c = five_commits(tmp_path)
    guess = site.guess(site.sizes_at(c[0]))
    assert guess.state == FOUND and guess.base == c[0]


def test_commits_that_changed_nothing_here_give_no_answer(tmp_path):
    site = Site(tmp_path, subfolder="hr")
    site.commit({"index.php": b"one\n"})
    for n in range(3):
        site.repo.write(f"elsewhere{n}.txt", "x\n")
        site.repo.git("add", "-A")
        site.repo.git("commit", "-q", "-m", f"elsewhere {n}")
    guess = guess_base(
        site.repo.path, site.folder, site.repo.head(), {"index.php": 4}, {"index.php": 4},
        None, window=2,
    )
    # Only the folder's own commits are looked at, and one cannot be told from none.
    assert guess.state == INCONCLUSIVE


def test_no_repository_is_an_answer_not_an_exception(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    guess = guess_base(str(plain), str(plain), "a" * 40, {}, {})
    assert guess.state == NO_GIT


def test_progress_is_reported_while_git_runs(tmp_path):
    site, c = five_commits(tmp_path)
    beats = []
    site.guess(site.sizes_at(c[2]), on_progress=lambda: beats.append(1))
    assert len(beats) >= 4


def test_a_huge_history_shrinks_the_window_instead_of_the_lookups(tmp_path, monkeypatch):
    site, c = five_commits(tmp_path)
    monkeypatch.setattr(deployguess, "MAX_LOOKUPS", 12)
    monkeypatch.setattr(deployguess, "MIN_WINDOW", 2)
    guess = site.guess(site.sizes_at(c[4]))
    # 7 files and 5 commits is 35 lookups; the window halves until it fits.
    assert guess.window < 5


def test_a_server_further_back_than_the_first_look_is_found_by_a_wider_one(tmp_path, monkeypatch):
    monkeypatch.setattr(deployguess, "STAGES", (2,))
    site, c = five_commits(tmp_path)
    guess = site.guess(site.sizes_at(c[1]))
    assert guess.state == FOUND and guess.base == c[1]


def test_a_nearby_server_is_settled_by_the_first_look(tmp_path, monkeypatch):
    seen = []
    real = deployguess._attempt

    def spy(*args, **kwargs):
        seen.append(args[7])  # the window of this look
        return real(*args, **kwargs)

    monkeypatch.setattr(deployguess, "_attempt", spy)
    monkeypatch.setattr(deployguess, "STAGES", (4,))
    site, c = five_commits(tmp_path)
    assert site.guess(site.sizes_at(c[3])).base == c[3]
    assert seen == [4]


def test_a_folder_that_syncs_only_its_top_level_ignores_what_is_nested(tmp_path):
    site, c = five_commits(tmp_path)
    server = {rel: size for rel, size in site.sizes_at(c[2]).items() if "/" not in rel}
    guess = site.guess(server, recursive=False)
    # Commit 3 only touched nested files, which this folder never looks at, so
    # it is the same as commit 2 from here - and the older one is the answer.
    assert guess.state == FOUND and guess.base == c[1]
    assert "lang/en.php" not in guess.drift
