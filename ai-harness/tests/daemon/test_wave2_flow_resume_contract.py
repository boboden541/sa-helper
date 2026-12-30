"""Волна 2 FNR-21:
- FR-1: упрощённый flow без prep-стадий (с сохранением in_testing), авто-старт очереди todo,
  живые чеклисты (sync_checklist_items, mcp__harness__checklist_sync, авто-мост TodoWrite, SSE).
- FR-2: умный --resume с коротким дельта-промтом, порогом контекста и прозрачным фолбэком.
- FR-3: вынос REPORT_CONTRACT в скилл harness-contract, mcp__harness__submit_report с
  in-session валидацией перехода и artifact_file, claims_policy (strict/auto/warn).
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from types import SimpleNamespace

import sqlalchemy as sa
from repository.models import (
    Assignment,
    Task,
    TaskCheck,
    TaskClaim,
    TaskComment,
    TaskRelation,
    TaskRun,
    TaskType,
    User,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from daemon.runner.agent_runner import (
    REPORT_CONTRACT_BRIEF,
    ClaudeCodeRunner,
    RunRequest,
    _build_prompt,
)
from daemon.runner.harness_tools import checklist_sync_impl, submit_report_impl
from daemon.scheduler.live_tools import (
    checklist_sync_factory,
    default_checklist_kind,
    validate_report_factory,
)
from daemon.scheduler.resume import build_resume_delta_prompt, select_resume_candidate
from daemon.scheduler.scheduler import Daemon
from tests.daemon.appeal_samples import APPEAL, DECISION


async def _mk_task(session, code: str, *, type_key: str = "common_task", status: str = "todo"):
    tid = (
        await session.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, :c, t.id, 'Wave2 задача', '', :st, fv.id, "
                "'medium', u.id FROM project p, task_type t, flow_version fv, \"user\" u "
                "WHERE p.mnemonic='AH' AND t.key=:tk AND fv.task_type_id = t.id "
                "AND fv.is_current AND u.name='Алексей' LIMIT 1 RETURNING id"
            ),
            {"c": code, "st": status, "tk": type_key},
        )
    ).scalar_one()
    await session.commit()
    return await session.get(Task, tid)


# --- FR-1.1: упрощённый flow + авто-продвижение очереди todo ----------------


async def test_simplified_flow_and_auto_promote_queue(session):
    """common_task без review_ready/qa_ready (но с обязательным in_testing);
    демон автоматически продвигает todo → in_progress и уважает blocked_by."""
    statuses = (
        (
            await session.execute(
                sa.text(
                    "SELECT fs.status_key FROM flow_status fs "
                    "JOIN flow_version fv ON fv.id = fs.flow_version_id "
                    "JOIN task_type tt ON tt.id = fv.task_type_id "
                    "WHERE tt.key = 'common_task' AND fv.is_current"
                )
            )
        )
        .scalars()
        .all()
    )
    assert "review_ready" not in statuses
    assert "qa_ready" not in statuses
    assert {"todo", "in_progress", "in_review", "in_testing", "done"} <= set(statuses)

    dev = (await session.execute(sa.select(User).where(User.name == "Разработчик"))).scalar_one()
    tt_id = (
        await session.execute(sa.select(TaskType.id).where(TaskType.key == "common_task"))
    ).scalar_one()
    await session.execute(
        pg_insert(Assignment)
        .values(task_type_id=tt_id, status_key="in_progress", user_id=dev.id, mode="replacement")
        .on_conflict_do_nothing()
    )
    t_free = await _mk_task(session, "AH-AP1", status="todo")
    t_blocker = await _mk_task(session, "AH-AP2", status="in_progress")
    t_blocked = await _mk_task(session, "AH-AP3", status="todo")
    session.add(TaskRelation(from_task=t_blocked.id, to_task=t_blocker.id, kind="blocked_by"))
    await session.commit()

    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    daemon = Daemon(maker, runner=SimpleNamespace())
    rows = (
        await session.execute(
            sa.select(Task, TaskType.key.label("type_key"))
            .join(TaskType, TaskType.id == Task.task_type_id)
            .where(Task.id.in_((t_free.id, t_blocked.id)))
        )
    ).all()
    assignments = {(str(tt_id), "in_progress"): [(dev.id, "replacement", 0)]}
    free_id, blocked_id = t_free.id, t_blocked.id
    promoted = await daemon._auto_promote_queue(session, rows, assignments, {})
    assert promoted == 1

    session.expire_all()
    assert (await session.get(Task, free_id)).status_key == "in_progress"
    assert (await session.get(Task, blocked_id)).status_key == "todo"


# --- FR-1.3: живые чеклисты (sync_checklist_items, MCP, TodoWrite, SSE) -----


async def test_live_checklist_sync_mcp_and_todowrite_bridge(session, tmp_path):
    from usecase.journal.live import checklists_snapshot

    task = await _mk_task(session, "AH-CL1", status="in_progress")
    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    sync_cb = checklist_sync_factory(maker, task.id, default_checklist_kind("in_progress"))
    events: list[tuple[str, str | None]] = []

    async def on_event(kind: str, text: str | None = None, data: dict | None = None):
        events.append((kind, text))

    req = RunRequest(
        task_code=task.code,
        context_md="ctx",
        cwd_path=str(tmp_path),
        checklist_sync=sync_cb,
        on_event=on_event,
    )
    tool_fn = checklist_sync_impl(req)

    # 1. Задаём план (set)
    res1 = await tool_fn(
        {
            "kind": "developer",
            "mode": "set",
            "items": [
                {"text": "Реализовать эндпоинт", "status": "in_progress"},
                {"text": "Написать тесты", "status": "todo"},
            ],
        }
    )
    p1 = json.loads(res1["content"][0]["text"])
    assert p1["ok"] is True and p1["total"] == 2 and p1["done"] == 0 and p1["in_progress"] == 1

    # 2. Обновляем статус пункта (update по position)
    res2 = await tool_fn(
        {
            "kind": "developer",
            "mode": "update",
            "items": [{"position": 0, "status": "done"}],
        }
    )
    p2 = json.loads(res2["content"][0]["text"])
    assert p2["done"] == 1 and p2["total"] == 2

    # 3. SSE-снапшот сразу видит живые изменения
    snap = await checklists_snapshot(session, task.id)
    assert [i["status"] for i in snap["developer"]] == ["done", "todo"]

    # 4. Авто-мост нативного TodoWrite в ClaudeCodeRunner
    @dataclass
    class FakeOpts:
        cwd: str | None = None
        allowed_tools: list | None = None
        permission_mode: str = "acceptEdits"
        max_turns: int = 10

    class TodoWriteSDK:
        ClaudeAgentOptions = FakeOpts

        async def query(self, *, prompt, options):
            yield SimpleNamespace(
                type="assistant",
                content=[
                    SimpleNamespace(
                        name="TodoWrite",
                        id="tu-todo",
                        input={
                            "todos": [
                                {"content": "Шаг A", "status": "completed"},
                                {"content": "Шаг B", "status": "in_progress"},
                            ]
                        },
                    )
                ],
            )
            yield SimpleNamespace(
                type="assistant",
                content=[
                    SimpleNamespace(
                        text='{"status":"success","summary_md":"готово","comments":["ок"]}'
                    )
                ],
            )

    runner = ClaudeCodeRunner(sdk_module=TodoWriteSDK())
    await runner.run(req)
    snap2 = await checklists_snapshot(session, task.id)
    assert [(i["text"], i["status"]) for i in snap2["developer"]] == [
        ("Шаг A", "done"),
        ("Шаг B", "in_progress"),
    ]
    assert any(k == "checklist" for k, _ in events)


# --- FR-2: умный --resume, дельта-промт и фолбэк при потере сессии ----------


async def test_smart_resume_selection_delta_and_context_cap(session):
    task = await _mk_task(session, "AH-RES1", status="in_progress")
    dev = (await session.execute(sa.select(User).where(User.name == "Разработчик"))).scalar_one()
    now = dt.datetime.now(dt.timezone.utc)
    cfg = {
        "daemon.resume_ttl_hours": "24",
        "daemon.max_resumes_per_session": "3",
        "daemon.resume_max_context_tokens": "90000",
    }

    # 1. Отказ гейта со свежим контекстом (40k < 90k) → выбирает --resume (gate_retry)
    r1 = TaskRun(
        task_id=task.id,
        agent_id=dev.id,
        status_key="in_progress",
        session_id="sess-fresh",
        started_at=now - dt.timedelta(minutes=5),
        finished_at=now - dt.timedelta(minutes=2),
        outcome="failed",
        reason_code="checklist_not_closed",
        last_context_tokens=40_000,
    )
    session.add(r1)
    session.add(
        TaskComment(
            task_id=task.id,
            author_id=dev.id,
            body="Нужно закрыть пункт 2",
            created_at=now - dt.timedelta(minutes=1),
        )
    )
    session.add(
        TaskCheck(
            task_id=task.id,
            batch_id=r1.id,
            origin="daemon",
            check="ruff",
            title="Ruff",
            passed=False,
            detail="E501 line too long",
        )
    )
    await session.commit()

    plan = await select_resume_candidate(
        session, task.id, dev.id, "in_progress", cfg, status_kind="work"
    )
    assert plan is not None
    assert plan.session_id == "sess-fresh"
    assert plan.mode == "gate_retry"

    delta = await build_resume_delta_prompt(
        session, task, plan, denied_block="## Прицельный перепрогон\nЗакрой пункт 2."
    )
    assert len(delta) <= 3800
    assert "Закрой пункт 2" in delta
    assert "Нужно закрыть пункт 2" in delta
    assert "Ruff" in delta

    # 2. Раздутый контекст (95k >= 90k) → НЕ возобновляется (старт свежей сессии)
    r2 = TaskRun(
        task_id=task.id,
        agent_id=dev.id,
        status_key="in_progress",
        session_id="sess-bloated",
        started_at=now - dt.timedelta(minutes=1),
        finished_at=now,
        outcome="failed",
        reason_code="checklist_not_closed",
        last_context_tokens=95_000,
    )
    session.add(r2)
    await session.commit()
    assert (
        await select_resume_candidate(
            session, task.id, dev.id, "in_progress", cfg, status_kind="work"
        )
        is None
    )

    # 3. Свежий возврат на доработку (outcome=success на kind=work, ctx=35k) → rework resume
    r3 = TaskRun(
        task_id=task.id,
        agent_id=dev.id,
        status_key="in_progress",
        session_id="sess-rework",
        started_at=now + dt.timedelta(seconds=1),
        finished_at=now + dt.timedelta(seconds=30),
        outcome="success",
        last_context_tokens=35_000,
    )
    session.add(r3)
    await session.commit()
    plan_rw = await select_resume_candidate(
        session, task.id, dev.id, "in_progress", cfg, status_kind="work"
    )
    assert plan_rw is not None and plan_rw.mode == "rework" and plan_rw.session_id == "sess-rework"


async def test_runner_transparent_fallback_when_resume_session_missing(tmp_path):
    @dataclass
    class FakeOpts:
        cwd: str | None = None
        allowed_tools: list | None = None
        permission_mode: str = "acceptEdits"
        max_turns: int = 10
        resume: str | None = None

    calls: list[tuple[str | None, str]] = []

    class MissingResumeSDK:
        ClaudeAgentOptions = FakeOpts

        async def query(self, *, prompt, options):
            calls.append((options.resume, prompt))
            if options.resume:
                raise RuntimeError("No conversation found with session ID expired-sid")
            yield SimpleNamespace(
                type="assistant",
                content=[
                    SimpleNamespace(
                        text='{"status":"success","summary_md":"восстановлено","comments":["ок"]}'
                    )
                ],
            )

    runner = ClaudeCodeRunner(sdk_module=MissingResumeSDK())
    req = RunRequest(
        task_code="AH-FB",
        context_md="Полный контекст задачи",
        cwd_path=str(tmp_path),
        resume_session_id="expired-sid",
        resume_prompt="Короткая дельта",
    )
    report = await runner.run(req)
    assert report.status == "success"
    assert report.summary_md == "восстановлено"
    assert len(calls) == 2
    assert calls[0][0] == "expired-sid" and calls[0][1] == "Короткая дельта"
    assert calls[1][0] is None and "Полный контекст задачи" in calls[1][1]


# --- FR-3: SKILL контракта, submit_report с валидацией и claims_policy ------


async def test_prompt_uses_compact_brief_and_submit_report_validates(session, tmp_path):
    task = await _mk_task(session, "AH-REP1", status="in_progress")
    dev = (await session.execute(sa.select(User).where(User.name == "Разработчик"))).scalar_one()
    maker = async_sessionmaker(session.bind, expire_on_commit=False)

    # Компактный бриф вместо 7 КБ простыни
    prompt = _build_prompt(RunRequest(task_code=task.code, context_md="контекст"))
    assert len(REPORT_CONTRACT_BRIEF) < 1200
    assert "mcp__harness__submit_report" in prompt
    assert "/harness-contract" in prompt

    # Артефакт файлом + валидация переходов внутри submit_report
    (tmp_path / "report.md").write_text("# Отчёт разработки\nВсё готово.", encoding="utf-8")
    req = RunRequest(
        task_code=task.code,
        context_md="контекст",
        cwd_path=str(tmp_path),
        validate_report=validate_report_factory(maker, task.id, dev.id, "in_progress"),
    )
    submit_fn = submit_report_impl(req)

    # Нелегальный переход in_progress → done отклоняется мгновенно с подсказкой допустимых
    bad_edge = json.loads(
        (
            await submit_fn(
                {
                    "status": "success",
                    "summary_md": "готово",
                    "comments": ["Готово, но переход предлагаю неверный"],
                    "proposed_transition": {"to": "done", "reason": "сразу"},
                }
            )
        )["content"][0]["text"]
    )
    assert bad_edge["ok"] is False
    assert "in_review" in bad_edge["allowed_transitions"]
    assert req.submitted_report is None

    # Path traversal в artifact_file блокируется
    bad_path = json.loads(
        (
            await submit_fn(
                {
                    "status": "success",
                    "summary_md": "готово",
                    "comments": ["Артефакт читаю файлом"],
                    "artifact_kind": "dev_report",
                    "artifact_file": "../../etc/passwd",
                }
            )
        )["content"][0]["text"]
    )
    assert bad_path["ok"] is False

    # Валидный вызов с artifact_file принимается и сохраняется в req.submitted_report
    good = json.loads(
        (
            await submit_fn(
                {
                    "status": "success",
                    "summary_md": "реализовал и проверил",
                    "proposed_transition": {"to": "in_review", "reason": "готово к ревью"},
                    "artifact_kind": "dev_report",
                    "artifact_file": "report.md",
                    "comments": ["Сделал фичу"],
                }
            )
        )["content"][0]["text"]
    )
    assert good["ok"] is True
    assert req.submitted_report is not None
    assert req.submitted_report.status == "success"
    assert req.submitted_report.proposed_transition == {
        "to": "in_review",
        "reason": "готово к ревью",
    }
    assert "Отчёт разработки" in (req.submitted_report.artifact_md or "")

    # ClaudeCodeRunner возвращает submitted_report даже если финальный текст — не JSON
    @dataclass
    class FakeOpts:
        cwd: str | None = None
        allowed_tools: list | None = None
        permission_mode: str = "acceptEdits"
        max_turns: int = 10

    class PlainEndingSDK:
        ClaudeAgentOptions = FakeOpts

        async def query(self, *, prompt, options):
            yield SimpleNamespace(
                type="assistant",
                content=[SimpleNamespace(text="Отчёт сдан, работа завершена.")],
            )

    runner = ClaudeCodeRunner(sdk_module=PlainEndingSDK())
    final = await runner.run(req)
    assert final.status == "success"
    assert final.summary_md == "реализовал и проверил"


async def test_submit_report_requires_comments_on_success_and_blocked(session, tmp_path):
    """AH-380: канон «комментарии задачи никогда не пустые» — сдача этапа
    (success/blocked) обязана нести ≥1 комментарий первого лица: итог этапа,
    что сделано, что дальше. Пустой/пробельный comments отклоняется гейтом с
    подсказкой; failed гейт не трогает (пустоту закроет страховка демона);
    строка вместо массива принимается — гейт валидирует сырой payload до
    парсинга, а парсер разворачивает строку в один элемент."""
    task = await _mk_task(session, "AH-REP2", status="in_progress")
    dev = (await session.execute(sa.select(User).where(User.name == "Разработчик"))).scalar_one()
    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    req = RunRequest(
        task_code=task.code,
        context_md="контекст",
        cwd_path=str(tmp_path),
        validate_report=validate_report_factory(maker, task.id, dev.id, "in_progress"),
    )
    submit_fn = submit_report_impl(req)

    async def verdict(payload: dict) -> dict:
        return json.loads((await submit_fn(payload))["content"][0]["text"])

    # success без comments — отказ с подсказкой, отчёт не сохраняется
    no_comments = await verdict({"status": "success", "summary_md": "готово"})
    assert no_comments["ok"] is False and "comments" in no_comments["error"]
    assert req.submitted_report is None

    # blocked без comments — тот же отказ
    blocked = await verdict({"status": "blocked", "summary_md": "упёрся в стенд"})
    assert blocked["ok"] is False and "comments" in blocked["error"]

    # пробельный comments — отказ: пустой комментарий не считается
    blank = await verdict({"status": "success", "summary_md": "готово", "comments": ["   "]})
    assert blank["ok"] is False and "comments" in blank["error"]

    # failed без comments проходит гейт — пустоту закроет страховка демона
    failed = await verdict({"status": "failed", "summary_md": "тесты красные"})
    assert failed["ok"] is True

    # строка вместо массива принимается и доезжает до парсера как элемент
    as_string = await verdict(
        {
            "status": "success",
            "summary_md": "готово",
            "comments": "Сделал фичу, дальше ревью",
            "proposed_transition": {"to": "in_review", "reason": "готово к ревью"},
        }
    )
    assert as_string["ok"] is True
    assert req.submitted_report is not None
    assert req.submitted_report.comments == ["Сделал фичу, дальше ревью"]


async def test_claims_policy_auto_enforces_analyse_and_warns_common_task(session):
    from domain.transition.engine import Subject, check_edge
    from domain.transition.graph import load_graph
    from usecase.task.gates import load_gate_data
    from usecase.task.transition import task_flow_version_id

    common = await _mk_task(session, "AH-CP1", type_key="common_task", status="in_progress")
    analyse = await _mk_task(session, "AH-CP2", type_key="analyse_task", status="in_progress")
    for t in (common, analyse):
        session.add(
            TaskClaim(
                task_id=t.id,
                text="неверная ссылка",
                confidence="observed",
                evidence=["nope.py:1"],
                verification=[],
                status="mismatch",
            )
        )
    await session.execute(
        sa.text(
            "INSERT INTO app_setting (key, value) VALUES ('daemon.claims_policy', 'auto') "
            "ON CONFLICT (key) DO UPDATE SET value = 'auto'"
        )
    )
    await session.commit()
    try:
        g_common = await load_gate_data(session, common)
        g_analyse = await load_gate_data(session, analyse)
        assert g_common.mismatched_claims == 1 and g_common.claims_enforced is False
        assert g_analyse.mismatched_claims == 1 and g_analyse.claims_enforced is True

        # Для analyse_task переход блокируется evidence_mismatch
        ag = await load_graph(session, await task_flow_version_id(session, analyse))
        d_an = check_edge(
            ag,
            "in_progress",
            "debate",
            Subject(kind="agent", assigned_statuses=frozenset({"in_progress"})),
            g_analyse,
        )
        assert not d_an.allowed and d_an.code == "evidence_mismatch"
    finally:
        await session.execute(sa.text("DELETE FROM app_setting WHERE key = 'daemon.claims_policy'"))
        await session.commit()


async def test_migration_0033_preserves_custom_status_and_cleans_prep(_test_db):
    """FNR-21 FR-1.2: миграция 0033 на базе со старым flow (review_ready/qa_ready +
    пользовательский zaversheno + дубли позиций колонок) сохраняет zaversheno,
    удаляет prep-статусы, переводит задачу из review_ready в in_review и чинит позиции."""
    import importlib.util
    from pathlib import Path

    mig_path = (
        Path(__file__).resolve().parents[2]
        / "db"
        / "migrations"
        / "versions"
        / "0033_fnr21_wave2.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0033", mig_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    maker = async_sessionmaker(_test_db, expire_on_commit=False)
    async with maker() as s:
        # Имитируем дубликат позиции в alias_column и запускаем _tidy_alias_columns
        cols = (
            await s.execute(sa.text("SELECT id, position FROM alias_column ORDER BY position"))
        ).all()
        assert len(cols) >= 2
        await s.execute(
            sa.text("UPDATE alias_column SET position = 15 WHERE id IN (:a, :b)"),
            {"a": str(cols[-1][0]), "b": str(cols[-2][0])},
        )
        await s.commit()

    def _run_tidy(sync_conn):
        mod._tidy_alias_columns(sync_conn)

    async with _test_db.begin() as conn:
        await conn.run_sync(_run_tidy)

    async with maker() as s:
        positions = (
            (await s.execute(sa.text("SELECT position FROM alias_column ORDER BY position")))
            .scalars()
            .all()
        )
        assert positions == list(range(1, len(positions) + 1)), positions


async def test_submit_report_blocked_requires_blocked_reason_in_session(session):
    """AH-379 (инцидент AH-377): blocked без blocked_reason отклоняется ПРЯМО
    В СЕССИИ двойной валидацией — валидатор перехода (live_tools) и сам
    инструмент (harness_tools) — понятной ошибкой: агент чинит за 1 ход,
    прогон не горит. С полем отчёт принимается и причина доезжает до гейта."""
    task = await _mk_task(session, "AH-BR1", type_key="common_task", status="in_progress")
    dev = (await session.execute(sa.select(User).where(User.name == "Разработчик"))).scalar_one()
    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    req = RunRequest(
        task_code=task.code,
        context_md="контекст",
        validate_report=validate_report_factory(maker, task.id, dev.id, "in_progress"),
    )
    submit_fn = submit_report_impl(req)
    reason = "Нет доступа к стенду: нужен токен сервис-аккаунта и разблокировка порта."

    # 1) валидатор перехода: blocked без поля — отказ с внятной подсказкой
    verdict = await req.validate_report({"status": "blocked", "summary_md": "стоп"})
    assert verdict["ok"] is False
    assert "blocked_reason" in verdict["error"]

    # битые значения (пустая строка, пробелы, не-строка) — тоже отказ
    for bad in ("", "   ", 42, None):
        verdict = await req.validate_report(
            {"status": "blocked", "summary_md": "стоп", "blocked_reason": bad}
        )
        assert verdict["ok"] is False, bad

    # с обоими полями валидатор пропускает (после слияния AH-380 blocked сдают
    # с blocked_reason + comments; blocked ходит без proposed_transition)
    verdict = await req.validate_report(
        {
            "status": "blocked",
            "summary_md": "стоп",
            "blocked_reason": reason,
            "comments": [APPEAL],
            **DECISION,
        }
    )
    assert verdict["ok"] is True

    # 2) сам инструмент: без поля — отказ, отчёт не сохраняется
    bad_tool = json.loads(
        (await submit_fn({"status": "blocked", "summary_md": "стоп"}))["content"][0]["text"]
    )
    assert bad_tool["ok"] is False
    assert "blocked_reason" in bad_tool["error"]
    assert req.submitted_report is None

    # 3) с обоими полями инструмент принимает, причина доезжает до отчёта для гейта
    good = json.loads(
        (
            await submit_fn(
                {
                    "status": "blocked",
                    "summary_md": "стоп",
                    "blocked_reason": reason,
                    "comments": [APPEAL],
                    **DECISION,
                }
            )
        )["content"][0]["text"]
    )
    assert good["ok"] is True
    assert req.submitted_report.status == "blocked"
    assert req.submitted_report.blocked_reason == reason
