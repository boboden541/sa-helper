"""Ночь AH-384 (26.12.2026): 5 детей VERIFIED 12 часов не вливались — merge
--abort падал «not uptodate», копия истории оставалась полуслитой, очередь
повторяла вливание каждый тик и плодила уведомления. Плюс расход: гейт
чеклиста после сдачи, чтение через shell, полный набор e2e."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from infrastructure.git.worktree import (
    MergeConflict,
    _merge_locked,
    _sync_locked,
    abort_merge_hard,
)

from daemon.runner.tool_truncator import bash_waste_reason
from daemon.scheduler.stall_watch import stall_text


async def _run(cwd: Path, *args: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        "git", *args, cwd=str(cwd), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out, err = await proc.communicate()
    assert proc.returncode == 0, (args, err.decode())
    return out.decode()


async def _repo_with_conflict(tmp_path: Path) -> tuple[Path, Path]:
    """root (main + task/X с конфликтом) и рабочая копия ветки истории."""
    root = tmp_path / "repo"
    root.mkdir()
    await _run(root, "init", "-q", "-b", "main")
    await _run(root, "config", "user.email", "t@t")
    await _run(root, "config", "user.name", "t")
    (root / "a.txt").write_text("base\n", encoding="utf-8")
    await _run(root, "add", "a.txt")
    await _run(root, "commit", "-qm", "base")
    await _run(root, "branch", "story/S-1")
    await _run(root, "checkout", "-qb", "task/X")
    (root / "a.txt").write_text("task\n", encoding="utf-8")
    await _run(root, "commit", "-qam", "task")
    await _run(root, "checkout", "-q", "main")
    wt = tmp_path / "wt"
    await _run(root, "worktree", "add", "-q", str(wt), "story/S-1")
    (wt / "a.txt").write_text("story\n", encoding="utf-8")
    await _run(wt, "commit", "-qam", "story")
    return root, wt


async def test_conflict_raises_merge_conflict_and_leaves_copy_clean(tmp_path):
    root, wt = await _repo_with_conflict(tmp_path)
    with pytest.raises(MergeConflict) as exc:
        await _merge_locked(root, "task/X", "story/S-1", wt, None)
    assert exc.value.files == ["a.txt"]
    assert (await _run(wt, "status", "--porcelain", "--untracked-files=no")).strip() == ""


async def test_leftover_half_merge_is_healed_before_next_merge(tmp_path):
    root, wt = await _repo_with_conflict(tmp_path)
    proc = await asyncio.create_subprocess_exec(
        "git",
        "merge",
        "--no-ff",
        "task/X",
        cwd=str(wt),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.wait()
    assert (wt / ".git").exists()
    gitdir = Path((await _run(wt, "rev-parse", "--git-dir")).strip())
    if not gitdir.is_absolute():
        gitdir = wt / gitdir
    assert (gitdir / "MERGE_HEAD").exists(), "полуслияние воспроизведено"
    assert await abort_merge_hard(wt)
    assert not (gitdir / "MERGE_HEAD").exists()
    assert (await _run(wt, "status", "--porcelain", "--untracked-files=no")).strip() == ""


def test_bash_waste_shell_read_and_full_e2e(tmp_path):
    big = tmp_path / "App.tsx"
    big.write_text("".join(f"export const a{i} = {i}\n" for i in range(900)), encoding="utf-8")
    assert "900 строк" in bash_waste_reason("cat App.tsx", tmp_path, 400)
    assert "900 строк" in bash_waste_reason("sed -n '1,600p' App.tsx", tmp_path, 400)
    assert bash_waste_reason("sed -n '100,160p' App.tsx", tmp_path, 400) == ""
    assert bash_waste_reason("grep -n Board App.tsx", tmp_path, 400) == ""
    assert bash_waste_reason("head -50 App.tsx", tmp_path, 400) == ""
    assert "полный набор e2e" in bash_waste_reason("npx playwright test --reporter=line", None, 400)
    assert bash_waste_reason("npx playwright test e2e/board.spec.ts", None, 400) == ""
    assert bash_waste_reason("npx playwright test -g 'dnd'", None, 400) == ""


def test_shared_tool_links_protected_from_mv_rm(tmp_path):
    """AH-385: `mv .claude/skills/<методология>` в копии задачи вынес 4
    методологии из ОБЩЕЙ папки инструментов посреди работы конвейера."""
    from daemon.runner.tool_truncator import shared_link_write_reason

    shared = tmp_path / "shared"
    shared.mkdir()
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text("gitdir: x\n", encoding="utf-8")
    (wt / ".claude").symlink_to(shared, target_is_directory=True)
    (wt / "node_modules").symlink_to(shared, target_is_directory=True)
    sub = wt / "ai-harness"
    sub.mkdir()
    for cmd in (
        'for f in a b; do mv ".claude/skills/$f" /tmp/x; done',
        "rm -rf .claude/skills/qa-methodology",
        "rm -rf node_modules",
        "cp -r /tmp/x ./.claude/skills/",
    ):
        assert ".claude" in shared_link_write_reason(cmd, wt) or "node_modules" in (
            shared_link_write_reason(cmd, wt)
        ), cmd
    # из подкаталога копии ../.claude — та же общая ссылка
    assert ".claude" in shared_link_write_reason("rm -rf ../.claude/skills/x", sub)
    assert shared_link_write_reason("cat .claude/skills/x/SKILL.md", wt) == ""
    assert shared_link_write_reason("git merge story/S-1", wt) == ""
    assert shared_link_write_reason("rm -rf frontend/node_modules/.vite", wt) == ""
    real = tmp_path / "real"
    (real / ".claude").mkdir(parents=True)
    assert shared_link_write_reason("rm -rf .claude/skills/x", real) == ""


def test_stall_text_names_each_child():
    text = stall_text(
        "AH-384", 95, [("AH-385", "in_testing", True), ("AH-387", "in_progress", False)]
    )
    assert "95 мин" in text and "AH-385 — in_testing (ждёт слияния)" in text
    assert "AH-387 — in_progress" in text


async def test_submit_report_checks_checklist_gate_in_session(_test_db):
    """Ночь AH-384: 9 прогонов / 30.5M отклонены гейтом «не закрыт пункт» уже
    ПОСЛЕ сдачи. Теперь submit_report отвечает в той же сессии; пункт,
    закрываемый тем же отчётом (checklist_updates), не мешает."""
    import sqlalchemy as sa
    from repository.models import Task, User
    from usecase.journal.checklists import put_checklist

    from daemon.scheduler.live_tools import validate_report_factory
    from tests.daemon.test_heartbeat_retry import _maker, _ready_task

    agent_id, code = await _ready_task(_test_db, status="in_progress")
    maker = _maker(_test_db)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        human = (await s.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()
        await put_checklist(s, human, task, "developer", "x готово\n- осталось")
        await s.commit()
        task_id = task.id
    validate = validate_report_factory(maker, task_id, agent_id, "in_progress")
    base = {
        "status": "success",
        "summary_md": "итог",
        "comments": ["итог этапа"],
        "proposed_transition": {"to": "in_review", "reason": "готово"},
    }
    denied = await validate(dict(base))
    assert denied["ok"] is False and "№1: осталось" in denied["error"]
    closing = {
        **base,
        "checklist_updates": [
            {"checklist_kind": "developer", "item_position": 1, "new_status": "done"}
        ],
    }
    assert (await validate(closing))["ok"] is True


async def test_sync_through_tools_link_reaches_real_conflict(tmp_path):
    """AH-388: ветка истории меняет .claude/*, копия задачи — со ссылкой .claude
    на живую папку инструментов. git отказывал «would be overwritten», догон
    уходил в «грязь», агент не видел конфликта кода. Теперь: настоящий список
    конфликта, ссылка на месте, живая папка не тронута."""
    root, story_wt = await _repo_with_conflict(tmp_path)
    (story_wt / ".claude").mkdir()
    (story_wt / ".claude" / "S.md").write_text("story tools\n", encoding="utf-8")
    await _run(story_wt, "add", ".claude")
    await _run(story_wt, "commit", "-qm", "story tools")
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "S.md").write_text("LIVE\n", encoding="utf-8")
    task_wt = tmp_path / "task_wt"
    await _run(root, "worktree", "add", "-q", str(task_wt), "task/X")
    (task_wt / ".claude").symlink_to(tools, target_is_directory=True)
    res = await _sync_locked(root, task_wt, "task/X", "story/S-1")
    assert res["reason"] == "conflict" and res["files"] == ["a.txt"]
    assert (task_wt / ".claude").is_symlink()
    assert (tools / "S.md").read_text(encoding="utf-8") == "LIVE\n"
    (task_wt / "a.txt").write_text("story\n", encoding="utf-8")
    await _run(task_wt, "commit", "-qam", "take story side")
    res = await _sync_locked(root, task_wt, "task/X", "story/S-1")
    assert res["synced"] is True
    assert (task_wt / ".claude").is_symlink()
    assert (tools / "S.md").read_text(encoding="utf-8") == "LIVE\n"


async def test_tool_links_not_committed_by_add_all(tmp_path):
    """AH-385: `git add -A` агента закоммитил ссылку node_modules в ветку —
    шаблон «x/» не ловит симлинк, а info/exclude копии задачи git не читает.
    Теперь ссылки скрыты, настоящая .claude главной копии по-прежнему видна."""
    from infrastructure.git.worktree import exclude_link_patterns

    root, _ = await _repo_with_conflict(tmp_path)
    task_wt = tmp_path / "task_wt"
    await _run(root, "worktree", "add", "-q", str(task_wt), "task/X")
    tools = tmp_path / "tools"
    tools.mkdir()
    (task_wt / ".claude").symlink_to(tools, target_is_directory=True)
    (task_wt / "node_modules").symlink_to(tools, target_is_directory=True)
    exclude_link_patterns(task_wt, ["node_modules", ".claude"])
    exclude_link_patterns(task_wt, ["node_modules", ".claude"])
    await _run(task_wt, "add", "-A")
    assert (await _run(task_wt, "status", "--porcelain")).strip() == ""
    (root / ".claude").mkdir()
    (root / ".claude" / "new.md").write_text("x\n", encoding="utf-8")
    assert "?? .claude/" in await _run(root, "status", "--porcelain")
    exclude = (root / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert exclude.count("/node_modules\n") == 1


async def test_committed_tool_link_dropped_before_merge(tmp_path):
    """Ссылка node_modules, закоммиченная агентом в ветку задачи, не уходит
    в ветку истории: демон убирает её коммитом, копия задачи остаётся чистой,
    сама ссылка на диске цела."""
    root, story_wt = await _repo_with_conflict(tmp_path)
    task_wt = tmp_path / "task_wt"
    await _run(root, "worktree", "add", "-q", str(task_wt), "task/X")
    (task_wt / "a.txt").write_text("story\n", encoding="utf-8")
    (task_wt / "node_modules").symlink_to(tmp_path, target_is_directory=True)
    await _run(task_wt, "add", "-A")
    await _run(task_wt, "commit", "-qm", "work + link")
    assert (await _run(root, "ls-tree", "task/X", "node_modules")).startswith("120000")
    await _merge_locked(root, "task/X", "story/S-1", story_wt, None)
    assert (await _run(root, "ls-tree", "story/S-1", "node_modules")).strip() == ""
    assert (await _run(root, "ls-tree", "task/X", "node_modules")).strip() == ""
    assert (task_wt / "node_modules").is_symlink()
    status = await _run(task_wt, "status", "--porcelain", "--untracked-files=no")
    assert status.strip() == ""


async def test_sync_conflict_leaves_task_copy_clean(tmp_path):
    """Догон ветки истории в ветку задачи с конфликтом: копия задачи не
    остаётся полуслитой, файлы конфликта — точные (не весь дифф веток)."""
    root, wt = await _repo_with_conflict(tmp_path)
    task_wt = tmp_path / "task_wt"
    await _run(root, "worktree", "add", "-q", str(task_wt), "task/X")
    res = await _sync_locked(root, task_wt, "task/X", "story/S-1")
    assert res["reason"] == "conflict" and res["files"] == ["a.txt"]
    gitdir = Path((await _run(task_wt, "rev-parse", "--git-dir")).strip())
    if not gitdir.is_absolute():
        gitdir = task_wt / gitdir
    assert not (gitdir / "MERGE_HEAD").exists()
