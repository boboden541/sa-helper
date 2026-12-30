"""DTO задач: контракты по СТ §4.1.2."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class TaskCreateIn(BaseModel):
    project_id: str = Field(alias="projectId")
    type: str
    title: str
    priority: str
    author_tag: str = Field(alias="authorTag")
    tags: list[str] = []
    description_md: str = Field(default="", alias="descriptionMd")
    story_code: str | None = Field(default=None, alias="storyCode")
    psi_path: str | None = Field(default=None, alias="psiPath", max_length=500)
    repo_path: str | None = Field(default=None, alias="repoPath", max_length=200)
    file_scope: list[str] | None = Field(default=None, alias="fileScope")
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class TaskPatchIn(BaseModel):
    title: str | None = None
    description_md: str | None = Field(default=None, alias="descriptionMd")
    priority: str | None = None
    psi_path: str | None = Field(default=None, alias="psiPath", max_length=500)
    repo_path: str | None = Field(default=None, alias="repoPath", max_length=200)
    # пустая строка снимает досье
    dossier_path: str | None = Field(default=None, alias="dossierPath", max_length=500)
    tags: list[str] | None = None
    # охват файлов (FNR-22 4.6.2): пустой список снимает охват
    file_scope: list[str] | None = Field(default=None, alias="fileScope")
    if_updated_at: datetime | None = Field(default=None, alias="ifUpdatedAt")
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class GateOut(BaseModel):
    allowed: list[str] = []
    denied: list[dict] = []
    # подписи целей перехода по flow-версии задачи: кастомные статусы
    # («Завершено») показываются на карточке людьми, а не ключами
    labels: dict[str, str] = {}


class TaskCardOut(BaseModel):
    """Единая карточка задачи: список/доска заполняют базовое подмножество,
    GET /{code} — полное (описание, гейты, связи, метки времени). Один DTO
    вместо двух расходившихся копий (анализ 30.10.2026)."""

    model_config = ConfigDict(populate_by_name=True)

    code: str
    title: str
    priority: str
    type: str
    status_key: str = Field(alias="statusKey")
    ref_version: int = Field(default=1, alias="refVersion")  # ФТ-FNR14-07
    ref_hash: str | None = Field(default=None, alias="refHash")
    project: str = ""
    story_code: str | None = Field(default=None, alias="storyCode")
    psi_path: str | None = Field(default=None, alias="psiPath")
    repo_path: str | None = Field(default=None, alias="repoPath")
    # досье постановки: каталог документов этапов анализа
    dossier_path: str | None = Field(default=None, alias="dossierPath")
    # охват файлов задачи / зона истории (FNR-22 4.6.2, 4.6.4)
    file_scope: list[str] | None = Field(default=None, alias="fileScope")
    # ссылка на GitHub/GitLab-репозиторий проекта и ветка задачи
    # (решение владельца 09.12.2026); ветка появляется после создания
    # worktree прогона, репо-ссылка — у git-проектов с origin
    repo_url: str | None = Field(default=None, alias="repoUrl")
    branch: str | None = None
    # политика веток 24.12.2026: ветка истории — родитель задачи истории;
    # prUrl — страница создания PR, когда ветка в «Готово» ждёт человека
    branch_parent: str | None = Field(default=None, alias="branchParent")
    pr_url: str | None = Field(default=None, alias="prUrl")
    tags: list[str] = []
    agent: dict | None = None
    tokens_used: int = Field(default=0, alias="tokensUsed")
    # разбивка суммы: вход / выход / кэш по всем прогонам задачи (фича 30.10)
    tokens_input: int = Field(default=0, alias="tokensInput")
    tokens_output: int = Field(default=0, alias="tokensOutput")
    tokens_cache: int = Field(default=0, alias="tokensCache")
    gate: GateOut = GateOut()
    description_md: str | None = Field(default=None, alias="descriptionMd")
    created_at: str | None = Field(default=None, alias="createdAt")
    updated_at: str | None = Field(default=None, alias="updatedAt")
    blocked_reason: str | None = Field(default=None, alias="blockedReason")
    blocked_rule: str | None = Field(default=None, alias="blockedRule")
    blocked_from: str | None = Field(default=None, alias="blockedFrom")
    relations: list[dict] = []
    # конфликтное обновление (чужая правка между чтением и записью): раньше
    # поле не сериализовалось вовсе (exclude=True) — тост фронта не работал
    changed_by_other: bool | None = Field(default=None, alias="changedByOther")
    # внешние оракулы и диалог (миграция 0021): вопросы агента (открытые сверху),
    # открытые неизвестности, последняя пачка проверок, утверждения последнего отчёта
    questions: list[dict] = []
    unknowns: list[dict] = []
    checks: list[dict] = []
    claims: list[dict] = []
    allowed_commands: list[str] = Field(default_factory=list, alias="allowedCommands")
    # FNR-22 UI 5.4: последнее остановленное вливание (удаляет работу соседа /
    # ломает проверки истории), пока задача не влилась успешно
    stopped_merge: str | None = Field(default=None, alias="stoppedMerge")


class TaskListOut(BaseModel):
    total: int
    items: list[TaskCardOut]
