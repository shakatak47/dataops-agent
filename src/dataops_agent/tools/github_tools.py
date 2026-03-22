from __future__ import annotations

from datetime import datetime, timedelta, timezone

from github import Github, GithubException
from langchain_core.tools import tool
from loguru import logger
from pydantic import BaseModel

from dataops_agent.config import settings


class CommitSummary(BaseModel):
    sha: str
    short_sha: str
    message: str
    author: str
    timestamp: str
    files_changed: list[str]
    url: str


class CommitsResult(BaseModel):
    repo: str
    path_filter: str | None
    hours_lookback: int
    commits: list[CommitSummary]
    total: int
    error: str | None = None


class FileDiffResult(BaseModel):
    sha: str
    filename: str
    patch: str | None
    additions: int
    deletions: int
    error: str | None = None


@tool
def get_recent_commits(path_filter: str | None = None, hours_lookback: int = 24) -> dict:
    """
    Fetch recent commits to the dbt/data repository.
    Correlates pipeline failures with code changes.

    Args:
        path_filter: Optional path to limit commits to (e.g. 'models/staging').
        hours_lookback: How many hours back to look.
    """
    logger.info(f"[github] get_recent_commits  path={path_filter}  hours={hours_lookback}")
    if not settings.github_token or not settings.github_repo:
        return CommitsResult(
            repo=settings.github_repo or "not_configured",
            path_filter=path_filter, hours_lookback=hours_lookback,
            commits=[], total=0,
            error="GITHUB_TOKEN or GITHUB_REPO not configured in .env",
        ).model_dump()
    try:
        gh = Github(settings.github_token)
        repo = gh.get_repo(settings.github_repo)
        since = datetime.now(timezone.utc) - timedelta(hours=hours_lookback)
        commits = []
        for commit in repo.get_commits(since=since, path=path_filter):
            commits.append(CommitSummary(
                sha=commit.sha,
                short_sha=commit.sha[:8],
                message=commit.commit.message.split("\n")[0][:200],
                author=commit.commit.author.name if commit.commit.author else "unknown",
                timestamp=commit.commit.author.date.isoformat() if commit.commit.author else "",
                files_changed=[f.filename for f in commit.files][:20],
                url=commit.html_url,
            ))
        logger.info(f"[github] {len(commits)} commits in last {hours_lookback}h")
        return CommitsResult(
            repo=settings.github_repo, path_filter=path_filter,
            hours_lookback=hours_lookback, commits=commits, total=len(commits),
        ).model_dump()
    except GithubException as e:
        logger.error(f"[github] {e.status}: {e.data}")
        return CommitsResult(
            repo=settings.github_repo, path_filter=path_filter,
            hours_lookback=hours_lookback, commits=[], total=0,
            error=f"GitHub API {e.status}: {str(e.data)[:200]}",
        ).model_dump()
    except Exception as e:
        logger.error(f"[github] {e}")
        return CommitsResult(
            repo=settings.github_repo, path_filter=path_filter,
            hours_lookback=hours_lookback, commits=[], total=0, error=str(e),
        ).model_dump()


@tool
def get_file_diff(sha: str, filename: str) -> dict:
    """
    Get the diff for a specific file in a specific commit.
    Use after get_recent_commits identifies a suspicious change.

    Args:
        sha: Commit SHA from get_recent_commits results.
        filename: File path within the repo (e.g. 'models/staging/stg_orders.sql').
    """
    logger.info(f"[github] get_file_diff  sha={sha[:8]}  file={filename}")
    if not settings.github_token:
        return FileDiffResult(sha=sha, filename=filename, patch=None, additions=0, deletions=0,
                              error="GitHub not configured").model_dump()
    try:
        gh = Github(settings.github_token)
        repo = gh.get_repo(settings.github_repo)
        commit = repo.get_commit(sha)
        for f in commit.files:
            if f.filename == filename:
                patch = (f.patch or "")[:1000]
                if len(f.patch or "") > 1000:
                    patch += "\n[diff truncated]"
                return FileDiffResult(
                    sha=sha, filename=filename, patch=patch,
                    additions=f.additions, deletions=f.deletions,
                ).model_dump()
        return FileDiffResult(sha=sha, filename=filename, patch=None, additions=0, deletions=0,
                              error=f"File not found in commit {sha[:8]}").model_dump()
    except Exception as e:
        logger.error(f"[github] {e}")
        return FileDiffResult(sha=sha, filename=filename, patch=None, additions=0, deletions=0,
                              error=str(e)).model_dump()
