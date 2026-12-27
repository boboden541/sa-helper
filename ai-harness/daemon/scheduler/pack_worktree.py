"""Временные рабочие копии пакета приёмки истории (СТ FNR-22 4.2.5 п. 1, 4):
предварительное слияние ветки ребёнка с вершиной ветки истории и снимок
вершины ветки истории. Копии отсоединены от веток (--detach): ни ветка
истории, ни её рабочая копия, где идут настоящие вливания, не трогаются."""

from __future__ import annotations

import shutil
from pathlib import Path

from infrastructure.git.worktree import GitError, _git, _link_node_modules

_IDENTITY = ["-c", "user.name=ai-harness", "-c", "user.email=daemon@ai-harness.local"]


def pack_worktree_path(root: str | Path, story_code: str, kind: str) -> Path:
    return Path(root) / ".harness" / "worktrees" / f"_pack-{story_code}-{kind}"


async def drop_worktree(root: str | Path, wt: Path) -> None:
    try:
        await _git(["worktree", "remove", "--force", str(wt)], cwd=Path(root))
    except GitError:
        pass
    # каталог только внутри .harness/worktrees — снос остатков безопасен
    if wt.exists() and wt.parent.name == "worktrees":
        shutil.rmtree(wt, ignore_errors=True)


async def detached_worktree(root: str | Path, wt: Path, commit: str) -> tuple[bool, str]:
    await drop_worktree(root, wt)
    wt.parent.mkdir(parents=True, exist_ok=True)
    try:
        await _git(["worktree", "add", "--detach", "--force", str(wt), commit], cwd=Path(root))
    except GitError as err:
        return False, f"рабочая копия пакета не создана: {err}"
    _link_node_modules(Path(root), wt)
    return True, ""


async def premerge_worktree(
    root: str | Path, wt: Path, story_head: str, task_head: str
) -> tuple[bool, str]:
    """Копия с результатом слияния ветки ребёнка в вершину ветки истории."""
    ok, reason = await detached_worktree(root, wt, story_head)
    if not ok:
        return ok, reason
    try:
        await _git([*_IDENTITY, "merge", "--no-ff", "--no-edit", task_head], cwd=wt)
    except GitError as err:
        try:
            await _git(["merge", "--abort"], cwd=wt)
        except GitError:
            pass
        return False, f"предварительное слияние не удалось (конфликт): {str(err)[:200]}"
    return True, ""
