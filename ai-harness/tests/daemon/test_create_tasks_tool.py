"""AH-196: MCP-инструмент create_tasks — дети истории создаются ПО ХОДУ РАБОТЫ.

AC-T3-1 — вызов инструмента создаёт детей истории (actor=агент прогона, статус
todo), ответ несёт коды для relations_updates;
AC-T3-2 — повторный вызов с тем же title не дублирует (общий хелпер сверки
с блоком tasks_create отчёта AH-195);
AC-T3-3 — подсказка об инструменте попадает в промт только при подключённом
колбэке; ошибка «задача не история» — текстом агенту, не падение прогона.
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from repository.models import Chronicle, Task

from daemon.runner import agent_runner as ar
from daemon.runner.agent_runner import RunRequest
from daemon.runner.harness_server import harness_server
from daemon.runner.harness_tools import harness_tools_note
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker, _ready_task
from tests.daemon.test_report_tasks_create import _children, _ready_story


class _FakeSDK:
    """Минимальный SDK: только MCP-часть (как в test_ask_person)."""

    @staticmethod
    def tool(name, description, schema):
        def deco(fn):
            fn.__tool_name__ = name
            return fn

        return deco

    @staticmethod
    def create_sdk_mcp_server(name, tools):
        return {"name": name, "tools": tools}


async def _create_tasks_cb(_test_db, code, agent_id, spec_mode: str = "off"):
    """Колбэк из фабрики демона — как в run.py: сессия сборки запроса закрылась,
    колбэк открывает свою (task.id прочитан фабрикой из ORM-объекта). Механику
    создания проверяем без проверки постановки (spec_mode=off); строгий режим —
    отдельные тесты test_task_spec_*."""
    maker = _maker(_test_db)
    async with maker() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        return Daemon(maker, runner=None)._create_tasks_factory(
            story, agent_id, {"daemon.task_spec_check": spec_mode}
        )


def _tool(req: RunRequest):
    """Инструмент create_tasks из in-process сервера «harness»."""
    server = harness_server(_FakeSDK(), req)
    assert server is not None, "колбэк подключён — сервер инструментов должен быть"
    srv, names = server
    return next(t for t in srv["tools"] if t.__tool_name__ == "create_tasks"), names


async def test_create_tasks_tool_creates_children(_test_db):
    """AC-T3-1: вызов инструмента создаёт детей истории — actor=агент прогона,
    статус todo (минуя pending), ответ несёт коды."""
    agent_id, code = await _ready_story(_test_db)
    cb = await _create_tasks_cb(_test_db, code, agent_id)
    req = RunRequest(task_code=code, context_md="c", create_tasks=cb)
    tool, names = _tool(req)
    assert "create_tasks" in names, "колбэк create_tasks подключён"
    assert names == ["create_tasks", "verify_claims"], (
        "колбэки + самопроверка claims (общий инструмент конвейера)"
    )
    out = await tool(
        {
            "tasks": [
                {
                    "title": "Подзадача А",
                    "description_md": "Сделать А",
                    "priority": "high",
                    "type_key": "common_task",
                },
                {"title": "Подзадача Б"},
            ]
        }
    )
    payload = json.loads(out["content"][0]["text"])
    assert [c["code"] for c in payload["created"]] == ["AH-2", "AH-3"], "ответ несёт коды"
    assert payload["created"][0] == {"code": "AH-2", "title": "Подзадача А"}
    assert payload["skipped"] == [] and payload["failed"] == []
    children = await _children(_test_db, code)
    assert [c.code for c in children] == ["AH-2", "AH-3"]
    assert all(c.status_key == "todo" for c in children), "дети сразу todo"
    assert all(str(c.author_id) == str(agent_id) for c in children), "автор детей — агент прогона"
    assert children[0].priority == "high"
    assert children[1].priority == "medium", "нет priority — приоритет истории"
    assert children[0].description_md == "Сделать А"


async def test_create_tasks_tool_idempotent(_test_db):
    """AC-T3-2: повторный вызов с тем же title не дублирует — пропуск по
    нормализованному title, счётчик в хронике истории."""
    agent_id, code = await _ready_story(_test_db)
    cb = await _create_tasks_cb(_test_db, code, agent_id)
    req = RunRequest(task_code=code, context_md="c", create_tasks=cb)
    tool, _ = _tool(req)
    first = json.loads((await tool({"tasks": [{"title": "Подзадача А"}]}))["content"][0]["text"])
    assert [c["code"] for c in first["created"]] == ["AH-2"]
    # вариации пробелов нормализуются в тот же title; новая задача создаётся
    second = json.loads(
        (await tool({"tasks": [{"title": "  Подзадача  А "}, {"title": "Подзадача В"}]}))[
            "content"
        ][0]["text"]
    )
    assert second["skipped"] == ["Подзадача А"], "повтор с тем же title — пропуск"
    assert [c["code"] for c in second["created"]] == ["AH-3"]
    children = await _children(_test_db, code)
    assert [c.code for c in children] == ["AH-2", "AH-3"], "дубль не создан"
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        messages = (
            (await s.execute(sa.select(Chronicle.message).where(Chronicle.task_id == story.id)))
            .scalars()
            .all()
        )
        assert any(
            "Подзадачи созданы агентом по ходу работы (create_tasks: 1 шт., "
            "пропущено дублей 1)" in m
            for m in messages
        ), "итог вызова — в хронике истории"


async def test_create_tasks_tool_rejects_non_story(_test_db):
    """Задача прогона не история — ошибка инструмента текстом агенту (не падение),
    дети-сироты не создаются."""
    agent_id, code = await _ready_task(_test_db)  # common_task
    cb = await _create_tasks_cb(_test_db, code, agent_id)
    req = RunRequest(task_code=code, context_md="c", create_tasks=cb)
    tool, _ = _tool(req)
    out = await tool({"tasks": [{"title": "Сирота без истории"}]})
    assert "не выполнен" in out["content"][0]["text"]
    assert "не история" in out["content"][0]["text"]
    assert await _children(_test_db, code) == [], "дети не созданы"
    # пустой/битый args —_usage-подсказка без вызова колбэка
    empty = await tool({})
    assert "tasks обязателен" in empty["content"][0]["text"]


def test_harness_tools_note_mentions_create_tasks():
    """AC-T3-3: подсказка об инструменте — в note и в промте — только при
    подключённом колбэке; формулировка ведёт к relations_updates."""

    async def create_tasks(tasks):
        return {"created": [], "skipped": [], "failed": []}

    with_cb = RunRequest(task_code="AH-1", context_md="c", create_tasks=create_tasks)
    note = harness_tools_note(with_cb)
    assert "mcp__harness__create_tasks" in note
    # 25.12.2026: порядок детей — полем depends_on (связь заводит демон)
    assert "depends_on" in note, "подсказка объясняет, как задать порядок детей"
    assert "mcp__harness__create_tasks" in ar._build_prompt(with_cb)

    without_cb = RunRequest(task_code="AH-1", context_md="c")
    assert "create_tasks" not in harness_tools_note(without_cb)
    assert "create_tasks" not in ar._build_prompt(without_cb), "без колбэка подсказки нет"

    async def ask_person(question, choices=None):
        return {}

    both = RunRequest(
        task_code="AH-1", context_md="c", ask_person=ask_person, create_tasks=create_tasks
    )
    note_both = harness_tools_note(both)
    assert "mcp__harness__ask_person" in note_both
    assert "mcp__harness__create_tasks" in note_both, "подсказки инструментов соседствуют"


async def test_create_tasks_truncates_long_title(_test_db):
    """Фикс AH-278 (16.12): title длиннее 64 символов не отваливается —
    демон обрезает с «…», полный текст переезжает в описание (замечания
    ревизии ПСИ больше не теряются молча)."""
    agent_id, code = await _ready_story(_test_db)
    cb = await _create_tasks_cb(_test_db, code, agent_id)
    req = RunRequest(task_code=code, context_md="c", create_tasks=cb)
    tool, _names = _tool(req)
    long = "[ПСИ] Дельта-регистрация оставляет пустые группы-фантомы в psi.md и psi-чеклисте"
    out = await tool({"tasks": [{"title": long, "description_md": "чинить фантомы"}]})
    payload = json.loads(out["content"][0]["text"])
    assert payload["created"], "подзадача создана, а не отклонена лимитом названия"
    kids = await _children(_test_db, code)
    assert kids[0].title == long[:63] + "…"
    assert kids[0].description_md.startswith(f"Полное название: {long}")
    assert "чинить фантомы" in kids[0].description_md
