"""Охрана живого конвейера от записей из агентской зоны (решение владельца
25.12.2026, ночь AH-384: e2e агента 7 раз опубликовал схему статусов живого
трекера через preview-прокси на :8000).

Политика команд ловит curl, но не браузерные тесты и прокси — поэтому граница
здесь, на входе бэкенда. Мутирующий запрос /api/v1/* пропускается, только если
он пришёл «как от человека»:

- адрес клиента — не контейнер демона (агенты и их браузеры работают там);
- заголовок Host — локальный адрес хоста на человеческом порту (8000/8088) или
  без порта (nginx фронтенда передаёт $host без порта). Агентские пути выглядят
  иначе: host.docker.internal / frontend / backend — имена из контейнера;
  vite preview с прокси — localhost:<порт превью>. Через host.docker.internal
  запрос приходит с адреса шлюза, как у человека, — поэтому одного IP мало
  (найдено 25.12: обход через host.docker.internal:8000 и frontend:80).

Узел моста /v1/* (SDK-трафик агентов) — не /api/v1, не затрагивается.
Включение: HARNESS_LIVE_GUARD=1 (живой стек; стенды задач и песок — 0).
HARNESS_AGENT_HOSTS — имена сервисов агентов (по умолчанию «daemon»),
HARNESS_HUMAN_HOSTS / HARNESS_HUMAN_PORTS — адреса и порты человека."""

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


def _split_host(value: str) -> tuple[str, str]:
    value = (value or "").strip().lower()
    if value.startswith("["):  # [::1]:8000
        host, _, rest = value[1:].partition("]")
        return host, rest.lstrip(":")
    if value.count(":") == 1:
        host, _, port = value.partition(":")
        return host, port
    return value, ""


def human_host(host_header: str | None) -> bool:
    """Host — локальный адрес человека на его порту (или без порта — nginx)."""
    hosts = {
        h.strip().lower()
        for h in os.getenv("HARNESS_HUMAN_HOSTS", "localhost,127.0.0.1,::1").split(",")
        if h.strip()
    }
    ports = {
        p.strip() for p in os.getenv("HARNESS_HUMAN_PORTS", "8000,8088").split(",") if p.strip()
    }
    host, port = _split_host(host_header or "")
    return host in hosts and (port == "" or port in ports)


def is_agent_write(
    method: str, path: str, client_host: str | None, host_header: str | None = None
) -> bool:
    if method.upper() not in _MUTATING or not path.startswith("/api/v1/"):
        return False
    if client_host and client_host in agent_addresses():
        return True
    return host_header is not None and not human_host(host_header)


class LiveGuardMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        client = request.client.host if request.client else None
        host = request.headers.get("host", "")
        if guard_enabled() and is_agent_write(request.method, request.url.path, client, host):
            return JSONResponse(
                status_code=403,
                content={"message": MESSAGE, "techDetail": f"live_guard: {client} host={host}"},
            )
        return await call_next(request)
