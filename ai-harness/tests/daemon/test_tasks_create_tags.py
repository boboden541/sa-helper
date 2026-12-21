"""AH-378: теги детям при нарезке истории — блок tasks_create отчёта и
MCP-инструмент create_tasks принимают tags[].

AC: нарезанная история даёт детей с тегами; существующие лейблы
переиспользуются, новые — создаются; валидация — список строк, до 8 меток
Планировщика на подзадачу, дубли схлопываются; needs_e2e у ребёнка — тот
тег, по которому демон сам поднимает песок на приёмке
(qa_lifecycle._LIFECYCLE_TAG), ручной простановки больше не требуется.
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from repository.models import Chronicle, Tag, Task, TaskTag

from daemon.runner.agent_runner import RunRequest
from tests.daemon.test_create_tasks_tool import _create_tasks_cb, _tool
from tests.daemon.test_heartbeat_retry import _maker
from tests.daemon.test_report_tasks_create import _apply, _ready_story


async def _labels_by_code(_test_db, story_code) -> dict[str, list[str]]:
    """Метки детей истории (сортированные) — task_tag без порядка вставки,
    состав важнее очередности: авторский by_ai + метки элемента."""
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == story_code))).scalar_one()
        rows = (
            await s.execute(
                sa.select(Task.code, Tag.label)
                .join(TaskTag, TaskTag.task_id == Task.id)
                .join(Tag, Tag.id == TaskTag.tag_id)
                .where(Task.story_id == story.id)
                .order_by(Task.code, Tag.label)
            )
        ).all()
    out: dict[str, list[str]] = {}
    for code, label in rows:
        out.setdefault(code, []).append(label)
    return out


async def _tag_label_counts(_test_db) -> dict[str, int]:
    async with _maker(_test_db)() as s:
        rows = (await s.execute(sa.select(Tag.label, sa.func.count()).group_by(Tag.label))).all()
    return {label: n for label, n in rows}


async def _child_titles(_test_db, story_code) -> list[str]:
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == story_code))).scalar_one()
        return (
            (
                await s.execute(
                    sa.select(Task.title)
                    .where(Task.story_id == story.id)
                    .order_by(Task.code)
                )
            )
            .scalars()
            .all()
        )


async def _story_chronicle(_test_db, story_code) -> list[str]:
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == story_code))).scalar_one()
        return (
            (
                await s.execute(
                    sa.select(Chronicle.message)
                    .where(Chronicle.task_id == story.id)
                    .order_by(Chronicle.created_at)
                )
            )
            .scalars()
            .all()
        )


async def test_report_children_get_tags(_test_db):
    """Создание с тегами: существующий лейбл переиспользуется (без дубль-строки
    в tag), новые лейблы создаются и привязываются к ребёнку; без tags[] —
    как прежде, только авторский by_ai."""
    agent_id, code = await _ready_story(_test_db)
    async with _maker(_test_db)() as s:
        s.add(Tag(label="backend", is_author=False))  # лейбл, существующий до нарезки
        await s.commit()
    await _apply(
        _test_db,
        code,
        agent_id,
        [
            {"title": "Бэкенд-правка", "tags": ["backend", "needs_e2e", "db"]},
            {"title": "Без тегов"},
        ],
    )
    labels = await _labels_by_code(_test_db, code)
    assert labels["AH-2"] == ["backend", "by_ai", "db", "needs_e2e"], (
        "теги элемента проставлены ребёнку вместе с авторским by_ai"
    )
    assert labels["AH-3"] == ["by_ai"], "нет tags[] — только авторский, как прежде"
    counts = await _tag_label_counts(_test_db)
    assert counts["backend"] == 1, "существующий лейбл переиспользован, второй строки нет"
    assert counts["needs_e2e"] == 1 and counts["db"] == 1, "новые лейблы созданы"
    assert "needs_e2e" in labels["AH-2"], (
        "needs_e2e на ребёнке — демоновский подъём песка на приёмке (qa_lifecycle)"
    )


async def test_report_tags_dedup_and_shape(_test_db):
    """Валидация: список строк — не-строки мусор (фильтр), дубли схлопываются,
    голая строка вместо списка разворачивается в один тег (молчаливая потеря
    needs_e2e хуже лишней снисходительности)."""
    agent_id, code = await _ready_story(_test_db)
    await _apply(
        _test_db,
        code,
        agent_id,
        [
            {"title": "С дублями", "tags": [" ui ", "#ui", "ui", "needs_e2e", 42, None, ""]},
            {"title": "Голая строка", "tags": "backend"},
        ],
    )
    labels = await _labels_by_code(_test_db, code)
    assert labels["AH-2"] == ["by_ai", "needs_e2e", "ui"], (
        "дубли (« ui », #ui, ui) схлопнулись, не-строки и пустые отфильтрованы"
    )
    assert labels["AH-3"] == ["backend", "by_ai"], "голая строка — один тег, а не потеря"


async def test_report_tags_limit_8(_test_db):
    """Лимит Планировщика — 8 меток на подзадачу (в домене max_total=9 с
    авторским by_ai): 8 уникальных проходит, 9 — отказ элемента с причиной
    в хронике истории, остальные дети не страдают; дубли схлопываются ДО
    проверки лимита — раздутый повторами список из 8 уникальных проходит."""
    agent_id, code = await _ready_story(_test_db)
    eight = [f"метка-{i}" for i in range(8)]
    await _apply(_test_db, code, agent_id, [{"title": "Восемь меток", "tags": eight}])
    labels = await _labels_by_code(_test_db, code)
    assert len(labels["AH-2"]) == 9, "8 меток Планировщика + авторский by_ai проходят"

    nine = [f"метка-{i}" for i in range(9)]
    await _apply(
        _test_db,
        code,
        agent_id,
        [{"title": "Девять меток", "tags": nine}, {"title": "Хороший ребёнок"}],
    )
    titles = await _child_titles(_test_db, code)
    assert "Девять меток" not in titles, "ребёнок с 9 метками не создан"
    labels = await _labels_by_code(_test_db, code)
    assert labels["AH-3"] == ["by_ai"], (
        "отказ до создания — номер проекта не сгорает: «Хороший ребёнок» получил AH-3"
    )
    failures = [m for m in await _story_chronicle(_test_db, code) if "Не созданы подзадачи" in m]
    assert any(
        "Девять меток" in m and "Максимум 8 тегов" in m for m in failures
    ), "причина отказа элемента — в хронике истории"

    # дубли схлопываются до лимита: 16 записей → 8 уникальных — элемент проходит
    await _apply(
        _test_db, code, agent_id, [{"title": "Раздутый до лимита", "tags": eight + eight}]
    )
    labels = await _labels_by_code(_test_db, code)
    assert labels["AH-4"] == sorted(["by_ai"] + eight), (
        "дубли схлопнулись до лимита — элемент создан"
    )


async def test_create_tasks_tool_passes_tags(_test_db):
    """MCP-путь (create_tasks по ходу работы): tags[] доходит до детей с той же
    нормализацией (общий хелпер), отказ по лимиту — в failed ответа, не падение
    инструмента."""
    agent_id, code = await _ready_story(_test_db)
    cb = await _create_tasks_cb(_test_db, code, agent_id)
    req = RunRequest(task_code=code, context_md="c", create_tasks=cb)
    tool, _ = _tool(req)
    payload = json.loads(
        (
            await tool(
                {
                    "tasks": [
                        {"title": "С e2e", "tags": ["needs_e2e", "ui"]},
                        {"title": "С дублирующими", "tags": ["db", "#db"]},
                        {"title": "Слишком много", "tags": [f"т-{i}" for i in range(9)]},
                    ]
                }
            )
        )["content"][0]["text"]
    )
    assert [c["code"] for c in payload["created"]] == ["AH-2", "AH-3"], "коды созданных в ответе"
    assert len(payload["failed"]) == 1 and "Максимум 8 тегов" in payload["failed"][0], (
        "лимит — отказ элемента текстом в failed, не исключение"
    )
    labels = await _labels_by_code(_test_db, code)
    assert labels["AH-2"] == ["by_ai", "needs_e2e", "ui"], "теги проставлены через инструмент"
    assert labels["AH-3"] == ["by_ai", "db"], "дубль («db», #db) схлопнулся"
