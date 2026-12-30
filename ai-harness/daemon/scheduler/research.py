"""Изыскание — тоже работа (0039).

Сторож застоя раньше видел прогресс только в коде, чеклисте и отчёте: разбор,
записанный в заметки досье, выглядел простоем, и задача уходила в блок к
человеку (AH-490, 29.12). Теперь изменение заметок — прогресс. Прогоны подряд,
где менялись только заметки или отчёт, считает notes_streak: с порога N агент
получает поручение подвести итог и перейти к правкам; если и после него
изыскание идёт дальше — блок с понятной причиной.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path

from domain.model.appeal import plural_ru

NOTES_DIRECTIVE_KEY = "daemon.notes_streak_directive"
NOTES_BLOCK_KEY = "daemon.notes_streak_block"
NOTES_DIRECTIVE_DEFAULT = 3
NOTES_BLOCK_DEFAULT = 5
_MAX_FILES = 3000


def _int(cfg, key: str, default: int) -> int:
    try:
        return max(0, int(str(cfg.get(key) or default).strip()))
    except ValueError:
        return default


def notes_limits(cfg) -> tuple[int, int]:
    """(с какого прогона «только заметки» поручение, с какого — блок); 0 — выключено."""
    return (
        _int(cfg, NOTES_DIRECTIVE_KEY, NOTES_DIRECTIVE_DEFAULT),
        _int(cfg, NOTES_BLOCK_KEY, NOTES_BLOCK_DEFAULT),
    )


def dossier_dir(project_root: str | Path, task) -> Path:
    rel = (getattr(task, "dossier_path", None) or f".harness/plans/{task.code}").strip()
    path = Path(rel)
    return path if path.is_absolute() else Path(project_root) / path


def _fingerprint(root: Path) -> str | None:
    if not root.is_dir():
        return None
    digest = hashlib.sha256()
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            full = Path(dirpath) / name
            try:
                st = full.stat()
            except OSError:
                continue
            digest.update(f"{full.relative_to(root)}|{st.st_size}|{st.st_mtime_ns}\n".encode())
            count += 1
            if count >= _MAX_FILES:
                return digest.hexdigest()
    return digest.hexdigest() if count else None


async def dossier_fingerprint(project_root: str | None, task) -> str | None:
    """Отпечаток заметок досье задачи; None — досье нет или оно пусто."""
    if not project_root:
        return None
    return await asyncio.to_thread(_fingerprint, dossier_dir(project_root, task))


def research_block_reason(streak: int) -> str:
    return (
        f"Агент {plural_ru(streak, 'прогон', 'прогона', 'прогонов')} подряд только изучает "
        "задачу и пишет заметки, а к правкам не переходит — даже после поручения подвести "
        "итог. Посмотрите его заметки в досье и последний отчёт: если план есть — верните "
        "задачу в работу с комментарием, с чего начать; если изыскание оказалось больше "
        "задачи — выделите его в отдельную задачу."
    )
