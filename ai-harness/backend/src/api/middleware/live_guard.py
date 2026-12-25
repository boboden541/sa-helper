"""Охрана живого конвейера от записей из агентской зоны (решение владельца
25.12.2026, ночь AH-384: e2e агента 7 раз опубликовал схему статусов живого
трекера через preview-прокси на :8000).

Политика команд ловит curl, но не браузерные тесты и прокси — поэтому граница
здесь, на входе бэкенда: мутирующие запросы /api/v1/* с адреса контейнера
демона (там работают агенты и их браузеры) отклоняются 403 с объяснением.
Человек ходит через nginx фронтенда или с хоста — его адреса другие.
Узел моста /v1/* (SDK-трафик агентов) — не /api/v1, не затрагивается.

Включение: HARNESS_LIVE_GUARD=1 (живой стек; стенды задач и песок — 0).
Адреса демона резолвятся по имени сервиса (HARNESS_AGENT_HOSTS, по умолчанию
«daemon»), кэшируются на минуту — пересоздание контейнера меняет IP."""

from __future__ import annotations

import os
import socket
import time

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

_MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_CACHE: dict[str, tuple[float, frozenset[str]]] = {}
_TTL = 60.0

MESSAGE = (
    "Запись в живой конвейер из агентской зоны запрещена: живой трекер "
    "обслуживают демон и человек. Проверяй на стенде задачи (адреса — в "
    "контексте прогона) — там можно всё."
)


def guard_enabled() -> bool:
    return str(os.getenv("HARNESS_LIVE_GUARD", "0")).strip().lower() in ("1", "true", "on")


def agent_addresses() -> frozenset[str]:
    hosts = os.getenv("HARNESS_AGENT_HOSTS", "daemon")
    now = time.monotonic()
    cached = _CACHE.get(hosts)
    if cached and now - cached[0] < _TTL:
        return cached[1]
    found: set[str] = set()
    for name in (h.strip() for h in hosts.split(",") if h.strip()):
        try:
            for info in socket.getaddrinfo(name, None):
                found.add(str(info[4][0]))
        except OSError:
            continue
    addrs = frozenset(found)
    _CACHE[hosts] = (now, addrs)
    return addrs


def is_agent_write(method: str, path: str, client_host: str | None) -> bool:
    if method.upper() not in _MUTATING or not path.startswith("/api/v1/"):
        return False
    return bool(client_host) and client_host in agent_addresses()


class LiveGuardMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        client = request.client.host if request.client else None
        if guard_enabled() and is_agent_write(request.method, request.url.path, client):
            return JSONResponse(
                status_code=403,
                content={"message": MESSAGE, "techDetail": f"live_guard: {client}"},
            )
        return await call_next(request)
