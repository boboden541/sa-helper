"""Релизная политика веток (решение владельца 24.12.2026): агент никогда не
пишет в базовую ветку. Задача истории ответвляется от ветки истории
story/<код>-<slug> и вливается в неё; история целиком и одиночная задача
остаются в своих ветках — в базовую их вливает человек через PR.

Здесь — имена веток и выбор базовой ссылки (origin/<base> или локальная).
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from infrastructure.git.worktree import GitError, _git

STORY_PREFIX = "story/"
TASK_PREFIX = "task/"

_RU = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}  # fmt: skip

_SLUG_WORDS = 4
_SLUG_MAX = 32


def slugify(title: str) -> str:
    """Короткая суть заголовка латиницей: первые слова длиннее двух букв."""
    text = "".join(_RU.get(ch, ch) for ch in (title or "").lower())
    words = [w for w in re.split(r"[^a-z0-9]+", text) if len(w) > 2]
    slug = ""
    for word in words[:_SLUG_WORDS]:
        candidate = f"{slug}-{word}" if slug else word
        if len(candidate) > _SLUG_MAX:
            break
        slug = candidate
    return slug or (words[0][:_SLUG_MAX] if words else "")


def story_branch_name(code: str, title: str) -> str:
    slug = slugify(title)
    return f"{STORY_PREFIX}{code}" + (f"-{slug}" if slug else "")


def task_branch_name(code: str) -> str:
    return f"{TASK_PREFIX}{code}"


async def ref_exists(root: Path, ref: str) -> bool:
    try:
        out = await _git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=root)
    except GitError:
        return False
    return bool(out.strip())


async def branch_exists(root: Path, branch: str) -> bool:
    return await ref_exists(root, f"refs/heads/{branch}")


async def is_ancestor(root: Path, older: str, newer: str) -> bool:
    try:
        await _git(["merge-base", "--is-ancestor", older, newer], cwd=root)
    except GitError:
        return False
    return True


_FETCH_INTERVAL = 120.0
_FETCH_TIMEOUT = 30
_last_fetch: dict[str, float] = {}


async def fetch_origin(root: Path, branch: str) -> bool:
    """git fetch origin <branch> — только чтение, пуш и слияние в origin
    по-прежнему делает человек. Без интерактива (нет учётки — тихий отказ),
    не чаще раза в _FETCH_INTERVAL на репозиторий."""
    key = str(root)
    now = time.monotonic()
    if now - _last_fetch.get(key, -_FETCH_INTERVAL) < _FETCH_INTERVAL:
        return False
    _last_fetch[key] = now
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": "ssh -o BatchMode=yes"}
    try:
        proc = await asyncio.create_subprocess_exec(
            "git",
            "fetch",
            "--quiet",
            "--no-tags",
            "origin",
            branch,
            cwd=str(root),
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=_FETCH_TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return False
    except OSError:
        return False
    return proc.returncode == 0


async def base_ref(root: Path, base_branch: str, *, fetch: bool = False) -> str:
    """Ссылка, от которой растут история и одиночная задача. После слияния PR
    через UI локальная base отстаёт от origin — берём более свежую из двух:
    локальная содержит origin/<base> → локальная, иначе origin/<base>.
    Базовой ветки нет в репозитории (мультирепозиторий) — его текущая ветка."""
    local = base_branch
    if not await branch_exists(root, base_branch):
        local = await _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=root)
    if fetch:
        await fetch_origin(root, local)
    remote = f"origin/{local}"
    if not await ref_exists(root, f"refs/remotes/{remote}"):
        return local
    if await is_ancestor(root, remote, local):
        return local
    return remote


@dataclass(frozen=True)
class BranchSummary:
    head_commit: str | None
    ahead: int
    diff_stat: str


async def branch_summary(root: Path, branch: str, base: str) -> BranchSummary:
    """HEAD ветки, число коммитов поверх base и сводка диффа — для карточки и
    хроники «ветка готова к PR»."""
    head = (await _git(["rev-parse", f"refs/heads/{branch}"], cwd=root)).strip() or None
    try:
        ahead = int((await _git(["rev-list", "--count", f"{base}..{branch}"], cwd=root)) or 0)
    except (GitError, ValueError):
        ahead = 0
    try:
        stat = await _git(["diff", "--stat", f"{base}...{branch}"], cwd=root)
    except GitError:
        stat = ""
    return BranchSummary(head_commit=head, ahead=ahead, diff_stat=stat.strip())
