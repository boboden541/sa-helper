"""Отчёт при уходе со статуса и слияние перед done (анти-потери работы).

Аудит 09.12.2026: отчёт агента, чья задача ушла со статуса, отбрасывался
целиком (артефакт, чеклист) — этап повторялся с нуля; отсутствие ветки
task/<код> валило слияние «not something we can merge» и сжигало попытку
тестирования. Здесь: авто-увод сохраняет работу, человеческий перехват
сохраняет отчёт комментарием, merge-отказ блокирует задачу с причиной."""

from __future__ import annotations

import subprocess

import sqlalchemy as sa
from repository.models import (
    Chronicle,
    Notification,
    Project,
    Task,
    TaskArtifact,
    TaskComment,
    TaskRun,
    User,
)
from usecase.task.transition import apply_transition

from daemon.runner import agent_runner as ar
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker, _ready_task


async def _run_row(session, task, agent_id, status_key):
    run = TaskRun(task_id=task.id, agent_id=agent_id, status_key=status_key, attempt_no=1)
    session.add(run)
    await session.commit()
    return run


async def test_stale_by_auto_keeps_artifact(_test_db):
    """Задачу уведено автозеркалом, пока агент писал отчёт: артефакт и итоги
    применяются, попытка не сжигается (увод — следствие действия самого агента)."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        run = await _run_row(s, task, agent_id, "in_progress")
        # автомат уводит задачу (auto_or_agent-ребро): хроника author_kind=auto
        await apply_transition(s, None, code, "blocked", subject_kind="auto", rule_code="M5")
        await s.commit()
        agent = await s.get(User, agent_id)
        report = ar.RunReport(
            status="success",
            summary_md="этап готов",
            artifact_md="# Отчёт этапа\nвсё зелёное",
            artifact_kind="dev_report",
        )
        applied = await daemon._apply_report_txn(s, task, agent, report, {}, str(run.id))
        assert applied is True, "авто-увод не отменяет отчёт"
    async with maker() as s:
        run_row = (await s.execute(sa.select(TaskRun).where(TaskRun.id == run.id))).scalar_one()
        assert run_row.outcome == "success" and run_row.reason_code == "stale_status"
        art_count = (
            await s.execute(
                sa.select(sa.func.count())
                .select_from(TaskArtifact)
                .where(TaskArtifact.task_id == run_row.task_id)
            )
        ).scalar_one()
        assert art_count == 1, "артефакт отчёта сохранён"
        messages = (
            (
                await s.execute(
                    sa.select(Chronicle.message).where(Chronicle.task_id == run_row.task_id)
                )
            )
            .scalars()
            .all()
        )
        assert any("post factum" in m for m in messages)


async def test_stale_by_human_saves_comment(_test_db):
    """Человек перевёл задачу, пока агент работал: отчёт сохраняется комментарием,
    чеклист и артефакт не применяются (гейты нового статуса не обманываются)."""
    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        run = await _run_row(s, task, agent_id, "in_progress")
        human = (await s.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()
        await apply_transition(s, human, code, "canceled")
        await s.commit()
        agent = await s.get(User, agent_id)
        report = ar.RunReport(
            status="success",
            summary_md="работа сделана, переход нужен",
            artifact_md="не должен сохраниться",
            artifact_kind="dev_report",
        )
        applied = await daemon._apply_report_txn(s, task, agent, report, {}, str(run.id))
        assert applied is False
    async with maker() as s:
        run_row = (await s.execute(sa.select(TaskRun).where(TaskRun.id == run.id))).scalar_one()
        assert run_row.outcome == "interrupted" and run_row.reason_code == "stale_status"
        art_count = (
            await s.execute(
                sa.select(sa.func.count())
                .select_from(TaskArtifact)
                .where(TaskArtifact.task_id == run_row.task_id)
            )
        ).scalar_one()
        assert art_count == 0, "артефакт чужого статуса не пишется"
        comments = (
            (
                await s.execute(
                    sa.select(TaskComment.body).where(TaskComment.task_id == run_row.task_id)
                )
            )
            .scalars()
            .all()
        )
        assert any("незавершённый отчёт" in b and "работа сделана" in b for b in comments)
        chron = (
            await s.execute(
                sa.select(Chronicle.message).where(Chronicle.task_id == run_row.task_id)
            )
        ).scalar_one()
        # «Отчёт агента: …» не пишется — отчёт не применён
        assert not (chron or "").startswith("Отчёт агента")


def _mk_conflict_repo(tmp_path, branch: str):
    root = tmp_path / "proj"
    root.mkdir()

    def git(*args, cwd=root):
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    subprocess.run(["git", "init", "-b", "main", str(root)], check=True, capture_output=True)
    git("config", "user.name", "t")
    git("config", "user.email", "t@t")
    (root / "f.txt").write_text("base\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "init")
    subprocess.run(["git", "checkout", "-b", branch], cwd=root, check=True, capture_output=True)
    (root / "f.txt").write_text("task side\n", encoding="utf-8")
    git("commit", "-am", "task work")
    subprocess.run(["git", "checkout", "main"], cwd=root, check=True, capture_output=True)
    (root / "f.txt").write_text("main side\n", encoding="utf-8")
    git("commit", "-am", "main moved")
    return root


async def test_merge_conflict_hands_over_to_agent(_test_db, tmp_path):
    """Конфликт слияния задачи истории в ветку истории перед done — отложенное
    слияние (концепт «печать» 13.12, политика веток 24.12): VERIFIED-отчёт
    принят, прогон УСПЕШЕН, merge_pending ставится — очередь демона ретраит
    каждый тик; затянувшееся ожидание уведомляет человека; после разрешения
    конфликта в копии истории очередь применяет done."""
    from infrastructure.git.worktree import ensure_task_worktree

    agent_id, code = await _ready_task(_test_db, status="in_testing")
    story_code = code.split("-")[0] + "-990"
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    repo = _mk_conflict_repo(tmp_path, f"task/{code}")
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        project = await s.get(Project, task.project_id)
        project.path = str(repo)
        await s.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), t.project_id, :sc, tt.id, 'Т', '', 'in_progress', "
                "fv.id, 'medium', t.author_id FROM task t, task_type tt, flow_version fv "
                "WHERE t.code = :c AND tt.key = 'story' AND fv.task_type_id = tt.id "
                "AND fv.is_current LIMIT 1"
            ),
            {"sc": story_code, "c": code},
        )
        story = (await s.execute(sa.select(Task).where(Task.code == story_code))).scalar_one()
        task.story_id = story.id
        # гасим чеклист-гейт: сцена теста — только отказ слияния
        await s.execute(
            sa.text(
                "UPDATE flow_transition SET cond_checklist = false "
                "WHERE flow_version_id = :fv AND from_status = 'in_testing' "
                "AND to_status = 'done'"
            ),
            {"fv": str(task.flow_version_id)},
        )
        await s.commit()
        from domain.transition.graph import invalidate_cache

        invalidate_cache()  # граф закэширован прошлыми тестами процесса
        # ветка истории растёт от main («main side») — ветка задачи с ней конфликтует
        swt = await ensure_task_worktree(
            str(repo), story_code, "main", branch=f"story/{story_code}"
        )
        run = await _run_row(s, task, agent_id, "in_testing")
        agent = await s.get(User, agent_id)
        report = ar.RunReport(
            status="success",
            summary_md="тесты зелёные, готово",
            artifact_md="# qa_report\n12/12 пройдено",
            artifact_kind="qa_report",
            proposed_transition={"to": "done", "reason": "приёмка пройдена"},
        )
        applied = await daemon._apply_report_txn(s, task, agent, report, {}, str(run.id))
        assert applied is True
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.status_key == "in_testing", "задача остаётся на статусе"
        assert task.retry_count == 0, "попытка не сгорает — отчёт VERIFIED принят"
        assert task.merge_pending_since is not None, "слияние отложено в очередь"
        run_row = (await s.execute(sa.select(TaskRun).where(TaskRun.id == run.id))).scalar_one()
        assert run_row.outcome == "success", "VERIFIED-прогон не сгорает на слиянии"
    # конфликт сам не разрешится: очередь уведомляет человека, pending остаётся
    async with maker() as s:
        merged = await daemon._tick_merge_queue(s)
        await s.commit()
        assert merged == 0
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.merge_pending_since is not None and task.status_key == "in_testing"
        note = (
            await s.execute(
                sa.select(Notification.message).where(
                    Notification.code == code, Notification.event_key == "merge_deferred"
                )
            )
        ).scalar_one_or_none()
        assert note and "отложено" in note.lower()
    # конфликт разрешён человеком в копии истории (-X ours — в пользу истории)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "merge",
            "-X",
            "ours",
            "--no-edit",
            f"task/{code}",
        ],
        cwd=swt,
        check=True,
        capture_output=True,
    )
    async with maker() as s:
        merged = await daemon._tick_merge_queue(s)
        assert merged == 1
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.status_key == "done"
        assert task.merge_pending_since is None
    main_log = subprocess.run(
        ["git", "log", "--format=%s", "main"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout
    assert "Merge" not in main_log, "main не тронут — в него вливает человек через PR"


async def test_merge_without_branch_skips_and_done(_test_db, tmp_path):
    """Ветки нет (работа в основной ветке): слияние пропускается с хроникой,
    переход done выполняется — раньше отсутствие ветки отклоняло переход
    «not something we can merge» и повторяло этап целиком."""
    agent_id, code = await _ready_task(_test_db, status="in_testing")
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    root = tmp_path / "proj"
    root.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    subprocess.run(["git", "init", "-b", "main", str(root)], check=True, capture_output=True)
    git("config", "user.name", "t")
    git("config", "user.email", "t@t")
    (root / "f.txt").write_text("base\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "init")
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        project = await s.get(Project, task.project_id)
        project.path = str(root)
        await s.execute(
            sa.text(
                "UPDATE flow_transition SET cond_checklist = false "
                "WHERE flow_version_id = :fv AND from_status = 'in_testing' "
                "AND to_status = 'done'"
            ),
            {"fv": str(task.flow_version_id)},
        )
        await s.commit()
        from domain.transition.graph import invalidate_cache

        invalidate_cache()  # граф закэширован прошлыми тестами процесса
        run = await _run_row(s, task, agent_id, "in_testing")
        agent = await s.get(User, agent_id)
        report = ar.RunReport(
            status="success",
            summary_md="готово",
            artifact_md="# qa_report\n12/12 пройдено",
            artifact_kind="qa_report",
            proposed_transition={"to": "done", "reason": "приёмка пройдена"},
        )
        applied = await daemon._apply_report_txn(s, task, agent, report, {}, str(run.id))
        assert applied is True
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.status_key == "done", "переход выполняется без ветки"
        run_row = (await s.execute(sa.select(TaskRun).where(TaskRun.id == run.id))).scalar_one()
        assert run_row.outcome == "success"
        messages = (
            (await s.execute(sa.select(Chronicle.message).where(Chronicle.task_id == task.id)))
            .scalars()
            .all()
        )
        assert any("нет ветки" in m for m in messages)


async def test_stall_exempt_outcomes(_test_db):
    """Обрывы среды (лимит ходов, таймауты, смены сессии) не считаются
    «прогонами без изменений»: два оборванных прогона подряд раньше
    блокировали тестировщика NO_PROGRESS (AH-287/AH-296, 11.12.2026)."""
    from daemon.scheduler.helpers import STALL_EXEMPT_OUTCOMES

    agent_id, code = await _ready_task(_test_db)
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        run = await _run_row(s, task, agent_id, "in_progress")
        agent = await s.get(User, agent_id)
        for outcome in sorted(STALL_EXEMPT_OUTCOMES):
            report = ar.RunReport(status="success", summary_md="обрыв среды", outcome_code=outcome)
            await daemon._after_run(task, agent, report, str(run.id), None, "in_progress", {})
        await s.commit()
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert (task.stall_count or 0) == 0, "обрывы среды не растят счётчик стагнации"
        assert task.status_key == "in_progress", "задача не блокируется NO_PROGRESS"
