"""The page's question which commit ids have a web address."""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from ..store_repo import bound_git_dir
from .context import OwnerContext
from .pagination import BoardFilter
from .scope import require_board

# With the board's name this stays under the page server's limit for a query.
MAX_COMMITS = 40
_ID = r"(?:[0-9a-f]{40}|[0-9a-f]{64})"


class CommitLinkQuery(BaseModel):
    """Full commit ids of one board, separated by commas."""

    model_config = ConfigDict(extra="forbid")
    board: BoardFilter
    commits: str = Field(pattern=f"^{_ID}(?:,{_ID}){{0,{MAX_COMMITS - 1}}}$", max_length=MAX_COMMITS * 65)


class CommitLink(BaseModel):
    """The web address of a commit, or null when no remote branch is known to hold it."""

    commit: str
    url: str | None


class CommitLinkList(BaseModel):
    """The answers in the order of the question. A commit that could not be checked now is left out."""

    items: list[CommitLink]


router = APIRouter()


@router.get("/commit-links", operation_id="listCommitLinks")
async def list_commit_links(context: OwnerContext, query: Annotated[CommitLinkQuery, Query()]) -> CommitLinkList:
    """Look up many commits at once. Without a repository every commit reads as null."""

    def repository(db: sqlite3.Connection) -> str | None:
        require_board(db, context.scope, query.board)
        return bound_git_dir(db, query.board)

    git_dir = await context.read(repository)
    commits = query.commits.split(",")
    found = await context.compute(lambda: context.commit_links.find(git_dir, commits))
    context.validate()
    return CommitLinkList(items=[CommitLink(commit=commit, url=found[commit]) for commit in commits if commit in found])
