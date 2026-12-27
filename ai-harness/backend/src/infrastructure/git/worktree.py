"""Git-контур: ветки задач, worktree, слияние в ветку истории перед done
(СТ §4.3.2, ФТ-ah-37; политика веток 24.12.2026 — infrastructure/git/branches.py).

Кроссплатформенно: только pathlib + subprocess со списком аргументов;
worktree внутри пути проекта (тот же диск — требование git worktree).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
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

_wt_locks: dict[tuple[int, str], asyncio.Lock] = {}


def _lock_for(path: Path) -> asyncio.Lock:
    """Копия ветки истории общая для её задач: создание, догон и слияние в
    одной рабочей копии — строго по очереди (параллельные задачи истории
    иначе обрывали бы чужой merge своим merge --abort)."""
    key = (id(asyncio.get_running_loop()), str(path))
    return _wt_locks.setdefault(key, asyncio.Lock())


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
    project_path: str,
    task_code: str,
    base_branch: str = "main",
    repo_path: str | None = None,
    *,
    branch: str | None = None,
) -> Path:
    """Создаёт ветку (по умолчанию task/<code>) от base_branch при первом входе
    в работу; повторный вход продолжает ту же ветку (ФТ-ah-37). base_branch —
    любая ссылка: origin/main, ветка истории. repo_path — целевой репозиторий
    в мультирепозитории проекта (решение владельца 29.10.2026)."""
    from infrastructure.paths import host_to_container

    root = Path(
        host_to_container(str(Path(project_path) / repo_path if repo_path else project_path))
    )
    branch = branch or f"task/{task_code}"
    wt = worktree_path_for(str(root), worktree_code(task_code))
    wt.parent.mkdir(parents=True, exist_ok=True)
    async with _lock_for(wt):
        return await _ensure_worktree_locked(root, wt, branch, base_branch)


async def enable_rerere(root: Path) -> None:
    """СТ FNR-22 4.6.7: запоминание решений конфликтов — в общем config
    репозитория (решения в общем rr-cache видны всем рабочим копиям, коммит
    агента записывает решение). Запись только при отсутствии: config.lock
    лишний раз не берётся. Сбой не критичен — слияние работает и без него."""
    try:
        current = await _git(["config", "--get", "rerere.enabled"], cwd=root)
    except GitError:
        current = ""
    if current.strip().lower() == "true":
        return
    try:
        await _git(["config", "rerere.enabled", "true"], cwd=root)
    except GitError:
        log.warning("rerere.enabled не выставлен в %s", root, exc_info=True)


async def _ensure_worktree_locked(root: Path, wt: Path, branch: str, base_branch: str) -> Path:
    await enable_rerere(root)
    if wt.exists() and (wt / ".git").exists():
        exclude_link_patterns(wt, ["node_modules", ".claude"])
        return wt
    exists = await _git(["branch", "--list", branch], cwd=root)
    if not exists.strip():
        # базовая ветка проекта может отсутствовать в целевом репо
        # (мультирепозиторий: tc-admin@develop при base_branch=main) —
        # детерминированный фолбэк: HEAD-ветка репозитория (его дефолт)
        base = base_branch
        try:
            head = await _git(
                ["rev-parse", "--verify", "--quiet", f"{base_branch}^{{commit}}"], cwd=root
            )
        except GitError:
            head = ""  # ссылки нет в целевом репо — фолбэк на дефолт репо
        if not head.strip():
            base = await _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=root)
        await _git(["branch", branch, base], cwd=root)
    await _git(["worktree", "add", str(wt), branch], cwd=root)
    _link_node_modules(root, wt)
    exclude_link_patterns(wt, ["node_modules", ".claude"])
    return wt


def exclude_link_patterns(wt: Path, names: list[str]) -> None:
    """Ссылки .claude/node_modules в корне копии задачи — вне git: «/x» ловит
    симлинк (а «x/» — нет), «!/x/» оставляет видимой настоящую папку. Пишется
    в ОБЩИЙ info/exclude: per-worktree git не читает. Сбой не критичен."""
    dot_git = wt / ".git"
    try:
        if dot_git.is_file():
            gitdir = Path(
                dot_git.read_text(encoding="utf-8").strip().removeprefix("gitdir:").strip()
            )
            if not gitdir.is_absolute():
                gitdir = (wt / gitdir).resolve()
            common = gitdir / "commondir"
            if common.exists():
                gitdir = (gitdir / common.read_text(encoding="utf-8").strip()).resolve()
        elif dot_git.is_dir():
            gitdir = dot_git
        else:
            return
        exclude = gitdir / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
        wanted = [p for n in names for p in (f"/{n}", f"!/{n}/")]
        missing = [p for p in wanted if p not in lines]
        if missing:
            exclude.write_text("\n".join(lines + missing) + "\n", encoding="utf-8")
    except OSError:
        log.warning("не удалось дописать info/exclude для %s", wt, exc_info=True)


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


async def merge_into_branch(
    project_path: str,
    task_code: str,
    target_branch: str,
    target_code: str,
    repo_path: str | None = None,
    keep_paths: list[str] | None = None,
    guard=None,
) -> dict[str, str | dict | None]:
    """Слияние task/<code> в ветку истории перед done — в рабочей копии ветки
    истории (.harness/worktrees/<target_code>), основной checkout человека не
    трогается (политика 24.12.2026: в базовую ветку вливает только человек).
    Возвращает head_commit, merge_commit, diff_stats (ФТ-FNR14-03); конфликт
    или грязная копия истории → GitError (→ очередь отложенных слияний).
    Ветки задачи нет → {"skipped": "no_branch"}: сливать нечего."""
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
    target_wt = worktree_path_for(str(root), worktree_code(target_code))
    async with _lock_for(target_wt):
        return await _merge_locked(root, branch, target_branch, target_wt, keep_paths, guard)


class MergeConflict(GitError):
    """Слияние ветки задачи в цель дало конфликт кода: повтор бессмыслен —
    разрешать должен разработчик задачи (files — конфликтные пути)."""

    def __init__(self, message: str, files: list[str]) -> None:
        super().__init__(message)
        self.files = files


async def _merge_in_progress(wt: Path) -> bool:
    try:
        await _git(["rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=wt)
        return True
    except GitError:
        return False


async def abort_merge_hard(wt: Path) -> bool:
    """Надёжная отмена незавершённого слияния (26.12.2026, AH-384: «merge
    --abort failed: … not uptodate» оставлял копию истории полуслитой на 12 ч,
    и все последующие вливания отклонялись «копия не чиста»). Порядок:
    освежить stat индекса → abort → при отказе reset --merge. True — чисто."""
    for args in (["update-index", "-q", "--refresh"], ["merge", "--abort"]):
        try:
            await _git(args, cwd=wt)
        except GitError:
            pass
    if not await _merge_in_progress(wt):
        return True
    try:
        await _git(["reset", "--merge"], cwd=wt)
    except GitError:
        log.warning("reset --merge не удался в %s", wt, exc_info=True)
    return not await _merge_in_progress(wt)


async def _merge_locked(
    root: Path,
    branch: str,
    target_branch: str,
    target_wt: Path,
    keep_paths: list[str] | None,
    guard=None,
) -> dict[str, str | dict | None]:
    if not (target_wt / ".git").exists():
        raise GitError(f"Нет рабочей копии ветки {target_branch} ({target_wt})")
    await hide_linked_tools(target_wt)
    # самолечение: незавершённое слияние прошлой попытки (копию пишут только
    # демон и агенты по канону вливания) — снимаем, иначе копия «не чиста» вечно
    if await _merge_in_progress(target_wt):
        async with _tools_link_detached(target_wt):
            await abort_merge_hard(target_wt)
    # копию истории пишут только демон и ПСИ-агент; untracked грязью не считаем
    if not await _tracked_status_clean(target_wt, keep_paths=keep_paths):
        dirty = await _tracked_dirty_paths(target_wt, keep_paths)
        listing = ", ".join(dirty[:5])
        more = f" (и ещё {len(dirty) - 5})" if len(dirty) > 5 else ""
        raise GitError(
            f"Рабочая копия ветки {target_branch} не чиста"
            + (f": {listing}{more}" if listing else "")
            + " — закоммитьте или уберите изменения, автомат повторит слияние"
        )

    await _drop_committed_links(root, branch)
    head_commit = await _git(["rev-parse", f"refs/heads/{branch}"], cwd=root)
    diff_stat = ""
    try:
        diff_stat = await _git(["diff", "--stat", f"{target_branch}...{branch}"], cwd=root)
    except GitError:
        diff_stat = ""

    # повторное слияние смёрженной ветки не выполняем: HEAD после «Already up
    # to date» — это tip цели (возможно ЧУЖОЙ merge-коммит), и перезапись им
    # tb.merge_commit портила прослеживаемость (анализ 06.11.2026).
    # merge-base --is-ancestor — locale-независимый детект (вывод git локален)
    already_merged = False
    try:
        await _git(["merge-base", "--is-ancestor", branch, target_branch], cwd=root)
        already_merged = True
    except GitError:
        already_merged = False

    if already_merged:
        return {
            "head_commit": head_commit.strip() or None,
            "merge_commit": None,  # None = нового слияния не было — метаданные не трогаем
            "diff_stats": {"stat": diff_stat.strip()} if diff_stat.strip() else None,
        }

    # СТ FNR-22 4.1.2: вливание, удаляющее сданную работу соседей истории,
    # не выполняется (SiblingWorkLoss → задача разработчику с перечнем)
    from infrastructure.git.merge_guard import check_sibling_work_loss

    await check_sibling_work_loss(root, branch, target_branch, guard, keep_paths)
    from infrastructure.git.frozen_paths import check_frozen_paths  # FNR-22 4.2.4

    await check_frozen_paths(root, branch, target_branch, guard)
    # отмена тоже без ссылки: иначе abort пишет .claude/* в живую папку инструментов
    async with _tools_link_detached(target_wt):
        merge_commit, replayed = await _merge_or_conflict(branch, target_branch, target_wt)
    return {
        "head_commit": head_commit.strip() if head_commit else None,
        "merge_commit": merge_commit.strip() if merge_commit else None,
        "diff_stats": {"stat": diff_stat.strip()} if diff_stat.strip() else None,
        "rerere": replayed,
    }


_TOOL_LINKS = ("node_modules", ".claude")


async def _drop_committed_links(root: Path, branch: str) -> None:
    """Закоммиченная агентом ссылка node_modules/.claude (AH-385 26.12) ушла бы
    в ветку истории и дальше в main. Убираем её коммитом в ветке задачи через
    временный индекс (рабочие копии не трогаются), затем индекс копии задачи
    приводится к новому HEAD — ссылка остаётся на диске, вне git."""
    import tempfile

    ref = f"refs/heads/{branch}"
    links = [
        name
        for name in _TOOL_LINKS
        if (await _git(["ls-tree", ref, name], cwd=root)).startswith("120000 ")
    ]
    if not links:
        return
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        await _git_env(["read-tree", ref], root, env)
        await _git_env(["rm", "--cached", "-q", "--", *links], root, env)
        tree = await _git_env(["write-tree"], root, env)
    parent = await _git(["rev-parse", ref], cwd=root)
    msg = f"chore: служебные ссылки {', '.join(links)} — вне git (демон)"
    commit = await _git(["commit-tree", tree, "-p", parent, "-m", msg], cwd=root)
    await _git(["update-ref", ref, commit, parent], cwd=root)
    listing = await _git(["worktree", "list", "--porcelain"], cwd=root)
    for block in listing.split("\n\n"):
        if f"branch {ref}" in block.splitlines():
            wt = Path(block.splitlines()[0].removeprefix("worktree "))
            await _git(["rm", "--cached", "-q", "--ignore-unmatch", "--", *links], cwd=wt)
    log.warning("из ветки %s убраны закоммиченные ссылки %s", branch, links)


async def _git_env(args: list[str], cwd: Path, env: dict[str, str]) -> str:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *_GIT_FLAGS,
        *args,
        cwd=str(cwd),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout=_GIT_TIMEOUT)
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed", err.decode(errors="replace"))
    return out.decode(errors="replace").strip()


_RERERE = ["-c", "rerere.enabled=true", "-c", "rerere.autoupdate=true"]
_RERERE_LINE = re.compile(r"^(?:Staged|Resolved) '(.+)' using previous resolution", re.MULTILINE)


async def _finish_with_rerere(wt: Path, err: GitError) -> list[str]:
    """СТ FNR-22 4.6.7: конфликт целиком закрыт запомненными решениями (git
    уже применил и проиндексировал их) — слияние дозавершается коммитом.
    Возвращает файлы с применённым решением; [] — решать по-прежнему нужно."""
    files = _RERERE_LINE.findall(err.stderr or "")
    if not files or not await _merge_in_progress(wt):
        return []
    try:
        left = await _git(["diff", "--name-only", "--diff-filter=U"], cwd=wt)
    except GitError:
        return []
    if left.strip():
        return []
    try:
        await _git([*_RERERE, "commit", "--no-edit"], cwd=wt)
    except GitError:
        log.warning("коммит слияния по запомненному решению не удался в %s", wt, exc_info=True)
        return []
    return files


async def _merge_or_conflict(
    branch: str, target_branch: str, target_wt: Path
) -> tuple[str, list[str]]:
    """(merge-коммит, файлы с применённым запомненным решением конфликта)."""
    try:
        await _git(
            [*_RERERE, "merge", "--no-ff", "-m", f"Merge {branch} into {target_branch}", branch],
            cwd=target_wt,
        )
        return await _git(["rev-parse", "HEAD"], cwd=target_wt), []
    except GitError as err:
        replayed = await _finish_with_rerere(target_wt, err)
        if replayed:
            return await _git(["rev-parse", "HEAD"], cwd=target_wt), replayed
        conflicted: list[str] = []
        if await _merge_in_progress(target_wt):
            try:
                out = await _git(["diff", "--name-only", "--diff-filter=U"], cwd=target_wt)
                conflicted = [ln for ln in out.splitlines() if ln.strip()]
            except GitError:
                conflicted = []
        if not await abort_merge_hard(target_wt):
            log.warning("копия %s осталась в состоянии слияния", target_wt)
        if conflicted:
            raise MergeConflict(
                f"Конфликт слияния {branch} → {target_branch}: {', '.join(conflicted[:8])}",
                conflicted,
            ) from err
        raise


async def sync_task_branch(
    project_path: str,
    task_code: str,
    base_branch: str = "main",
    repo_path: str | None = None,
    *,
    branch: str | None = None,
) -> dict:
    """Свежий код в ветке задачи: слияние родительской ветки (base_branch —
    origin/main, main или ветка истории) В ветку задачи (в worktree) перед
    запуском агента. Ревьюер/тестировщик проверяют актуальное состояние
    родителя, а не срез на момент старта задачи.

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
    branch = branch or f"task/{task_code}"
    wt = worktree_path_for(str(root), worktree_code(task_code))
    async with _lock_for(wt):
        return await _sync_locked(root, wt, branch, base_branch)


async def hide_linked_tools(wt: Path) -> int:
    """.claude в рабочей копии задачи — симлинк на папку инструментов главной
    копии; отслеживаемые .claude/* git видит удалёнными, и merge ломался
    «beyond a symbolic link / stash failed» (AH-384, 24.12: догон истории
    падал у всех задач). Помечаем их skip-worktree — слияние их не трогает.
    Возвращает число помеченных файлов."""
    if not (wt / ".claude").is_symlink():
        return 0
    try:
        listed = await _git(["ls-files", "-v", "--", ".claude"], cwd=wt)
    except GitError:
        return 0
    targets = [ln[2:] for ln in listed.splitlines() if len(ln) > 2 and ln[0] not in ("S", "s")]
    for i in range(0, len(targets), 200):
        try:
            await _git(["update-index", "--skip-worktree", "--", *targets[i : i + 200]], cwd=wt)
        except GitError:
            return 0
    return len(targets)


@contextlib.asynccontextmanager
async def _tools_link_detached(wt: Path):
    """Слияние, меняющее отслеживаемые .claude/*, git отклоняет через симлинк
    («would be overwritten») даже при skip-worktree: догон молча уходил в
    «грязь», разработчик не видел конфликта, дозор блокировал NO_PROGRESS
    (AH-388, 26.12.2026). На время слияния ссылка снимается, потом
    возвращается; материализованная git-ом папка — копия из коммита."""
    link = wt / ".claude"
    if not link.is_symlink():
        yield
        return
    target = os.readlink(link)
    link.unlink()
    try:
        yield
    finally:
        try:
            if link.exists() and not link.is_symlink():
                shutil.rmtree(link)
            if not link.exists() and not link.is_symlink():
                link.symlink_to(target, target_is_directory=True)
        except OSError:
            log.warning("не удалось вернуть ссылку .claude в %s", wt, exc_info=True)


async def _sync_locked(root: Path, wt: Path, branch: str, base_branch: str) -> dict:
    if not (wt / ".git").exists():
        return {"synced": False, "reason": "no_worktree"}
    await hide_linked_tools(wt)
    async with _tools_link_detached(wt):
        return await _sync_merge(root, wt, branch, base_branch)


async def _sync_merge(root: Path, wt: Path, branch: str, base_branch: str) -> dict:
    # незавершённое слияние прошлого догона (abort падал «not uptodate») —
    # снимаем, иначе агент стартует в полуслитой копии (26.12.2026)
    if await _merge_in_progress(wt):
        await abort_merge_hard(wt)
    try:
        await _git(["merge-base", "--is-ancestor", base_branch, branch], cwd=root)
        return {"synced": False, "reason": "up_to_date"}
    except GitError:
        pass  # base не предок ветки — ветка отстала, синхронизируем
    try:
        await _git(
            [*_RERERE, "merge", "--no-ff", "-m", f"sync: {base_branch} → {branch}", base_branch],
            cwd=wt,
        )
        commit = await _git(["rev-parse", "HEAD"], cwd=wt)
        return {"synced": True, "commit": commit}
    except GitError as err:
        replayed = await _finish_with_rerere(wt, err)
        if replayed:
            commit = await _git(["rev-parse", "HEAD"], cwd=wt)
            return {"synced": True, "commit": commit, "rerere": replayed}
        raw = err.stderr or ""
        stderr = raw.lower()
        dirty_marks = (
            "would be overwritten",
            "not uptodate",
            "cannot merge",
            "uncommitted changes",
        )
        if any(mark in stderr for mark in dirty_marks) and not await _merge_in_progress(wt):
            # пересекающаяся грязь: слияние не началось (abort не нужен),
            # незакоммиченный след сессии не тронут
            dirty = [ln.strip() for ln in raw.splitlines() if ln.startswith("\t")]
            return {"synced": False, "reason": "dirty", "stderr": stderr[:400], "files": dirty[:10]}
        files: list[str] = []
        if await _merge_in_progress(wt):
            try:
                out = await _git(["diff", "--name-only", "--diff-filter=U"], cwd=wt)
                files = [ln for ln in out.splitlines() if ln.strip()]
            except GitError:
                files = []
        if not await abort_merge_hard(wt):
            log.warning("sync: копия %s осталась в состоянии слияния", wt)
        if not files:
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
