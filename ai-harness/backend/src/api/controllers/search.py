"""Контроллер глобального поиска: GET /api/v1/search (AH-383, история AH-381).

Зависимости как у всего API: Depends(get_actor) + Depends(get_session)
(образец controllers/tasks.py:51-73). Контракт фиксируется постановкой
AH-383 — форма ответа согласована с FE-задачей AH-382.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Query
from repository.models import User
from sqlalchemy.ext.asyncio import AsyncSession
from usecase.task.search import global_search

from api.deps import get_actor, get_session
from api.dto.search_dto import (
    SearchArtifactOut,
    SearchCommentOut,
    SearchOut,
    SearchSnippetOut,
    SearchTaskOut,
)

if TYPE_CHECKING:
    from usecase.task.search import SearchResult

router = APIRouter(prefix="/api/v1/search", tags=["search"])


@router.get("", response_model=SearchOut)
async def global_search_view(
    q: str | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
    actor: User = Depends(get_actor),
) -> SearchOut:
    result: SearchResult = await global_search(session, q)
    return _to_out(result)


def _to_out(result: SearchResult) -> SearchOut:
    return SearchOut(
        tasks=[
            SearchTaskOut(
                code=t.code,
                title=t.title,
                statusKey=t.status_key,
                statusLabel=t.status_label,
                project=t.project,
                storyCode=t.story_code,
                type=t.type,
            )
            for t in result.tasks
        ],
        artifacts=[
            SearchArtifactOut(
                taskCode=a.task_code,
                taskTitle=a.task_title,
                statusKey=a.status_key,
                statusLabel=a.status_label,
                kind=a.kind,
                version=a.version,
                snippet=SearchSnippetOut(
                    before=a.snippet.before, hit=a.snippet.hit, after=a.snippet.after
                ),
            )
            for a in result.artifacts
        ],
        comments=[
            SearchCommentOut(
                taskCode=c.task_code,
                taskTitle=c.task_title,
                statusKey=c.status_key,
                statusLabel=c.status_label,
                author=c.author,
                authorType=c.author_type,
                createdAt=c.created_at.isoformat() if c.created_at else None,
                snippet=SearchSnippetOut(
                    before=c.snippet.before, hit=c.snippet.hit, after=c.snippet.after
                ),
            )
            for c in result.comments
        ],
        tookMs=result.took_ms,
    )
