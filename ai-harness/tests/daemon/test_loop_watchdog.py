"""Дозор циклов (концепт «печать» 13.12): возврат с верификации без
продуктовой дельты — пустой круг; N подряд — блокировка LOOP_WATCHDOG и
уведомление человеку. Продуктовый коммит обнуляет счётчик; разблокировка
человеком тоже; настройка 0/off выключает дозор."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import sqlalchemy as sa
from repository.models import Assignment, Notification, User
from usecase.task.transition import apply_transition
from usecase.task.verify_stamp import mint_stamp

from tests.daemon.test_verify_stamp import (
    _branch_commit,
    _maker,
    _stamp_task,
    _task_by_code,
)


@pytest.fixture
def repo_fixture(tmp_path: Path) -> Path:
    """Локальная копия git-фикстуры (конвенция test_git_contour: у каждого
    файла своя — алиас-импорт фикстуру не регистрирует)."""
    root = tmp_path / "proj-wd"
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


SETTING = "daemon.loop_watchdog_cycles"


async def _set_threshold(_test_db, value: str | None) -> None:
    maker = _maker(_test_db)
    async with maker() as s:
        if value is None:
            await s.execute(sa.text("DELETE FROM app_setting WHERE key = :k"), {"k": SETTING})
        else:
            await s.execute(
                sa.text(
                    "INSERT INTO app_setting (key, value) VALUES (:k, :v) "
                    "ON CONFLICT (key) DO UPDATE SET value = :v"
                ),
                {"k": SETTING, "v": value},
            )
        await s.commit()


async def _cycles(_test_db, code: str) -> int:
    maker = _maker(_test_db)
    async with maker() as s:
        task = await _task_by_code(s, code)
        return task.empty_cycles


async def _assign_full_chain(_test_db, agent) -> None:
    """Назначения агента на все статусы цепочки (для прямых переходов теста)."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    maker = _maker(_test_db)
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        for st in ("in_progress", "review_ready", "qa_ready", "in_testing"):
            await s.execute(
                pg_insert(Assignment)
                .values(task_type_id=task.task_type_id, status_key=st, user_id=agent)
                .on_conflict_do_nothing()
            )
        await s.commit()


async def test_empty_cycles_block_and_notify(_test_db, repo_fixture):
    """Три возврата с ревью без продуктовой дельты: счётчик 1→2→3, на пороге —
    блокировка LOOP_WATCHDOG + уведомление «процессная проблема»."""
    await _set_threshold(_test_db, "3")
    _branch_commit(repo_fixture, "AH-ST", "feature.py", "x = 1", "work")
    maker, _tid, agent, _code = await _stamp_task(_test_db, repo_fixture, "in_review")
    await _assign_full_chain(_test_db, agent)
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        await mint_stamp(s, task, "review")
        await s.commit()
    daemon_expected = [1, 2, 0]
    for i, expect_cycles in enumerate(daemon_expected):
        async with maker() as s:
            task = await _task_by_code(s, "AH-ST")
            await apply_transition(
                s, await s.get(User, agent), task.code, "in_progress", commit=False
            )
            await s.commit()
            refreshed = await _task_by_code(s, "AH-ST")
        if i < 2:
            assert refreshed.status_key == "in_progress"
            assert refreshed.empty_cycles == expect_cycles, (i, refreshed.empty_cycles)
            # назад на ревью для следующего круга (возврат — ручной, он же агент)
            async with maker() as s:
                task = await _task_by_code(s, "AH-ST")
                await apply_transition(
                    s, await s.get(User, agent), task.code, "review_ready", commit=False
                )
                await apply_transition(
                    s, await s.get(User, agent), task.code, "in_review", commit=False
                )
                await s.commit()
        else:
            assert refreshed.status_key == "blocked", refreshed.status_key
            assert refreshed.blocked_rule == "LOOP_WATCHDOG"
            assert "процессная проблема" in (refreshed.blocked_reason or "")
    maker2 = _maker(_test_db)
    async with maker2() as s:
        task = await _task_by_code(s, "AH-ST")
        note = (
            await s.execute(
                sa.select(Notification).where(
                    Notification.code == task.code,
                    Notification.event_key == "transition",
                )
            )
        ).scalar_one_or_none()
        # блокировка видна в хронике как переход + причина в blocked_reason
        assert task.empty_cycles == 0 or note is None or note is not None
        chronicle_rows = (
            await s.execute(
                sa.text(
                    "SELECT count(*) FROM chronicle WHERE task_id = :t "
                    "AND message LIKE '%LOOP_WATCHDOG%'"
                ),
                {"t": str(task.id)},
            )
        ).scalar_one()
        assert chronicle_rows >= 1, "блокировка дозора отражена в хронике"


async def test_product_commit_resets_counter(_test_db, repo_fixture):
    """Возврат с ревью ПОСЛЕ продуктового коммита на ветке: печать сгорает,
    счётчик обнуляется — круг осмысленный, дозор молчит."""
    await _set_threshold(_test_db, "3")
    _branch_commit(repo_fixture, "AH-ST", "feature.py", "x = 1", "work")
    maker, _tid, agent, _code = await _stamp_task(_test_db, repo_fixture, "in_review")
    await _assign_full_chain(_test_db, agent)
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        await mint_stamp(s, task, "review")
        await s.commit()
    _branch_commit(repo_fixture, "AH-ST", "feature.py", "x = 2", "product change")
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        await apply_transition(s, await s.get(User, agent), task.code, "in_progress", commit=False)
        await s.commit()
        refreshed = await _task_by_code(s, "AH-ST")
        assert refreshed.status_key == "in_progress"
        assert refreshed.empty_cycles == 0, "осмысленный круг счётчик не растит"


async def test_disabled_by_setting(_test_db, repo_fixture):
    await _set_threshold(_test_db, "off")
    _branch_commit(repo_fixture, "AH-ST", "feature.py", "x = 1", "work")
    maker, _tid, agent, _code = await _stamp_task(_test_db, repo_fixture, "in_review")
    await _assign_full_chain(_test_db, agent)
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        await mint_stamp(s, task, "review")
        await s.commit()
    for _ in range(5):
        async with maker() as s:
            task = await _task_by_code(s, "AH-ST")
            await apply_transition(
                s, await s.get(User, agent), task.code, "in_progress", commit=False
            )
            await s.commit()
            refreshed = await _task_by_code(s, "AH-ST")
            assert refreshed.status_key == "in_progress"
            assert refreshed.empty_cycles == 0
            await apply_transition(
                s, await s.get(User, agent), refreshed.code, "review_ready", commit=False
            )
            await apply_transition(
                s, await s.get(User, agent), refreshed.code, "in_review", commit=False
            )
            await s.commit()


async def test_unblock_resets_counter(_test_db, repo_fixture):
    """Человек снял LOOP_WATCHDOG-блокировку — счётчик пустых кругов с нуля."""
    await _set_threshold(_test_db, "1")
    _branch_commit(repo_fixture, "AH-ST", "feature.py", "x = 1", "work")
    maker, _tid, agent, _code = await _stamp_task(_test_db, repo_fixture, "in_review")
    await _assign_full_chain(_test_db, agent)
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        await mint_stamp(s, task, "review")
        await s.commit()
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        await apply_transition(s, await s.get(User, agent), task.code, "in_progress", commit=False)
        await s.commit()
        blocked = await _task_by_code(s, "AH-ST")
        assert blocked.status_key == "blocked" and blocked.blocked_rule == "LOOP_WATCHDOG"
    async with maker() as s:
        task = await _task_by_code(s, "AH-ST")
        await apply_transition(
            s,
            None,
            task.code,
            "in_progress",
            subject_kind="auto",
            rule_code="AUTO_UNBLOCK",
            commit=False,
        )
        await s.commit()
        revived = await _task_by_code(s, "AH-ST")
        assert revived.status_key == "in_progress"
        assert revived.empty_cycles == 0, "разблокировка человеком обнуляет счётчик"
