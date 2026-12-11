"""Виды артефактов отчётов задачи: 4-й вид handoff (СТ FNR_17 §4.5.3, AH-291).

GET /tasks/{code}/artifacts/{kind} — 4 вида (dev_report, review_report, qa_report,
handoff), handoff только чтение; POST — прежние 3 вида, ручной handoff отклоняется
(документ пишет только демон, СТ FNR_17 §4.3.3).

Внимание: не путать с базовым СТ §4.5.3 (Eve) — те тесты в test_journal_stage5.py.
"""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from api.controllers.journal.artifacts import ArtifactIn, artifact_add, artifact_get
from api.middleware.errors import ApiError
from repository.models import Task, TaskArtifact, User
from usecase.task.create_task import CreateTaskInput, create_task


def _inp(**kw):
    base = dict(
        project_mnemonic="AH",
        type_key="common_task",
        title="Отчёты",
        priority="medium",
        author_tag="by_human",
    )
    base.update(kw)
    return CreateTaskInput(**base)


async def _task(session, actor_id, **kw) -> Task:
    actor = await session.get(User, actor_id)
    created = await create_task(session, actor, _inp(**kw))
    return (await session.execute(sa.select(Task).where(Task.code == created.code))).scalar_one()


async def _insert_handoff(session, task, actor_id, version: int, body: str) -> None:
    """Запись handoff как делает демон (СТ FNR_17 §4.3.3): ORM-ом, мимо API."""
    session.add(
        TaskArtifact(
            task_id=task.id, kind="handoff", version=version, body_md=body, created_by=actor_id
        )
    )
    await session.commit()


# ---------- AC-4.5.3.1: две версии handoff — обе по возрастанию номера ----------


async def test_handoff_versions_ascending(session, actor_id):
    """Две handoff-версии демона читаются по возрастанию version; состав ответа прежний."""
    task = await _task(session, actor_id)
    actor = await session.get(User, actor_id)
    # вставка намеренно в обратном порядке — сортировку даёт контроллер
    await _insert_handoff(session, task, actor_id, 2, "Вторая передача")
    await _insert_handoff(session, task, actor_id, 1, "Первая передача")

    res = await artifact_get(code=task.code, kind="handoff", session=session, actor=actor)
    assert [v["version"] for v in res["versions"]] == [1, 2]
    assert res["versions"][0]["bodyMd"] == "Первая передача"
    assert res["versions"][1]["bodyMd"] == "Вторая передача"
    # состав ответа без изменений (СТ §4.5.3): version, bodyMd, at
    assert set(res["versions"][0]) == {"version", "bodyMd", "at"}
    assert isinstance(res["versions"][0]["at"], str)


# ---------- AC-4.5.3.2: handoff-документов нет — 200 и пустой перечень ----------


async def test_handoff_empty_versions(session, actor_id):
    """Задача без handoff-документов отдаёт пустой перечень с 200."""
    task = await _task(session, actor_id)
    actor = await session.get(User, actor_id)

    res = await artifact_get(code=task.code, kind="handoff", session=session, actor=actor)
    assert res == {"versions": []}


# ---------- AC-4.5.3.3: вид вне четырёх значений — 400 ----------


async def test_unknown_kind_rejected(session, actor_id):
    """GET неизвестного вида — 400 «Неизвестный вид артефакта» (на существующей задаче)."""
    task = await _task(session, actor_id)
    actor = await session.get(User, actor_id)

    with pytest.raises(ApiError) as ei:
        await artifact_get(code=task.code, kind="handoff_note", session=session, actor=actor)
    assert ei.value.status_code == 400
    assert ei.value.message == "Неизвестный вид артефакта"


# ---------- AC-4.5.3.4: задача не найдена — 404 ----------


async def test_task_not_found_404(session, actor_id):
    """GET валидного вида handoff по несуществующей задаче — 404."""
    actor = await session.get(User, actor_id)

    with pytest.raises(ApiError) as ei:
        await artifact_get(code="ZZ9999", kind="handoff", session=session, actor=actor)
    assert ei.value.status_code == 404
    assert "ZZ9999" in ei.value.message


# ---------- AC-4.5.3.5: ручной handoff — 400; прежние виды как раньше ----------


async def test_manual_handoff_rejected_previous_kinds_intact(session, actor_id):
    """POST handoff отклоняется (документ пишет только демон); прежние 3 вида без изменений."""
    task = await _task(session, actor_id)
    actor = await session.get(User, actor_id)

    # ручной handoff — 400 «Вид handoff записывает только демон»
    with pytest.raises(ApiError) as ei:
        await artifact_add(
            code=task.code,
            kind="handoff",
            payload=ArtifactIn(bodyMd="ручная передача"),
            session=session,
            actor=actor,
        )
    assert ei.value.status_code == 400
    assert ei.value.message == "Вид handoff записывает только демон"
    # в БД ничего не записалось
    stored = (
        await session.execute(
            sa.select(TaskArtifact).where(
                TaskArtifact.task_id == task.id, TaskArtifact.kind == "handoff"
            )
        )
    ).scalar_one_or_none()
    assert stored is None

    # порядок проверок сохранён: вид → задача (400 раньше 404)
    with pytest.raises(ApiError) as ei404:
        await artifact_add(
            code="ZZ9999",
            kind="handoff",
            payload=ArtifactIn(bodyMd="ручная передача"),
            session=session,
            actor=actor,
        )
    assert ei404.value.status_code == 400

    # прежние три вида POST-ом добавляются как раньше (версии max+1)
    assert await artifact_add(
        code=task.code,
        kind="dev_report",
        payload=ArtifactIn(bodyMd="отчёт разработки v1"),
        session=session,
        actor=actor,
    ) == {"version": 1}
    assert await artifact_add(
        code=task.code,
        kind="review_report",
        payload=ArtifactIn(bodyMd="отчёт ревью v1"),
        session=session,
        actor=actor,
    ) == {"version": 1}
    assert await artifact_add(
        code=task.code,
        kind="qa_report",
        payload=ArtifactIn(bodyMd="отчёт тестирования v1"),
        session=session,
        actor=actor,
    ) == {"version": 1}
    assert await artifact_add(
        code=task.code,
        kind="dev_report",
        payload=ArtifactIn(bodyMd="отчёт разработки v2"),
        session=session,
        actor=actor,
    ) == {"version": 2}

    # прежние виды читаются GET-ом как раньше, handoff в их перечни не попадает
    res = await artifact_get(code=task.code, kind="dev_report", session=session, actor=actor)
    assert [v["version"] for v in res["versions"]] == [1, 2]
    assert res["versions"][1]["bodyMd"] == "отчёт разработки v2"

    # POST прежнего вида неизвестного вида — по-прежнему 400 «Неизвестный вид артефакта»
    with pytest.raises(ApiError) as ei_unknown:
        await artifact_add(
            code=task.code,
            kind="dev_report_v2",
            payload=ArtifactIn(bodyMd="x"),
            session=session,
            actor=actor,
        )
    assert ei_unknown.value.status_code == 400
    assert ei_unknown.value.message == "Неизвестный вид артефакта"
