"""Политика веток 24.12.2026 на уровне демона: задача истории ответвляется от
ветки истории и вливается в неё; одиночная задача и история в «Готово» ждут
PR человека — основной checkout и main автомат не трогает."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import sqlalchemy as sa
from repository.models import Chronicle, Task, TaskBranch, User
from sqlalchemy.ext.asyncio import async_sessionmaker

from daemon.scheduler.scheduler import Daemon

STORY_TITLE = "Глобальный поиск по системе"
STORY_BRANCH = "story/AH-1-globalnyy-poisk-sisteme"

_TRUNCATE = (
    "TRUNCATE task, task_run, chronicle, notification, task_branch, checklist, "
    "checklist_item, task_artifact, task_stamp RESTART IDENTITY CASCADE"
)


def _git(cwd: Path, *args) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit_all(wt: Path, msg: str) -> None:
    _git(wt, "add", ".")
    _git(wt, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", msg)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(root)], check=True, capture_output=True)
    _git(root, "config", "user.name", "t")
    _git(root, "config", "user.email", "t@t")
    (root / "README.md").write_text("demo\n", encoding="utf-8")
    _commit_all(root, "init")
    return root


@pytest.fixture
async def maker(_test_db, repo):
    await _test_db.dispose()
    mk = async_sessionmaker(_test_db, expire_on_commit=False)
    async with mk() as s:
        prev = (
            await s.execute(sa.text("SELECT path FROM project WHERE mnemonic = 'AH'"))
        ).scalar_one()
        await s.execute(sa.text(_TRUNCATE))
        await s.execute(
            sa.text("UPDATE project SET next_number = 1, path = :p WHERE mnemonic = 'AH'"),
            {"p": str(repo)},
        )
        await s.commit()
    yield mk
    async with mk() as s:
        await s.execute(sa.text(_TRUNCATE))
        await s.execute(sa.text("UPDATE project SET path = :p WHERE mnemonic = 'AH'"), {"p": prev})
        await s.commit()


async def _task(s, code: str, type_key: str, status: str, title: str = "Т") -> Task:
    await s.execute(
        sa.text(
            "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
            "status_key, flow_version_id, priority, author_id) "
            "SELECT gen_random_uuid(), p.id, :code, tt.id, :title, '', :st, fv.id, "
            "'medium', u.id FROM project p, task_type tt, flow_version fv, \"user\" u "
            "WHERE p.mnemonic = 'AH' AND tt.key = :tk AND fv.task_type_id = tt.id "
            "AND fv.is_current AND fv.is_published AND u.name = 'Алексей'"
        ),
        {"code": code, "title": title, "st": status, "tk": type_key},
    )
    await s.commit()
    return await _by_code(s, code)


async def _by_code(s, code: str) -> Task:
    return (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()


async def _story_with_child(maker) -> None:
    async with maker() as s:
        story = await _task(s, "AH-1", "story", "in_progress", STORY_TITLE)
        child = await _task(s, "AH-2", "common_task", "in_progress")
        child.story_id = story.id
        await s.commit()


async def test_story_child_forks_from_story_branch_and_merges_into_it(maker, repo):
    await _story_with_child(maker)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        wt = await daemon._ensure_worktree(s, await _by_code(s, "AH-2"))
        await s.commit()
    swt = repo / ".harness" / "worktrees" / "AH-1"
    assert wt == repo / ".harness" / "worktrees" / "AH-2"
    assert _git(swt, "rev-parse", "--abbrev-ref", "HEAD") == STORY_BRANCH
    _git(repo, "merge-base", "--is-ancestor", STORY_BRANCH, "task/AH-2")

    (wt / "feature.txt").write_text("фича\n", encoding="utf-8")
    _commit_all(wt, "work")
    (repo / "README.md").write_text("human edits\n", encoding="utf-8")  # не мешает
    async with maker() as s:
        await daemon._merge_before_done(s, await _by_code(s, "AH-2"))

    assert (swt / "feature.txt").exists()  # влито в ветку истории
    assert not (repo / "feature.txt").exists()  # основной checkout не тронут
    assert _git(repo, "rev-list", "--count", "main") == "1"  # main не двигался
    assert not wt.exists()  # чистая копия задачи убрана, ветка осталась
    _git(repo, "rev-parse", "--verify", "task/AH-2")
    async with maker() as s:
        rows = {
            code: (name, merge)
            for code, name, merge in (
                await s.execute(
                    sa.select(Task.code, TaskBranch.branch_name, TaskBranch.merge_commit).join(
                        TaskBranch, TaskBranch.task_id == Task.id
                    )
                )
            ).all()
        }
    assert rows["AH-1"][0] == STORY_BRANCH
    assert rows["AH-2"][0] == "task/AH-2" and rows["AH-2"][1]


async def test_story_psi_worktree_only_when_story_branch_exists(maker, repo):
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        lonely = await _task(s, "AH-3", "story", "qa_ready", "История без кода")
        assert await daemon._ensure_worktree(s, lonely) is None
    await _story_with_child(maker)
    async with maker() as s:
        await daemon._ensure_worktree(s, await _by_code(s, "AH-2"))
        story = await _by_code(s, "AH-1")
        story.status_key = "qa_ready"
        await s.commit()
    async with maker() as s:
        swt = await daemon._ensure_worktree(s, await _by_code(s, "AH-1"))
    assert swt == repo / ".harness" / "worktrees" / "AH-1"


async def test_standalone_task_done_is_pr_ready_not_merged(maker, repo):
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        wt = await daemon._ensure_worktree(s, await _task(s, "AH-5", "common_task", "in_progress"))
        await s.commit()
    (wt / "feature.txt").write_text("x\n", encoding="utf-8")
    _commit_all(wt, "work")
    async with maker() as s:
        await daemon._merge_before_done(s, await _by_code(s, "AH-5"))

    assert not (repo / "feature.txt").exists()
    assert _git(repo, "rev-list", "--count", "main") == "1"
    head = _git(repo, "rev-parse", "task/AH-5")
    async with maker() as s:
        task = await _by_code(s, "AH-5")
        tb = (
            await s.execute(sa.select(TaskBranch).where(TaskBranch.task_id == task.id))
        ).scalar_one()
        notes = (
            (await s.execute(sa.select(Chronicle.message).where(Chronicle.task_id == task.id)))
            .scalars()
            .all()
        )
    assert tb.head_commit == head and tb.merge_commit is None
    assert any("готова к PR" in n and "git push -u origin task/AH-5" in n for n in notes)


async def test_card_offers_pr_for_ready_branch(maker, repo):
    from usecase.task.card_view import build_task_card

    await _story_with_child(maker)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        await daemon._ensure_worktree(s, await _by_code(s, "AH-2"))
        await s.commit()
    _git(repo, "remote", "add", "origin", "git@github.com:owner/repo.git")
    async with maker() as s:
        actor = (await s.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()
        child = await build_task_card(s, "AH-2", actor)
        assert child.branch == "task/AH-2" and child.branch_parent == STORY_BRANCH
        assert child.pr_url is None  # задача истории вливается в историю, не PR
        story = await _by_code(s, "AH-1")
        story.status_key = "done"
        await s.commit()
        card = await build_task_card(s, "AH-1", actor)
    assert card.pr_url == (f"https://github.com/owner/repo/compare/main...{STORY_BRANCH}?expand=1")
