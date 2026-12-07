"""Подключение папки инструментов (.claude SA-Helper) к каталогу прогона.

Симлинк (Windows — junction, совсем без прав — копия). Ссылка живая: правки
пользователя в папке сразу видны агенту (решение владельца 27.10.2026:
SA-Helper уже установлен в папке — плодить копии по каждой задаче нельзя).

Два режима: в worktree ссылки постоянные (дерево одноразовое); в корне
проекта (прогоны без worktree — анализ, QA) — временные: своя папка .claude
проекта не трогается, наша ссылка снимается, когда последний прогон в этом
каталоге закончился.

Вынесено из agent_runner.py (лимит 800 строк, check_file_length.py)."""

from __future__ import annotations

import asyncio
from pathlib import Path

_lock = asyncio.Lock()
# каталог прогона → [счётчик активных прогонов, ссылка наша]
_active: dict[str, list] = {}


def _link_src_dst(src: Path, dst: Path) -> str:
    """Заменяет dst ссылкой на src; возвращает способ подключения."""
    import shutil
    import sys

    if dst.is_symlink():
        dst.unlink()
    elif dst.exists():  # копия от прежней версии механики
        shutil.rmtree(dst)
    mode = "симлинк"
    try:
        dst.symlink_to(src, target_is_directory=True)
    except (OSError, NotImplementedError):
        linked = False
        if sys.platform == "win32":
            try:
                import _winapi

                _winapi.CreateJunction(str(src), str(dst))
                mode, linked = "junction", True
            except OSError:
                pass
        if not linked:
            shutil.copytree(src, dst, dirs_exist_ok=True)
            mode = "копия"
    return mode


def _link_agent_dir(agent_dir: str, worktree) -> str:
    """Подключает папку инструментов к worktree БЕЗ копии. Возвращает способ."""
    src = Path(agent_dir).expanduser().resolve()
    mode = _link_src_dst(src, Path(worktree) / ".claude")
    _exclude_from_git(worktree, ".claude/")
    return mode


def _same_target(dst: Path, src: Path) -> bool:
    """dst — ссылка на ту же папку инструментов (наша, оставшаяся от обрыва)."""
    try:
        return dst.is_symlink() and dst.resolve() == src
    except OSError:
        return False


async def link_tools_for_cwd(agent_dir: str | None, cwd) -> str | None:
    """Прогон без worktree: работает в корне проекта.

    Своя папка .claude проекта не трогается — используется она. Иначе в корень
    кладётся временная ссылка на папку инструментов (скиллы, команды и их
    resources/examples видны агенту так же, как в worktree); снимается в
    unlink_tools_for_cwd после прогона. Возвращает строку для журнала прогона."""
    if not agent_dir or not cwd:
        return None
    src = Path(agent_dir).expanduser().resolve()
    root = Path(cwd)
    dst = root / ".claude"
    async with _lock:
        state = _active.setdefault(str(dst), [0, False])
        state[0] += 1
        if dst.exists() or dst.is_symlink():
            if not state[1] and not _same_target(dst, src):
                return "папка инструментов: в проекте своя .claude — используется она"
        try:
            if not (dst.exists() or dst.is_symlink()):
                mode = _link_src_dst(src, dst)
                state[1] = True
                _exclude_from_git(root, ".claude/")
            else:
                mode = "симлинк"
        except OSError as err:
            state[0] -= 1
            return f"папка инструментов не подключена: {err}"
    return f"папка инструментов подключена ({mode}): {agent_dir} → .claude"


async def unlink_tools_for_cwd(agent_dir: str | None, cwd) -> None:
    """Последний закончившийся прогон в каталоге снимает нашу временную ссылку."""
    if not agent_dir or not cwd:
        return
    dst = Path(cwd) / ".claude"
    async with _lock:
        state = _active.get(str(dst))
        if not state:
            return
        state[0] -= 1
        if state[0] > 0:
            return
        _active.pop(str(dst), None)
        if state[1] and dst.is_symlink():
            try:
                dst.unlink()
            except OSError:
                pass


def _exclude_from_git(worktree, pattern: str) -> None:
    """Прячет служебную папку из git-статуса агента (только внутри worktree)."""
    dot_git = Path(worktree) / ".git"
    try:
        if dot_git.is_file():  # linked worktree: файл «gitdir: …»
            target = dot_git.read_text(encoding="utf-8").strip()
            gitdir = Path(target.removeprefix("gitdir:").strip())
            if not gitdir.is_absolute():
                gitdir = (Path(worktree) / gitdir).resolve()
        elif dot_git.is_dir():
            gitdir = dot_git
        else:
            return
        info = gitdir / "info"
        info.mkdir(parents=True, exist_ok=True)
        exclude = info / "exclude"
        lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
        if pattern not in lines:
            lines.append(pattern)
            exclude.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass  # не критично: worst case — .claude видна в git status
