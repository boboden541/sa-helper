"""FNR-22 волны 2 и 6: правила истории в детях (4.2.2), старт после вливания
предшественника и ручная блокировка истории (4.2.3), «Проверки приёмки» первой
(4.2.4 п.1), охват файлов и горячие файлы (4.6.2)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import sqlalchemy as sa
from repository.flow_queries import current_flow_version_id
from repository.models import AppSetting, Chronicle, Task, TaskBranch, TaskRelation, TaskType, User

from daemon.runner.agent_runner import RunRequest
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_conveyor_autonomy import FULL_SPEC
from tests.daemon.test_create_tasks_tool import _create_tasks_cb, _tool
from tests.daemon.test_heartbeat_retry import _maker
from tests.daemon.test_report_tasks_create import _ready_story

SPEC = FULL_SPEC.replace("Место — после основы.", "Место — в шапке.")

STORY_MD = """## Как переносить
CSS прототипа переносится как есть, старые стили заменяются.

## Критерии приёмки
1. Шапка из четырёх элементов.
2. Пилюля паузы янтарная.
3. Сверка с прототипом всех экранов (уровень истории).
"""


async def _fresh(_test_db):
    await _test_db.dispose()
    maker = _maker(_test_db)
    async with maker() as s:
        await s.execute(
            sa.text(
                "TRUNCATE task, task_run, task_tag, tag, chronicle, notification, task_relation, "
                "checklist, checklist_item, task_assignee, task_branch RESTART IDENTITY CASCADE"
            )
        )
        await s.execute(sa.text("UPDATE project SET next_number = 1"))
        await s.commit()
    return maker


async def _mk(s, code, type_key, status, story=None, desc="", scope=None):
    pid = (await s.execute(sa.text("SELECT id FROM project WHERE mnemonic='AH'"))).scalar_one()
    tt = (await s.execute(sa.select(TaskType.id).where(TaskType.key == type_key))).scalar_one()
    author = (await s.execute(sa.select(User.id).where(User.name == "Алексей"))).scalar_one()
    task = Task(
        project_id=pid,
        code=code,
        task_type_id=tt,
        title=code,
        description_md=desc,
        status_key=status,
        flow_version_id=await current_flow_version_id(s, tt),
        priority="medium",
        author_id=author,
        story_id=story.id if story else None,
        file_scope=scope,
    )
    s.add(task)
    await s.flush()
    return task


async def _set_story_md(_test_db, code, md):
    async with _maker(_test_db)() as s:
        await s.execute(sa.update(Task).where(Task.code == code).values(description_md=md))
        await s.commit()


async def _call(_test_db, code, agent_id, tasks):
    cb = await _create_tasks_cb(_test_db, code, agent_id, spec_mode="strict")
    tool, _ = _tool(RunRequest(task_code=code, context_md="c", create_tasks=cb))
    return json.loads((await tool({"tasks": tasks}))["content"][0]["text"])


def _item(title, desc=SPEC, tags=("ui",), scope=("frontend/src/x/**",), **extra):
    item = {"title": title, "description_md": desc, "tags": list(tags), **extra}
    if scope is not None:
        item["file_scope"] = list(scope)
    return item


def _acc(desc=SPEC + "\nПроверяет AC истории 1."):
    return _item("Проверки приёмки", desc=desc, tags=("acceptance", "ui"), scope=None)


# --- 4.2.2: правила истории ---------------------------------------------------


async def test_child_context_has_story_rules_verbatim(_test_db):
    """AC-4.2.2.1: контекст ребёнка содержит раздел «Как переносить» дословно."""
    from usecase.task.context_bundle import build_context_md

    maker = await _fresh(_test_db)
    async with maker() as s:
        story = await _mk(s, "AH-1", "story", "in_progress", desc="## Контекст\nфон\n" + STORY_MD)
        child = await _mk(s, "AH-2", "common_task", "in_progress", story=story, desc="своё")
        solo = await _mk(s, "AH-3", "common_task", "in_progress", desc="одиночная")
        await s.commit()
        ctx = await build_context_md(s, child)
        assert "## Правила истории AH-1 (неизменяемые)" in ctx
        assert "CSS прототипа переносится как есть, старые стили заменяются." in ctx
        assert "фон" not in ctx.split("(неизменяемые)", 1)[1].split("##", 2)[0]
        # блок — сразу после постановки ребёнка
        assert ctx.index("## Постановка") < ctx.index("## Правила истории")
        assert "Правила истории" not in await build_context_md(s, solo)


async def test_uncovered_story_criterion_rejects_children(_test_db):
    """AC-4.2.2.2: критерий истории без «AC истории N» у ребёнка и без пометки
    «уровень истории» отклоняет создание детей; покрытие — проходит."""
    agent_id, code = await _ready_story(_test_db)
    await _set_story_md(_test_db, code, STORY_MD)
    out = await _call(_test_db, code, agent_id, [_acc(), _item("Шапка")])
    assert out["created"] == []
    assert any("AC истории 2" in f and "уровень истории" in f for f in out["failed"])
    out = await _call(
        _test_db, code, agent_id, [_acc(), _item("Шапка", desc=SPEC + "\nAC истории 2.")]
    )
    assert [c["title"] for c in out["created"]] == ["Проверки приёмки", "Шапка"], out


async def test_long_story_rules_reject_children(_test_db):
    """AC-4.2.2.3: правила истории длиннее 8000 знаков — дети не создаются."""
    agent_id, code = await _ready_story(_test_db)
    await _set_story_md(_test_db, code, "## Правила истории\n" + "правило. " * 1000)
    out = await _call(_test_db, code, agent_id, [_acc(), _item("Шапка")])
    assert out["created"] == []
    assert any("8000" in f and "сократить" in f for f in out["failed"])


# --- 4.2.4 п.1: «Проверки приёмки» первой --------------------------------------


async def test_acceptance_first_and_auto_dependencies(_test_db):
    """AC-4.2.4.1: у новой истории без ребёнка «Проверки приёмки» дети не
    создаются; с ним он создаётся первым, остальные зависят от него; охват
    сохраняется, у приёмки по умолчанию — её каталог."""
    agent_id, code = await _ready_story(_test_db)
    out = await _call(_test_db, code, agent_id, [_item("Шапка")])
    assert out["created"] == [] and any("Проверки приёмки" in f for f in out["failed"])
    out = await _call(
        _test_db,
        code,
        agent_id,
        [_item("Шапка"), _item("Доска", scope=("frontend/src/board/**",)), _acc()],
    )
    titles = [c["title"] for c in out["created"]]
    assert titles == ["Проверки приёмки", "Шапка", "Доска"], out
    async with _maker(_test_db)() as s:
        acc = (
            await s.execute(sa.select(Task).where(Task.title == "Проверки приёмки"))
        ).scalar_one()
        assert acc.file_scope == [f".harness/acceptance/{code}/**"]
        for title in ("Шапка", "Доска"):
            child = (await s.execute(sa.select(Task).where(Task.title == title))).scalar_one()
            rel = (
                await s.execute(
                    sa.select(TaskRelation.kind).where(
                        TaskRelation.from_task == child.id, TaskRelation.to_task == acc.id
                    )
                )
            ).scalar_one()
            assert rel == "blocked_by"
        board = (await s.execute(sa.select(Task).where(Task.title == "Доска"))).scalar_one()
        assert board.file_scope == ["frontend/src/board/**"]


async def test_child_without_scope_fails_alone(_test_db):
    """4.6.2 п.5: ребёнок истории без охвата не создаётся, остальные — да."""
    agent_id, code = await _ready_story(_test_db)
    out = await _call(_test_db, code, agent_id, [_acc(), _item("Шапка"), _item("Без", scope=None)])
    assert [c["title"] for c in out["created"]] == ["Проверки приёмки", "Шапка"]
    assert any("file_scope" in f and "«Без»" in f for f in out["failed"])


async def test_order_words_without_links_rejected(_test_db):
    """AC-4.2.3.3: «после основы» без зависимостей — отказ с подсказкой."""
    agent_id, code = await _ready_story(_test_db)
    later = _item("Экраны", desc=SPEC + "\nДелается после задачи «Основа».")
    out = await _call(_test_db, code, agent_id, [_acc(), _item("Основа"), later])
    assert out["created"] == []
    assert any("depends_on" in f and "словами" in f for f in out["failed"])
    later["depends_on"] = ["Основа"]
    out = await _call(_test_db, code, agent_id, [_acc(), _item("Основа"), later])
    assert len(out["created"]) == 3, out


# --- 4.2.3: старт после вливания, отмена, ручная блокировка ------------------


async def test_blocker_released_by_merge_not_status(_test_db):
    """AC-4.2.3.1/4.2.3.2: «Готово» без вливания держит, вливание снимает;
    отменённый предшественник истории держит с причиной; вне истории — прежнее."""
    from domain.transition.engine import LINKS_BLOCKED, Subject, check_edge
    from domain.transition.graph import load_graph
    from usecase.task.blockers import CANCELED_REASON, NOT_MERGED_REASON, open_blockers
    from usecase.task.gates import load_gate_data

    maker = await _fresh(_test_db)
    async with maker() as s:
        story = await _mk(s, "AH-1", "story", "in_progress")
        base = await _mk(s, "AH-2", "common_task", "done", story=story)
        child = await _mk(s, "AH-3", "common_task", "todo", story=story)
        solo_dep = await _mk(s, "AH-4", "common_task", "canceled")
        solo = await _mk(s, "AH-5", "common_task", "todo")
        s.add(TaskRelation(from_task=child.id, to_task=base.id, kind="blocked_by"))
        s.add(TaskRelation(from_task=solo.id, to_task=solo_dep.id, kind="blocked_by"))
        branch = TaskBranch(task_id=base.id, branch_name="task/AH-2", worktree_path="/x")
        s.add(branch)
        await s.commit()

        assert [b.reason for b in await open_blockers(s, child)] == [NOT_MERGED_REASON]
        gates = await load_gate_data(s, child)
        graph = await load_graph(s, await current_flow_version_id(s, child.task_type_id))
        denied = check_edge(graph, "todo", "in_progress", Subject(kind="auto"), gates)
        assert not denied.allowed and denied.code == LINKS_BLOCKED
        assert "не влита в ветку истории" in denied.reason
        assert await open_blockers(s, solo) == [], "вне истории отмена разблокирует"

        branch.merged_at = sa.func.now()
        await s.commit()
        assert await open_blockers(s, child) == []

        base.status_key = "canceled"
        await s.commit()
        assert [b.reason for b in await open_blockers(s, child)] == [CANCELED_REASON]


async def test_manual_story_block_survives_active_child(_test_db):
    """AC-4.2.3.4: человек блокирует историю, у которой ребёнок на ревью, —
    M1 её не поднимает; блокировку конвейера (M5) M1 по-прежнему снимает."""
    from usecase.story.mirror import recompute_story_mirroring
    from usecase.task.transition import apply_force

    maker = await _fresh(_test_db)
    async with maker() as s:
        story = await _mk(s, "AH-1", "story", "in_progress")
        await _mk(s, "AH-2", "common_task", "in_review", story=story)
        await s.commit()
        human = (await s.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()
        await apply_force(s, human, "AH-1", "blocked", "пилот FNR-22: стоп")
        story = (await s.execute(sa.select(Task).where(Task.code == "AH-1"))).scalar_one()
        assert story.blocked_rule == "MANUAL"
        assert await recompute_story_mirroring(s, story) is None
        await s.refresh(story)
        assert story.status_key == "blocked"

        story.blocked_rule = "M5"
        await s.commit()
        assert await recompute_story_mirroring(s, story) == "M1"


# --- 4.6.2: горячие файлы в автостарте ---------------------------------------


async def test_hot_file_overlap_waits_with_do_after(_test_db):
    """AC-4.6.2.1/4.6.2.2: общий горячий файл с работающей соседкой — ждать
    (связь «после» и одна запись хроники); непересекающийся охват — стартует;
    без охвата — одно предупреждение. AUTO_START уважает ожидание."""
    from daemon.scheduler.file_scope import NO_SCOPE_NOTE, hot_file_wait

    maker = await _fresh(_test_db)
    async with maker() as s:
        await s.execute(sa.delete(AppSetting).where(AppSetting.key == "merge.hot_files"))
        s.add(AppSetting(key="merge.hot_files", value="frontend/src/styles.css"))
        await s.commit()
    try:
        async with maker() as s:
            story = await _mk(s, "AH-1", "story", "in_progress")
            await _mk(
                s,
                "AH-2",
                "common_task",
                "in_progress",
                story=story,
                scope=["frontend/src/styles.css", "frontend/src/board/**"],
            )
            queued = await _mk(
                s, "AH-3", "common_task", "todo", story=story, scope=["frontend/src/styles.css"]
            )
            apart = await _mk(s, "AH-4", "common_task", "todo", story=story, scope=["backend/**"])
            bare = await _mk(s, "AH-5", "common_task", "todo", story=story)
            await s.commit()

            reason = await hot_file_wait(s, queued)
            assert reason == "ждёт AH-2: общий горячий файл frontend/src/styles.css"
            await s.commit()
            assert await hot_file_wait(s, queued) == reason
            await s.commit()
            notes = (
                (
                    await s.execute(
                        sa.select(Chronicle.message).where(Chronicle.task_id == queued.id)
                    )
                )
                .scalars()
                .all()
            )
            assert notes == ["Ждёт AH-2: общий горячий файл frontend/src/styles.css"]
            rel = (
                await s.execute(
                    sa.select(TaskRelation.kind).where(TaskRelation.from_task == queued.id)
                )
            ).scalar_one()
            assert rel == "do_after"

            assert await hot_file_wait(s, apart) is None
            assert await hot_file_wait(s, bare) is None
            assert await hot_file_wait(s, bare) is None
            await s.commit()
            bare_notes = (
                (await s.execute(sa.select(Chronicle.message).where(Chronicle.task_id == bare.id)))
                .scalars()
                .all()
            )
            assert len(bare_notes) == 1 and bare_notes[0].startswith(NO_SCOPE_NOTE)

            agent = (await s.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()
            assignments = {(str(queued.task_type_id), "in_progress"): [agent.id]}
            rows = [SimpleNamespace(Task=queued), SimpleNamespace(Task=apart)]
            promoted = await Daemon(maker, runner=None)._auto_promote_queue(
                s, rows, assignments, {}
            )
            assert promoted == 1
            states = dict(
                (
                    await s.execute(
                        sa.select(Task.code, Task.status_key).where(Task.code.in_(("AH-3", "AH-4")))
                    )
                ).all()
            )
            assert states == {"AH-3": "todo", "AH-4": "in_progress"}
    finally:
        async with maker() as s:
            await s.execute(sa.delete(AppSetting).where(AppSetting.key == "merge.hot_files"))
            await s.commit()


async def test_hot_file_ignores_sibling_in_terminal_status_of_any_flow(_test_db):
    """Схема со своими статусами (VITRINA: «zaversheno»): закрытая соседка
    горячий файл не держит — по признаку статуса схемы, а не по ключу."""
    from repository.models import FlowStatus

    from daemon.scheduler.file_scope import hot_file_wait

    maker = await _fresh(_test_db)
    async with maker() as s:
        await s.execute(sa.delete(AppSetting).where(AppSetting.key == "merge.hot_files"))
        s.add(AppSetting(key="merge.hot_files", value="frontend/src/styles.css"))
        await s.commit()
    status_row = None
    try:
        async with maker() as s:
            story = await _mk(s, "AH-1", "story", "in_progress")
            other = await _mk(
                s, "AH-2", "common_task", "in_progress", story=story, scope=["frontend/src/**"]
            )
            queued = await _mk(
                s, "AH-3", "common_task", "todo", story=story, scope=["frontend/src/styles.css"]
            )
            await s.commit()
            assert await hot_file_wait(s, queued)  # соседка работает — ждать
            await s.commit()
            status_row = (
                await s.execute(
                    sa.select(FlowStatus).where(
                        FlowStatus.flow_version_id == other.flow_version_id,
                        FlowStatus.status_key == "in_progress",
                    )
                )
            ).scalar_one()
            status_row.is_terminal = True  # как «zaversheno» в своей схеме проекта
            await s.commit()
            assert await hot_file_wait(s, queued) is None
    finally:
        async with maker() as s:
            if status_row is not None:
                await s.execute(
                    sa.update(FlowStatus)
                    .where(FlowStatus.id == status_row.id)
                    .values(is_terminal=False)
                )
            await s.execute(sa.delete(AppSetting).where(AppSetting.key == "merge.hot_files"))
            await s.commit()
