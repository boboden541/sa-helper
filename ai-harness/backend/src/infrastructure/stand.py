"""Читатель манифеста стенда (.harness/stand.json) — единая точка доступа.

Раньше путь манифеста и разбор его сервисов повторялись в четырёх местах
(verify_stand, stand-down-гейт, контекст прогона, изолированный контекст
ревизора); политика команд добавила пятого потребителя — доверенные хосты.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlparse


def stand_path(project_path: str, repo_path: str | None = None) -> Path:
    """Путь манифеста стенда относительно корня целевого репозитория."""
    from infrastructure.paths import host_to_container, task_repo_root

    return (
        Path(host_to_container(task_repo_root(project_path, repo_path))) / ".harness" / "stand.json"
    )


def stand_health(stand_file: Path) -> str:
    """«up» / «down» / «unknown» — TCP-доступность каждого сервиса манифеста.
    Нечитаемый манифест — unknown (недетерминированная сеть не блокирует)."""
    import asyncio

    if not stand_file.exists():
        return "unknown"
    try:
        stand = json.loads(stand_file.read_text(encoding="utf-8"))
        services = stand.get("services", {})
    except Exception:  # noqa: BLE001 — нечитаемый манифест = «unknown»
        return "unknown"

    async def _check() -> str:
        status = "up"
        for _name, info in services.items():
            url = info.get("base_url") or info.get("dsn") or ""
            parsed = urlparse(url)
            if not (parsed.hostname and parsed.port):
                continue  # dsn без порта и прочие неразборчивые — пропустить
            try:
                _reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(parsed.hostname, parsed.port), timeout=3.0
                )
                writer.close()
            except Exception:  # noqa: BLE001 — любой сетевой отказ = «down»
                status = "down"
                break
        return status

    try:
        return asyncio.run(_check())
    except RuntimeError:  # цикл событий уже крутится (демон/тесты) — не ронять
        try:
            loop = asyncio.get_event_loop()
            return loop.run_until_complete(_check())
        except Exception:  # noqa: BLE001
            return "unknown"


def _is_internal_host(host: str) -> bool:
    """Манифест пишет сам агент — доверять из него можно только внутренним
    адресам: loopback, приватные сети, host.docker.internal, имена без точки
    (docker-сервисы compose). Публичные хосты — только через настройку
    daemon.command_trusted_hosts."""
    h = (host or "").lower().strip(".")
    if not h:
        return False
    if h in ("localhost", "host.docker.internal") or "." not in h:
        return True
    if h == "::1" or h.startswith("127."):
        return True
    if h.startswith("10.") or h.startswith("192.168."):
        return True
    if h.startswith("172."):
        try:
            second = int(h.split(".")[1])
        except (ValueError, IndexError):
            return False
        return 16 <= second <= 31
    return False


def stand_trusted_hosts(stand_file: Path) -> set[str]:
    """«host:port» доверенных адресов манифеста: base_url/dsn сервисов,
    отфильтрованные по _is_internal_host и обязательно с портом."""
    hosts: set[str] = set()
    if not stand_file.exists():
        return hosts
    try:
        stand = json.loads(stand_file.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — нечитаемый манифест: доверять нечему
        return hosts
    for info in stand.get("services", {}).values():
        url = info.get("base_url") or info.get("dsn") or ""
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if not host or parsed.port is None:
            continue
        if not _is_internal_host(host):
            continue
        hosts.add(f"{host}:{parsed.port}")
    return hosts


def settings_trusted_hosts(value: str | None) -> set[str]:
    """Настройка daemon.command_trusted_hosts: «host:port» через запятую/перевод
    строки. Владелец сознательно вписывает адрес — фильтр внутренности не нужен."""
    import re

    out: set[str] = set()
    for chunk in re.split(r"[,\n]", value or ""):
        item = chunk.strip().lower().rstrip("/")
        if item and ":" in item:
            out.add(item)
    return out
