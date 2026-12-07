"""Досье задачи: каталог документов этапов анализа хранится на задаче.

Путь сообщает агент первого этапа в отчёте (dossier_path), следующие этапы
получают его в контексте прогона; человек может задать или снять путь правкой
карточки. Путь — не постановка: версия эталона от него не растёт."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Chronicle, Task, User
from usecase.task.context_bundle import build_context_md
from usecase.task.create_task import CreateTaskInput, create_task
from usecase.task.list_tasks import list_tasks
from usecase.task.patch_task import patch_task

DOSSIER = "sa_documentation/FNR/FNR_3"


async def _mk_task(session, actor_id):
    human = await session.get(User, actor_id)
    created = await create_task(
        session,
        human,
        CreateTaskInput(
            project_mnemonic="AH",
            type_key="analyse_task",
            title="Досье-тест",
            priority="medium",
            author_tag="by_human",
        ),
    )
    task = (await session.execute(sa.select(Task).where(Task.code == created.code))).scalar_one()
    return human, task


async def test_dossier_patch_context_and_list(session, actor_id):
    human, task = await _mk_task(session, actor_id)
    assert task.dossier_path is None
    assert "Досье задачи" not in await build_context_md(session, task)

    await patch_task(session, human, task.code, {"dossierPath": DOSSIER})
    assert task.dossier_path == DOSSIER
    assert task.ref_version == 1, "путь досье — не изменение постановки"

    md = await build_context_md(session, task)
    assert "Досье задачи" in md and DOSSIER in md
    _total, cards = await list_tasks(session, types=["analyse_task"])
    assert next(c for c in cards if c.code == task.code).dossier_path == DOSSIER
    messages = (
        (await session.execute(sa.select(Chronicle.message).where(Chronicle.task_id == task.id)))
        .scalars()
        .all()
    )
    assert any("досье" in m for m in messages)

    await patch_task(session, human, task.code, {"dossierPath": ""})
    assert task.dossier_path is None, "пустая строка снимает досье"
    assert "Досье задачи" not in await build_context_md(session, task)


async def test_dossier_in_api_contract(client):
    res = await client.post(
        "/api/v1/tasks",
        json={
            "projectId": "AH",
            "type": "analyse_task",
            "title": "Досье API",
            "priority": "medium",
            "authorTag": "by_human",
        },
    )
    assert res.status_code == 200, res.text
    code = res.json()["code"]
    assert res.json()["dossierPath"] is None

    res = await client.patch(f"/api/v1/tasks/{code}", json={"dossierPath": DOSSIER})
    assert res.status_code == 200, res.text
    assert res.json()["dossierPath"] == DOSSIER

    card = (await client.get(f"/api/v1/tasks/{code}")).json()
    assert card["dossierPath"] == DOSSIER
    listing = (await client.get("/api/v1/tasks?type=analyse_task")).json()
    assert next(t for t in listing["items"] if t["code"] == code)["dossierPath"] == DOSSIER

    res = await client.patch(f"/api/v1/tasks/{code}", json={"dossierPath": "x" * 501})
    assert res.status_code == 422, "путь длиннее 500 знаков не принимается"
