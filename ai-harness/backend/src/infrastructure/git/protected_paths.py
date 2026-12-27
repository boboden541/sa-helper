"""Охрана защищённых путей от удаления (СТ FNR-22 4.6.6).

Рабочие копии задач видят .claude ссылкой на общую папку инструментов, и
коммиты в них иногда фиксируют файлы правил агентов удалёнными: в ветке AH-384
так «удалён» навык harness-contract. Влитая в базу ветка унесла бы правила у
всех агентов. Удаление отслеживаемого защищённого файла останавливает
вливание задачи в историю и закрывает переход истории в «Готово»; задуманное
удаление разрешает строка постановки «Удаляет: <путь>».
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass

from infrastructure.git.worktree import GitError, MergeConflict, _git

SETTING_KEY = "merge.protected_paths"
DEFAULT_PROTECTED: tuple[str, ...] = (".claude/**",)
_OFF = frozenset({"off", "false", "no", "none"})
_DELETES = re.compile(r"^[\s>*_-]*Удаляет[*_]*\s*:\s*(.+)$", re.MULTILINE | re.IGNORECASE)


def parse_patterns(raw: str | None) -> tuple[str, ...]:
    """Шаблоны из настройки: через запятую или перевод строки; пусто — по
    умолчанию .claude/**; off — охрана выключена."""
    text = (raw or "").strip()
    if not text:
        return DEFAULT_PROTECTED
    if text.lower() in _OFF:
        return ()
    return tuple(p.strip() for p in re.split(r"[,\n]", text) if p.strip())


def allowed_deletions(*texts: str | None) -> tuple[str, ...]:
    """Пути из строк постановки «Удаляет: <путь>[, <путь>]»."""
    found: list[str] = []
    for text in texts:
        for match in _DELETES.finditer(text or ""):
            for part in re.split(r"[,;]", match.group(1)):
                path = part.strip().strip("`'\"«»*_ ").rstrip("/")
                if path and path not in found:
                    found.append(path)
    return tuple(found)


def _matches(path: str, pattern: str) -> bool:
    pat = pattern.strip().rstrip("/")
    if not pat:
        return False
    if any(ch in pat for ch in "*?["):
        return fnmatch.fnmatchcase(path, pat)
    return path == pat or path.startswith(pat + "/")


def is_protected(path: str, patterns: tuple[str, ...]) -> bool:
    return any(_matches(path, p) for p in patterns)


async def _present(root, ref: str, paths: list[str]) -> set[str]:
    present: set[str] = set()
    for i in range(0, len(paths), 200):
        chunk = paths[i : i + 200]
        listed = await _git(["ls-tree", "-r", "--name-only", "-z", ref, "--", *chunk], cwd=root)
        present |= {p for p in listed.split("\x00") if p}
    return present


async def deleted_protected(
    root,
    target: str,
    branch: str,
    patterns: tuple[str, ...],
    allowed: tuple[str, ...] = (),
    absent_ok_in: str | None = None,
) -> list[str]:
    """Защищённые файлы, которые ветка удалила со своей точки ответвления и
    которые есть в цели: их удалит слияние ветки в цель (или PR истории в базу).
    Файл, удалённый и в цели, нарушением не считается; absent_ok_in — ссылка
    (база для задачи догона), удаление файла, которого нет и там, — не нарушение."""
    if not patterns:
        return []
    raw = await _git(
        ["diff", "--name-only", "--no-renames", "--diff-filter=D", "-z", f"{target}...{branch}"],
        cwd=root,
    )
    candidates = [
        p
        for p in raw.split("\x00")
        if p and is_protected(p, patterns) and not any(_matches(p, a) for a in allowed)
    ]
    keep = await _present(root, target, candidates)
    if absent_ok_in and keep:
        keep &= await _present(root, absent_ok_in, sorted(keep))
    return [p for p in candidates if p in keep]


@dataclass(frozen=True)
class ProtectedFileDeletion:
    path: str
    target: str  # ветка, из которой файл возвращается


class ProtectedPathDeletion(MergeConflict):
    """Вливание удаляет защищённые файлы: повтор бессмыслен — вернуть файлы
    должен разработчик задачи (наследник MergeConflict: точки вливания
    возвращают задачу в работу с перечнем)."""

    def __init__(self, message: str, target: str, paths: list[str]) -> None:
        super().__init__(message, sorted(paths))
        self.target = target
        self.violations = [ProtectedFileDeletion(p, target) for p in sorted(paths)]


def deletion_texts(violations: list[ProtectedFileDeletion], limit: int = 30) -> tuple[str, str]:
    """(заголовок хроники с маркером «Вливание остановлено:», полный текст)."""
    paths = [v.path for v in violations]
    target = violations[0].target if violations else "<ветка истории>"
    shown = ", ".join(paths[:3]) + ("…" if len(paths) > 3 else "")
    head = f"Вливание остановлено: задача удаляет защищённые файлы ({len(paths)}: {shown})"
    rows = [f"- {p}" for p in paths[:limit]]
    if len(paths) > limit:
        rows.append(f"- … и ещё {len(paths) - limit}")
    body = (
        f"{head}.\nУдаляемые файлы защищённых путей ({SETTING_KEY}):\n"
        + "\n".join(rows)
        + f"\nРазработчику: верни файлы из базы — `git checkout {target} -- <путь>`, затем "
        "коммит. Удаление задумано — только задачей, в постановке которой есть строка "
        "«Удаляет: <путь>»."
    )
    return head, body


async def check_protected_deletions(
    root,
    branch: str,
    target: str,
    patterns: tuple[str, ...],
    allowed: tuple[str, ...],
    absent_ok_in: str | None = None,
) -> None:
    """Шаг вливания: удаление защищённого файла → ProtectedPathDeletion."""
    try:
        paths = await deleted_protected(root, target, branch, patterns, allowed, absent_ok_in)
    except GitError as err:
        raise GitError(
            "Вливание отложено: не удалось проверить удаление защищённых файлов", err.stderr
        ) from None
    if paths:
        raise ProtectedPathDeletion(
            f"Вливание остановлено: {branch} удаляет защищённые файлы ({len(paths)})",
            target,
            paths,
        )
