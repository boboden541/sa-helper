"""Волна 3 FNR-21 FR-6.2/6.3/6.4: watermark-миграция контекста.

Капсула передачи (лимиты секций), watermark-хук (жёлтый/красный пороги,
грейс, финализирующие инструменты и git-фиксация разрешены), лёгкий старт
контекста (тяжёлые секции пропущены, капсула-код), коды исходов (resume
исключён, handoff-наборы расширены), бюджетный стоп-кран демона."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from repository.models import TaskRun

from daemon.config import _DEFAULTS as DEFAULTS
from daemon.runner.agent_runner import RunRequest
from daemon.runner.harness_tools import watermark_hook
from daemon.scheduler.handoff import build_capsule_md
from daemon.scheduler.helpers import (
    HANDOFF_CONTEXT_CODES,
    HANDOFF_OUTCOMES,
    STALL_EXEMPT_OUTCOMES,
    git_diff_stat_summary,
)
from daemon.scheduler.resume import RESUME_RETRY_REASONS

# --- капсула FR-6.3 ---------------------------------------------------------


def _capsule(**overrides) -> dict:
    base = {
        "goal_and_constraints": "Починить экспорт, инвариант: не ломать импорт",
        "done_and_verified": "Коммит abc1234, ruff зелёный",
        "next_step": "daemon/export.py:42 — заменить SQL на параметризованный",
        "pitfalls_and_dead_ends": "Прямой UPDATE через ORM падает на триггере",
        "workspace_state": "Ветка task/AH-1, worktree чист",
    }
    base.update(overrides)
    return base


def test_capsule_md_valid():
    md = build_capsule_md(_capsule())
    assert "Handoff-капсула" in md
    assert "daemon/export.py:42" in md


def test_capsule_md_rejects_oversize_section():
    with pytest.raises(ValueError) as err:
        build_capsule_md(_capsule(next_step="x" * 1300))
    assert "next_step" in str(err.value) and "1200" in str(err.value)


def test_capsule_md_rejects_missing_section():
    with pytest.raises(ValueError) as err:
        build_capsule_md({k: v for k, v in _capsule().items() if k != "next_step"})
    assert "next_step" in str(err.value)


def test_capsule_md_accepts_max_size():
    huge = {k: v for k, v in _capsule().items()}
    huge["done_and_verified"] = "д" * 1500
    huge["pitfalls_and_dead_ends"] = "п" * 1200
    huge["next_step"] = "н" * 1200
    huge["goal_and_constraints"] = "г" * 600
    huge["workspace_state"] = "w" * 500
    md = build_capsule_md(huge)  # 5000 < 6000 — принимается
    assert md.startswith("# Handoff-капсула")


# --- watermark-хук FR-6.2 ---------------------------------------------------


def _req(usage: dict | None, thresholds: dict | None = None) -> RunRequest:
    req = RunRequest(task_code="AH-MIG", context_md="")
    req.watermark = thresholds or {
        "handoff": 1000,
        "hard": 1500,
        "grace": 2,
        "max_run_tokens": 0,
        "max_task_tokens": 0,
    }

    async def snap():
        return usage

    req.usage_snapshot = snap
    return req


def _with_request_stop(req: RunRequest) -> list[int]:
    calls: list[int] = []

    async def request_stop() -> None:
        calls.append(1)

    req.request_stop = request_stop
    return calls


async def test_below_threshold_noop():
    hook = watermark_hook(_req({"last_context": 500}))
    assert await hook({"tool_name": "Read", "tool_input": {}}, "t1") == {}


async def test_yellow_activates_and_denies_research():
    req = _req({"last_context": 1200})
    hook = watermark_hook(req)
    res = await hook({"tool_name": "Read", "tool_input": {}}, "t1")
    out = res["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    assert "МИГРАЦИИ" in out["permissionDecisionReason"]
    assert req.turn_state["migration_activated"] is True
    # событие системы ушло в лог (emit без on_event — no-op, ошибок нет)


async def test_harness_tools_and_git_commit_allowed_in_migration():
    req = _req({"last_context": 1200})
    hook = watermark_hook(req)
    await hook({"tool_name": "Read", "tool_input": {}}, "t1")  # активировать
    assert await hook({"tool_name": "mcp__harness__save_handoff", "tool_input": {}}, "t2") == {}
    assert await hook({"tool_name": "mcp__harness__submit_report", "tool_input": {}}, "t3") == {}
    assert (
        await hook(
            {"tool_name": "Bash", "tool_input": {"command": "git add -A && git commit -m WIP"}},
            "t4",
        )
        == {}
    )
    assert await hook({"tool_name": "Bash", "tool_input": {"command": "git status"}}, "t5") == {}


async def test_grace_exhausted_hard_directive():
    req = _req({"last_context": 1200})
    hook = watermark_hook(req)
    await hook({"tool_name": "Read", "tool_input": {}}, "t1")
    for i in range(2):  # grace=2
        await hook({"tool_name": "Grep", "tool_input": {}}, f"g{i}")
    res = await hook({"tool_name": "Edit", "tool_input": {}}, "e1")
    assert "ПЕРЕПОЛНЕНО" in res["hookSpecificOutput"]["permissionDecisionReason"]


async def test_red_threshold_hard_immediately():
    req = _req({"last_context": 1600})
    hook = watermark_hook(req)
    res = await hook({"tool_name": "Glob", "tool_input": {}}, "t1")
    assert "ПЕРЕПОЛНЕНО" in res["hookSpecificOutput"]["permissionDecisionReason"]
    assert req.turn_state.get("hard_migration") is True


def test_blocked_report_in_migration_becomes_migration():
    """Инцидент AH-380: агент в режиме миграции сдал status=blocked («код не
    написан») — миграция не должна оформлять блок: плановая смена сессии."""
    from daemon.runner.agent_runner import apply_migration_outcome
    from daemon.runner.report_contract import RunReport

    report = RunReport(status="blocked", summary_md="приостановлен миграцией")
    assert apply_migration_outcome(report, migration_activated=True) is True
    assert report.status == "failed"
    assert report.outcome_code == "context_migration"


def test_migration_outcome_untouched_without_activation():
    from daemon.runner.agent_runner import apply_migration_outcome
    from daemon.runner.report_contract import RunReport

    report = RunReport(status="blocked", summary_md="честный блок вне миграции")
    assert apply_migration_outcome(report, migration_activated=False) is False
    assert report.status == "blocked"


def test_no_report_in_migration_becomes_migration():
    from daemon.runner.agent_runner import apply_migration_outcome
    from daemon.runner.report_contract import RunReport

    report = RunReport(status="failed", summary_md="", outcome_code="no_report")
    assert apply_migration_outcome(report, migration_activated=True) is True
    assert report.outcome_code == "context_migration"


async def test_hard_requests_daemon_stop_once():
    """Красный порог — штатный стоп-кран (stop_requested_at), а не deny-петля:
    инцидент 21–22.12 (отказные ходы множили расход, кран резал на 20M)."""
    req = _req({"last_context": 1600})
    calls = _with_request_stop(req)
    hook = watermark_hook(req)
    await hook({"tool_name": "Read", "tool_input": {}}, "t1")
    assert calls == [1]
    await hook({"tool_name": "Grep", "tool_input": {}}, "t2")
    await hook({"tool_name": "Glob", "tool_input": {}}, "t3")
    assert calls == [1]  # idempotent: стоп-кран ставится один раз


async def test_snapshot_failure_fail_open():
    req = RunRequest(task_code="AH-MIG", context_md="")
    req.watermark = {"handoff": 1000, "hard": 1500, "grace": 2}

    async def boom():
        raise RuntimeError("db gone")

    req.usage_snapshot = boom
    hook = watermark_hook(req)
    assert await hook({"tool_name": "Read", "tool_input": {}}, "t1") == {}


async def test_disabled_without_thresholds_or_callback():
    req = _req({"last_context": 5000}, thresholds={"handoff": 0})
    assert await watermark_hook(req)({"tool_name": "Read", "tool_input": {}}, "t") == {}
    bare = RunRequest(task_code="AH-MIG", context_md="")
    assert await watermark_hook(bare)({"tool_name": "Read", "tool_input": {}}, "t") == {}


# --- коды исходов и лёгкий старт --------------------------------------------


def test_outcome_code_tables():
    assert "context_migration" in HANDOFF_CONTEXT_CODES
    assert "context_migration" in HANDOFF_OUTCOMES
    assert "context_migration" in STALL_EXEMPT_OUTCOMES
    # FR-6.2: миграция НЕ возобновляет сессию — свежий старт с капсулы
    assert "context_migration" not in RESUME_RETRY_REASONS


async def test_light_context_skips_heavy_sections(session, actor_id):
    from repository.models import Task, TaskArtifact, TaskComment, User
    from usecase.task.context_bundle import build_context_md
    from usecase.task.create_task import CreateTaskInput, create_task

    human = await session.get(User, actor_id)
    created = await create_task(
        session,
        human,
        CreateTaskInput(
            project_mnemonic="AH",
            type_key="common_task",
            title="Лёгкий старт",
            priority="medium",
            author_tag="by_human",
        ),
    )
    task = (await session.execute(sa.select(Task).where(Task.code == created.code))).scalar_one()
    task.description_md = "Суть задачи: починить экспорт. " + "детали " * 800
    from usecase.journal.checklists import put_checklist

    await put_checklist(
        session, human, task, "developer", "# План\n- открытый шаг продолжения\nx закрытый пункт"
    )
    session.add(
        TaskArtifact(
            task_id=task.id,
            kind="dev_report",
            version=1,
            created_by=actor_id,
            body_md="## Вердикт\nGREEN " + "тело отчёта " * 200,
        )
    )
    session.add(TaskComment(task_id=task.id, author_id=actor_id, body="человеческий коммент"))
    await session.commit()

    full = await build_context_md(session, task)
    assert "Отчёты этапов" in full
    assert "Комментарии" in full
    assert "…[сокращено]…" not in full.split("## Чеклисты")[0].split("## Постановка")[1]

    light = await build_context_md(session, task, light=True)
    assert "ЛЁГКОГО СТАРТА" in light
    assert "Отчёты этапов" not in light
    assert "Комментарии" not in light
    assert "Задачи проекта" not in light
    # постановка сжата до 4000 + маркер сокращения
    постановка = light.split("## Постановка")[1].split("##")[0]
    assert "…[сокращено]…" in постановка
    # чеклист — источник истины — остаётся
    assert "Чеклисты" in light


def test_wave3_defaults_present():
    assert DEFAULTS["daemon.context_handoff_tokens"] == "90000"
    assert DEFAULTS["daemon.context_hard_stop_tokens"] == "130000"
    assert DEFAULTS["daemon.max_migrations_per_stage"] == "3"


async def test_git_diff_stat_summary(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (("init", "-q"), ("config", "user.email", "t@t"), ("config", "user.name", "t")):
        import asyncio

        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=str(repo), stdout=asyncio.subprocess.DEVNULL
        )
        await proc.wait()
    (repo / "a.txt").write_text("hello", encoding="utf-8")
    import asyncio

    add = await asyncio.create_subprocess_exec(
        "git", "add", "a.txt", cwd=str(repo), stdout=asyncio.subprocess.DEVNULL
    )
    await add.wait()
    commit = await asyncio.create_subprocess_exec(
        "git", "commit", "-qm", "init", cwd=str(repo), stdout=asyncio.subprocess.DEVNULL
    )
    await commit.wait()
    (repo / "a.txt").write_text("changed", encoding="utf-8")  # незафиксированное
    out = await git_diff_stat_summary(str(repo), None)
    assert "a.txt" in out
    assert await git_diff_stat_summary(None, "main") == ""


# --- бюджетный стоп-кран FR-6.4 ---------------------------------------------


async def test_budget_stops_marks_run_and_blocks_task(session, actor_id):
    from daemon.scheduler.stops import StopsMixin

    task_row = (
        await session.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-BUDG', t.id, 'Т', '', 'in_progress', "
                "fv.id, 'medium', u.id FROM project p, task_type t, flow_version fv, "
                "\"user\" u WHERE p.mnemonic='AH' AND t.key='common_task' AND "
                "fv.task_type_id = t.id AND fv.is_current AND u.name='Алексей' "
                "LIMIT 1 RETURNING id"
            )
        )
    ).scalar_one()
    run = TaskRun(
        task_id=task_row,
        agent_id=actor_id,
        status_key="in_progress",
        session_id="budget-1",
        input_tokens=500,
        output_tokens=600,
        cache_tokens=0,
    )
    session.add(run)
    await session.commit()
    rid = str(run.id)
    tid = str(task_row)

    mgr = StopsMixin.__new__(StopsMixin)
    mgr._active = {rid}
    cfg = {"daemon.max_tokens_per_run": "1000", "daemon.max_tokens_per_task": "0"}
    assert await mgr._budget_stops(session, cfg) == 1
    row = (
        await session.execute(
            sa.text(
                "SELECT (SELECT stop_requested_at IS NOT NULL FROM task_run WHERE id = :r), "
                "(SELECT status_key FROM task WHERE id = :t), "
                "(SELECT blocked_rule FROM task WHERE id = :t)"
            ),
            {"r": rid, "t": tid},
        )
    ).first()
    await session.commit()
    assert row[0] is True
    assert row[1] == "blocked"
    assert row[2] == "BUDGET"

    # здоровый прогон не трогается; выключенный кран — тоже
    await session.execute(
        sa.text("UPDATE task_run SET finished_at = now() WHERE id = :r"), {"r": rid}
    )
    await session.commit()
    run2 = TaskRun(
        task_id=task_row,
        agent_id=actor_id,
        status_key="in_progress",
        session_id="budget-2",
        input_tokens=1,
        output_tokens=1,
        cache_tokens=0,
    )
    session.add(run2)
    await session.commit()
    mgr._active = {str(run2.id)}
    assert await mgr._budget_stops(session, cfg) == 0
    assert await mgr._budget_stops(session, {"daemon.max_tokens_per_run": "0"}) == 0


async def test_budget_cache_weight_discounts_cache(session, actor_id):
    """daemon.budget_cache_weight < 1 снижает вес кэш-перечитываний в сумме
    крана (инцидент AH-374: 88% бюджета = кэш ~0.1x стоимости); дефолт 1.0 —
    прежняя семантика."""
    from daemon.scheduler.stops import StopsMixin

    task_row = (
        await session.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-BUDW', t.id, 'Т', '', 'in_progress', "
                "fv.id, 'medium', u.id FROM project p, task_type t, flow_version fv, "
                "\"user\" u WHERE p.mnemonic='AH' AND t.key='common_task' AND "
                "fv.task_type_id = t.id AND fv.is_current AND u.name='Алексей' "
                "LIMIT 1 RETURNING id"
            )
        )
    ).scalar_one()
    run = TaskRun(
        task_id=task_row,
        agent_id=actor_id,
        status_key="in_progress",
        session_id="budget-w",
        input_tokens=500,
        output_tokens=600,
        cache_tokens=20000,
    )
    session.add(run)
    await session.commit()
    rid = str(run.id)
    mgr = StopsMixin.__new__(StopsMixin)
    mgr._active = {rid}
    limit = {"daemon.max_tokens_per_run": "2000", "daemon.max_tokens_per_task": "0"}

    # вес 0.01: 500+600+20000*0.01=1300 < 2000 — не трогается
    assert await mgr._budget_stops(session, {**limit, "daemon.budget_cache_weight": "0.01"}) == 0
    row = (
        await session.execute(
            sa.text("SELECT stop_requested_at IS NULL FROM task_run WHERE id = :r"), {"r": rid}
        )
    ).scalar_one()
    await session.commit()
    assert row is True

    # вес по умолчанию (1.0): 21100 > 2000 — гасится
    assert await mgr._budget_stops(session, limit) == 1
    row = (
        await session.execute(
            sa.text("SELECT stop_requested_at IS NOT NULL FROM task_run WHERE id = :r"), {"r": rid}
        )
    ).scalar_one()
    await session.commit()
    assert row is True


async def test_blocked_task_stops_active_run(session, actor_id):
    """Зона «задача заблокирована» (инцидент AH-374 22.12): форс-блок задачи
    человеком ставит запрос на остановку её активному прогону."""
    from daemon.scheduler.stops import StopsMixin

    task_row = (
        await session.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-BORB', t.id, 'Т', '', 'blocked', "
                "fv.id, 'medium', u.id FROM project p, task_type t, flow_version fv, "
                "\"user\" u WHERE p.mnemonic='AH' AND t.key='common_task' AND "
                "fv.task_type_id = t.id AND fv.is_current AND u.name='Алексей' "
                "LIMIT 1 RETURNING id"
            )
        )
    ).scalar_one()
    healthy = (
        await session.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-BORH', t.id, 'Т', '', 'in_progress', "
                "fv.id, 'medium', u.id FROM project p, task_type t, flow_version fv, "
                "\"user\" u WHERE p.mnemonic='AH' AND t.key='common_task' AND "
                "fv.task_type_id = t.id AND fv.is_current AND u.name='Алексей' "
                "LIMIT 1 RETURNING id"
            )
        )
    ).scalar_one()
    run_b = TaskRun(
        task_id=task_row, agent_id=actor_id, status_key="blocked", session_id="orphan-b"
    )
    run_h = TaskRun(
        task_id=healthy, agent_id=actor_id, status_key="in_progress", session_id="orphan-h"
    )
    session.add_all([run_b, run_h])
    await session.commit()

    mgr = StopsMixin.__new__(StopsMixin)
    assert await mgr._mark_stop_requests(session) >= 1
    rows = (
        await session.execute(
            sa.text(
                "SELECT id, stop_requested_at IS NOT NULL FROM task_run "
                "WHERE id = ANY(:a) ORDER BY id"
            ),
            {"a": [str(run_b.id), str(run_h.id)]},
        )
    ).all()
    await session.commit()
    by_id = {str(r[0]): r[1] for r in rows}
    assert by_id[str(run_b.id)] is True  # заблокированная — гасится
    assert by_id[str(run_h.id)] is False  # здоровая (проект не на паузе) — нет

    reason = (
        await session.execute(
            sa.text(
                "SELECT message FROM chronicle WHERE task_id = :t "
                "AND rule_code = 'stop_requested' LIMIT 1"
            ),
            {"t": str(task_row)},
        )
    ).scalar_one()
    assert "задача заблокирована" in reason
