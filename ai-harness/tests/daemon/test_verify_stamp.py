"""Печать верификации дельты (концепт «печать» 13.12): зачёт привязан к HEAD
ветки; инфраструктурные касания и merge-догоны main печать сохраняют,
продуктовый коммит сжигает. Fast-path проходит статусы ревью/теста без
агентов; отложенное слияние не сжигает VERIFIED-прогон — очередь демона
повторяет merge и применяет done."""

from __future__ import annotations

import subprocess
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from repository.models import Assignment, Project, TaskCheck, TaskType, User
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import async_sessionmaker
from usecase.task.verify_stamp import is_infra_path, mint_stamp, stamp_valid

from daemon.scheduler.scheduler import Daemon


def _maker(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    subprocess.run(["git", "init", "-b", "main", str(root)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@t"], cwd=root, check=True, capture_output=True
    )
    (root / "README.md").write_text("demo\n", encoding="utf-8")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "init")
    return root


async def _stamp_task(_test_db, repo: Path, status: str = "in_review", code: str = "AH-ST"):
    """Задача в проекте с path=repo + назначение агента + печать-готовые строки."""
    await _test_db.dispose()
    maker = _maker(_test_db)
    async with maker() as s:
        await s.execute(
            sa.text(
                "TRUNCATE task, task_run, task_tag, tag, chronicle, notification, "
                "task_relation, checklist, checklist_item, task_assignee, task_stamp, "
                "task_branch RESTART IDENTITY CASCADE"
            )
        )
        await s.execute(sa.text("UPDATE project SET next_number = 1, path = :p"), {"p": str(repo)})
        await s.commit()
    async with maker() as s:
        type_id = (
            await s.execute(sa.select(TaskType.id).where(TaskType.key == "common_task"))
        ).scalar_one()
        agent = (
            await s.execute(sa.select(User).where(User.name == "Разработчик"))
        ).scalar_one_or_none()
        if agent is None:
            agent = (
                await s.execute(
                    pg_insert(User).values(name="Разработчик", user_type="agent").returning(User)
                )
            ).scalar_one()
        for st in {status, "todo"}:
            await s.execute(
                pg_insert(Assignment)
                .values(task_type_id=type_id, status_key=st, user_id=agent.id)
                .on_conflict_do_nothing()
            )
        await s.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, :code, t.id, 'Т', '', :st, fv.id, "
                "'medium', :agent FROM project p, task_type t, flow_version fv, \"user\" u "
                "WHERE p.mnemonic='AH' AND t.key='common_task' AND fv.task_type_id = t.id "
                "AND u.id = :agent LIMIT 1"
            ),
            {"code": code, "st": status, "agent": agent.id},
        )
        # гейты cond_artifact и чек-листов: отчёты прошлых раундов записаны,
        # чек-листы этапов созданы и закрыты (реальный цикл их оставляет)
        await s.execute(
            sa.text(
                "INSERT INTO task_artifact (id, task_id, kind, version, body_md, created_by) "
                "SELECT gen_random_uuid(), t.id, k, 1, 'отчёт', t.author_id FROM task t, "
                "(VALUES ('review_report'), ('qa_report')) AS kinds(k) WHERE t.code = :code"
            ),
            {"code": code},
        )
        await s.execute(
            sa.text(
                "INSERT INTO checklist (id, task_id, kind) "
                "SELECT gen_random_uuid(), t.id, k FROM task t, "
                "(VALUES ('developer'), ('reviewer'), ('tester')) AS kinds(k) "
                "WHERE t.code = :code"
            ),
            {"code": code},
        )
        await s.execute(
            sa.text(
                "INSERT INTO checklist_item (id, checklist_id, position, kind, status, text) "
                "SELECT gen_random_uuid(), c.id, 1, 'item', 'closed', 'пункт' FROM checklist c "
                "JOIN task t ON t.id = c.task_id WHERE t.code = :code"
            ),
            {"code": code},
        )
        await s.commit()
        row = (
            await s.execute(
                sa.text("SELECT id, project_id, author_id FROM task WHERE code = :c"),
                {"c": code},
            )
        ).one()
        pid = row[1]
        project = await s.get(Project, pid)
        project.path = str(repo)
        await s.commit()
        return maker, str(row[0]), agent.id, code


def _branch_commit(repo: Path, task_code: str, filename: str, text: str, msg: str) -> None:
    branch = f"task/{task_code}"
    subprocess.run(
        ["git", "checkout", "-q", "-B", branch, "main"], cwd=repo, check=True, capture_output=True
    )
    target = repo / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", msg],
        cwd=repo,
        check=True,
        capture_output=True,
    )


async def test_is_infra_paths():
    assert is_infra_path("sa_documentation/FNR/x.md")
    assert is_infra_path(".harness/plans/x.md")
    assert is_infra_path("docs/notes.md")
    assert is_infra_path("CHANGELOG.md")
    assert not is_infra_path("backend/src/domain/x.py")
    assert not is_infra_path("frontend/src/app.tsx")


async def test_mint_and_product_commit_burns(_test_db, repo):
    _branch_commit(repo, "AH-ST", "feature.py", "x = 1", "work")
    maker, task_id, _agent, _code = await _stamp_task(_test_db, repo, "in_review")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        stamp = await mint_stamp(s, task, "review")
        assert stamp is not None and stamp.head_commit
        await s.commit()
        # за момент зачёта продуктовых изменений нет — печать действительна
        assert await stamp_valid(s, task, "review") is not None
    # продуктовый коммит на ветке — печать сгорает
    _branch_commit(repo, "AH-ST", "feature.py", "x = 2", "product change")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        assert await stamp_valid(s, task, "review") is None


async def test_infra_and_main_merge_keep_stamp(_test_db, repo):
    _branch_commit(repo, "AH-ST", "docs/readme.md", "x", "infra")
    maker, task_id, _agent, _code = await _stamp_task(_test_db, repo, "in_review")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        await mint_stamp(s, task, "review")
        await s.commit()
    # markdown-правка на ветке — печать жива
    _branch_commit(repo, "AH-ST", "docs/readme.md", "y", "docs edit")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        assert await stamp_valid(s, task, "review") is not None
    # догон main: merge-коммит исключается (--no-merges) — печать жива
    subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True, capture_output=True)
    (repo / "mainline.txt").write_text("main moves\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "main work"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "checkout", "-q", "task/AH-ST"], cwd=repo, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-edit", "main"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        assert await stamp_valid(s, task, "review") is not None


async def test_hand_resolved_merge_conflict_burns_stamp(_test_db, repo):
    """AH-388 26.12: разработчик разрешил конфликт догона в merge-коммите —
    печати ревью/теста не должны пропускать эту правку в «Готово» без агентов.
    Чистый догон (тот же файл, разные строки, без ручной правки) печать держит."""

    def git(*args):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=repo,
            check=True,
            capture_output=True,
        )

    lines = [str(i) for i in range(1, 31)]
    _branch_commit(repo, "AH-ST", "app.py", "\n".join(lines) + "\n", "base")
    git("checkout", "-q", "main")
    git("merge", "-q", "task/AH-ST")
    git("checkout", "-q", "task/AH-ST")
    (repo / "app.py").write_text("\n".join(["TASK", *lines[1:]]) + "\n", encoding="utf-8")
    git("commit", "-qam", "task work")
    maker, _task_id, _agent, _code = await _stamp_task(_test_db, repo, "in_review")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        await mint_stamp(s, task, "review")
        await s.commit()
    git("checkout", "-q", "main")
    (repo / "app.py").write_text("\n".join([*lines[:-1], "MAIN"]) + "\n", encoding="utf-8")
    git("commit", "-qam", "main far edit")
    git("checkout", "-q", "task/AH-ST")
    git("merge", "-q", "--no-edit", "main")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        assert await stamp_valid(s, task, "review") is not None, "чистый догон держит печать"
    git("checkout", "-q", "main")
    (repo / "app.py").write_text("\n".join(["MAIN0", *lines[1:-1], "MAIN"]) + "\n", "utf-8")
    git("commit", "-qam", "main near edit")
    git("checkout", "-q", "task/AH-ST")
    subprocess.run(["git", "merge", "-q", "main"], cwd=repo, capture_output=True)
    (repo / "app.py").write_text("\n".join(["MERGED", *lines[1:-1], "MAIN"]) + "\n", "utf-8")
    git("commit", "-qam", "resolve conflict")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        assert await stamp_valid(s, task, "review") is None, "ручное разрешение сжигает печать"


async def test_fast_path_review_to_qa_ready(_test_db, repo):
    _branch_commit(repo, "AH-ST", "feature.py", "x = 1", "work")
    maker, task_id, _agent, _code = await _stamp_task(_test_db, repo, "in_review")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        await mint_stamp(s, task, "review")
        await s.commit()
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        moved = await daemon._tick_stamp_fast_path(s)
        await s.commit()
        assert moved == 1
        refreshed = await _task_by_code(s, "AH-ST")
        assert refreshed.status_key == "in_testing", refreshed.status_key
    # без действующей печати fast-path не двигает
    _branch_commit(repo, "AH-ST", "feature.py", "x = 3", "more product work")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        moved = await daemon._tick_stamp_fast_path(s)
        refreshed = await _task_by_code(s, "AH-ST")
        assert moved == 0 and refreshed.status_key == "in_testing"


async def test_fast_path_requires_green_batch(_test_db, repo):
    """Быстрое продвижение по печати требует зелёной последней пачки проверок
    (СТ FNR-19 4.1.2): красная пачка путь закрывает (AC-4.1.2.2), зелёная
    открывает (AC-4.1.2.1); проект без пачек не затронут (AC-4.1.2.3 —
    остальные тесты файла идут без task_check)."""
    _branch_commit(repo, "AH-ST", "feature.py", "x = 1", "work")
    maker, task_id, _agent, _code = await _stamp_task(_test_db, repo, "in_review")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        await mint_stamp(s, task, "review")
        s.add(
            TaskCheck(
                task_id=task.id,
                batch_id=uuid.uuid4(),
                origin="daemon",
                check="style",
                title="Стиль кода",
                passed=False,
                detail="exit 3",
            )
        )
        await s.commit()
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        moved = await daemon._tick_stamp_fast_path(s)
        refreshed = await _task_by_code(s, "AH-ST")
        assert moved == 0 and refreshed.status_key == "in_review"
    # зелёная пачка последней — быстрый путь снова работает
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        s.add(
            TaskCheck(
                task_id=task.id,
                batch_id=uuid.uuid4(),
                origin="agent",
                check="style",
                title="Стиль кода",
                passed=True,
            )
        )
        await s.commit()
    async with maker() as s:
        moved = await daemon._tick_stamp_fast_path(s)
        await s.commit()
        assert moved == 1
        refreshed = await _task_by_code(s, "AH-ST")
        assert refreshed.status_key == "in_testing"


async def test_standalone_stamp_done_needs_no_merge(_test_db, repo):
    """Одиночная задача (политика веток 24.12.2026): печать QA ведёт в done без
    слияния — в main вливает человек через PR, грязный checkout не задерживает."""
    _branch_commit(repo, "AH-ST", "feature.py", "x = 1", "work")
    subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True, capture_output=True)
    maker, _task_id, _agent, _code = await _stamp_task(_test_db, repo, "in_testing")
    async with maker() as s:
        await mint_stamp(s, await _task_by_code(s, "AH-ST"), "qa")
        await s.commit()
    (repo / "README.md").write_text("dirty\n", encoding="utf-8")
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        moved = await daemon._tick_stamp_fast_path(s)
        await s.commit()
        assert moved == 1
        refreshed = await _task_by_code(s, "AH-ST")
        assert refreshed.status_key == "done"
        assert refreshed.merge_pending_since is None
    count = subprocess.run(
        ["git", "rev-list", "--count", "main"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    assert count == "1", "main не двигался"


async def test_story_child_merge_deferred_then_queue_applies_done(_test_db, repo):
    """Задача истории вливается в ветку истории: грязная копия истории
    откладывает слияние (прогон не сгорает), очередь демона применяет done."""
    from infrastructure.git.worktree import ensure_task_worktree

    _branch_commit(repo, "AH-ST", "feature.py", "x = 1", "work")
    subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True, capture_output=True)
    maker, _task_id, _agent, _code = await _stamp_task(_test_db, repo, "in_testing")
    async with maker() as s:
        await s.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-SS', t.id, 'Т', '', 'in_progress', fv.id, "
                "'medium', u.id FROM project p, task_type t, flow_version fv, \"user\" u "
                "WHERE p.mnemonic='AH' AND t.key='story' AND fv.task_type_id = t.id "
                "AND fv.is_current AND u.name = 'Алексей' LIMIT 1"
            )
        )
        story = await _task_by_code(s, "AH-SS")
        task = await _task_by_code(s, "AH-ST")
        task.story_id = story.id
        await mint_stamp(s, task, "qa")
        await s.commit()
    swt = await ensure_task_worktree(str(repo), "AH-SS", "main", branch="story/AH-SS")
    (swt / "README.md").write_text("dirty\n", encoding="utf-8")
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        moved = await daemon._tick_stamp_fast_path(s)
        await s.commit()
        assert moved == 0
        refreshed = await _task_by_code(s, "AH-ST")
        assert refreshed.status_key == "in_testing"
        assert refreshed.merge_pending_since is not None
    subprocess.run(["git", "checkout", "--", "."], cwd=swt, check=True, capture_output=True)
    async with maker() as s:
        merged = await daemon._tick_merge_queue(s)
        assert merged == 1
        refreshed = await _task_by_code(s, "AH-ST")
        assert refreshed.status_key == "done"
        assert refreshed.merge_pending_since is None
    assert (swt / "feature.py").exists(), "задача влита в ветку истории"


async def _story_child_with_open_tester_item(_test_db, repo, *, pending: bool):
    """Ребёнок истории с печатью QA, но тестировщик начал новый круг: пункт его
    чек-листа снова открыт — гейт «Готово» отказывает (AH-498, 30.12)."""
    import datetime as dt

    from infrastructure.git.worktree import ensure_task_worktree

    _branch_commit(repo, "AH-ST", "feature.py", "x = 1", "work")
    subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True, capture_output=True)
    maker, _task_id, _agent, _code = await _stamp_task(_test_db, repo, "in_testing")
    async with maker() as s:
        await s.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-SS', t.id, 'Т', '', 'in_progress', fv.id, "
                "'medium', u.id FROM project p, task_type t, flow_version fv, \"user\" u "
                "WHERE p.mnemonic='AH' AND t.key='story' AND fv.task_type_id = t.id "
                "AND fv.is_current AND u.name = 'Алексей' LIMIT 1"
            )
        )
        story = await _task_by_code(s, "AH-SS")
        task = await _task_by_code(s, "AH-ST")
        task.story_id = story.id
        await mint_stamp(s, task, "qa")
        if pending:
            task.merge_pending_since = dt.datetime.now(dt.timezone.utc)
        await s.execute(
            sa.text(
                "UPDATE checklist_item SET status = 'todo' FROM checklist c "
                "WHERE c.id = checklist_item.checklist_id AND c.kind = 'tester' "
                "AND c.task_id = :t"
            ),
            {"t": task.id},
        )
        await s.commit()
    swt = await ensure_task_worktree(str(repo), "AH-SS", "main", branch="story/AH-SS")
    return maker, swt


async def _denials(s, code: str) -> int:
    return (
        await s.execute(
            sa.text(
                "SELECT count(*) FROM chronicle c JOIN task t ON t.id = c.task_id "
                "WHERE t.code = :c AND c.event_type = 'denied'"
            ),
            {"c": code},
        )
    ).scalar_one()


async def test_queue_does_not_merge_when_done_is_refused(_test_db, repo):
    """Очередь вливаний сверяет гейт «Готово» до вливания: код не уходит в
    историю без перехода, очередь снимается, отказ не засчитан агенту."""
    maker, swt = await _story_child_with_open_tester_item(_test_db, repo, pending=True)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        assert await daemon._tick_merge_queue(s) == 0
        refreshed = await _task_by_code(s, "AH-ST")
        assert refreshed.status_key == "in_testing"
        assert refreshed.merge_pending_since is None
        assert await _denials(s, "AH-ST") == 0
    assert not (swt / "feature.py").exists(), "без перехода в «Готово» вливания нет"


async def test_stamp_does_not_merge_or_block_when_done_is_refused(_test_db, repo):
    """Печать QA при отказе гейта «Готово» не вливает и не копит «нарушения»:
    раньше два тика подряд давали автоблок «Повторные нарушения прав агента»."""
    maker, swt = await _story_child_with_open_tester_item(_test_db, repo, pending=False)
    daemon = Daemon(maker, runner=None)
    for _ in range(2):
        async with maker() as s:
            assert await daemon._tick_stamp_fast_path(s) == 0
    async with maker() as s:
        refreshed = await _task_by_code(s, "AH-ST")
        assert refreshed.status_key == "in_testing", refreshed.blocked_reason
        assert await _denials(s, "AH-ST") == 0
    assert not (swt / "feature.py").exists()


async def _task_by_code(s, code: str):
    from repository.models import Task

    return (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
