import os

from mysql_runner.transfer import githistory


def test_rev_range_lists_only_commits_after_the_base(repo):
    c1 = repo.commit({"a.txt": "1"}, "first")
    repo.commit({"a.txt": "2"}, "second")
    repo.commit({"a.txt": "3"}, "third")
    log = githistory.commit_log(repo.path, rev=f"{c1}..HEAD")
    assert [c.subject for c in log] == ["third", "second"]


def test_rev_and_path_limit_the_log_to_one_folder(repo):
    c0 = repo.commit({"site/a.txt": "1", "other/b.txt": "1"}, "base")
    repo.commit({"site/a.txt": "2"}, "site one")
    repo.commit({"other/b.txt": "2"}, "other one")
    repo.commit({"site/a.txt": "3"}, "site two")
    repo.commit({"other/b.txt": "3"}, "other two")
    log = githistory.commit_log(repo.path, rev=f"{c0}..HEAD", path=repo.abs("site"))
    assert [c.subject for c in log] == ["site two", "site one"]


def test_czech_subjects_and_spaces_in_folder_names_survive(repo):
    c0 = repo.commit({"my site/a.txt": "1"}, "base")
    repo.commit({"my site/a.txt": "2"}, "Rezervace 1.1.2: PDF lístky")
    log = githistory.commit_log(repo.path, rev=f"{c0}..HEAD", path=repo.abs("my site"))
    assert [c.subject for c in log] == ["Rezervace 1.1.2: PDF lístky"]


def test_unknown_rev_gives_none(repo):
    repo.commit({"a.txt": "1"}, "first")
    assert githistory.commit_log(repo.path, rev="f" * 40 + "..HEAD") is None


def test_a_rev_that_looks_like_an_option_is_refused(repo):
    # The base commit comes from a file on the server; never let it be a flag.
    repo.commit({"a.txt": "1"}, "first")
    target = os.path.join(repo.path, "planted.txt")
    assert githistory.commit_log(repo.path, rev=f"--output={target}") is None
    assert not os.path.exists(target)


def test_working_tree_changes(repo, tmp_path):
    repo.commit({"site/a.txt": "1", "other/b.txt": "1"}, "base")
    folder = repo.abs("site")
    assert githistory.working_tree_changes(repo.path, folder) == []
    repo.write("site/a.txt", "edited")
    repo.write("site/new.txt", "untracked")
    repo.write("other/b.txt", "edited elsewhere")
    lines = githistory.working_tree_changes(repo.path, folder)
    assert len(lines) == 2
    assert any("a.txt" in line for line in lines) and any("new.txt" in line for line in lines)
    assert not any("b.txt" in line for line in lines)
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    assert githistory.working_tree_changes(str(plain), str(plain)) is None


# ----- what counts as "not the commit" is what the comparison would send -------------------
def test_files_the_folders_rules_leave_out_do_not_make_it_dirty(repo):
    from mysql_runner.transfer.ignore import IgnoreRules

    repo.commit({"site/a.txt": "1"}, "base")
    repo.write("site/notes.tmp", "scratch")      # untracked, but deploy-ignored
    repo.write("site/cache/x.bin", "scratch")    # an untracked folder, deploy-ignored
    rules = IgnoreRules.from_lines(["*.tmp", "cache/"])
    changes = githistory.folder_changes(repo.path, repo.abs("site"), rules)
    assert changes is not None and changes.dirty == []
    assert githistory.working_tree_changes(repo.path, repo.abs("site"), rules) == []
    repo.write("site/new.txt", "would go up")
    dirty = githistory.working_tree_changes(repo.path, repo.abs("site"), rules)
    assert dirty == ["?? new.txt"]                # relative to the folder


def test_gitignored_files_the_comparison_would_send_are_listed_apart(repo):
    from mysql_runner.transfer.ignore import IgnoreRules

    repo.commit({".gitignore": "*.log\nbuild/\n", "site/a.txt": "1"}, "base")
    repo.write("site/debug.log", "x")
    repo.write("site/build/app.js", "x")
    repo.write("site/skip.log.tmp", "x")
    changes = githistory.folder_changes(
        repo.path, repo.abs("site"), IgnoreRules.from_lines(["*.tmp"])
    )
    assert sorted(changes.ignored) == ["build/", "debug.log"]
    assert changes.dirty == []                    # ignored by git is not "uncommitted"
    # The folder's own rules leaving them out takes them off the list.
    quiet = githistory.folder_changes(
        repo.path, repo.abs("site"), IgnoreRules.from_lines(["*.log", "build/", "*.tmp"])
    )
    assert quiet.ignored == [] and quiet.dirty == []


def test_a_staged_rename_is_one_change_and_names_the_new_path(repo):
    repo.commit({"site/old name.txt": "1"}, "base")
    repo.git("mv", "site/old name.txt", "site/new name.txt")
    dirty = githistory.working_tree_changes(repo.path, repo.abs("site"))
    assert dirty == ["R  new name.txt"]


def test_the_whole_repository_as_the_folder(repo):
    repo.commit({"a.txt": "1"}, "base")
    repo.write("b.txt", "new")
    assert githistory.working_tree_changes(repo.path, repo.path) == ["?? b.txt"]
