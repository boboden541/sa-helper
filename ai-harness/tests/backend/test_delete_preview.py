"""AC-4.7.2.1…AC-4.7.2.5: предпросмотр удаления проекта (СТ FNR_17 §4.7.2).

Масштаб удаления (7 чисел) сверяется с прямым подсчётом по базе; 4 группы
межпроектных связей проверяются каждая своим случаем; предпросмотр ничего
не меняет и не обращается к ФС (подмена os.path/Path по образцу
test_pipeline_state.py:110-152); мусор/неизвестный id — 400 (§4.7.2.4);
НФТ — ≤500 мс на ~10 000 связных строк (§4.7.2.6).
"""

from __future__ import annotations

import datetime
import os
import pathlib
import time
import uuid

import pytest
import sqlalchemy as sa
from repository.models import (
    Checklist,
    ChecklistItem,
    Chronicle,
    FlowVersion,
    Project,
    PsiDocument,
    Task,
    TaskRelation,
    TaskRun,
    TaskType,
    User,
)

# project НЕ входит в TRUNCATE фикстуры — служебные проекты убираются руками
# (образец test_pipeline_state.py:174-184)


@pytest.fixture
async def projects_cleanup(session):
    """Удаление служебных проектов DP/OP с детьми в обратном порядке
    зависимостей (FK не каскадные)."""
    yield
    mnemonics = ("DP", "OP")
    ids_sq = sa.select(Project.id).where(Project.mnemonic.in_(mnemonics))
    task_ids_sq = sa.select(Task.id).where(Task.project_id.in_(ids_sq))
    await session.execute(
        sa.delete(ChecklistItem).where(
            ChecklistItem.checklist_id.in_(
                sa.select(Checklist.id).where(Checklist.task_id.in_(task_ids_sq))
            )
        )
    )
    await session.execute(sa.delete(Checklist).where(Checklist.task_id.in_(task_ids_sq)))
    await session.execute(sa.delete(PsiDocument).where(PsiDocument.story_id.in_(task_ids_sq)))
    await session.execute(sa.delete(Chronicle).where(Chronicle.task_id.in_(task_ids_sq)))
    await session.execute(sa.delete(TaskRun).where(TaskRun.task_id.in_(task_ids_sq)))
    await session.execute(
        sa.delete(TaskRelation).where(
            sa.or_(
                TaskRelation.from_task.in_(task_ids_sq),
                TaskRelation.to_task.in_(task_ids_sq),
            )
        )
    )
    # задачи проектов + чужие задачи, ссылающиеся на наши истории (группа b)
    await session.execute(
        sa.delete(Task).where(sa.or_(Task.project_id.in_(ids_sq), Task.story_id.in_(task_ids_sq)))
    )
    await session.execute(sa.delete(Project).where(Project.mnemonic.in_(mnemonics)))
    await session.commit()


# ---------- фабрики тестовых данных (прямой ORM-ввод, без ФС) ----------


async def _author_id(session) -> uuid.UUID:
    return (await session.execute(sa.select(User.id).where(User.name == "Алексей"))).scalar_one()


async def _flow_ids(session, type_key: str) -> tuple[uuid.UUID, uuid.UUID]:
    """(task_type_id, flow_version_id) актуальной опубликованной версии типа."""
    return (
        await session.execute(
            sa.select(TaskType.id, FlowVersion.id)
            .join(
                FlowVersion,
                sa.and_(
                    FlowVersion.task_type_id == TaskType.id,
                    FlowVersion.is_current.is_(True),
                    FlowVersion.is_published.is_(True),
                ),
            )
            .where(TaskType.key == type_key)
            .order_by(FlowVersion.version.desc())
            .limit(1)
        )
    ).one()


async def _mk_project(session, mnemonic: str, name: str) -> Project:
    project = Project(name=name, mnemonic=mnemonic, path=f"/tmp/ah299/{mnemonic.lower()}")
    session.add(project)
    await session.flush()
    return project


async def _mk_task(
    session,
    project: Project,
    code: str,
    title: str,
    *,
    status_key: str = "todo",
    story_id: uuid.UUID | None = None,
    type_key: str = "common_task",
) -> Task:
    type_id, flow_version_id = await _flow_ids(session, type_key)
    task = Task(
        project_id=project.id,
        code=code,
        task_type_id=type_id,
        title=title,
        description_md="",
        status_key=status_key,
        flow_version_id=flow_version_id,
        priority="medium",
        story_id=story_id,
        author_id=await _author_id(session),
    )
    session.add(task)
    await session.flush()
    return task


async def _mk_chronicle(session, task: Task, message: str) -> None:
    session.add(
        Chronicle(task_id=task.id, event_type="agent", author_kind="agent", message=message)
    )
    await session.flush()


async def _mk_run(session, task: Task, actor_id: uuid.UUID, *, finished: bool) -> TaskRun:
    run = TaskRun(
        task_id=task.id,
        agent_id=actor_id,
        status_key="run",
        attempt_no=1,
        finished_at=datetime.datetime.now(datetime.UTC) if finished else None,
    )
    session.add(run)
    await session.flush()
    return run


async def _mk_relation(session, from_task: Task, to_task: Task, kind: str) -> TaskRelation:
    rel = TaskRelation(from_task=from_task.id, to_task=to_task.id, kind=kind)
    session.add(rel)
    await session.flush()
    return rel


async def _mk_psi_checklist(session, story: Task, items: list[tuple]) -> Checklist:
    """items: (position, bug_task_id | None, linked_task_id | None)."""
    cl = Checklist(task_id=story.id, kind="psi")
    session.add(cl)
    await session.flush()
    for position, bug_id, linked_id in items:
        session.add(
            ChecklistItem(
                checklist_id=cl.id,
                position=position,
                kind="item",
                text=f"пункт {position}",
                bug_task_id=bug_id,
                linked_task_id=linked_id,
            )
        )
    await session.flush()
    return cl


async def _seed_rich(session) -> dict:
    """Проект DP «с задачами всех видов» + сосед OP: по одной связи каждой
    из 4 групп. Возвращает объекты для ассертов.

    Расклад DP: задачи SH, SH2, DP1..DP5 (7); хроника DP1 ×2; прогон активный
    на DP1 и завершённый на DP4; ПСИ: история SH — 2 версии документа, история
    SH2 — ни одного; связи: DP4→DP1 внутри проекта, DP1→OP2 межпроектная.
    """
    dp = await _mk_project(session, "DP", "Удаляемый")
    op = await _mk_project(session, "OP", "Соседний")
    actor = await _author_id(session)

    o_story = await _mk_task(session, op, "OS1", "История соседа", type_key="story")
    story_h = await _mk_task(session, dp, "SH", "История с ПСИ", type_key="story")
    await _mk_task(session, dp, "SH2", "История без ПСИ", type_key="story")
    t_open = await _mk_task(session, dp, "DP1", "Открытая задача")
    await _mk_task(session, dp, "DP2", "Завершённая задача", status_key="done")
    await _mk_task(session, dp, "DP3", "Отменённая задача", status_key="canceled")
    t_child = await _mk_task(session, dp, "DP4", "Ребёнок истории", story_id=story_h.id)
    await _mk_task(session, dp, "DP5", "В чужой истории", story_id=o_story.id)
    await _mk_task(session, op, "OP1", "Чужой ребёнок нашей истории", story_id=story_h.id)
    o_task = await _mk_task(session, op, "OP2", "Задача соседа")

    session.add(PsiDocument(story_id=story_h.id, version=1, author_id=actor))
    session.add(PsiDocument(story_id=story_h.id, version=2, author_id=actor))

    await _mk_chronicle(session, t_open, "запись хроники 1")
    await _mk_chronicle(session, t_open, "запись хроники 2")

    await _mk_run(session, t_open, actor, finished=False)  # активный
    await _mk_run(session, t_child, actor, finished=True)  # завершённый

    await _mk_relation(session, t_child, t_open, "blocked_by")  # внутри проекта
    await _mk_relation(session, t_open, o_task, "do_after")  # межпроектная (группа a)

    await _mk_psi_checklist(session, o_story, [(1, t_open.id, None)])  # группа d

    return {"dp": dp, "op": op, "o_story": o_story}


async def _get_preview(client, project_id) -> dict:
    r = await client.get(f"/api/v1/projects/{project_id}/delete-preview")
    assert r.status_code == 200, r.text
    return r.json()


# ---------- AC-4.7.2.1: 7 чисел = прямому подсчёту по базе ----------


async def test_ac_4_7_2_1_counts_match_direct_sql(client, session, projects_cleanup):
    data = await _seed_rich(session)
    await session.commit()
    pid = data["dp"].id

    task_ids = (
        (await session.execute(sa.select(Task.id).where(Task.project_id == pid))).scalars().all()
    )
    # прямой подсчёт: простые независимые запросы к базе (не код предпросмотра)
    direct = {
        "tasks": len(task_ids),
        "runs": (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(TaskRun)
                .join(Task, Task.id == TaskRun.task_id)
                .where(Task.project_id == pid)
            )
        ).scalar_one(),
        "chronicle": (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(Chronicle)
                .join(Task, Task.id == Chronicle.task_id)
                .where(Task.project_id == pid)
            )
        ).scalar_one(),
        "psiDocuments": (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(PsiDocument)
                .join(Task, Task.id == PsiDocument.story_id)
                .where(Task.project_id == pid)
            )
        ).scalar_one(),
        "relations": (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(TaskRelation)
                .where(
                    sa.or_(
                        TaskRelation.from_task.in_(task_ids),
                        TaskRelation.to_task.in_(task_ids),
                    )
                )
            )
        ).scalar_one(),
        "activeRuns": (
            await session.execute(
                sa.select(sa.func.count())
                .select_from(TaskRun)
                .join(Task, Task.id == TaskRun.task_id)
                .where(Task.project_id == pid, TaskRun.finished_at.is_(None))
            )
        ).scalar_one(),
    }
    # openTasks — не терминальные по АКТУАЛЬНОЙ версии flow (решение 28.10.2026,
    # образец контроллера projects_list)
    from repository.flow_queries import current_flow_version_sq
    from repository.models import FlowStatus

    fstat = FlowStatus.__table__
    direct["openTasks"] = (
        await session.execute(
            sa.select(sa.func.count())
            .select_from(Task)
            .outerjoin(
                fstat,
                sa.and_(
                    fstat.c.flow_version_id == current_flow_version_sq(Task.task_type_id),
                    fstat.c.status_key == Task.status_key,
                ),
            )
            .where(
                Task.project_id == pid,
                sa.or_(fstat.c.is_terminal.is_(None), fstat.c.is_terminal.is_(False)),
            )
        )
    ).scalar_one()

    body = await _get_preview(client, pid)

    # контракт §4.7.2.4: ровно эти ключи, ничего лишнего и недостающего
    assert set(body) == {"project", "counts", "crossProject", "hasCrossProject"}
    assert set(body["project"]) == {"id", "mnemonic", "name", "path"}
    assert set(body["counts"]) == {
        "tasks",
        "openTasks",
        "runs",
        "chronicle",
        "psiDocuments",
        "relations",
        "activeRuns",
    }
    assert set(body["crossProject"]) == {
        "relations",
        "storyChildrenOutside",
        "tasksInOutsideStories",
        "psiLinks",
    }

    assert body["counts"] == direct, f"числа предпросмотра != прямому подсчёту: {body['counts']}"
    # контроль от «сломанного одинаково»: ожидания выведены из расклада _seed_rich
    assert body["counts"] == {
        "tasks": 7,  # SH, SH2, DP1..DP5 — включая истории и терминальные
        "openTasks": 5,  # SH, SH2, DP1, DP4, DP5 (DP2/DP3 — терминальные)
        "runs": 2,
        "chronicle": 2,
        "psiDocuments": 2,  # две версии документа истории SH; SH2 без документов
        "relations": 2,  # внутренняя DP4→DP1 + межпроектная DP1→OP2
        "activeRuns": 1,
    }
    assert body["project"] == {
        "id": str(pid),
        "mnemonic": "DP",
        "name": "Удаляемый",
        "path": "/tmp/ah299/dp",
    }


# ---------- AC-4.7.2.2: каждая группа своим случаем ----------


async def test_cross_relations_outgoing_and_incoming(client, session, projects_cleanup):
    """Группа a: РОВНО одна сторона в удаляемом проекте; направление считает
    сервис (outgoing — ребро исходит от задачи проекта); связи «обе задачи
    в проекте» в группу не входят (но входят в counts.relations)."""
    dp = await _mk_project(session, "DP", "Удаляемый")
    op = await _mk_project(session, "OP", "Соседний")
    a1 = await _mk_task(session, dp, "DA1", "Задача А1")
    a2 = await _mk_task(session, dp, "DA2", "Задача А2")
    b1 = await _mk_task(session, op, "OB1", "Задача Б1")
    b2 = await _mk_task(session, op, "OB2", "Задача Б2")

    rel_out = await _mk_relation(session, a1, b1, "blocked_by")  # исходит из DP
    rel_in = await _mk_relation(session, b2, a2, "do_after")  # указывает на DP
    await _mk_relation(session, a1, a2, "blocked_by")  # внутри DP — не в группу

    await session.commit()
    body = await _get_preview(client, dp.id)

    group = body["crossProject"]["relations"]
    assert len(group) == 2, f"ровно одна сторона в проекте: {group}"
    assert {(g["task"], g["otherTask"]) for g in group} == {("DA1", "OB1"), ("DA2", "OB2")}
    out = next(g for g in group if g["task"] == "DA1")
    assert out["id"] == str(rel_out.id)
    assert out["kind"] == "blocked_by"
    assert out["direction"] == "outgoing", "ребро исходит от задачи проекта"
    assert out["otherTaskTitle"] == "Задача Б1"
    assert out["otherProject"] == "OP"
    inc = next(g for g in group if g["task"] == "DA2")
    assert inc["id"] == str(rel_in.id)
    assert inc["kind"] == "do_after"
    assert inc["direction"] == "incoming", "ребро указывает на задачу проекта"
    assert inc["otherTaskTitle"] == "Задача Б2"
    assert inc["otherProject"] == "OP"
    # внутренняя связь проекта — в counts, но не в группу
    assert body["counts"]["relations"] == 3
    assert body["hasCrossProject"] is True


async def test_story_children_outside(client, session, projects_cleanup):
    """Группа b: задачи ДРУГИХ проектов в историях удаляемого проекта."""
    dp = await _mk_project(session, "DP", "Удаляемый")
    op = await _mk_project(session, "OP", "Соседний")
    story = await _mk_task(session, dp, "DS1", "Наша история", type_key="story")
    await _mk_task(session, dp, "DC1", "Свой ребёнок", story_id=story.id)
    await _mk_task(session, op, "OC1", "Чужой ребёнок", story_id=story.id)
    await session.commit()

    body = await _get_preview(client, dp.id)
    group = body["crossProject"]["storyChildrenOutside"]
    assert group == [
        {"task": "OC1", "taskTitle": "Чужой ребёнок", "otherProject": "OP", "story": "DS1"}
    ], f"чужие дети нашей истории: {group}"
    assert body["hasCrossProject"] is True


async def test_tasks_in_outside_stories(client, session, projects_cleanup):
    """Группа c: задачи удаляемого проекта в историях ДРУГИХ проектов."""
    dp = await _mk_project(session, "DP", "Удаляемый")
    op = await _mk_project(session, "OP", "Соседний")
    o_story = await _mk_task(session, op, "OS1", "История соседа", type_key="story")
    await _mk_task(session, dp, "DM1", "Моя в чужой истории", story_id=o_story.id)
    await _mk_task(session, op, "OC2", "Свой ребёнок соседа", story_id=o_story.id)
    await session.commit()

    body = await _get_preview(client, dp.id)
    group = body["crossProject"]["tasksInOutsideStories"]
    assert group == [{"task": "DM1", "story": "OS1", "storyProject": "OP"}], (
        f"мои задачи в чужих историях: {group}"
    )
    assert body["hasCrossProject"] is True


async def test_psi_links_bug_coverage_and_double_ref(client, session, projects_cleanup):
    """Группа d: пункты ПСИ ЧУЖИХ историй ссылаются на задачи проекта по
    bug_task_id (bug_task) и linked_task_id (coverage); пункт с обеими
    ссылками даёт ДВЕ записи (риск 3 досье)."""
    dp = await _mk_project(session, "DP", "Удаляемый")
    op = await _mk_project(session, "OP", "Соседний")
    o_story = await _mk_task(session, op, "OS1", "История соседа", type_key="story")
    p1 = await _mk_task(session, dp, "DP1", "Моя задача 1")
    p2 = await _mk_task(session, dp, "DP2", "Моя задача 2")

    await _mk_psi_checklist(
        session,
        o_story,
        [
            (1, p1.id, None),  # bug_task
            (2, None, p2.id),  # coverage
            (3, p1.id, p2.id),  # обе ссылки → две записи
        ],
    )
    # чеклист не-ПСИ того же соседа — в группу d не входит
    dev_cl = Checklist(task_id=o_story.id, kind="developer")
    session.add(dev_cl)
    await session.flush()
    session.add(
        ChecklistItem(
            checklist_id=dev_cl.id, position=1, kind="item", text="dev", bug_task_id=p1.id
        )
    )
    # ПСИ-чеклист СОБСТВЕННОЙ истории проекта — не межпроектная связь
    own_story = await _mk_task(session, dp, "DS1", "Своя история", type_key="story")
    await _mk_psi_checklist(session, own_story, [(1, p1.id, None)])
    await session.commit()

    body = await _get_preview(client, dp.id)
    group = body["crossProject"]["psiLinks"]
    got = {(g["story"], g["itemPosition"], g["linkKind"], g["task"]) for g in group}
    assert got == {
        ("OS1", 1, "bug_task", "DP1"),
        ("OS1", 2, "coverage", "DP2"),
        ("OS1", 3, "bug_task", "DP1"),
        ("OS1", 3, "coverage", "DP2"),
    }, f"пункты ПСИ соседей на мои задачи: {got}"
    assert all(g["storyProject"] == "OP" for g in group)
    assert body["hasCrossProject"] is True


async def test_no_cross_project_empty_groups_flag_false(client, session, projects_cleanup):
    """AC-4.7.2.2 (пустой случай): связей нет — все 4 группы пусты
    (контракт: группы в ответе ВСЕГДА), hasCrossProject=false."""
    dp = await _mk_project(session, "DP", "Удаляемый")
    op = await _mk_project(session, "OP", "Соседний")
    a1 = await _mk_task(session, dp, "DA1", "Задача А1")
    a2 = await _mk_task(session, dp, "DA2", "Задача А2")
    await _mk_task(session, op, "OB1", "Задача Б1")
    await _mk_relation(session, a1, a2, "blocked_by")  # только внутренняя связь
    await session.commit()

    body = await _get_preview(client, dp.id)
    cross = body["crossProject"]
    assert cross["relations"] == []
    assert cross["storyChildrenOutside"] == []
    assert cross["tasksInOutsideStories"] == []
    assert cross["psiLinks"] == []
    assert body["hasCrossProject"] is False


# ---------- AC-4.7.2.3: ничего не меняет, к ФС не обращается ----------


async def _snapshot_rows(session) -> dict:
    from repository.models.base import Base

    return {
        table.name: (
            await session.execute(sa.select(sa.func.count()).select_from(table))
        ).scalar_one()
        for table in Base.metadata.sorted_tables
    }


async def test_preview_no_fs_and_no_writes(session, projects_cleanup):
    """Подмена os.path/Path роняет любое обращение к ФС; снапшот строк всех
    таблиц до/после одинаков. Заглушки снимаются ДО ассертов: pytest при
    падении сам ходит в ФС (linecache → os.stat)."""
    data = await _seed_rich(session)
    await session.commit()

    from usecase.settings.projects import delete_preview

    fs_calls: list[str] = []

    def _deny(name):
        def fail(*_args, **_kwargs):
            fs_calls.append(name)
            raise AssertionError(f"предпросмотр обратился к ФС: {name}")

        return fail

    targets = [
        (os.path, "isdir", "os.path.isdir"),
        (os.path, "exists", "os.path.exists"),
        (os, "access", "os.access"),
        (os, "stat", "os.stat"),
        (pathlib.Path, "is_dir", "Path.is_dir"),
        (pathlib.Path, "exists", "Path.exists"),
        (pathlib.Path, "stat", "Path.stat"),
    ]
    originals = [(owner, name, getattr(owner, name)) for owner, name, _label in targets]

    before = await _snapshot_rows(session)
    try:
        for owner, name, label in targets:
            setattr(owner, name, _deny(label))
        preview = await delete_preview(session, data["dp"].id)
    finally:
        for owner, name, func in originals:  # owner+name+оригинал — без zip-распаковки
            setattr(owner, name, func)

    assert fs_calls == [], "обращений к ФС быть не должно"
    after = await _snapshot_rows(session)
    assert after == before, "предпросмотр не меняет данные"

    # масштаб совпал с тем, что увидит диалог (sanity-проверка)
    assert preview["project"]["mnemonic"] == "DP"
    assert preview["counts"]["tasks"] == 7
    assert preview["hasCrossProject"] is True


# ---------- AC-4.7.2.4: не UUID и не найден — 400 ----------


async def test_ac_4_7_2_4_not_uuid_400(client):
    r = await client.get("/api/v1/projects/not-a-uuid/delete-preview")
    assert r.status_code == 400, r.text
    assert "неверный идентификатор" in r.json()["message"]


async def test_ac_4_7_2_4_not_found_400(client):
    r = await client.get(f"/api/v1/projects/{uuid.uuid4()}/delete-preview")
    assert r.status_code == 400, r.text
    assert r.json()["message"] == "Проект не найден"


# ---------- AC-4.7.2.5: НФТ ≤500 мс на заполненной базе ----------


async def test_preview_under_500ms_on_filled_db(client, session, actor_id, projects_cleanup):
    """~10 000 связных строк (2000 задач + 6000 хроника + 4000 прогоны)
    батч-INSERT; порог 500 мс по СТ §4.7.2.6 — не занижать."""
    dp = await _mk_project(session, "DP", "Большой")
    op = await _mk_project(session, "OP", "Соседний")
    o_story = await _mk_task(session, op, "OS1", "История соседа", type_key="story")
    type_id, flow_version_id = await _flow_ids(session, "common_task")

    n_tasks = 2000
    task_rows = [
        {
            "id": uuid.uuid4(),
            "project_id": dp.id,
            "code": f"BT{i:05d}",
            "task_type_id": type_id,
            "title": f"Массовая задача {i}",
            "description_md": "",
            "status_key": "todo",
            "flow_version_id": flow_version_id,
            "priority": "medium",
            "story_id": None,
            "author_id": actor_id,
        }
        for i in range(n_tasks)
    ]
    await session.execute(sa.insert(Task), task_rows)
    await session.execute(
        sa.insert(Chronicle),
        [
            {
                "id": uuid.uuid4(),
                "task_id": row["id"],
                "event_type": "agent",
                "author_kind": "agent",
                "message": f"строка хроники {j}",
            }
            for row in task_rows
            for j in range(3)  # 3 записи хроники на задачу
        ],
    )
    finished = datetime.datetime.now(datetime.UTC)
    await session.execute(
        sa.insert(TaskRun),
        [
            {
                "id": uuid.uuid4(),
                "task_id": row["id"],
                "agent_id": actor_id,
                "status_key": "run",
                "attempt_no": attempt,
                "finished_at": None if attempt == 2 else finished,
            }
            for row in task_rows
            for attempt in (1, 2)  # два прогона на задачу, второй активный
        ],
    )
    # связность с соседом: межпроектная связь + пункт ПСИ соседа на мою задачу
    first = (await session.execute(sa.select(Task).where(Task.code == "BT00000"))).scalar_one()
    o_task = await _mk_task(session, op, "OPX", "Задача соседа")
    await _mk_relation(session, first, o_task, "do_after")
    await _mk_psi_checklist(session, o_story, [(1, first.id, None)])
    await session.commit()
    # актуальная статистика после массовых вставок: без ANALYZE планировщик
    # уходит в seq-scan и порог 500 мс (СТ §4.7.2.6) ломается на грязной БД
    await session.execute(sa.text("ANALYZE task, chronicle, task_run, task_relation"))

    # прогрев (холодный старт: компиляция плана, кэши соединения) не входит
    # в замер — под нагрузкой живого конвейера холодный запрос шумит в разы
    await client.get(f"/api/v1/projects/{dp.id}/delete-preview")
    t0 = time.perf_counter()
    r = await client.get(f"/api/v1/projects/{dp.id}/delete-preview")
    elapsed = time.perf_counter() - t0
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["counts"]["tasks"] == n_tasks
    assert body["counts"]["chronicle"] == 3 * n_tasks
    assert body["counts"]["runs"] == 2 * n_tasks
    assert body["counts"]["relations"] == 1
    assert body["hasCrossProject"] is True
    assert elapsed <= 0.5, f"предпросмотр дольше 500 мс: {elapsed * 1000:.0f} мс (СТ §4.7.2.6)"
