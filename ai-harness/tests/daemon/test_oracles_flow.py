"""Внешние оракулы после прогона (0021): программные проверки из .harness/checks.json,
проверка доказательств отчёта, реестр неизвестностей и детектор стагнации —
сквозной путь демона на FakeRunner. FNR-19: плейсхолдер {cwd} команды декларации,
стоп-кран красных пачек (4.1.3), пере-использование зелёных (4.2.1)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import sqlalchemy as sa
from repository.models import (
    Checklist,
    ChecklistItem,
    Task,
    TaskCheck,
    TaskClaim,
    TaskRun,
    Unknown,
    User,
)
from usecase.task.gates import load_gate_data

from daemon.config import load_daemon_settings
from daemon.runner.agent_runner import RunReport
from daemon.runner.reservation import reserve_task
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker, _ready_task


class _Daemon(Daemon):
    def __init__(self, maker):  # runner не нужен: вызываем шаги вручную
        super().__init__(maker, runner=None)


async def _project_path(session, path) -> str:
    old = (
        await session.execute(sa.text("SELECT path FROM project WHERE mnemonic='AH'"))
    ).scalar_one()
    await session.execute(
        sa.text("UPDATE project SET path = :p WHERE mnemonic='AH'"), {"p": str(path)}
    )
    await session.commit()
    return old


async def _restore_project_path(session, old):
    await session.execute(sa.text("UPDATE project SET path = :p WHERE mnemonic='AH'"), {"p": old})
    await session.commit()


async def _closed_dev_checklist(session, task_id):
    chk = Checklist(task_id=task_id, kind="developer")
    session.add(chk)
    await session.flush()
    session.add(
        ChecklistItem(checklist_id=chk.id, position=1, kind="item", text="сделано", status="done")
    )
    await session.commit()


def _write_checks(root, checks: list[dict]) -> None:
    (root / ".harness").mkdir(exist_ok=True)
    (root / ".harness" / "checks.json").write_text(json.dumps({"checks": checks}), "utf-8")


async def _reserve(session, task, agent_id) -> str:
    run_id = await reserve_task(session, task.id, agent_id, task.status_key)
    assert run_id
    return run_id


async def test_failed_check_and_broken_evidence_block_transition(_test_db, tmp_path):
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    daemon = _Daemon(maker)
    (tmp_path / "mod.py").write_text("x = 1\ny = 2\n", "utf-8")
    _write_checks(
        tmp_path,
        [
            {"id": "ok", "title": "Ок", "cmd": "echo fine"},
            {"id": "fail", "title": "Сборка", "cmd": "echo boom >&2; exit 3"},
        ],
    )
    cfg = await _cfg(maker)
    async with maker() as s:
        old = await _project_path(s, tmp_path)
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        await _closed_dev_checklist(s, task.id)
        run_id = await _reserve(s, task, agent_id)
        agent = await s.get(User, agent_id)
    try:
        report = RunReport(
            status="success",
            summary_md="готово",
            proposed_transition={"to": "review_ready", "reason": "сделано"},
            claims=[
                {"text": "видел", "confidence": "observed", "evidence": ["mod.py:1"]},
                {"text": "выдумал", "confidence": "observed", "evidence": ["mod.py:77"]},
            ],
            unknowns=[{"question": "Куда пишет cron?", "severity": "high"}],
        )
        await daemon._after_run(task, agent, report, run_id, str(tmp_path), "in_progress", cfg)

        async with maker() as s:
            checks = (await s.execute(sa.select(TaskCheck))).scalars().all()
            assert {c.check: c.passed for c in checks} == {"ok": True, "fail": False}
            assert all(c.origin == "daemon" for c in checks)
            assert "boom" in next(c.detail for c in checks if c.check == "fail")
            claims = (await s.execute(sa.select(TaskClaim))).scalars().all()
            assert sorted(c.status for c in claims) == ["mismatch", "verified"]
            unknowns = (await s.execute(sa.select(Unknown))).scalars().all()
            assert len(unknowns) == 1 and unknowns[0].severity == "high"
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            # гейт: проверки не пройдены → переход отклонён, задача на статусе
            await daemon._apply_report(s, task, agent, report, cfg, run_id)
            await s.commit()
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            assert task.status_key == "in_progress"
            assert task.retry_count == 1
            run = (await s.execute(sa.select(TaskRun).where(TaskRun.id == run_id))).scalar_one()
            assert run.outcome == "failed" and run.reason_code == "check_failed"
            denied = (
                (
                    await s.execute(
                        sa.text(
                            "SELECT message FROM chronicle WHERE task_id = :t AND message LIKE "
                            "'Переход отклонён%'"
                        ),
                        {"t": str(task.id)},
                    )
                )
                .scalars()
                .all()
            )
            assert denied and "Сборка" in denied[-1]

        # контекст следующего агента видит и проверки, и битые ссылки
        from usecase.task.context_bundle import build_context_md

        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            ctx = await build_context_md(s, task)
        assert "НЕ ПРОЙДЕНО 1" in ctx and "Сборка" in ctx
        assert "Доказательства не подтвердились" in ctx and "mod.py:77" in ctx
        assert "Открытые неизвестности" in ctx and "Куда пишет cron?" in ctx

        # агент исправил: проверки зелёные, ссылки верные → переход проходит
        _write_checks(
            tmp_path, [{"id": "ok", "cmd": "echo fine"}, {"id": "fail", "cmd": "echo fixed"}]
        )
        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            run_id2 = await _reserve(s, task, agent_id)
        fixed = RunReport(
            status="success",
            summary_md="исправлено",
            proposed_transition={"to": "review_ready", "reason": "теперь собирается"},
            claims=[{"text": "видел", "confidence": "observed", "evidence": ["mod.py:2"]}],
        )
        await daemon._after_run(task, agent, fixed, run_id2, str(tmp_path), "in_progress", cfg)
        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            await daemon._apply_report(s, task, agent, fixed, cfg, run_id2)
            await s.commit()
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            assert task.status_key == "review_ready"
            data = await load_gate_data(s, task)
            assert data.failed_checks == () and data.mismatched_claims == 0
    finally:
        async with maker() as s:
            await _restore_project_path(s, old)


async def test_self_check_tool_records_agent_origin(_test_db, tmp_path):
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    daemon = _Daemon(maker)
    _write_checks(tmp_path, [{"id": "t", "title": "Тесты", "cmd": "true"}])
    cfg = await _cfg(maker)
    async with maker() as s:
        old = await _project_path(s, tmp_path)
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        run_id = await _reserve(s, task, agent_id)
    try:
        self_check = daemon._self_check_factory(
            task, run_id, str(tmp_path), str(tmp_path), "in_progress", None, cfg, True
        )
        payload = await self_check()
        assert payload["passed"] is True and "Тесты" in payload["report"]
        async with maker() as s:
            rows = (await s.execute(sa.select(TaskCheck))).scalars().all()
            assert len(rows) == 1 and rows[0].origin == "agent"
        # без файла проверок — честное «не настроено»
        (tmp_path / ".harness" / "checks.json").unlink()
        payload2 = await self_check()
        assert payload2["checks"] == [] and "не настроены" in payload2["summary"]
    finally:
        async with maker() as s:
            await _restore_project_path(s, old)


async def test_no_checks_file_means_no_gate(_test_db, tmp_path):
    """Проект без checks.json — поведение прежнее: отчёт без claims не встречает оракулов."""
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    daemon = _Daemon(maker)
    cfg = await _cfg(maker)
    async with maker() as s:
        old = await _project_path(s, tmp_path)
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        await _closed_dev_checklist(s, task.id)
        run_id = await _reserve(s, task, agent_id)
        agent = await s.get(User, agent_id)
    try:
        report = RunReport(
            status="success", summary_md="ок", proposed_transition={"to": "review_ready"}
        )
        await daemon._after_run(task, agent, report, run_id, str(tmp_path), "in_progress", cfg)
        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            await daemon._apply_report(s, task, agent, report, cfg, run_id)
            await s.commit()
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            assert task.status_key == "review_ready"
            assert not (await s.execute(sa.select(TaskCheck))).scalars().all()
    finally:
        async with maker() as s:
            await _restore_project_path(s, old)


async def test_unreadable_checks_json_is_unknown_not_success(_test_db, tmp_path):
    import pytest

    from daemon.checks import CheckConfigError, load_checks
    from daemon.scheduler.verification import VerificationMixin

    (tmp_path / ".harness").mkdir()
    (tmp_path / ".harness" / "checks.json").write_text("{not json", "utf-8")
    with pytest.raises(CheckConfigError):
        load_checks(tmp_path)
    mixin = VerificationMixin()
    outcomes = await mixin._run_project_checks(
        str(tmp_path), str(tmp_path), "in_progress", None, {}, True
    )
    assert len(outcomes) == 1 and outcomes[0].check == "checks-config"
    assert not outcomes[0].passed and outcomes[0].unknowns


async def test_stall_blocks_after_runs_without_changes(_test_db, tmp_path):
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    daemon = _Daemon(maker)
    cfg = await _cfg(maker)
    cfg = {**cfg, "daemon.stall_runs": "2"}
    async with maker() as s:
        old = await _project_path(s, tmp_path)
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
    try:
        empty = RunReport(status="success", summary_md="ничего не сделал", comments=["посмотрел"])
        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            run1 = await _reserve(s, task, agent_id)
        await daemon._after_run(task, agent, empty, run1, str(tmp_path), "in_progress", cfg)
        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            await daemon._apply_report(s, task, agent, empty, cfg, run1)
            await s.commit()
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            assert task.status_key == "in_progress" and task.stall_count == 1
        # второй прогон без изменений — блокировка «нет прогресса»
        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            run2 = await _reserve(s, task, agent_id)
        await daemon._after_run(task, agent, empty, run2, str(tmp_path), "in_progress", cfg)
        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            await daemon._apply_report(s, task, agent, empty, cfg, run2)
            await s.commit()
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            assert task.status_key == "blocked" and task.blocked_rule == "NO_PROGRESS"
            assert "без единого изменения" in (task.blocked_reason or "")
    finally:
        async with maker() as s:
            await _restore_project_path(s, old)


async def test_report_is_applied_atomically(_test_db, monkeypatch):
    """Сбой посреди применения отчёта не оставляет половины состояния."""
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    daemon = _Daemon(maker)
    cfg = await _cfg(maker)
    report = RunReport(
        status="success",
        summary_md="работа",
        artifact_md="# Отчёт",
        artifact_kind="dev_report",
        checklist_updates=[{"checklist_kind": "developer", "text": "пункт", "new_status": "done"}],
    )

    async def boom(*_a, **_k):
        raise RuntimeError("сбой посреди применения")

    monkeypatch.setattr(daemon, "_apply_checklist_updates", boom)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        task_id = task.id
        agent = await s.get(User, agent_id)
        run_id = await _reserve(s, task, agent_id)
    raised = False
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        try:
            await daemon._apply_report(s, task, agent, report, cfg, run_id)
        except RuntimeError:
            raised = True
        await s.rollback()
    assert raised
    async with maker() as s:
        chron = (
            await s.execute(
                sa.text("SELECT count(*) FROM chronicle WHERE task_id = :t"), {"t": str(task_id)}
            )
        ).scalar_one()
        arts = (await s.execute(sa.text("SELECT count(*) FROM task_artifact"))).scalar_one()
        # до перехода nothing не закоммичено: ни хроника «Отчёт агента», ни артефакт
        assert chron == 0 and arts == 0


async def _cfg(maker) -> dict:
    async with maker() as s:
        return await load_daemon_settings(s)


# --- FNR-19: плейсхолдер {cwd}, стоп-кран красных пачек, kept-checks ----------


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


async def _crank_run(maker, daemon, code, agent_id, cwd: str, cfg, checks: list[dict]):
    """Один прогон с заданной декларацией: reserve → _after_run → release."""
    from daemon.runner.reservation import release_reservation

    (Path(cwd) / ".harness").mkdir(exist_ok=True)
    (Path(cwd) / ".harness" / "checks.json").write_text(json.dumps({"checks": checks}), "utf-8")
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        run_id = await _reserve(s, task, agent_id)
    await daemon._after_run(
        task,
        agent,
        RunReport(status="success", summary_md="работа"),
        run_id,
        cwd,
        "in_progress",
        cfg,
    )
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        await release_reservation(s, task.id, run_id)


async def test_cwd_placeholder_in_check_command(_test_db, tmp_path):
    """{cwd} в команде декларации подставляется каталогом работы задачи
    (СТ FNR-19 4.1.1.2 п.6)."""
    from daemon.checks import CheckDef, run_check

    probe = await run_check(CheckDef(id="probe", title="Проба", cmd="echo {cwd}"), cwd=tmp_path)
    assert probe.passed and str(tmp_path) in (probe.detail or "")


async def test_stop_crank_sequence(_test_db, tmp_path):
    """Три красные пачки подряд при пороге 3 — блокировка CHECK_FAIL с перечнем
    упавших и уведомлением владельцу (AC-4.1.3.1); зелёная пачка обнуляет счёт
    (AC-4.1.3.3); пачка из одних неизвестностей счётчик не двигает (AC-4.1.3.2)."""
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    daemon = _Daemon(maker)
    cfg = await _cfg(maker)
    cfg = {**cfg, "daemon.check_fail_limit": "3"}
    async with maker() as s:
        old = await _project_path(s, tmp_path)
    try:

        async def state():
            async with maker() as s:
                task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
                return task.status_key, task.blocked_rule, task.check_fail_streak

        red = [{"id": "lint", "title": "Линт", "cmd": "echo boom >&2; exit 3"}]
        green = [{"id": "lint", "title": "Линт", "cmd": "echo ok"}]
        unknown = [{"id": "slow", "title": "Среда", "cmd": "sleep 5", "timeout_sec": 1}]

        await _crank_run(maker, daemon, code, agent_id, str(tmp_path), cfg, red)
        assert await state() == ("in_progress", None, 1)
        await _crank_run(maker, daemon, code, agent_id, str(tmp_path), cfg, green)
        assert await state() == ("in_progress", None, 0)
        await _crank_run(maker, daemon, code, agent_id, str(tmp_path), cfg, red)
        assert await state() == ("in_progress", None, 1)
        await _crank_run(maker, daemon, code, agent_id, str(tmp_path), cfg, unknown)
        assert await state() == ("in_progress", None, 1)
        await _crank_run(maker, daemon, code, agent_id, str(tmp_path), cfg, red)
        assert await state() == ("in_progress", None, 2)
        await _crank_run(maker, daemon, code, agent_id, str(tmp_path), cfg, red)
        status, rule, streak = await state()
        assert (status, rule, streak) == ("blocked", "CHECK_FAIL", 3)
        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            assert "Линт" in (task.blocked_reason or "")
            note = (
                await s.execute(
                    sa.text(
                        "SELECT count(*) FROM notification WHERE code = :c "
                        "AND event_key = 'check_fail_limit' AND resolved_at IS NULL"
                    ),
                    {"c": code},
                )
            ).scalar_one()
            assert note == 1
    finally:
        async with maker() as s:
            await _restore_project_path(s, old)


async def test_stop_crank_unblock_resets(_test_db, tmp_path):
    """Снятие блокировки человеком обнуляет счёт красных пачек (AC-4.1.3.5)."""
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    daemon = _Daemon(maker)
    cfg = await _cfg(maker)
    cfg = {**cfg, "daemon.check_fail_limit": "1"}
    async with maker() as s:
        old = await _project_path(s, tmp_path)
    try:
        red = [{"id": "lint", "title": "Линт", "cmd": "echo boom >&2; exit 3"}]
        await _crank_run(maker, daemon, code, agent_id, str(tmp_path), cfg, red)
        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            assert (task.status_key, task.check_fail_streak) == ("blocked", 1)
        from usecase.task.transition import apply_transition

        async with maker() as s:
            owner = (
                await s.execute(sa.text("SELECT id FROM \"user\" WHERE name='Алексей' LIMIT 1"))
            ).scalar_one()
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            await _closed_dev_checklist(s, task.id)
            await apply_transition(s, await s.get(User, owner), code, "in_progress", commit=False)
            await s.commit()
        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            assert (task.status_key, task.check_fail_streak, task.blocked_rule) == (
                "in_progress",
                0,
                None,
            )
    finally:
        async with maker() as s:
            await _restore_project_path(s, old)


async def test_kept_checks_reuse_and_rerun(_test_db, tmp_path):
    """Зелёная пачка при неизменной дельте не перегоняется (AC-4.2.1.1),
    продуктовый коммит — полный перегон (AC-4.2.1.2), docs-коммит пачка
    сохраняет (NFR 4.2.1.2), красная последняя пачка — всегда полный перегон
    (AC-4.2.1.4)."""
    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    daemon = _Daemon(maker)
    cfg = await _cfg(maker)
    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@t"], cwd=repo, check=True, capture_output=True
    )
    (repo / "mod.py").write_text("x = 1\n", encoding="utf-8")
    _write_checks(repo, [{"id": "lint", "title": "Линт", "cmd": "echo ok"}])
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "init")
    _git(repo, "checkout", "-q", "-b", f"task/{code}")
    async with maker() as s:
        old = await _project_path(s, repo)
    try:

        async def batch_rows() -> int:
            async with maker() as s:
                task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
                return (
                    await s.execute(
                        sa.text("SELECT count(*) FROM task_check WHERE task_id = :t"),
                        {"t": str(task.id)},
                    )
                ).scalar_one()

        async def stamps() -> int:
            async with maker() as s:
                task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
                return (
                    await s.execute(
                        sa.text(
                            "SELECT count(*) FROM task_stamp WHERE task_id = :t "
                            "AND kind = 'checks' AND revoked_at IS NULL"
                        ),
                        {"t": str(task.id)},
                    )
                ).scalar_one()

        green = [{"id": "lint", "title": "Линт", "cmd": "echo ok"}]

        # прогон 1: зелёная пачка + печать checks
        await _crank_run(maker, daemon, code, agent_id, str(repo), cfg, green)
        rows1 = await batch_rows()
        assert rows1 == 1 and await stamps() == 1

        # прогон 2: дельта не менялась — пере-использование, новой пачки нет
        await _crank_run(maker, daemon, code, agent_id, str(repo), cfg, green)
        assert await batch_rows() == rows1

        # продуктовый коммит — полный перегон, новая зелёная пачка + печать
        (repo / "mod.py").write_text("x = 2\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "product")
        await _crank_run(maker, daemon, code, agent_id, str(repo), cfg, green)
        rows3 = await batch_rows()
        assert rows3 == rows1 + 1 and await stamps() == 1

        # docs-коммит — пачка пере-используется (маска печатей)
        (repo / "notes.md").write_text("заметка\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "docs")
        await _crank_run(maker, daemon, code, agent_id, str(repo), cfg, green)
        assert await batch_rows() == rows3

        # красная пачка — счёт 1; повторный прогон той же красной декларации —
        # полный перегон (красная последняя пачка не пере-используется)
        red = [{"id": "lint", "title": "Линт", "cmd": "echo boom >&2; exit 3"}]
        await _crank_run(maker, daemon, code, agent_id, str(repo), cfg, red)
        assert await batch_rows() == rows3 + 1
        await _crank_run(maker, daemon, code, agent_id, str(repo), cfg, red)
        assert await batch_rows() == rows3 + 2
    finally:
        async with maker() as s:
            await _restore_project_path(s, old)
