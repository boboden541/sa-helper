"""AC-4.3.2.1–3: ветки задач, worktree, слияние в ветку истории перед done
(политика веток 24.12.2026: основной checkout и базовую ветку автомат не трогает)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from infrastructure.git.branches import base_ref, slugify, story_branch_name
from infrastructure.git.worktree import (
    GitError,
    ensure_task_worktree,
    merge_into_branch,
    sync_task_branch,
    worktree_path_for,
)

STORY = "story/AH-S"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    subprocess.run(["git", "init", "-b", "main", str(root)], check=True, capture_output=True)
    # identity локально в репо: merge через production-код создаёт коммит,
    # per-command -c на него не действует (CI-раннер без global identity)
    subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@t"], cwd=root, check=True, capture_output=True
    )
    (root / "README.md").write_text("demo\n", encoding="utf-8")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "init")
    return root


def _git(cwd: Path, *args) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit_all(wt: Path, msg: str) -> None:
    subprocess.run(["git", "add", "."], cwd=wt, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", msg],
        cwd=wt,
        check=True,
        capture_output=True,
    )


def _main_moves(repo: Path) -> None:
    (repo / "other.txt").write_text("main side\n", encoding="utf-8")
    _commit_all(repo, "main moves")


async def _story_and_child(repo: Path, child: str) -> tuple[Path, Path]:
    swt = await ensure_task_worktree(str(repo), "AH-S", "main", branch=STORY)
    wt = await ensure_task_worktree(str(repo), child, STORY)
    return swt, wt


def test_story_branch_name_is_short_slug():
    assert (
        story_branch_name("AH-381", "Глобальный поиск: одна строка по всей системе")
        == "story/AH-381-globalnyy-poisk-odna-stroka"
    )
    assert story_branch_name("AH-1", "Fix login bug") == "story/AH-1-fix-login-bug"
    assert story_branch_name("AH-2", "") == "story/AH-2"
    assert len(slugify("очень " * 40)) <= 32


async def test_branch_created_once_and_reused(repo):
    """AC-4.3.2.1: первый вход создаёт ветку, повторный не дублирует."""
    wt = await ensure_task_worktree(str(repo), "AH-7", "main")
    assert (wt / ".git").exists()
    assert worktree_path_for(str(repo), "AH-7") == wt
    (wt / "feature.txt").write_text("x\n", encoding="utf-8")
    wt2 = await ensure_task_worktree(str(repo), "AH-7", "main")
    assert wt2 == wt


async def test_child_branch_forks_from_story_branch(repo):
    swt, _wt = await _story_and_child(repo, "AH-8")
    (swt / "story.txt").write_text("история\n", encoding="utf-8")
    _commit_all(swt, "story work")
    _wt2 = await ensure_task_worktree(str(repo), "AH-9", STORY)
    _git(repo, "merge-base", "--is-ancestor", STORY, "task/AH-9")
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"


async def test_ensure_accepts_remote_ref(repo):
    """База — любая ссылка (origin/main после fetch), не только локальная ветка."""
    _main_moves(repo)
    ahead = _git(repo, "rev-parse", "HEAD")
    _git(repo, "reset", "-q", "--hard", "HEAD~1")
    _git(repo, "update-ref", "refs/remotes/origin/main", ahead)
    wt = await ensure_task_worktree(str(repo), "AH-12", "origin/main")
    assert (wt / "other.txt").exists()


async def test_base_ref_picks_fresher_of_local_and_origin(repo):
    root = Path(repo)
    assert await base_ref(root, "main") == "main"  # origin нет
    assert await base_ref(root, "develop") == "main"  # базовой нет в репо — текущая ветка
    init = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", init)
    assert await base_ref(root, "main") == "main"  # равны
    _main_moves(repo)
    assert await base_ref(root, "main") == "main"  # локальная впереди (не запушено)
    _git(repo, "checkout", "-q", "-b", "pr-merged", init)
    (repo / "pr.txt").write_text("merged via UI\n", encoding="utf-8")
    _commit_all(repo, "PR merged")
    _git(repo, "update-ref", "refs/remotes/origin/main", _git(repo, "rev-parse", "HEAD"))
    _git(repo, "checkout", "-q", "main")
    assert await base_ref(root, "main") == "origin/main"  # PR влит в UI — origin свежее


async def test_merge_into_story_branch_keeps_main(repo):
    swt, wt = await _story_and_child(repo, "AH-8")
    (wt / "feature.txt").write_text("изменение\n", encoding="utf-8")
    _commit_all(wt, "work")
    first = await merge_into_branch(str(repo), "AH-8", STORY, "AH-S")
    assert first["merge_commit"], "первое слияние возвращает merge_commit"
    assert (swt / "feature.txt").exists()  # слияние попало в ветку истории
    assert not (repo / "feature.txt").exists()  # основной checkout не тронут
    assert _git(repo, "rev-list", "--count", "main") == "1"  # main не двигался
    # повторное слияние смёрженной ветки: merge_commit=None = «нового слияния
    # не было» — демон сохранит прежние метаданные (анализ 06.11)
    second = await merge_into_branch(str(repo), "AH-8", STORY, "AH-S")
    assert second["merge_commit"] is None
    assert second["head_commit"] == first["head_commit"]


async def test_merge_conflict_raises_and_aborts(repo):
    """AC-4.3.2.2: конфликт → GitError (очередь отложенных слияний), копия истории чиста."""
    swt, wt = await _story_and_child(repo, "AH-9")
    (wt / "README.md").write_text("task version\n", encoding="utf-8")
    _commit_all(wt, "task edit")
    (swt / "README.md").write_text("story version\n", encoding="utf-8")
    _commit_all(swt, "story edit")
    with pytest.raises(GitError):
        await merge_into_branch(str(repo), "AH-9", STORY, "AH-S")
    assert _git(swt, "status", "--porcelain") == ""


def test_task_repo_root_formula():
    """Единая формула корня целевого репозитория (анализ 30.10.2026)."""
    from infrastructure.paths import task_repo_root

    assert task_repo_root("/ws/proj", None) == "/ws/proj"
    assert task_repo_root("/ws/proj", "tc-admin") == "/ws/proj/tc-admin"
    assert task_repo_root("/ws/proj/", "a/b") == "/ws/proj/a/b"
    assert task_repo_root("", "x") == "/x"


async def test_merge_refuses_dirty_story_copy_not_human_checkout(repo):
    """Грязь в основном checkout человека слиянию больше не мешает; грязь в
    копии истории — честный отказ с перечнем файлов."""
    swt, wt = await _story_and_child(repo, "AH-10")
    (wt / "feature.txt").write_text("x\n", encoding="utf-8")
    _commit_all(wt, "work")
    (swt / "README.md").write_text("psi edits\n", encoding="utf-8")
    with pytest.raises(GitError, match="не чиста"):
        await merge_into_branch(str(repo), "AH-10", STORY, "AH-S")
    _git(swt, "checkout", "--", ".")
    (repo / "README.md").write_text("human edits\n", encoding="utf-8")
    await merge_into_branch(str(repo), "AH-10", STORY, "AH-S")
    assert (swt / "feature.txt").exists()


async def test_merge_ignores_untracked_files(repo):
    swt, wt = await _story_and_child(repo, "AH-11")
    (swt / "notes.txt").write_text("untracked\n", encoding="utf-8")
    (wt / "feature.txt").write_text("x\n", encoding="utf-8")
    _commit_all(wt, "work")
    await merge_into_branch(str(repo), "AH-11", STORY, "AH-S")
    assert (swt / "feature.txt").exists()


async def test_merge_without_story_worktree_raises(repo):
    await ensure_task_worktree(str(repo), "AH-13", "main")
    with pytest.raises(GitError, match="Нет рабочей копии"):
        await merge_into_branch(str(repo), "AH-13", STORY, "AH-S")


async def test_merge_non_repo_clear_error(tmp_path):
    """Каталог без .git — честная диагностика, а не «копия не чиста»."""
    empty = tmp_path / "not-a-repo"
    empty.mkdir()
    with pytest.raises(GitError) as ei:
        await merge_into_branch(str(empty), "AH-99", STORY, "AH-S")
    assert "не является git-репозиторием" in str(ei.value)
    assert "не чиста" not in str(ei.value)


async def test_merge_without_branch_is_skipped(repo):
    """Ветки задачи нет (работа в основной ветке): слияние честно пропускается."""
    result = await merge_into_branch(str(repo), "AH-77", STORY, "AH-S")
    assert result.get("skipped") == "no_branch"


async def test_sync_merges_despite_nonintersecting_dirty(repo):
    """Догон не блокируется грязью, не пересекающейся с дельтой родителя (AH-301)."""
    wt = await ensure_task_worktree(str(repo), "AH-23", "main")
    (wt / "feature.txt").write_text("task side\n", encoding="utf-8")
    _commit_all(wt, "work")
    (wt / "feature.txt").unlink()
    (wt / "node_modules").mkdir()
    (wt / "node_modules" / "lib.js").write_text("x\n", encoding="utf-8")
    _main_moves(repo)
    sync = await sync_task_branch(str(repo), "AH-23", "main")
    assert sync.get("synced") is True and sync.get("commit")
    assert (wt / "other.txt").read_text(encoding="utf-8") == "main side\n"
    assert not (wt / "feature.txt").exists()


async def test_sync_dirty_intersection_reports_dirty(repo):
    """Грязь, ПЕРЕСЕКАЮЩАЯСЯ с дельтой родителя: dirty без попытки abort."""
    wt = await ensure_task_worktree(str(repo), "AH-24", "main")
    (wt / "shared.txt").write_text("task committed\n", encoding="utf-8")
    _commit_all(wt, "work")
    (wt / "shared.txt").write_text("task UNCOMMITTED edit\n", encoding="utf-8")
    (repo / "shared.txt").write_text("main side\n", encoding="utf-8")
    _main_moves(repo)
    sync = await sync_task_branch(str(repo), "AH-24", "main")
    assert sync.get("reason") == "dirty"
    assert sync.get("synced") is False
    merge_head = wt / ".git" / "MERGE_HEAD"
    if not merge_head.exists():  # worktree: .git — файл-ссылка
        gitdir = (wt / ".git").read_text(encoding="utf-8").split("gitdir:", 1)[1].strip()
        merge_head = Path(gitdir) / "MERGE_HEAD"
    assert not merge_head.exists()
    assert (wt / "shared.txt").read_text(encoding="utf-8") == "task UNCOMMITTED edit\n"


async def test_sync_task_branch_merges_base(repo):
    wt = await ensure_task_worktree(str(repo), "AH-21", "main")
    (wt / "feature.txt").write_text("task side\n", encoding="utf-8")
    _commit_all(wt, "work")
    _main_moves(repo)
    sync = await sync_task_branch(str(repo), "AH-21", "main")
    assert sync.get("synced") is True and sync.get("commit")
    assert (wt / "other.txt").read_text(encoding="utf-8") == "main side\n"
    assert (wt / "feature.txt").read_text(encoding="utf-8") == "task side\n"
    sync2 = await sync_task_branch(str(repo), "AH-21", "main")
    assert sync2.get("reason") == "up_to_date"


async def test_sync_chain_main_story_task(repo):
    """Цепочка догона: main → ветка истории (её копия) → ветка задачи."""
    swt, wt = await _story_and_child(repo, "AH-25")
    _main_moves(repo)
    story_sync = await sync_task_branch(str(repo), "AH-S", "main", branch=STORY)
    assert story_sync.get("synced") is True
    assert (swt / "other.txt").exists()
    task_sync = await sync_task_branch(str(repo), "AH-25", STORY)
    assert task_sync.get("synced") is True
    assert (wt / "other.txt").exists()


async def test_sync_task_branch_reports_conflict(repo):
    """Конфликт синхронизации: слияние отменяется, перечень файлов — агенту."""
    wt = await ensure_task_worktree(str(repo), "AH-22", "main")
    (wt / "shared.txt").write_text("task side\n", encoding="utf-8")
    _commit_all(wt, "work")
    (repo / "shared.txt").write_text("main side\n", encoding="utf-8")
    _commit_all(repo, "main moves")
    sync = await sync_task_branch(str(repo), "AH-22", "main")
    assert sync.get("reason") == "conflict"
    assert "shared.txt" in (sync.get("files") or [])
    assert _git(wt, "status", "--porcelain") == ""
