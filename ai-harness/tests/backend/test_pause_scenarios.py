"""AC-4.5.1.1…AC-4.5.1.8: сценарии паузы — глобальная и по проекту (СТ FNR_17 §4.5.1).

Обе паузы НЕ закрывают прогоны (остановку выполняет демон — задачи 4.3.1–4.3.3):
сценарий только ставит/снимает флаг, пишет журнал с автором/причиной и возвращает
число незавершённых не-чат прогонов как stopRequested. Поле interrupted из ответа
глобальной паузы удалено (контракт §4.5.1.4, AC-4.5.1.8).

app_setting не входит в TRUNCATE фикстуры — тесты, ставившие daemon.paused,
снимают его сами (иначе demo-флаг уедет в daemon-тесты, идущие позже).
"""

from __future__ import annotations

import sqlalchemy as sa

GLOBAL_REASON = "Плановое обслуживание"
PROJECT_REASON = "Заморозка зависимостей"


# ---------- помощники (образцы: test_pipeline_health.py, test_project_conveyor_state.py) ----------


async def _actor(session):
    from repository.models import User

    return (
        await session.execute(sa.select(User).where(User.name == "Алексей"))
    ).scalar_one()


async def _user_id(session, name: str):
    from repository.models import User

    return (await session.execute(sa.select(User.id).where(User.name == name))).scalar_one()


async def _sandbox_project(session, mnemonic: str, tmp_path):
    from repository.models import Project
    from usecase.settings.projects import ProjectInput, create_project

    project = await create_project(
        session,
        ProjectInput(name=f"Проект {mnemonic}", mnemonic=mnemonic, path=str(tmp_path / mnemonic)),
    )
    await session.commit()
    return await session.get(Project, project.id)


async def _task_with_run(session, actor, mnemonic: str, agent_id=None):
    """Задача проекта + незавершённый прогон (finished_at пуст — образец GR досье §5)."""
    from repository.models import Task, TaskRun
    from usecase.task.create_task import CreateTaskInput, create_task

    created = await create_task(
        session,
        actor,
        CreateTaskInput(
            project_mnemonic=mnemonic,
            type_key="common_task",
            title=f"Задача-мишень паузы {mnemonic}",
            priority="low",
            author_tag="by_human",
        ),
    )
    task = (await session.execute(sa.select(Task).where(Task.code == created.code))).scalar_one()
    run = TaskRun(
        task_id=task.id,
        agent_id=agent_id or actor.id,
        status_key="in_progress",
    )
    session.add(run)
    await session.commit()
    return task, run


async def _clear_global_flag(session):
    await session.execute(sa.text("DELETE FROM app_setting WHERE key = 'daemon.paused'"))
    await session.commit()


async def _project_row(session, project_id):
    return (
        await session.execute(
            sa.text(
                "SELECT paused, paused_at, paused_by, pause_reason "
                "FROM project WHERE id = :i"
            ),
            {"i": project_id},
        )
    ).one()


async def _journal(session, summary_prefix: str) -> dict:
    """Запись журнала настроек по префиксу формулировки (последняя подходящая)."""
    rows = (
        await session.execute(
            sa.text(
                "SELECT j.entity, j.summary, u.name FROM settings_journal j "
                "JOIN \"user\" u ON u.id = j.who_id "
                "WHERE j.summary LIKE :p || '%' ORDER BY j.created_at DESC LIMIT 1"
            ),
            {"p": summary_prefix},
        )
    ).one_or_none()
    assert rows is not None, f"в журнале нет записи на «{summary_prefix}…»"
    return {"entity": rows[0], "summary": rows[1], "who": rows[2]}


# ---------- AC-4.5.1.1: глобальная пауза — прогоны не закрыты ----------


async def test_global_pause_sets_flag_without_closing_runs(client, session, actor_id, tmp_path):
    actor = await _actor(session)
    await _sandbox_project(session, "PA", tmp_path)
    task, run = await _task_with_run(session, actor, "PA")
    # резерв задачи выставлен ДО паузы — сценарий не должен его снимать (СТ §4.5.1.2.2)
    task.reserved_by = actor.id
    task.reserved_at = sa.func.now()
    session.add(task)
    await session.commit()
    # второй незавершённый прогон того же агента — счётчик считает оба
    second_task, second_run = await _task_with_run(session, actor, "PA")
    # чат-бот Eve: его прогон в счёт не идёт (СТ §4.5.1.2.2)
    eve_id = await _user_id(session, "Eve")
    eve_task, eve_run = await _task_with_run(session, actor, "PA", agent_id=eve_id)

    r = await client.post(
        "/api/v1/pipeline-pause", json={"paused": True, "reason": GLOBAL_REASON}
    )
    assert r.status_code == 200
    data = r.json()
    assert data["paused"] is True
    assert data["stopRequested"] == 2, "два не-чата прогона; прогон Eve не считается"

    # флаг стоит
    flag = (
        await session.execute(
            sa.text("SELECT value FROM app_setting WHERE key = 'daemon.paused'")
        )
    ).scalar_one()
    assert flag == "true"

    # прогоны НЕ закрыты, резерв НЕ снят, исход не выставлен
    for run_row in (run, second_run, eve_run):
        fresh = (
            await session.execute(
                sa.text("SELECT finished_at, outcome FROM task_run WHERE id = :i"),
                {"i": run_row.id},
            )
        ).one()
        assert fresh.finished_at is None, "сценарий не закрывает прогоны (демон — 4.3.1)"
        assert fresh.outcome is None
    reserved = (
        await session.execute(
            sa.text("SELECT reserved_by FROM task WHERE id = :i"), {"i": task.id}
        )
    ).scalar_one()
    assert str(reserved) == str(actor.id), "сценарий не снимает резерв задачи"

    # журнал: автор и причина (СТ §4.5.1.2.1)
    entry = await _journal(session, "Конвейер приостановлен")
    assert entry["entity"] == "flow"
    assert entry["summary"] == f"Конвейер приостановлен: {GLOBAL_REASON}"
    assert entry["who"] == "Алексей"
    await _clear_global_flag(session)


async def test_global_pause_without_reason_says_not_specified(client, session, actor_id):
    await client.post("/api/v1/pipeline-pause", json={"paused": True})
    entry = await _journal(session, "Конвейер приостановлен")
    assert entry["summary"] == "Конвейер приостановлен: причина не указана"  # СТ §4.5.1.2.6
    await _clear_global_flag(session)


# ---------- AC-4.5.1.2: снятие глобальной паузы ----------


async def test_global_resume_clears_flag_zero_requested(client, session, actor_id, tmp_path):
    actor = await _actor(session)
    await _sandbox_project(session, "PB", tmp_path)
    await _task_with_run(session, actor, "PB")  # незавершённый прогон существует
    await client.post("/api/v1/pipeline-pause", json={"paused": True, "reason": GLOBAL_REASON})

    r = await client.post("/api/v1/pipeline-pause", json={"paused": False})
    assert r.status_code == 200
    data = r.json()
    assert data["paused"] is False
    assert data["stopRequested"] == 0, "при снятии — всегда 0 (решение досье §3.7)"

    flag = (
        await session.execute(
            sa.text("SELECT value FROM app_setting WHERE key = 'daemon.paused'")
        )
    ).scalar_one()
    assert flag == "false"
    entry = await _journal(session, "Конвейер возобновлён")
    assert entry["summary"] == "Конвейер возобновлён: причина не указана"
    await _clear_global_flag(session)


# ---------- AC-4.5.1.3: пауза проекта — все четыре поля ----------


async def test_project_pause_records_all_fields(client, session, actor_id, tmp_path):
    actor = await _actor(session)
    zz = await _sandbox_project(session, "PC", tmp_path)
    yy = await _sandbox_project(session, "PD", tmp_path)
    zz_task, _ = await _task_with_run(session, actor, "PC")
    yy_task, _ = await _task_with_run(session, actor, "PD")
    # чат-прогон проекта PC в счёт не идёт
    eve_id = await _user_id(session, "Eve")
    eve_task, _ = await _task_with_run(session, actor, "PC", agent_id=eve_id)

    r = await client.post(
        f"/api/v1/projects/{zz.id}/pause", json={"paused": True, "reason": PROJECT_REASON}
    )
    assert r.status_code == 200
    data = r.json()
    assert data == {"ok": True, "paused": True, "stopRequested": 1}, "прогон Eve не считается"

    row = await _project_row(session, zz.id)
    assert row.paused is True
    assert row.paused_at is not None, "время паузы записано"
    assert str(row.paused_by) == str(actor_id), "автор — актор запроса"
    assert row.pause_reason == PROJECT_REASON
    # чужой проект не тронут (AC-4.5.1.3)
    other = await _project_row(session, yy.id)
    assert other.paused is False and other.paused_at is None and other.paused_by is None

    entry = await _journal(session, "Проект PC приостановлен")
    assert entry["entity"] == "project"
    assert entry["summary"] == f"Проект PC приостановлен: {PROJECT_REASON}"
    assert entry["who"] == "Алексей"


# ---------- AC-4.5.1.4: снятие паузы проекта ----------


async def test_project_resume_clears_fields(client, session, actor_id, tmp_path):
    actor = await _actor(session)
    zz = await _sandbox_project(session, "PE", tmp_path)
    await _task_with_run(session, actor, "PE")
    await client.post(
        f"/api/v1/projects/{zz.id}/pause", json={"paused": True, "reason": PROJECT_REASON}
    )

    r = await client.post(f"/api/v1/projects/{zz.id}/pause", json={"paused": False})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "paused": False, "stopRequested": 0}

    row = await _project_row(session, zz.id)
    assert row.paused is False
    assert row.paused_at is None and row.paused_by is None and row.pause_reason is None, (
        "снятие очищает время/автора/причину без нарушения CHECK ck_project_pause_state"
    )
    entry = await _journal(session, "Проект PE возобновлён")
    assert entry["summary"] == "Проект PE возобновлён"


# ---------- AC-4.5.1.5: не найден / не UUID ----------


async def test_project_pause_unknown_id_400(client, session):
    import uuid as uuid_mod

    r = await client.post(
        f"/api/v1/projects/{uuid_mod.uuid4()}/pause", json={"paused": True}
    )
    assert r.status_code == 400
    assert r.json()["message"] == "Проект не найден"


async def test_project_pause_bad_uuid_400(client, session):
    r = await client.post("/api/v1/projects/not-a-uuid/pause", json={"paused": True})
    assert r.status_code == 400


# ---------- AC-4.5.1.6: причина 501 → 400, 500 → 200 ----------


async def test_project_pause_reason_501_rejected_500_ok(client, session, actor_id, tmp_path):
    zz = await _sandbox_project(session, "PF", tmp_path)
    over = "п" * 501
    r = await client.post(f"/api/v1/projects/{zz.id}/pause", json={"paused": True, "reason": over})
    assert r.status_code == 400
    assert r.json()["field"] == "reason", "отказ с указанием поля (DomainError не глотать)"

    ok = "п" * 500
    r = await client.post(f"/api/v1/projects/{zz.id}/pause", json={"paused": True, "reason": ok})
    assert r.status_code == 200
    assert r.json()["paused"] is True
    row = await _project_row(session, zz.id)
    assert row.pause_reason == ok, "причина на пределе сохраняется целиком (не обрезается)"


# ---------- AC-4.5.1.7: архивный проект — на общих основаниях ----------


async def test_project_pause_on_archived_project(client, session, actor_id, tmp_path):
    actor = await _actor(session)
    zz = await _sandbox_project(session, "PG", tmp_path)
    task, _ = await _task_with_run(session, actor, "PG")  # задача до архивирования
    from usecase.settings.projects import set_archived

    await set_archived(session, zz.id, True)

    r = await client.post(
        f"/api/v1/projects/{zz.id}/pause", json={"paused": True, "reason": PROJECT_REASON}
    )
    assert r.status_code == 200, "архив не мешает паузе (СТ §4.5.1.2.8)"
    row = await _project_row(session, zz.id)
    assert row.paused is True and row.paused_at is not None and row.pause_reason == PROJECT_REASON

    r = await client.post(f"/api/v1/projects/{zz.id}/pause", json={"paused": False})
    assert r.status_code == 200
    row = await _project_row(session, zz.id)
    assert row.paused is False and row.paused_at is None and row.paused_by is None
    assert row.pause_reason is None


# ---------- AC-4.5.1.8: контракт ответа глобальной паузы ----------


async def test_global_pause_response_contract(client, session, actor_id):
    r = await client.post("/api/v1/pipeline-pause", json={"paused": True, "reason": "r"})
    assert r.status_code == 200
    data = r.json()
    assert "interrupted" not in data, "поле interrupted удалено (контракт §4.5.1.4)"
    assert "stopRequested" in data
    assert isinstance(data["stopRequested"], int)
    await _clear_global_flag(session)


async def test_global_pause_reason_501_rejected(client, session):
    r = await client.post("/api/v1/pipeline-pause", json={"paused": True, "reason": "п" * 501})
    assert r.status_code == 400
    assert r.json()["field"] == "reason"
    # флаг не записан после отказа
    flag = (
        await session.execute(
            sa.text("SELECT value FROM app_setting WHERE key = 'daemon.paused'")
        )
    ).scalar_one_or_none()
    assert flag != "true"
