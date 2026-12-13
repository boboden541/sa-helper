"""Живые данные интерфейса (решение владельца 27.10.2026): снапшот активности,
токены в выдаче задач, прирост хроники по watermark."""

from __future__ import annotations

import datetime as dt

import sqlalchemy as sa
from repository.models import Task, TaskRun, User
from sqlalchemy.ext.asyncio import async_sessionmaker
from usecase.journal.live import activity_snapshot, chronicle_after, task_activity


async def _mk_project(_test_db, mnemonic: str, tmp_path, **fields) -> None:
    """Песочный проект + правка полей UPDATE-ом (образец test_pause_scenarios.py:82).
    paused=True требует и paused_at (CHECK ck_project_pause_state) — ставим вместе."""
    from repository.models import Project
    from usecase.settings.projects import ProjectInput, create_project

    if fields.get("paused"):
        fields.setdefault("paused_at", dt.datetime.now(dt.timezone.utc))
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        created = await create_project(
            s,
            ProjectInput(
                name=f"Проект {mnemonic}", mnemonic=mnemonic, path=str(tmp_path / mnemonic)
            ),
        )
        await s.commit()
        if fields:
            await s.execute(sa.update(Project).where(Project.id == created.id).values(**fields))
            await s.commit()


async def _mk_run(
    _test_db, code: str, tokens: tuple[int, int, int], finished: bool = False
) -> None:
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = (
            (await s.execute(sa.select(User).where(User.user_type == "agent"))).scalars().first()
        )
        s.add(
            TaskRun(
                task_id=task.id,
                agent_id=agent.id,
                status_key=task.status_key,
                input_tokens=tokens[0],
                output_tokens=tokens[1],
                cache_tokens=tokens[2],
                finished_at=dt.datetime.now(dt.timezone.utc) if finished else None,
            )
        )
        await s.commit()


async def _clean(_test_db) -> None:
    async with async_sessionmaker(_test_db, expire_on_commit=False)() as s:
        await s.execute(
            sa.text(
                "TRUNCATE task, task_run, task_tag, tag, chronicle, notification, "
                "task_relation RESTART IDENTITY CASCADE"
            )
        )
        await s.execute(sa.text("UPDATE project SET next_number = 1"))
        await s.commit()


async def _mk_task(client, title="Живая задача") -> str:
    r = await client.post(
        "/api/v1/tasks",
        json={
            "projectId": "AH",
            "type": "common_task",
            "title": title,
            "priority": "high",
            "authorTag": "by_human",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["code"]


async def test_activity_snapshot_and_task_activity(client, _test_db):
    await _clean(_test_db)
    code = await _mk_task(client)
    await _mk_run(_test_db, code, (1200000, 80000, 20000))
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        snap = await activity_snapshot(s)
        assert [x["code"] for x in snap] == [code]
        item = snap[0]
        assert item["total"] == 1300000 and item["minutes"] >= 0
        assert item["stale"] is False and item["agent"]
        act = await task_activity(s, task.id)
        assert act is not None and act["total"] == 1300000 and act["runId"]


async def test_finished_run_not_in_snapshot(client, _test_db):
    await _clean(_test_db)
    code = await _mk_task(client)
    await _mk_run(_test_db, code, (10, 20, 30), finished=True)
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        assert await activity_snapshot(s) == []


async def test_chronicle_after_watermark(client, _test_db):
    await _clean(_test_db)
    code = await _mk_task(client)
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        after = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=5)
        seen: set[str] = set()
        items, after = await chronicle_after(s, task.id, after, seen)
        assert items, "создание задачи пишется в хронику"
        ids = {i["id"] for i in items}
        items2, _ = await chronicle_after(s, task.id, after, seen)
        assert items2 == [], "без новых записей прироста нет (seen отсекает повторы)"
        from repository.models import Chronicle

        s.add(
            Chronicle(
                task_id=task.id, event_type="agent", author_kind="agent", message="живая запись"
            )
        )
        await s.commit()
        items3, _ = await chronicle_after(s, task.id, after, seen)
        assert len(items3) == 1 and items3[0]["message"] == "живая запись"
        assert not (ids & {i["id"] for i in items3})


async def test_tokens_used_in_task_list(client, _test_db):
    await _clean(_test_db)
    code = await _mk_task(client)
    await _mk_run(_test_db, code, (1000, 500, 0), finished=True)
    await _mk_run(_test_db, code, (300, 200, 100))
    r = await client.get("/api/v1/tasks", params={"q": code})
    assert r.status_code == 200, r.text
    card = next(c for c in r.json()["items"] if c["code"] == code)
    assert card["tokensUsed"] == 2100, "сумма токенов всех прогонов задачи"


async def test_runs_log_pruned_flag(client, _test_db):
    """logPruned: прогон старше окна хранения честно помечен — чипы в «Хрониках»
    не выглядят сломанными «Лог пуст.» (баг 26.11.2026, VITRINA-35)."""
    from repository.models import TaskRun, User

    await _clean(_test_db)
    code = await _mk_task(client)
    await _mk_run(_test_db, code, (10, 20, 30), finished=True)  # свежий завершённый
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = (
            (await s.execute(sa.select(User).where(User.user_type == "agent"))).scalars().first()
        )
        old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=10)
        s.add(
            TaskRun(
                task_id=task.id,
                agent_id=agent.id,
                status_key=task.status_key,
                input_tokens=1,
                output_tokens=2,
                cache_tokens=3,
                started_at=old,
                finished_at=old,
            )
        )
        await s.commit()

    r = await client.get(f"/api/v1/tasks/{code}/runs")
    assert r.status_code == 200, r.text
    runs = r.json()
    assert len(runs) == 2
    assert {x["logRetentionDays"] for x in runs} == {7}, "окно по умолчанию — дефолт"
    stale, fresh = sorted(runs, key=lambda x: x["startedAt"])  # по возрастанию: старый первый
    assert stale["logPruned"] is True, "прогон старше окна хранения лог не сохраняет"
    assert fresh["logPruned"] is False, "свежий прогон мог оставить лог"


# ---------- AH-295: состояния проектов в payload потока (СТ FNR_17 §5.2.1) ----------


async def test_activity_snapshot_includes_project_states(client, _test_db, tmp_path):
    """Payload потока /activity/stream — задачи + раздел projects (аддитивно):
    пауза и состояние пути проекта доносятся вкладке ≤2 с (AC-5.2.1.9)."""
    from usecase.journal.live import activity_payload

    await _clean(_test_db)
    code = await _mk_task(client)
    await _mk_run(_test_db, code, (10, 20, 30))
    now = dt.datetime.now(dt.timezone.utc)
    await _mk_project(
        _test_db,
        "SB",
        tmp_path,
        paused=True,
        path_status="missing",
        path_detail="Каталог не найден",
        path_checked_at=now,
    )
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        payload = await activity_payload(s)
    assert set(payload) == {"tasks", "projects"}, "payload аддитивен: tasks + projects"
    assert [x["code"] for x in payload["tasks"]] == [code]
    row = next(x for x in payload["projects"] if x["mnemonic"] == "SB")
    assert row["paused"] is True
    assert row["pathStatus"] == "missing" and row["pathDetail"] == "Каталог не найден"
    assert row["pathCheckedAt"] is not None
    assert row["stopping"] is False
    # обязательные поля строки проекта — набор фиксирует контракт для фронта
    assert set(row) == {
        "mnemonic",
        "paused",
        "stopping",
        "pathStatus",
        "pathDetail",
        "pathCheckedAt",
    }


async def test_project_states_snapshot_hides_archived(client, _test_db, tmp_path):
    """Снапшот потоков отдаёт только не-архивные проекты (граница §5.2.1)."""
    from usecase.journal.live import project_states_snapshot

    await _clean(_test_db)
    await _mk_project(_test_db, "S1", tmp_path)
    await _mk_project(_test_db, "S2", tmp_path, is_archived=True)
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        rows = await project_states_snapshot(s)
    mnemonics = {x["mnemonic"] for x in rows}
    assert "S1" in mnemonics
    assert "S2" not in mnemonics, "архивный проект в снапшоте потока скрыт"


async def test_project_states_snapshot_marks_stopping(client, _test_db, tmp_path):
    """stopping=true — у проекта есть незавершённый не-чат прогон с запросом
    на остановку; без него stopping=false (AC-5.2.1.5)."""
    from usecase.journal.live import project_states_snapshot

    await _clean(_test_db)
    code = await _mk_task(client)  # задача проекта AH
    await _mk_project(_test_db, "S3", tmp_path)
    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = (
            (await s.execute(sa.select(User).where(User.user_type == "agent"))).scalars().first()
        )
        s.add(TaskRun(task_id=task.id, agent_id=agent.id, status_key=task.status_key))
        await s.commit()
        rows = await project_states_snapshot(s)
        by_mn = {x["mnemonic"]: x for x in rows}
        assert by_mn["AH"]["stopping"] is False, "прогон без запроса остановки — не stopping"
        assert by_mn["S3"]["stopping"] is False
        await s.execute(
            sa.update(TaskRun)
            .where(TaskRun.task_id == task.id)
            .values(stop_requested_at=dt.datetime.now(dt.timezone.utc))
        )
        await s.commit()
        rows = await project_states_snapshot(s)
        by_mn = {x["mnemonic"]: x for x in rows}
        assert by_mn["AH"]["stopping"] is True, "stop_requested_at на прогоне — stopping"
