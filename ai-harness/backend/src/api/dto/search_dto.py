"""DTO глобального поиска (AH-383): контракт фиксирован постановкой AH-381.

camelCase как в task_dto.py; форма ответа согласована с FE-задачей AH-382
(строка поиска в шапке) — менять без согласования в истории нельзя.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class SearchSnippetOut(BaseModel):
    """Машинная разметка подсветки: вхождение целиком в hit, ±60 символов
    вокруг него в before/after (кириллица режется по символам)."""

    before: str
    hit: str
    after: str


class SearchTaskOut(BaseModel):
    code: str
    title: str
    status_key: str = Field(alias="statusKey")
    status_label: str | None = Field(default=None, alias="statusLabel")
    project: str = ""
    story_code: str | None = Field(default=None, alias="storyCode")
    type: str
    model_config = ConfigDict(populate_by_name=True)


class SearchArtifactOut(BaseModel):
    task_code: str = Field(alias="taskCode")
    task_title: str = Field(alias="taskTitle")
    status_key: str = Field(alias="statusKey")
    status_label: str | None = Field(default=None, alias="statusLabel")
    kind: str
    version: int
    snippet: SearchSnippetOut
    model_config = ConfigDict(populate_by_name=True)


class SearchCommentOut(BaseModel):
    task_code: str = Field(alias="taskCode")
    task_title: str = Field(alias="taskTitle")
    status_key: str = Field(alias="statusKey")
    status_label: str | None = Field(default=None, alias="statusLabel")
    author: str
    author_type: str = Field(alias="authorType")
    created_at: str | None = Field(default=None, alias="createdAt")
    snippet: SearchSnippetOut
    model_config = ConfigDict(populate_by_name=True)


class SearchOut(BaseModel):
    tasks: list[SearchTaskOut]
    artifacts: list[SearchArtifactOut]
    comments: list[SearchCommentOut]
    took_ms: int = Field(alias="tookMs")
    model_config = ConfigDict(populate_by_name=True)
