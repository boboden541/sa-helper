"""«Всегда разрешать» для команд агента: список на проект в app_setting
(ключ policy.allowed_commands:<project_id>, JSON). Пишет API (ответ человека
«разрешить всегда»), читают демон (политика хука) и карточка."""

from __future__ import annotations

import json

import sqlalchemy as sa
from repository.models import AppSetting

KEY_PREFIX = "policy.allowed_commands"
MAX_ITEMS = 500


def _key(project_id) -> str:
    return f"{KEY_PREFIX}:{project_id}"


def allowed_commands_sync(value: str | None) -> list[str]:
    try:
        items = json.loads(value) if value else []
    except ValueError:
        return []
    return [str(x) for x in items if isinstance(x, str)] if isinstance(items, list) else []


async def allowed_commands(session, project_id) -> list[str]:
    row = (
        await session.execute(sa.select(AppSetting.value).where(AppSetting.key == _key(project_id)))
    ).scalar_one_or_none()
    return allowed_commands_sync(row)


async def remember_command(session, project_id, command: str) -> bool:
    """Хранит и точную нормализованную команду, и сигнатуру (концепт Б п.6):
    для curl/wget сигнатура «программа МЕТОД host:port» делает «-m 10» и
    «-m 15» одного запроса одним согласием."""
    from daemon.command_policy import command_signature, normalize_command

    normalized = normalize_command(command)
    signature = command_signature(command)
    if not normalized and not signature:
        return False
    items = await allowed_commands(session, project_id)
    fresh = False
    for entry in (normalized, signature):
        if entry and entry not in items:
            items.append(entry)
            fresh = True
    if not fresh:
        return False
    await _write(session, project_id, items)
    return True


async def forget_command(session, project_id, command: str) -> bool:
    from daemon.command_policy import command_signature, normalize_command

    normalized = normalize_command(command)
    signature = command_signature(command)
    items = await allowed_commands(session, project_id)
    doomed = {e for e in (normalized, signature) if e and e in items}
    if not doomed:
        return False
    items[:] = [x for x in items if x not in doomed]
    await _write(session, project_id, items)
    return True


async def _write(session, project_id, items: list[str]) -> None:
    value = json.dumps(items[:MAX_ITEMS], ensure_ascii=False)
    row = (
        await session.execute(sa.select(AppSetting).where(AppSetting.key == _key(project_id)))
    ).scalar_one_or_none()
    if row is None:
        session.add(AppSetting(key=_key(project_id), value=value))
    else:
        row.value = value
