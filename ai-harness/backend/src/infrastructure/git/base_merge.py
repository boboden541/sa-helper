"""Вливание базы в ветку задачи догона (СТ FNR-22 4.6.1, 4.6.6).

В рабочей копии задачи .claude — ссылка на живую папку инструментов. Слияние
«руками» агента при базе, меняющей .claude/*, git отклоняет («untracked
working tree files would be overwritten»): так задача догона AH-384 зациклилась
бы. Поэтому базу вливает демон со снятой ссылкой:
- защищённые пути (.claude/**) берутся со стороны базы, а если база файл
  удалила — остаются со стороны истории (защищённое не удаляется);
- остальные конфликтные файлы коммитятся как есть, с маркерами diff3
  (<<<<<<< история, ||||||| общий предок, ======= , >>>>>>> база): агент
  сводит стороны в обычных файлах и делает обычный коммит — ни незавершённого
  слияния, ни снятия ссылки ему не нужно.
"""

from __future__ import annotations

import re
from pathlib import Path

from infrastructure.git.protected_paths import is_protected
from infrastructure.git.worktree import (
    _RERERE,
    GitError,
    _finish_with_rerere,
    _git,
    _lock_for,
    _merge_in_progress,
    _tools_link_detached,
    abort_merge_hard,
    hide_linked_tools,
    worktree_code,
    worktree_path_for,
)

_OPEN = re.compile(r"^<<<<<<<(?: |$)", re.MULTILINE)
_CLOSE = re.compile(r"^>>>>>>>(?: |$)", re.MULTILINE)
_MAX_SCAN_BYTES = 2_000_000


def has_markers(text: str) -> bool:
    return bool(_OPEN.search(text) and _CLOSE.search(text))


async def _exists(cwd: Path, ref: str, path: str) -> bool:
    try:
        return bool((await _git(["ls-tree", "--name-only", ref, "--", path], cwd=cwd)).strip())
    except GitError:
        return False


async def _merge(root: Path, wt: Path, branch: str, base: str, patterns) -> dict:
    if await _merge_in_progress(wt):
        await abort_merge_hard(wt)
    try:
        await _git(["merge-base", "--is-ancestor", base, branch], cwd=root)
        return {"state": "up_to_date"}
    except GitError:
        pass
    msg = f"sync: {base} → {branch}"
    try:
        await _git(
            [*_RERERE, "-c", "merge.conflictStyle=diff3", "merge", "--no-ff", "-m", msg, base],
            cwd=wt,
        )
        return {"state": "merged", "commit": await _git(["rev-parse", "HEAD"], cwd=wt)}
    except GitError as err:
        replayed = await _finish_with_rerere(wt, err)
        if replayed:
            commit = await _git(["rev-parse", "HEAD"], cwd=wt)
            return {"state": "merged", "commit": commit, "rerere": replayed}
        if not await _merge_in_progress(wt):
            # слияние не началось: незакоммиченные правки копии пересекаются с базой
            return {"state": "dirty", "stderr": (err.stderr or "")[:400]}
    unmerged = [
        p
        for p in (await _git(["diff", "--name-only", "--diff-filter=U"], cwd=wt)).splitlines()
        if p.strip()
    ]
    protected = [p for p in unmerged if is_protected(p, patterns)]
    others = [p for p in unmerged if p not in protected]
    for path in protected:
        if await _exists(wt, base, path):
            await _git(["checkout", base, "--", path], cwd=wt)
        elif await _exists(wt, "HEAD", path):
            await _git(["checkout", "HEAD", "--", path], cwd=wt)
        else:
            await _git(["rm", "--cached", "-q", "--ignore-unmatch", "--", path], cwd=wt)
    for path in others:
        if (wt / path).exists():
            await _git(["add", "--", path], cwd=wt)
        else:
            await _git(["rm", "--cached", "-q", "--ignore-unmatch", "--", path], cwd=wt)
    if (await _git(["diff", "--name-only", "--diff-filter=U"], cwd=wt)).strip():
        await abort_merge_hard(wt)
        return {"state": "error", "files": unmerged}
    # маркеры — не решение: rerere их не запоминает (иначе повтор конфликта
    # «решился» бы маркерами молча)
    await _git(["rerere", "clear"], cwd=wt)
    note = f" (маркеры конфликта в задаче: {', '.join(others[:8])})" if others else ""
    await _git(["-c", "rerere.enabled=false", "commit", "-q", "-m", msg + note], cwd=wt)
    return {
        "state": "markers" if others else "merged",
        "commit": await _git(["rev-parse", "HEAD"], cwd=wt),
        "files": others,
        "protected": protected,
    }


async def merge_base_keeping_protected(
    root: Path, task_code: str, branch: str, base: str, patterns: tuple[str, ...]
) -> dict:
    """state: up_to_date | merged | markers (files — конфликтные файлы с
    маркерами, закоммичены) | dirty | error | no_worktree; protected — пути,
    взятые без участия агента."""
    wt = worktree_path_for(str(root), worktree_code(task_code))
    async with _lock_for(wt):
        if not (wt / ".git").exists():
            return {"state": "no_worktree"}
        await hide_linked_tools(wt)
        try:
            async with _tools_link_detached(wt):
                return await _merge(root, wt, branch, base, patterns)
        finally:
            # новые записи .claude/* из базы — тоже мимо ссылки
            await hide_linked_tools(wt)


async def marker_files(cwd: Path, against: str, ref: str | None = None) -> list[str]:
    """Файлы ветки (дельта against...HEAD/ref) с несведёнными маркерами
    конфликта. ref=None — рабочая копия (с незакоммиченными правками агента),
    иначе — содержимое коммита ref."""
    head = ref or "HEAD"
    try:
        names = (await _git(["diff", "--name-only", f"{against}...{head}"], cwd=cwd)).splitlines()
        if ref is None:
            names += (await _git(["diff", "--name-only"], cwd=cwd)).splitlines()
    except GitError:
        return []
    found: list[str] = []
    for path in dict.fromkeys(n.strip() for n in names if n.strip()):
        if path == ".claude" or path.startswith(".claude/"):
            continue
        if ref is None:
            target = cwd / path
            try:
                if not target.is_file() or target.stat().st_size > _MAX_SCAN_BYTES:
                    continue
                text = target.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
        else:
            try:
                text = await _git(["cat-file", "-p", f"{ref}:{path}"], cwd=cwd)
            except GitError:
                continue
        if has_markers(text):
            found.append(path)
    return found
