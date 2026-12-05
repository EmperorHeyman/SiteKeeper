"""Which commits a folder's server has not got - the logic behind the window.

A commit deploy leaves a ``.sitekeeper-deployed`` marker on the server naming
the last commit it put there in full (see :mod:`deploymarker`). Comparing that
commit with this copy's HEAD, for the commits that touched the rule's folder,
says what is missing - and whether deploying is allowed at all.

Reading is separate from judging: the worker reads the marker and the lock
(``deploymarker.read_status``, which takes no lock and writes nothing), and
:func:`compute_status` turns that and git into one :class:`RuleStatus`. It runs
git, so callers use a thread.

Nothing here imports Qt.
"""

from __future__ import annotations

from dataclasses import dataclass

from mysql_runner.transfer import deploymarker, gitwatch, githistory
from mysql_runner.transfer.deploymarker import DeployMarker, LockInfo
from mysql_runner.transfer.githistory import Commit
from mysql_runner.transfer.hashing import DiffStatus

NOT_RECORDED = "not_recorded"  # the server has no marker: nothing is known
UP_TO_DATE = "up_to_date"
BEHIND = "behind"              # the server is at an older commit of this line
BLOCKED = "blocked"            # deploying would roll back or overwrite
LOCKED = "locked"              # a deploy is running, or one died holding it
ERROR = "error"

#: How many commits to list. A server this far behind needs the whole folder
#: compared anyway; the list only has to be readable.
LIST_LIMIT = 500


@dataclass(frozen=True)
class RuleStatus:
    """One on-commit folder against its server."""

    rule_id: str
    name: str
    local: str
    remote: str
    state: str
    head: str = ""
    marker: DeployMarker | None = None
    commits: tuple[Commit, ...] = ()
    reason: str = ""
    #: A lock that may be broken: it is stale, or this computer took it.
    breakable: bool = False
    #: Who held the lock when it was read, and whether it was old enough to
    #: have been left behind. Breaking it later names this holder, so it only
    #: happens if that is still the lock there.
    holder: LockInfo | None = None
    stale: bool = False
    #: There are more commits than ``commits`` lists (it stops at LIST_LIMIT).
    more: bool = False

    @property
    def can_deploy(self) -> bool:
        return self.state in (NOT_RECORDED, BEHIND) or (
            self.state == LOCKED and self.breakable
        )


def comparison_gaps(report) -> str:
    """Why a comparison of the folder cannot be taken as the whole truth, or "".

    A deploy that compared the folder marks the server as being at a commit,
    which is only honest if the comparison saw every file on both sides and
    could judge each one. A walk that stopped at its file limit, paths it could
    not read, and files with nothing to tell them apart by all leave the answer
    "already in step" or "these few files" resting on less than it claims.
    """
    reasons: list[str] = []
    local = getattr(report, "local", None)
    remote = getattr(report, "remote", None)
    for where, shot in (("on this computer", local), ("on the server", remote)):
        if getattr(shot, "truncated", False):
            reasons.append(
                f"the folder has more files than one comparison reads, so some "
                f"{where} were never looked at"
            )
    unread = sum(len(getattr(shot, "errors", ()) or ()) for shot in (local, remote))
    if unread:
        reasons.append(f"{unread} path(s) could not be read")
    statuses = getattr(report, "statuses", None) or {}
    unknown = sum(1 for status in statuses.values() if status == DiffStatus.UNKNOWN)
    if unknown:
        reasons.append(
            f"{unknown} file(s) could not be compared (no checksum or timestamp "
            "to go by)"
        )
    return "; ".join(reasons)


def compute_status(
    *,
    rule_id: str,
    name: str,
    local: str,
    remote: str,
    repo: str,
    read: deploymarker.Status,
) -> RuleStatus:
    """What the server has for one rule. Blocking: runs git."""

    def result(state: str, **extra) -> RuleStatus:
        return RuleStatus(
            rule_id=rule_id, name=name, local=local, remote=remote,
            state=state, **extra,
        )

    if read.error:
        return result(ERROR, reason=read.error)
    if not repo:
        return result(ERROR, reason="This folder is not inside a git repository.")
    gdir = gitwatch.git_dir(repo)
    head = gitwatch.head_commit(gdir) if gdir else ""
    if not head:
        return result(ERROR, reason="This repository has no commits yet.")
    marker = read.marker
    if read.locked:
        holder = read.holder or LockInfo()
        breakable = holder.stale() or holder.by == deploymarker.who()
        return result(
            LOCKED, head=head, marker=marker, reason=holder.describe(),
            breakable=breakable, holder=holder, stale=holder.stale(),
        )
    if marker is None:
        return result(NOT_RECORDED, head=head)

    how = gitwatch.commit_relation(repo, marker.commit, head)
    if how == gitwatch.SAME:
        return result(UP_TO_DATE, head=head, marker=marker)
    if how == gitwatch.FORWARD:
        # One past the limit, only to learn whether there are more.
        commits = githistory.commit_log(
            repo, rev=f"{marker.commit}..{head}", path=local, limit=LIST_LIMIT + 1
        )
        if commits is None:
            return result(
                ERROR, head=head, marker=marker,
                reason="git could not list the commits.",
            )
        if not commits:
            return result(
                UP_TO_DATE, head=head, marker=marker,
                reason="Nothing under this folder has changed since.",
            )
        return result(
            BEHIND, head=head, marker=marker, commits=tuple(commits[:LIST_LIMIT]),
            more=len(commits) > LIST_LIMIT,
        )
    if how == gitwatch.NO_GIT:
        return result(
            ERROR, head=head, marker=marker, reason="git could not be run."
        )
    return result(
        BLOCKED, head=head, marker=marker,
        reason=deploymarker.block_reason(how, marker),
    )
