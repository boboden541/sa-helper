"""Внешние оракулы в движке переходов: программные проверки, доказательства,
неизвестности (миграция 0021). Агент не может ехать вперёд с непройденной
проверкой или битой ссылкой; done закрыт при открытых неизвестностях."""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from domain.transition.engine import (
    CHECK_FAILED,
    EVIDENCE_MISMATCH,
    UNKNOWNS_OPEN,
    GateData,
    Subject,
    check_edge,
)
from domain.transition.graph import Edge, FlowGraph, StatusDef
from repository.models import Task, TaskCheck, TaskClaim, Unknown
from usecase.task.create_task import CreateTaskInput, create_task
from usecase.task.gates import load_gate_data


def _graph() -> FlowGraph:
    statuses = {
        k: StatusDef(
            key=k,
            label=k,
            checklist_gate=None,
            is_entry=(k == "todo"),
            is_terminal=(k == "done"),
            is_blocking=(k == "blocked"),
            alias=None,
        )
        for k in ("todo", "in_progress", "review_ready", "in_review", "done", "blocked")
    }
    edges = (
        Edge("todo", "in_progress", "agent", "", None, False, False, False),
        Edge("in_progress", "review_ready", "agent", "", None, False, False, False),
        Edge("in_progress", "blocked", "auto_or_agent", "", None, False, False, False),
        Edge("review_ready", "in_review", "agent", "", None, False, False, False),
        Edge("in_review", "in_progress", "agent", "", None, False, False, False),
        Edge("in_review", "done", "agent", "", None, False, False, False),
    )
    by_from: dict[str, tuple[Edge, ...]] = {}
    for e in edges:
        by_from[e.from_status] = by_from.get(e.from_status, ()) + (e,)
    graph = FlowGraph(flow_version_id="v", statuses=statuses, edges=edges)
    object.__setattr__(graph, "_by_from", by_from)
    return graph


AGENT = Subject(kind="agent", assigned_statuses=frozenset({"in_progress", "in_review"}))
HUMAN = Subject(kind="human")


def test_failed_check_blocks_agent_forward_only():
    g = _graph()
    gates = GateData(failed_checks=(("build", "Сборка"), ("tests", "Тесты")))
    d = check_edge(g, "in_progress", "review_ready", AGENT, gates)
    assert not d.allowed and d.code == CHECK_FAILED
    assert "Сборка" in d.reason and "harness_check" in d.reason
    # escape в blocked и человеческий переход — не блокируются проверками
    assert check_edge(g, "in_progress", "blocked", AGENT, gates).allowed
    assert check_edge(g, "in_progress", "review_ready", HUMAN, gates).allowed
    # возврат на доработку (назад) — не вперёд, проверками не мешает
    assert check_edge(g, "in_review", "in_progress", AGENT, gates).allowed


def test_failed_check_blocks_final_done_despite_alphabetical_positions():
    """Номера статусов живых версий flow идут по алфавиту (done=2, in_testing=5):
    «вперёд» определяется классом стадии, и красная проверка держит переход
    агента «На тестировании → Готово» (AH-494: временная сверка 0/88 не удержала)."""
    kinds = {
        "blocked": None,
        "canceled": "closed",
        "done": "closed",
        "in_progress": "work",
        "in_review": "review",
        "in_testing": "acceptance",
        "todo": "decomposition",
    }
    statuses = {
        k: StatusDef(
            key=k,
            label=k,
            checklist_gate=None,
            is_entry=(k == "todo"),
            is_terminal=(k == "canceled"),
            is_blocking=(k == "blocked"),
            alias=None,
            kind=kind,
        )
        for k, kind in kinds.items()  # порядок словаря = алфавитный, как в живой базе
    }
    edges = (
        Edge("in_testing", "done", "agent", "", None, False, False, False),
        Edge("in_testing", "in_progress", "agent", "", None, False, False, False),
        Edge("in_testing", "canceled", "agent", "", None, False, False, False),
    )
    g = FlowGraph(flow_version_id="v", statuses=statuses, edges=edges)
    object.__setattr__(g, "_by_from", {"in_testing": edges})
    gates = GateData(failed_checks=(("visual", "Сверка с прототипом"),))
    tester = Subject(kind="agent", assigned_statuses=frozenset({"in_testing"}))
    d = check_edge(g, "in_testing", "done", tester, gates)
    assert not d.allowed and d.code == CHECK_FAILED
    # возврат в работу и отмена — не «вперёд», проверками не держатся
    assert check_edge(g, "in_testing", "in_progress", tester, gates).allowed
    assert check_edge(g, "in_testing", "canceled", tester, gates).code != CHECK_FAILED


def test_mismatched_claims_block_agent_forward():
    g = _graph()
    gates = GateData(mismatched_claims=2)
    d = check_edge(g, "in_progress", "review_ready", AGENT, gates)
    assert not d.allowed and d.code == EVIDENCE_MISMATCH
    assert check_edge(g, "in_progress", "review_ready", HUMAN, gates).allowed


def test_open_unknowns_block_done_for_everyone():
    g = _graph()
    gates = GateData(open_unknowns=1)
    d = check_edge(g, "in_review", "done", AGENT, gates)
    assert not d.allowed and d.code == UNKNOWNS_OPEN
    d2 = check_edge(g, "in_review", "done", HUMAN, gates)
    assert not d2.allowed and d2.code == UNKNOWNS_OPEN
    # не-done переходы открыты
    assert check_edge(g, "in_review", "in_progress", AGENT, gates).allowed


def test_clean_gates_do_not_interfere():
    g = _graph()
    assert check_edge(g, "in_progress", "review_ready", AGENT, GateData()).allowed


async def _task_in_progress(session, actor_id):
    from repository.models import User

    actor = await session.get(User, actor_id)
    t = await create_task(
        session,
        actor,
        CreateTaskInput(
            project_mnemonic="AH",
            type_key="common_task",
            title="Оракулы",
            priority="medium",
            author_tag="by_human",
        ),
    )
    await session.execute(
        sa.update(Task).where(Task.code == t.code).values(status_key="in_progress")
    )
    await session.commit()
    return (await session.execute(sa.select(Task).where(Task.code == t.code))).scalar_one()


async def test_gate_data_reads_latest_batch_and_claims(session, actor_id):
    task = await _task_in_progress(session, actor_id)
    old_batch = uuid.uuid4()
    new_batch = uuid.uuid4()
    session.add(
        TaskCheck(
            task_id=task.id,
            batch_id=old_batch,
            origin="daemon",
            check="build",
            title="Сборка",
            passed=False,
            detail="error",
        )
    )
    await session.commit()
    gates = await load_gate_data(session, task)
    assert gates.failed_checks == (("build", "Сборка"),)
    # новая пачка перекрывает старую: проверка пройдена — гейт чист
    session.add(
        TaskCheck(
            task_id=task.id,
            batch_id=new_batch,
            origin="daemon",
            check="build",
            title="Сборка",
            passed=True,
        )
    )
    await session.commit()
    gates = await load_gate_data(session, task)
    assert gates.failed_checks == ()
    # unknowns внутри «пройденной» проверки тоже не дают засчитать успех
    session.add(
        TaskCheck(
            task_id=task.id,
            batch_id=uuid.uuid4(),
            origin="agent",
            check="build",
            title="Сборка",
            passed=True,
            unknowns=["не удалось сравнить"],
        )
    )
    await session.commit()
    gates = await load_gate_data(session, task)
    assert gates.failed_checks == (("build", "Сборка"),)

    # утверждения: последний отчёт решает (run_id — реальные строки task_run)
    from repository.models import TaskRun, User

    agent = (
        await session.execute(sa.select(User).where(User.name == "Разработчик"))
    ).scalar_one_or_none()
    if agent is None:
        agent = User(name="Разработчик", user_type="agent")
        session.add(agent)
        await session.flush()
    agent_id = agent.id
    session.add_all(
        [
            TaskRun(
                task_id=task.id,
                agent_id=agent_id,
                status_key="in_progress",
                attempt_no=1,
                finished_at=sa.func.now(),
            ),
            TaskRun(
                task_id=task.id,
                agent_id=agent_id,
                status_key="in_progress",
                attempt_no=2,
                finished_at=sa.func.now(),
            ),
        ]
    )
    await session.flush()
    run_a, run_b = (
        (
            await session.execute(
                sa.select(TaskRun.id).where(TaskRun.task_id == task.id).order_by(TaskRun.started_at)
            )
        )
        .scalars()
        .all()[-2:]
    )
    session.add(
        TaskClaim(
            task_id=task.id,
            run_id=run_a,
            text="m",
            confidence="observed",
            evidence=["x.py:1"],
            verification=[],
            status="mismatch",
        )
    )
    await session.commit()
    assert (await load_gate_data(session, task)).mismatched_claims == 1
    session.add(
        TaskClaim(
            task_id=task.id,
            run_id=run_b,
            text="ok",
            confidence="observed",
            evidence=["y.py:1"],
            verification=[],
            status="verified",
        )
    )
    await session.commit()
    assert (await load_gate_data(session, task)).mismatched_claims == 0

    # неизвестности: считаются только открытые high/critical
    session.add(Unknown(task_id=task.id, question="Q1", question_hash="h1", severity="high"))
    session.add(Unknown(task_id=task.id, question="Q2", question_hash="h2", severity="medium"))
    session.add(
        Unknown(
            task_id=task.id,
            question="Q3",
            question_hash="h3",
            severity="critical",
            status="resolved",
            resolution="нашёл в migrations/0010",
        )
    )
    await session.commit()
    assert (await load_gate_data(session, task)).open_unknowns == 1
