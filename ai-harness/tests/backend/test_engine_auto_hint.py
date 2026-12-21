"""Подсказка про автозеркало в отказе движка на auto-ребре (AH-197).

Код отказа RUNNER_AGENT сохраняется во всех ветках — планировщик демона и
targeted-retry решают по коду, а не подстроками (engine.py:13-15); меняется
только человекочитаемый текст причины. Для runner=auto с непустым when отказ
объясняет, что переход выполнит автозеркало и какие условия (имена +
описания предикатов из REGISTRY mirroring/predicates.py); для auto без when —
«переход выполнит автомат»; для runner=human текст дословно прежний.
"""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Task, User
from usecase.task.create_task import CreateTaskInput, create_task


def _inp(**kw):
    base = dict(
        project_mnemonic="AH",
        type_key="story",
        title="Автоподсказка",
        priority="high",
        author_tag="by_human",
    )
    base.update(kw)
    return CreateTaskInput(**base)


async def _to_status(session, code, status):
    await session.execute(sa.update(Task).where(Task.code == code).values(status_key=status))
    await session.commit()


async def _graph_for(session, task):
    from domain.transition.graph import load_graph
    from usecase.task.transition import task_flow_version_id

    row = (await session.execute(sa.select(Task).where(Task.code == task.code))).scalar_one()
    return await load_graph(session, await task_flow_version_id(session, row))


async def _actor(session):
    return (await session.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()


async def test_runner_auto_refusal_includes_mirroring_hint(_test_db):
    """AC-T4-1: отказ на auto-ребре с when называет автозеркало, условие ребра
    (имена + описания предикатов из REGISTRY) и говорит, что предложение не нужно."""
    from domain.transition.engine import GateData, Subject, check_edge
    from sqlalchemy.ext.asyncio import async_sessionmaker

    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as session:
        actor = await _actor(session)
        t = await create_task(session, actor, _inp())
        await _to_status(session, t.code, "todo")
        graph = await _graph_for(session, t)

        d = check_edge(
            graph,
            "todo",
            "in_progress",
            Subject(kind="agent", assigned_statuses=frozenset({"todo"})),
            GateData(),
        )
        assert not d.allowed
        # код отказа прежний — потребители решают по коду
        assert d.code == "runner_agent"
        # подсказка про автозеркало и условие ребра (имя предиката из when)
        assert "автозеркало" in d.reason
        assert "children_any_active" in d.reason
        # человекочитаемое описание предиката из REGISTRY (predicates.py:64)
        assert "хотя бы один дочерний элемент в работе" in d.reason
        # подсказка действия: предложение не нужно, достаточное условие — дети
        assert "предложение не нужно" in d.reason


async def test_runner_auto_refusal_without_when_mentions_auto_only(_test_db):
    """auto-ребро без when: отказ объясняет «переход выполнит автомат» без имён
    предикатов (story in_testing→blocked, пресет story.yaml:77 — rule M4)."""
    from domain.transition.engine import GateData, Subject, check_edge
    from sqlalchemy.ext.asyncio import async_sessionmaker

    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as session:
        actor = await _actor(session)
        t = await create_task(session, actor, _inp(title="Автоподсказка M4"))
        await _to_status(session, t.code, "in_testing")
        graph = await _graph_for(session, t)

        d = check_edge(
            graph,
            "in_testing",
            "blocked",
            Subject(kind="agent", assigned_statuses=frozenset({"in_testing"})),
            GateData(),
        )
        assert not d.allowed
        assert d.code == "runner_agent"
        assert "исполнитель ребра — auto" in d.reason
        assert "переход выполнит автомат" in d.reason
        assert "автозеркало" not in d.reason


async def test_runner_agent_refusal_unchanged_for_agent_edge(_test_db):
    """AC-T4-2: для не-auto рёбер поведение движка не изменилось:
    (а) human-ребро истории — текст дословно прежний, без подсказки;
    (б) agent-ребро common_task — права пройдены, дальше отказывает гейт чеклиста."""
    from domain.transition.engine import GateData, Subject, check_edge
    from sqlalchemy.ext.asyncio import async_sessionmaker

    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as session:
        actor = await _actor(session)

        # (а) story todo→canceled — runner=human (story.yaml:62)
        story = await create_task(session, actor, _inp(title="Автоподсказка human"))
        await _to_status(session, story.code, "todo")
        story_graph = await _graph_for(session, story)
        d = check_edge(
            story_graph,
            "todo",
            "canceled",
            Subject(kind="agent", assigned_statuses=frozenset({"todo"})),
            GateData(),
        )
        assert not d.allowed
        assert d.code == "runner_agent"
        assert d.reason == "Переход недоступен агенту: исполнитель ребра — human"
        assert "автозеркало" not in d.reason

        # (б) common_task in_progress→in_review — runner=agent (FNR-21 FR-1):
        # отказ не runner_agent, а гейт чеклиста разработчика
        task = await create_task(session, actor, _inp(type_key="common_task", title="Задача"))
        await _to_status(session, task.code, "in_progress")
        task_graph = await _graph_for(session, task)
        d = check_edge(
            task_graph,
            "in_progress",
            "in_review",
            Subject(kind="agent", assigned_statuses=frozenset({"in_progress"})),
            GateData(),
        )
        assert not d.allowed
        assert d.code == "checklist_not_created"
