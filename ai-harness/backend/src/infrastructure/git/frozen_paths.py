"""Замороженные пути ветки-цели (СТ FNR-22 4.2.4 п.4): вливание задачи, которая
меняет каталог проверок приёмки истории, не выполняется — проверку меняет
только задача «Проверки приёмки». Дельта задачи считается от общей базы с
целью (target...branch): принесённое догоном из ветки истории — не её правка.
Задача догона базы приносит в историю саму базу: пути, совпадающие с базой
(same_as), её правкой не считаются.
"""

from __future__ import annotations

from pathlib import Path

from infrastructure.git.worktree import GitError, MergeConflict, _git


class FrozenPathChange(MergeConflict):
    """Вливание меняет замороженные пути. note — готовый текст для задачи
    (возврат разработчику, хроника «Вливание остановлено: …»)."""

    def __init__(self, message: str, files: list[str], note: str) -> None:
        super().__init__(message, files)
        self.note = note


async def find_frozen_changes(
    root: Path, branch: str, target: str, frozen: tuple[str, ...], same_as: str | None = None
) -> list[str]:
    if not frozen:
        return []
    try:
        out = await _git(["diff", "--name-only", f"{target}...{branch}"], cwd=root)
    except GitError:
        return []  # дельту не посчитать — решает обычное вливание и его защита
    prefixes = tuple(p.rstrip("/") + "/" for p in frozen)
    files = sorted(f for f in (ln.strip() for ln in out.splitlines()) if f.startswith(prefixes))
    if files and same_as:
        try:
            differ = await _git(["diff", "--name-only", same_as, branch, "--", *files], cwd=root)
        except GitError:
            return files
        keep = {ln.strip() for ln in differ.splitlines() if ln.strip()}
        files = [f for f in files if f in keep]
    return files


async def check_frozen_paths(root: Path, branch: str, target: str, cfg) -> None:
    """Шаг вливания: правка замороженных путей → FrozenPathChange."""
    frozen = tuple(getattr(cfg, "frozen_paths", ()) or ())
    same_as = getattr(cfg, "frozen_same_as", None)
    files = await find_frozen_changes(root, branch, target, frozen, same_as)
    if not files:
        return
    listing = "\n".join(f"- {f}" for f in files[:30])
    more = f"\n- … и ещё {len(files) - 30}" if len(files) > 30 else ""
    note = (
        f"Вливание остановлено: {branch} меняет проверки приёмки истории "
        f"(файлов {len(files)}).\n{listing}{more}\n"
        "Проверки приёмки меняет только задача «Проверки приёмки» (СТ FNR-22 4.2.4). "
        f"Разработчику: верни файлы из ветки истории (git checkout {target} -- <путь> или "
        f"git restore --source={target} --staged --worktree <путь>), добавленные тобой — "
        "удали (git rm <путь>), закоммить и сдай заново. Если проверка неверна — опиши это "
        "в отчёте."
    )
    raise FrozenPathChange(
        f"Вливание остановлено: {branch} меняет проверки приёмки ({', '.join(files[:5])})",
        files,
        note,
    )
