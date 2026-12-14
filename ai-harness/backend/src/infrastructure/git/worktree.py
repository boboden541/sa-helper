"""Git-контур: ветки задач, worktree, слияние перед done (СТ §4.3.2, ФТ-ah-37).

Кроссплатформенно: только pathlib + subprocess со списком аргументов;
worktree внутри пути проекта (тот же диск — требование git worktree).
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from infrastructure.paths import task_repo_root

log = logging.getLogger("daemon.git")


class GitError(Exception):
    def __init__(self, message: str, stderr: str = "") -> None:
        super().__init__(message)
        self.stderr = stderr

    def __str__(self) -> str:
        # stderr раньше терялся: в причинах блокировок оставался только
        # «git ... failed» без настоящей причины git (шторм 29.10: 306 сбоев
        # longpaths без диагноза). Теперь причина видна сразу.
        msg = self.args[0] if self.args else "git error"
        err = (self.stderr or "").strip()
        if not err:
            return msg
        if "dubious ownership" in err:
            err += (
                " — папка репозитория принадлежит другому пользователю; "
                "в контейнере демона выполните: git config --global --add safe.directory '*'"
            )
        return f"{msg}: {err[:300]}"


_GIT_TIMEOUT = 300  # зависший git не держит прогон вечность

# longpaths/autocrlf — флагом на каждый вызов, а не записью в config
# репозитория: запись берёт .git/config.lock (убитый прогон оставлял lock —
# лавина детерминированных отказов 29.10) и портирует настройки в чужой repo.
# Оба флага нужны только на Windows.
import sys as _sys

# quotepath=false: porcelain печатает кириллицу как \320\xxx-эскейпы, strip('"') их
# не разворачивал — keep_paths с русскими путями (psi-документы) никогда не
# совпадали → ложное «копия не чиста» и отказ слияния перед done (11.11.2026)
_GIT_FLAGS = ["-c", "core.quotepath=false"] + (
    ["-c", "core.longpaths=true", "-c", "core.autocrlf=false"] if _sys.platform == "win32" else []
)


async def _git(args: list[str], cwd: Path | None = None) -> str:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *_GIT_FLAGS,
        *args,
        cwd=str(cwd) if cwd else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=_GIT_TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise GitError(f"git {' '.join(args)} timed out after {_GIT_TIMEOUT}s") from None
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed", err.decode(errors="replace"))
    return out.decode(errors="replace").strip()


def worktree_path_for(project_path: str, task_code: str) -> Path:
    return Path(project_path) / ".harness" / "worktrees" / task_code


async def ensure_task_worktree(
    project_path: str, task_code: str, base_branch: str = "main", repo_path: str | None = None
) -> Path:
    """Создаёт ветку task/<code> от базовой при первом входе в работу;
    повторный вход продолжает ту же ветку (ФТ-ah-37). repo_path — целевой
    репозиторий в мультирепозитории проекта (решение владельца 29.10.2026)."""
    from infrastructure.paths import host_to_container

    root = Path(
        host_to_container(str(Path(project_path) / repo_path if repo_path else project_path))
    )
    branch = f"task/{task_code}"
    wt = worktree_path_for(str(root), worktree_code(task_code))
    wt.parent.mkdir(parents=True, exist_ok=True)
    if wt.exists() and (wt / ".git").exists():
        return wt
    exists = await _git(["branch", "--list", branch], cwd=root)
    if not exists.strip():
        # базовая ветка проекта может отсутствовать в целевом репо
        # (мультирепозиторий: tc-admin@develop при base_branch=main) —
        # детерминированный фолбэк: HEAD-ветка репозитория (его дефолт)
        base = base_branch
        try:
            head = await _git(
                ["rev-parse", "--verify", "--quiet", f"refs/heads/{base_branch}"], cwd=root
            )
        except GitError:
            head = ""  # ветки нет в целевом репо — фолбэк на дефолт репо
        if not head.strip():
            base = await _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=root)
        await _git(["branch", branch, base], cwd=root)
    await _git(["worktree", "add", str(wt), branch], cwd=root)
    _link_node_modules(root, wt)
    return wt


def _link_node_modules(root: Path, wt: Path) -> None:
    """node_modules в свежий worktree — симлинком из главного checkout:
    vitest/playwright в worktree без зависимостей падают, а полный npm ci
    на каждую задачу — минуты и сотни мегабайт. Симлинк не критичен:
    не создался (Windows-права, нет node_modules) — агент поставит сам."""
    src = root / "node_modules"
    dst = wt / "node_modules"
    try:
        if src.is_dir() and not dst.exists() and not dst.is_symlink():
            dst.symlink_to(src, target_is_directory=True)
    except OSError:
        pass  # симлинк не критичен — fallback: npm ci внутри worktree


def worktree_code(task_code: str) -> str:
    return task_code  # AH-12 безопасен как имя каталога на обеих ОС


async def _tracked_status_clean(root, keep_paths: list[str] | None = None) -> bool:
    """Нет изменений отслеживаемых файлов. Untracked не грязь: .harness/worktrees
    живёт внутри репозитория и иначе слияние отказывало бы всегда.
    keep_paths (ФТ-FNR15-09): файлы, которые пишет сам конвейер (psi-документ,
    .harness/**), не делают копию «грязной» — иначе конвейер сам себе отказывал
    в слиянии (инцидент 06.11.2026: psi.md v4 записан → «копия не чиста»)."""
    try:
        status = await _git(["status", "--porcelain", "--untracked-files=no"], cwd=root)
    except GitError as err:
        # «не репозиторий» ≠ «не чиста»: раньше маскировалось одной ошибкой,
        # и агент/человек искали несуществующие незакоммиченные правки
        # (VITRINA-1: каталог проекта вообще без .git — разбор 06.11.2026)
        raise GitError(f"Каталог {root} не является git-репозиторием: {err}") from None
    if not status.strip():
        return True
    keep = tuple(p.rstrip("/") for p in (keep_paths or []) if p)
    for line in status.splitlines():
        path = line[3:].strip().strip('"')
        # porcelain rename: «R  old -> new» — копия чиста, только если ОБЕ
        # стороны переименования лежат в keep_paths
        parts = [q.strip().strip('"') for q in path.split(" -> ")] if " -> " in path else [path]
        if all(any(q == k or q.startswith(k + "/") for k in keep) for q in parts):
            continue
        return False
    return True


async def _tracked_dirty_paths(root, keep_paths: list[str] | None = None) -> list[str]:
    """Пути изменённых отслеживаемых файлов (для причины отказа слияния):
    человек должен видеть ЧТО именно мешает, а не искать по «не чиста»."""
    try:
        status = await _git(["status", "--porcelain", "--untracked-files=no"], cwd=root)
    except GitError:
        return []
    keep = tuple(p.rstrip("/") for p in (keep_paths or []) if p)
    out: list[str] = []
    for line in status.splitlines():
        path = line[3:].strip().strip('"')
        parts = [q.strip().strip('"') for q in path.split(" -> ")] if " -> " in path else [path]
        if all(any(q == k or q.startswith(k + "/") for k in keep) for q in parts):
            continue
        out.append(path)
    return out


async def merge_task_branch(
    project_path: str,
    task_code: str,
    base_branch: str = "main",
    repo_path: str | None = None,
    keep_paths: list[str] | None = None,
) -> dict[str, str | dict | None]:
    """Слияние task/<code> в базовую перед done; конфликт → GitError (→ blocked).
    Возвращает словарь с head_commit, merge_commit, diff_stats (ФТ-FNR14-03).
    Ветки задачи нет → {"skipped": "no_branch"}: работа велась в основной
    ветке (общий checkout), сливать нечего — раньше отсутствие ветки падало
    «not something we can merge» и сжигало попытку тестирования."""
    root = Path(task_repo_root(project_path, repo_path))
    branch = f"task/{task_code}"
    # не-репозиторий — честная диагностика до ветки и чистоты: «не репозиторий»
    # ≠ «не чиста» (VITRINA-1: каталог без .git маскировался под грязную копию)
    try:
        await _git(["rev-parse", "--git-dir"], cwd=root)
    except GitError as err:
        raise GitError(f"Каталог {root} не является git-репозиторием: {err}") from None
    exists = ""
    try:
        exists = await _git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], cwd=root)
    except GitError:
        exists = ""
    if not exists.strip():
        return {"skipped": "no_branch"}
    # Слияние идёт в живой checkout человека — проверяем чистоту
    # отслеживаемых файлов: грязная рабочая копия превращала checkout/merge
    # в ложный «конфликт слияния» и сжигала попытки без вины агента
    # (анализ 30.10.2026). Untracked (в т.ч. .harness/worktrees внутри репо)
    # грязью не считаем.
    if not await _tracked_status_clean(root, keep_paths=keep_paths):
        dirty = await _tracked_dirty_paths(root, keep_paths)
        listing = ", ".join(dirty[:5])
        more = f" (и ещё {len(dirty) - 5})" if len(dirty) > 5 else ""
        raise GitError(
            "Рабочая копия проекта не чиста"
            + (f": {listing}{more}" if listing else "")
            + " — закоммитьте или уберите изменения, автомат повторит слияние"
        )
    # слияние через временный checkout базовой ветки в основном репозитории.
    # Мультирепозиторий: базовой ветки проекта может не быть в целевом репо
    # (tc-admin@develop при base_branch=main) — тогда интеграция идёт в
    # текущую (дефолтную) ветку репозитория
    current = await _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=root)
    base = base_branch
    try:
        head = await _git(
            ["rev-parse", "--verify", "--quiet", f"refs/heads/{base_branch}"], cwd=root
        )
    except GitError:
        head = ""
    if not head.strip():
        base = current

    # фиксируем коммит ветки задачи и diff_stats до слияния
    head_commit = ""
    try:
        head_commit = await _git(["rev-parse", f"refs/heads/{branch}"], cwd=root)
    except GitError:
        try:
            head_commit = await _git(["rev-parse", branch], cwd=root)
        except GitError:
            head_commit = ""

    diff_stat = ""
    try:
        diff_stat = await _git(["diff", "--stat", f"{base}...{branch}"], cwd=root)
    except GitError:
        diff_stat = ""

    # повторное слияние смёрженной ветки не выполняем: HEAD после «Already up
    # to date» — это tip базы (возможно ЧУЖОЙ merge-коммит), и перезапись им
    # tb.merge_commit портила прослеживаемость (анализ 06.11.2026).
    # merge-base --is-ancestor — locale-независимый детект (вывод git локален)
    already_merged = False
    try:
        await _git(["merge-base", "--is-ancestor", branch, base], cwd=root)
        already_merged = True
    except GitError:
        already_merged = False

    if already_merged:
        return {
            "head_commit": head_commit.strip() or None,
            "merge_commit": None,  # None = нового слияния не было — метаданные не трогаем
            "diff_stats": {"stat": diff_stat.strip()} if diff_stat.strip() else None,
        }

    if current != base:
        await _git(["checkout", base], cwd=root)
    try:
        await _git(["merge", "--no-ff", "-m", f"Merge {branch}", branch], cwd=root)
        merge_commit = await _git(["rev-parse", "HEAD"], cwd=root)
    except GitError:
        try:
            await _git(["merge", "--abort"], cwd=root)
        except GitError:
            log.warning(
                "merge --abort не удался; репозиторий может требовать ручной очистки", exc_info=True
            )
        raise
    finally:
        if current != base:
            await _git(["checkout", current], cwd=root)

    return {
        "head_commit": head_commit.strip() if head_commit else None,
        "merge_commit": merge_commit.strip() if merge_commit else None,
        "diff_stats": {"stat": diff_stat.strip()} if diff_stat.strip() else None,
    }


async def sync_task_branch(
    project_path: str,
    task_code: str,
    base_branch: str = "main",
    repo_path: str | None = None,
) -> dict:
    """Свежий код в ветке задачи: слияние базовой ветки В ветку задачи
    (в worktree) перед запуском агента. Ревьюер/тестировщик проверяют
    актуальное состояние main, а не срез на момент старта задачи.

    up-to-date / нет worktree → {"synced": False, "reason": ...};
    грязная копия догону НЕ мешает, если незакоммиченные файлы не
    пересекаются с дельтой base (git сам отказывает слиянию при
    пересечении; прежняя проверка «любая грязь = пропуск» молча отключала
    автодогон на все раунды задачи — 117 позиций инструментария
    (.claude/node_modules) в AH-301, 14.12.2026); пересечение →
    {"reason": "dirty", "stderr": ...}; конфликт слияния →
    {"reason": "conflict", "files": [...]} — слияние отменяется,
    разрешение отдаётся агенту (прицельный блок в контексте);
    успех → {"synced": True, "commit": "<sha>"}."""
    root = Path(task_repo_root(project_path, repo_path))
    branch = f"task/{task_code}"
    wt = worktree_path_for(str(root), worktree_code(task_code))
    if not (wt / ".git").exists():
        return {"synced": False, "reason": "no_worktree"}
    try:
        await _git(["merge-base", "--is-ancestor", base_branch, branch], cwd=root)
        return {"synced": False, "reason": "up_to_date"}
    except GitError:
        pass  # base не предок ветки — ветка отстала, синхронизируем
    try:
        await _git(
            ["merge", "--no-ff", "-m", f"sync: {base_branch} → {branch}", base_branch], cwd=wt
        )
        commit = await _git(["rev-parse", "HEAD"], cwd=wt)
        return {"synced": True, "commit": commit}
    except GitError as err:
        stderr = (err.stderr or "").lower()
        dirty_marks = (
            "would be overwritten",
            "not uptodate",
            "cannot merge",
            "uncommitted changes",
        )
        if any(mark in stderr for mark in dirty_marks):
            # пересекающаяся грязь: слияние не началось (abort не нужен),
            # незакоммиченный след сессии не тронут
            return {"synced": False, "reason": "dirty", "stderr": stderr[:400]}
        try:
            await _git(["merge", "--abort"], cwd=wt)
        except GitError:
            log.warning("sync: merge --abort не удался в %s", wt, exc_info=True)
        try:
            files = (
                await _git(["diff", "--name-only", f"{base_branch}...{branch}"], cwd=root)
            ).splitlines()
        except GitError:
            files = []
        return {"synced": False, "reason": "conflict", "files": files[:10]}


async def remove_task_worktree(project_path: str, task_code: str) -> None:
    wt = worktree_path_for(project_path, worktree_code(task_code))
    root = Path(project_path)
    if wt.exists():
        await _git(["worktree", "remove", "--force", str(wt)], cwd=root)
    # ветку сохраняем: артефактный контракт - одна задача, одна ветка (ФТ-ah-37)


async def worktree_is_clean(wt: Path) -> bool:
    """True - в worktree нет незакоммиченных изменений."""
    try:
        status = await _git(["status", "--porcelain"], cwd=wt)
    except GitError:
        return False
    return not status.strip()


async def cleanup_task_worktree(
    project_path: str, task_code: str, repo_path: str | None = None
) -> None:
    """Убирает worktree задачи, если в нём нет незакоммиченных изменений.

    Ветка task/<code> сохраняется (артефактный контракт: одна задача - одна ветка).
    """
    root = Path(task_repo_root(project_path, repo_path))
    wt = worktree_path_for(str(root), worktree_code(task_code))
    if wt.exists() and not await worktree_is_clean(wt):
        return  # грязный worktree не трогаем - разберётся человек
    await remove_task_worktree(str(root), task_code)
