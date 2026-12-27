"""Ссылки на вложения в декларации проверок: {att:<имя>} (СТ FNR-22 4.3.1 п.8).

Общий контракт для проверок-команд и визуальной сверки: демон подставляет путь
текущей версии вложения и записывает в результат, по какой версии прошла
проверка."""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

ATT_REF = re.compile(r"\{att:([A-Za-z0-9][A-Za-z0-9-]{0,63})\}")


@dataclass(frozen=True)
class AttRef:
    name: str
    path: str  # путь текущей версии в хранилище, одинаковый для демона и рабочих копий
    version: int
    is_reference: bool
    inherited_from: str | None = None  # код истории, если вложение унаследовано


def att_names(text: str | None) -> set[str]:
    return set(ATT_REF.findall(text or ""))


def substitute_att(text: str, refs: dict[str, AttRef]) -> tuple[str, list[str]]:
    """Подставляет пути версий; возвращает (текст, имена без вложения)."""
    missing: list[str] = []

    def repl(m: re.Match) -> str:
        ref = refs.get(m.group(1))
        if ref is None:
            missing.append(m.group(1))
            return m.group(0)
        return ref.path

    return ATT_REF.sub(repl, text), missing


def used_versions(texts: list[str | None], refs: dict[str, AttRef]) -> dict[str, int]:
    """Версии вложений, на которые ссылаются тексты, — для записи в результат проверки."""
    names: set[str] = set()
    for t in texts:
        names |= att_names(t)
    return {n: refs[n].version for n in sorted(names) if n in refs}


async def current_attachment_refs(session: AsyncSession, task) -> dict[str, AttRef]:
    """Действующие вложения задачи и унаследованные от истории, по имени.

    Наполняет Т11 (снятие версий, хранилище); до неё вложений нет."""
    return {}
