"""Ресурсные зоны политики команд (концепт Б): защищённые порты/БД живого
контура, доверенные хосты и диапазоны песка, гарды чужого песка задачи.
Чистый слой поверх парсинга — без вердиктов конвейера."""

from __future__ import annotations

import re

from domain.verification.command_parse import (
    curl_host,
    curl_method,
    normalize_command,
    tokens,
)

# «локальная машина» с точки зрения агента: один и тот же стенд под разными
# именами (манифест пишет host.docker.internal, агент в команде — 127.0.0.1)
_LOCAL_HOST_ALIASES = frozenset({"localhost", "127.0.0.1", "::1", "host.docker.internal"})

# дефолты защищённых зон живого контура живут в домене: защита действует
# даже без настроенных ключей; «off» в настройке выключает зону сознательно
PROTECTED_PORTS_DEFAULT = "8000,8088,5433"
PROTECTED_DBS_DEFAULT = "5433/ai_harness"


def host_trusted(host: str, port: int, trusted: frozenset[str] | set[str]) -> str | None:
    """Вид сопоставления «host:port» с доверием: «exact» (точный адрес из
    манифеста/настройки) или «range» (диапазон «host:lo-hi» — FNR_18:
    песочницы берут случайный порт из 21000–29999 — каждая новая песочница
    не должна спрашивать человека). Диапазон — только на том же хосте;
    loopback-алиасы эквивалентны друг другу."""
    h = (host or "").lower().strip(".")
    names = _LOCAL_HOST_ALIASES if h in _LOCAL_HOST_ALIASES else {h}
    for name in names:
        if f"{name}:{port}" in trusted:
            return "exact"
    for name in names:
        prefix = f"{name}:"
        for entry in trusted or ():
            if not entry.startswith(prefix):
                continue
            rest = entry[len(prefix) :]
            if "-" in rest:
                try:
                    lo, hi = (int(x) for x in rest.split("-", 1))
                except ValueError:
                    continue
                if lo <= port <= hi:
                    return "range"
    return None


def parse_protected_ports(value: str | None) -> frozenset[int]:
    """daemon.protected_ports: «8000,8088,5433» — HTTP-записи на локальные
    алиасы с этими портами отказываются: живой контур обслуживают демон и
    человек (FNR_18). Чтение — свободно. Пусто/нет ключа — дефолт, «off» —
    зона снята владельцем сознательно."""
    text = (value or "").strip()
    if text.lower() in ("off", "0"):
        return frozenset()
    if not text:
        text = PROTECTED_PORTS_DEFAULT
    out: set[int] = set()
    for chunk in re.split(r"[,\s]+", text):
        chunk = chunk.strip()
        if chunk.isdigit():
            out.add(int(chunk))
    return frozenset(out)


def parse_protected_dbs(value: str | None) -> tuple:
    """daemon.protected_dbs: записи вида «host:port/db» или «port/db»
    (host нет — совпадение по любому хосту). По умолчанию «5433/ai_harness» —
    живая БД конвейера; запись в неё клиентскими утилитами отказывается.
    «off» — зона снята владельцем сознательно."""
    text = (value or "").strip()
    if text.lower() in ("off", "0"):
        return ()
    if not text:
        text = PROTECTED_DBS_DEFAULT
    out = []
    for chunk in re.split(r"[,\n]+", text):
        chunk = chunk.strip().lower()
        if not chunk or "/" not in chunk:
            continue
        head, _, db = chunk.rpartition("/")
        host: str | None = None
        if ":" in head:
            host, _, port = head.rpartition(":")
            host = host.strip(".") or None
        else:
            port = head
        if port.isdigit() and db:
            out.append((host, int(port), db))
    return tuple(out)


def is_own_sandbox(name: str, task_prefix: str | None) -> bool:
    """Имя контейнера/проекта — свой песок? Граница префикса обязательна:
    «harness-ah293-…» не свой для AH-29 («harness-ah29» — не префикс с чертой)."""
    if not task_prefix:
        return True  # защита чужого песка не активна (нет кода задачи)
    return name == task_prefix or name.startswith(task_prefix + "-")


def docker_cross_guard(tokens: list[str], task_prefix: str | None) -> tuple[str, str] | None:
    """Чужой песок задачи — защищённая зона: docker-операции над контейнерами
    harness-<иной код> и compose -p harness-<иной код> отказываются. Свои
    контейнеры (harness-<свой код>-*) и нейтральные имена — без мнения
    (None: дальше решают встроенные списки)."""
    if not task_prefix:
        return None
    text = " ".join(tokens)
    if re.search(r"\bharness-[A-Za-z0-9_.-]+", text) is None:
        return None
    # compose -p harness-<код>: чужой проект задачи — отказ
    if len(tokens) > 1 and tokens[1] == "compose":
        for i, t in enumerate(tokens[2:], start=2):
            if t in ("-p", "--project-name") and i + 1 < len(tokens):
                project = tokens[i + 1].lower()
                if project.startswith("harness-") and not is_own_sandbox(project, task_prefix):
                    return "refuse", "чужой песок задачи (compose -p harness-…)"
                return None
        return None
    # контейнеры/образы: имена = не-флаговые токены после подкоманды (best effort)
    names = [
        t.split(":", 1)[0].lstrip("/")
        for t in tokens[2:]
        if not t.startswith("-")
        and t
        not in (
            "exec",
            "rm",
            "rmi",
            "kill",
            "stop",
            "start",
            "restart",
            "pause",
            "unpause",
            "create",
            "run",
            "update",
            "rename",
            "commit",
            "cp",
            "attach",
            "wait",
        )
    ]
    for name in names:
        if name.startswith("harness-") and not is_own_sandbox(name, task_prefix):
            return "refuse", f"чужой песок задачи ({name})"
    return None


def db_protected(tokens: list[str], protected_dbs: tuple) -> bool:
    """Цель DB-клиента — защищённая БД конвейера? Разбираются -h/-p/-d,
    позиционное имя базы и URI-строка подключения; нет базы — не защищено."""
    host: str | None = None
    port: int | None = None
    db: str | None = None
    skip_next = False
    for i, t in enumerate(tokens[1:], start=1):
        if skip_next:
            skip_next = False
            continue
        if t.startswith("--"):
            continue
        if t in ("-h", "--host") and i + 1 < len(tokens):
            host = tokens[i + 1]
            skip_next = True
        elif t in ("-p", "-P", "--port") and i + 1 < len(tokens):
            port = int(tokens[i + 1]) if tokens[i + 1].isdigit() else None
            skip_next = True
        elif t in ("-d", "--db", "--database") and i + 1 < len(tokens):
            db = tokens[i + 1]
            skip_next = True
        elif (
            t.split("://", 1)[0]
            in (
                "postgresql",
                "postgres",
                "mysql",
                "mongodb",
                "redis",
            )
            and "://" in t
        ):
            from urllib.parse import urlparse

            parsed = urlparse(t)
            host = parsed.hostname
            port = parsed.port
            db = (parsed.path or "").lstrip("/") or None
    if db is None:
        return False
    if port is None:
        port = 5432
    host = (host or "localhost").lower().strip(".")
    for p_host, p_port, p_db in protected_dbs or ():
        if p_port != port or p_db != db.lower():
            continue
        if p_host is None:  # запись без хоста — совпадение по любому хосту
            return True
        if host == p_host:
            return True
        if host in _LOCAL_HOST_ALIASES and p_host in _LOCAL_HOST_ALIASES:
            return True
    return False


def command_signature(command: str) -> str | None:
    """Сигнатура «разрешить всегда» (концепт Б): для curl/wget —
    «программа МЕТОД host:port», чтобы «-m 10» и «-m 15» одного запроса
    были одним согласием. Для прочих команд — None (точная строка)."""
    toks = tokens(normalize_command(command))
    if not toks or toks[0].rsplit("/", 1)[-1].lower() not in ("curl", "wget"):
        return None
    method = curl_method(toks)
    host_port = curl_host(toks)
    if host_port is None:
        return None
    return f"{toks[0].lower()} {method} {host_port[0]}:{host_port[1]}"
