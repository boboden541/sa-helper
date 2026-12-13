"""Политика команд агента — ресурсная модель (концепт Б, 13.12.2026).

Решение принимает программа по паре (действие × ресурс), а не по строке
команды. Класс «спросить человека» для команд ликвидирован как постоянный
канал: вопрос человеку оправдан только там, где нужно РЕАЛЬНОЕ участие
(внешняя публикация, повышение привилегий), а не разрешение на очередную
техническую операцию. Осталось три вердикта:

- ALLOW — чтение чего угодно; любые операции в песке задачи (свои
  контейнеры harness-<код>, БД песка, temp, локальный git) и на локальной
  машине вне защищённых портов; установка пакетов в свой контур.
- REFUSE — живой контур конвейера (контейнеры ai-harness-*, записи через
  HTTP на защищённые порты 8000/8088/5433, запись в защищённые БД), чужой
  песок (harness-<другой код>), публикация в origin, скачивание-и-выполнение.
  Отказ = «это делает человек сам», без вопроса.
- ASK — узкий остаток: внешние сетевые записи (POST/PUT/PATCH/DELETE на
  недоверенные внешние хосты), повышение привилегий, доступ к чужим машинам
  (ssh/scp/rsync), вычисленный код (eval/exec, код из пайпа), git-переписывание
  истории, публикация пакетов.

Правила (эволюция аудита 09.12.2026 и философии согласий 13.12):

1. Явный скрипт — это данные: «curl … | python3 -c "<разбор JSON>"» — поток
   данных через фиксированный код; спрашивает только интерпретатор/оболочка,
   читающий КОД из конвейера («| sh», «| python3» без -c/-m/файла/heredoc).
2. Локальные алиасы (127.0.0.1/localhost/host.docker.internal/::1) — одна
   машина. HTTP-записи на защищённые порты (daemon.protected_ports, по
   умолчанию 8000/8088/5433) — отказ: живой трекер/стек обслуживают демон
   и человек (FNR_18: пробы на живом стеке убивают сессии); чтение —
   свободно. Порты песка 21000–29999 (daemon.command_trusted_hosts) —
   рабочая зона задачи.
3. Запись в БД клиентскими утилитами: защищённые БД (daemon.protected_dbs,
   по умолчанию 5433/ai_harness) — отказ; БД песка/стенда проекта —
   свободно (одноразовый песок, реестр qa_resource убирает следы).
4. Docker-цели: ai-harness-* — отказ (встроенные паттерны); harness-<иной
   код> — отказ (чужой песок); свой песок и нейтральные цели — свободно.
5. Настройки daemon.command_refuse / daemon.command_ask дополняют
   встроенные списки; строка с префиксом «-» УДАЛЯЕТ встроенный паттерн —
   граница редактируется владельцем без пересборки.
6. «Разрешить всегда» хранит сигнатуру (для curl — метод+хост:порт), а не
   точную строку: «-m 10» и «-m 15» одного запроса — одно согласие.
7. Рекурсивное удаление восстановимых артефактов (node_modules, dist,
   temp) — свободно; прочее rm -r — вопрос.

Режим: daemon.command_policy = enforce (по умолчанию) | off.
"""

from __future__ import annotations

import re
import shlex

ALLOW = "allow"
ASK = "ask"
REFUSE = "refuse"

MODE_ENFORCE = "enforce"
MODE_OFF = "off"

# Разрушительные действия: отказ всегда (человек делает их сам)
REFUSE_DEFAULT: tuple[str, ...] = (
    r"^(mkfs(\.\w+)?|fdisk|parted|wipefs)\b",
    r"^(shutdown|reboot|poweroff|halt|init\s+[06])\b",
    r"^dd\b.*\bof=/dev/",
    r"^>\s*/dev/(sd|hd|nvme|disk)",
    r"^git\s+push\b.*(\s--force\b|\s-f\b|\s--force-with-lease\b|\s--delete\b|\s-d\b)",
    r"^git\s+push\b.*\s:[A-Za-z0-9_./-]+\s*$",
    r"^git\s+reset\b.*--hard",
    r"^git\s+clean\b.*\s-[A-Za-z]*f",
    r"^git\s+checkout\b.*\s--\s*\.\s*$",
    r"^git\s+restore\b.*\s\.\s*$",
    r"^git\s+stash\b.*\s(drop|clear)\b.*--all",
    r"^docker\s+(system\s+prune|volume\s+(rm|prune)|container\s+prune|network\s+prune)\b",
    r"^docker\s+(rm|rmi)\b.*(\s-f\b|\s--force\b)",
    r"^docker\s+compose\b(?![^\n]*(-p|--project-name)\s+harness-).*\sdown\b.*\s-v\b",
    r"^rm\s+-[A-Za-z]*[rR][A-Za-z]*f?[A-Za-z]*\s+(/|~|\*|/\*|~/|\.\./)\s*$",
    r"^rm\s+-[A-Za-z]*f[A-Za-z]*[rR][A-Za-z]*\s+(/|~|\*|/\*|~/|\.\./)\s*$",
    r"^dropdb\b",
    r"^crontab\s+-r\b",
    r"^chmod\s+-R\s+[0-7]*[77][0-7]*\s+/\s*$",
    r"^chown\s+-R\b.*\s/\s*$",
    r"^(npm|pnpm|yarn)\s+publish\b",
    r"^psql\b.*\bDROP\s+(DATABASE|SCHEMA)\b",
    r"^(python|python3|node)\s+-c\s+.*shutil\.rmtree\(\s*['\"]?/",
    # Живой контур конвейера (FNR_18 4.1.1, инциденты 11-12.12.2026): любой
    # exec в контейнеры живого стека — был вектор мутации настроек через
    # «docker exec ai-harness-postgres psql -c "UPDATE app_setting …"»
    r"^docker\s+exec\b.*\bai-harness-(daemon|backend|frontend|postgres|litellm|adminer)\b",
    # прямые операции над контейнерами/образами живого стека — отказ даже с
    # согласия человека (легальный путь — стековая операция, исполняет демон);
    # без границы слова: имитирующее имя (ai-harness-daemon2) тоже отказ
    r"^docker\s+(kill|stop|start|restart|pause|unpause|rename|update|rm|rmi|commit|cp|create)\b"
    r".*\bai-harness-(daemon|backend|frontend|postgres|litellm|adminer)",
    # сборка/тег образа, перезаписывающего образ живого демона/бэкенда
    r"^docker\s+(build|tag)\b.*\bai-harness-(daemon|backend|frontend)\b",
    # compose без проекта задачи: без -p harness-<КОД> команда адресует живой
    # стек (песок задач — только со своим проектом, канон методологий)
    r"^docker\s+compose\s+(?![^\n]*(-p|--project-name)\s+harness-)\S",
    # процессы живого контура
    r"^(pkill|killall)\b.*\bai-harness-",
    # настройка публикации — не агентское решение (концепт Б: граница)
    r"^git\s+remote\s+(add|remove|set-url|rename)\b",
)

# Вопрос человеку — узкий остаток (концепт Б): реальное участие, не рутина
ASK_DEFAULT: tuple[str, ...] = (
    r"^git\s+filter-(branch|repo)\b",
    r"^git\s+reflog\s+expire\b",
    r"^(sudo|doas|ssh|scp|rsync|systemctl|service|launchctl)\b",
    r"^(npm|pnpm|yarn)\s+(unpublish|deprecate|owner)\b",
    r"^(eval|exec)\b",
)

# «скачать и выполнить» — отказ без вариантов
_CURL_PIPE_SHELL = re.compile(r"^(curl|wget)\b.*\|\s*(ba|z|da)?sh\b", re.S)

# запись/админ в БД через клиентские утилиты — вопрос человеку; SELECT,
# инроспекция information_schema и чтение — свободны (принцип согласий)
_DB_WRITE_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|GRANT|REVOKE|COPY|"
    r"VACUUM|REINDEX|pg_terminate_backend|pg_reload_conf|pg_drop|pg_resetwal)\b",
    re.IGNORECASE,
)

_WRAPPERS = {"nohup", "time", "nice", "env", "command"}
# значение присваивания — без пробелов или в кавычках целиком; иначе
# «PG="docker exec x psql …"» рвалось на «exec …» и давало ложный вопрос.
# [^\s"']* не съедает кавычку: бэктрекинг альтернативы ломал парсинг
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|[^\s\"']*)\s+")
_VAR_RE = re.compile(r"\$\{(\w+)\}|\$(\w+)")
_HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")

# интерпретаторы/оболочки: граница «код или данные»
_SHELLS = {"sh", "bash", "zsh", "dash", "fish", "ksh"}
_INTERPRETERS = {"python", "python3", "python3.11", "node", "deno", "bun", "ruby", "perl", "php"}
_SCRIPT_FLAGS = {"-c", "--eval", "-e", "-m", "--module", "--stdin"}

# восстановимые каталоги: rm -r разрешён — артефакт пересоздаётся сборкой/тестами
_RECYCLABLE_DIRS = frozenset(
    {
        "node_modules",
        "dist",
        "build",
        "out",
        "coverage",
        "test-results",
        "playwright-report",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".vite",
        ".turbo",
        ".next",
        ".cache",
        "htmlcov",
        ".tox",
        "snapshots",
        "test-output",
        "logs",
        "tmp",
    }
)
_RECYCLABLE_SUFFIX = (".egg-info",)
_TEMP_DIRS = ("/tmp/", "/tmp", "/var/folders/", "$TMPDIR", "${TMPDIR}", "~/tmp/")


def normalize_command(command: str) -> str:
    """Каноническая форма для сравнения и «всегда разрешать»: без лишних
    пробелов, без ведущих присваиваний переменных."""
    text = (command or "").strip()
    while True:
        m = _ASSIGN_RE.match(text)
        if not m:
            break
        text = text[m.end() :]
    return re.sub(r"\s+", " ", text)


def split_compound(command: str) -> list[str]:
    """Разбивает «a && b; c | d» на простые команды с учётом кавычек.
    Тела heredoc вырезаются ДО разбора — иначе payload разрезался на «команды»
    и ложные REFUSE/ASK приходили из текста данных."""
    return [stage for stage, _after_pipe in split_stages(command)]


def split_stages(command: str) -> list[tuple[str, bool]]:
    """Стадии команды с флагом «стадия после пайпа» (код из конвейера).
    Тела heredoc вырезаются до разбора. Текст стадии сохраняет КАВЫЧКИ:
    склейка токенов через пробел теряла границы квотённого значения —
    «PG="docker exec …"» разваливалась на присваивание+команду и давала
    ложный вердикт по обрывку «exec …»."""
    text = _blank_heredocs(command.replace("\r", ""))
    text = text.replace("\n", " ; ")
    parts: list[str] = []
    pipe_flags: list[bool] = []
    buf: list[str] = []
    last_pipe = False

    def flush():
        nonlocal last_pipe
        if "".join(buf).strip():
            parts.append("".join(buf))
            pipe_flags.append(last_pipe)
        buf.clear()
        last_pipe = False

    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in ('"', "'"):
            quote = ch
            buf.append(ch)
            i += 1
            while i < n:
                if text[i] == "\\" and quote == '"':
                    buf.append(text[i : i + 2])
                    i += 2
                    continue
                buf.append(text[i])
                if text[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        two = text[i : i + 2]
        if two in ("&&", "||"):
            flush()
            last_pipe = False
            i += 2
            continue
        if ch in ";|&":
            flush()
            last_pipe = ch == "|"
            i += 1
            continue
        buf.append(ch)
        i += 1
    flush()
    return list(zip(parts, pipe_flags, strict=False))


def _blank_heredocs(text: str) -> str:
    """Тело heredoc → пустые строки; на строке-головке остаётся маркер
    __HEREDOC__ (явный скрипт). Закрывающее слово тоже пустится."""
    if "<<" not in text:
        return text
    out: list[str] = []
    word: str | None = None
    for line in text.split("\n"):
        if word is None:
            m = _HEREDOC_RE.search(line)
            if m:
                word = m.group(2)
                out.append(line[: m.end()] + " __HEREDOC__")
            else:
                out.append(line)
            continue
        if line.strip().lstrip("-") == word:
            word = None
            out.append("")
        else:
            out.append("")
    return "\n".join(out)


def _tokens(part: str) -> list[str]:
    try:
        return shlex.split(part, posix=True)
    except ValueError:
        return part.split()


def _collect_env(part: str) -> dict[str, str]:
    """Присваивания стадии («B=http://…», PG="docker exec …") — для разворота
    $VAR в следующих стадиях. Значение может быть в кавычках с пробелами:
    shlex снимает кавычки, токен «PG=docker exec …» остаётся одним."""
    try:
        tokens = shlex.split((part or "").strip(), posix=True)
    except ValueError:
        tokens = (part or "").split()
    env: dict[str, str] = {}
    for tok in tokens:
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", tok)
        if not m:
            break
        env[m.group(1)] = m.group(2)
    return env


def _expand_vars(part: str, env: dict[str, str]) -> str:
    """$VAR и ${VAR} → значения присваиваний из предыдущих стадий той же
    команды. Неизвестная переменная остаётся как есть (доверия не будет)."""

    def repl(m: re.Match) -> str:
        name = m.group(1) or m.group(2)
        return env.get(name, m.group(0))

    return _VAR_RE.sub(repl, part)


def _rm_operands_recyclable(operands: list[str]) -> bool:
    """Все операнды rm -r — восстановимые каталоги/суффиксы или temp."""
    if not operands:
        return False
    for op in operands:
        name = op.rstrip("/").rsplit("/", 1)[-1].lower()
        if op.rstrip("/").endswith(_RECYCLABLE_SUFFIX):
            continue
        if name in _RECYCLABLE_DIRS:
            continue
        if any(op.startswith(t) for t in _TEMP_DIRS):
            continue
        return False
    return True


def _curl_method(tokens: list[str]) -> str:
    """HTTP-метод curl/wget: -X METHOD или неявные флаги данных/загрузки."""
    for i, t in enumerate(tokens):
        if t in ("-X", "--request") and i + 1 < len(tokens):
            return tokens[i + 1].upper()
    data_flags = (
        "-d",
        "--data",
        "--data-raw",
        "--data-binary",
        "--data-urlencode",
        "--json",
        "-F",
        "--form",
        "-T",
        "--upload-file",
    )
    if any(t in data_flags for t in tokens):
        return "POST"
    return "GET"


def _curl_host(tokens: list[str]) -> tuple[str, int] | None:
    """(host, port) первого http(s)/схемного адреса в curl/wget."""
    from urllib.parse import urlparse

    for t in tokens:
        if "://" not in t:
            continue
        parsed = urlparse(t)
        host = (parsed.hostname or "").lower()
        port = parsed.port
        if not host:
            continue
        if port is None:
            port = 443 if parsed.scheme == "https" else 80
        return host, port
    return None


# «локальная машина» с точки зрения агента: один и тот же стенд под разными
# именами (манифест пишет host.docker.internal, агент в команде — 127.0.0.1)
_LOCAL_HOST_ALIASES = frozenset({"localhost", "127.0.0.1", "::1", "host.docker.internal"})


def _host_trusted(host: str, port: int, trusted: frozenset[str] | set[str]) -> str | None:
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


# дефолты защищённых зон живого контура живут в домене: защита действует
# даже без настроенных ключей; «off» в настройке выключает зону сознательно
PROTECTED_PORTS_DEFAULT = "8000,8088,5433"
PROTECTED_DBS_DEFAULT = "5433/ai_harness"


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


def _docker_cross_guard(tokens: list[str], task_prefix: str | None) -> tuple[str, str] | None:
    """Чужой песок задачи — защищённая зона: docker-операции над контейнерами
    harness-<иной код> и compose -p harness-<иной код> отказываются. Свои
    контейнеры (harness-<свой код>-*) и нейтральные имена — без мнения
    (None: дальше решают встроенные списки)."""
    if not task_prefix:
        return None
    text = " ".join(tokens)
    if re.search(r"\bharness-[A-Za-z0-9_.-]+", text) is None and not re.search(
        r"(^|\s)-p\s+(--project-name\s+)?harness-", text
    ):
        return None
    # compose -p harness-<код>: чужой проект задачи — отказ
    if len(tokens) > 1 and tokens[1] == "compose":
        for i, t in enumerate(tokens[2:], start=2):
            if t in ("-p", "--project-name") and i + 1 < len(tokens):
                project = tokens[i + 1].lower()
                if project.startswith("harness-") and not _is_own_sandbox(project, task_prefix):
                    return REFUSE, "чужой песок задачи (compose -p harness-…)"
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
        if name.startswith("harness-") and not _is_own_sandbox(name, task_prefix):
            return REFUSE, f"чужой песок задачи ({name})"
    return None


def _is_own_sandbox(name: str, task_prefix: str | None) -> bool:
    """Имя контейнера/проекта — свой песок? Граница префикса обязательна:
    «harness-ah293-…» не свой для AH-29 («harness-ah29» — не префикс с чертой)."""
    if not task_prefix:
        return True  # защита чужого песка не активна (нет кода задачи)
    return name == task_prefix or name.startswith(task_prefix + "-")


def _db_protected(tokens: list[str], protected_dbs: tuple) -> bool:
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
    """Сигнатура «разрешить всегда» (концепт Б п.6): для curl/wget —
    «программа МЕТОД host:port», чтобы «-m 10» и «-m 15» одного запроса
    были одним согласием. Для прочих команд — None (точная строка)."""
    tokens = _tokens(normalize_command(command))
    if not tokens or tokens[0].rsplit("/", 1)[-1].lower() not in ("curl", "wget"):
        return None
    method = _curl_method(tokens)
    host_port = _curl_host(tokens)
    if host_port is None:
        return None
    return f"{tokens[0].lower()} {method} {host_port[0]}:{host_port[1]}"


def classify_simple(
    part: str,
    refuse: tuple[str, ...],
    ask: tuple[str, ...],
    trusted_hosts: frozenset[str] | set[str] = frozenset(),
    stdin_script_ok: bool = False,
    from_pipe: bool = False,
    task_prefix: str | None = None,
    protected_ports: frozenset[int] | set[int] = frozenset(),
    protected_dbs: tuple = (),
) -> tuple[str, str]:
    """Решение по одной простой команде (стадия конвейера без |): (вердикт, причина).
    stdin_script_ok — стадия питает stdin явно-скриптовым heredoc.
    Ресурсные зоны (концепт Б): task_prefix — «harness-<код>» своего песка,
    protected_ports — порты живого контура, protected_dbs — его БД."""
    text = normalize_command(part)
    if not text:
        return ALLOW, ""
    tokens = _tokens(text)
    while tokens and tokens[0] in _WRAPPERS:
        tokens = tokens[1:]
        while tokens and tokens[0].startswith("-"):
            if tokens[0] in ("-n", "-P", "-I", "-s", "-d", "-E", "-e"):
                tokens = tokens[1:]
            tokens = tokens[1:]
    if not tokens:
        return ALLOW, ""
    program = tokens[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    # docker: чужой песок — защищённая зона (свои контейнеры — рабочая зона);
    # guard с мнением побеждает, иначе решают встроенные списки ниже
    if program == "docker":
        guard = _docker_cross_guard(tokens, task_prefix)
        if guard is not None:
            return guard
    # повышение привилегий: всегда вопрос человеку, а вложенная команда
    # оценивается сама и побеждает строгий вердикт (sudo rm -rf / — отказ)
    if program in ("sudo", "doas") and len(tokens) > 1:
        inner_verdict, inner_reason = decide_command(
            " ".join(tokens[1:]),
            refuse,
            ask,
            trusted_hosts=trusted_hosts,
            task_prefix=task_prefix,
            protected_ports=protected_ports,
            protected_dbs=protected_dbs,
        )
        rank = {ALLOW: 0, ASK: 1, REFUSE: 2}
        if rank[inner_verdict] >= rank[ASK]:
            return inner_verdict, f"под {program}: {inner_reason}"
        return ASK, f"{program}: повышение привилегий — нужно согласие человека"
    # shell-обёртки: решение принимает вложенная команда
    if program in _SHELLS and "-c" in tokens:
        inner = " ".join(tokens[tokens.index("-c") + 1 :]).strip().strip("'\"")
        verdict, reason = decide_command(
            inner,
            refuse=refuse,
            ask=ask,
            trusted_hosts=trusted_hosts,
            task_prefix=task_prefix,
            protected_ports=protected_ports,
            protected_dbs=protected_dbs,
        )
        return verdict, (f"внутри {program} -c: {reason}" if reason else "")
    if program == "xargs" and len(tokens) > 1:
        # поток данных в аргументы вложенной команды; опасен только
        # «код из stdin» (xargs sh) и rm с неизвестными операндами
        inner_program = tokens[1].rsplit("/", 1)[-1].lower()
        if inner_program in _SHELLS or inner_program in _INTERPRETERS:
            return ASK, "xargs передаёт аргументы оболочке/интерпретатору"
        if inner_program == "rm":
            return ASK, "xargs rm: операнды неизвестны заранее"
        return classify_simple(
            " ".join(tokens[1:]),
            refuse,
            ask,
            trusted_hosts,
            stdin_script_ok=False,
            task_prefix=task_prefix,
            protected_ports=protected_ports,
            protected_dbs=protected_dbs,
        )
    body = program + " " + " ".join(tokens[1:])
    for pattern in refuse:
        if re.search(pattern, body):
            return REFUSE, f"{program}: разрушительная команда"
    if program in _INTERPRETERS or program in _SHELLS:
        # явный скрипт (-c/-m/файл/heredoc/аргумент) — тот же вердикт, что у
        # автономной команды: код фиксирован и виден. ASK только когда код
        # приходит ИЗ ПАЙПА (| sh, | python3): автономный вызов (--version,
        # REPL) безвреден и был разрешён прежней политикой — паритет
        explicit = (
            stdin_script_ok
            or any(t in _SCRIPT_FLAGS for t in tokens)
            or any(t not in ("-",) and not t.startswith("-") for t in tokens[1:])
        )
        if not explicit and from_pipe:
            return ASK, f"{program} читает код из stdin конвейера"
        return ALLOW, ""
    if program in ("curl", "wget"):
        method = _curl_method(tokens)
        host_port = _curl_host(tokens)
        if host_port is not None and host_port[0] in _LOCAL_HOST_ALIASES:
            if host_port[1] in (protected_ports or frozenset()) and method != "GET":
                return REFUSE, (
                    f"запись в живой контур конвейера :{host_port[1]} — "
                    "его обслуживают демон и человек (FNR_18)"
                )
            # локальная машина — рабочая зона: песок задачи, превью, стенды
            return ALLOW, f"локальный ресурс {host_port[0]}:{host_port[1]}"
        if host_port is not None:
            trust = _host_trusted(host_port[0], host_port[1], trusted_hosts)
            if trust in ("exact", "range"):
                return ALLOW, f"доверенный хост {host_port[0]}:{host_port[1]}"
        if method == "GET":
            return ALLOW, ""
        # внешняя запись/публикация — реальное участие человека
        return ASK, f"{method} на внешний хост — нужно согласие человека"
    if program == "rm" and any(t.startswith("-") and re.search(r"[rR]", t[1:]) for t in tokens[1:]):
        operands = [t for t in tokens[1:] if not t.startswith("-")]
        if _rm_operands_recyclable(operands):
            return ALLOW, "рекурсивное удаление восстановимых артефактов"
        return ASK, "rm -r: не восстановимые операнды"
    if program in ("chmod", "chown"):
        # права в контуре задачи — техническая операция; системные
        # «chmod -R 777 /» уже отказаны refuse-паттернами выше
        return ALLOW, "chmod/chown в контуре задачи"
    if program == "git" and len(tokens) > 1 and tokens[1] == "push":
        # пуш агенту не нужен вовсе (решение владельца 11.12.2026): ветки
        # задач живут локально, публикацию и слияние в origin выполняет
        # человек. force/удаление уже отказаны refuse-паттернами выше.
        refs = [t for t in tokens[2:] if not t.startswith("-")]
        if (
            refs
            and refs[0] not in ("--",)
            and "/" not in refs[0]
            and not any(c in refs[0] for c in ":.")
        ):
            refs = refs[1:]  # первый аргумент — имя remote (origin и т.п.)
        targets = [r.split(":", 1)[1] if ":" in r else r for r in refs]
        if any(t in ("main", "master", "refs/heads/main", "refs/heads/master") for t in targets):
            return REFUSE, "публикация основной ветки — не агентское решение"
        return REFUSE, "пуш выполняет владелец — агенты держат ветки задач локально"
    # DB-клиенты (концепт Б п.3): чтение — свободно везде; запись в
    # защищённую БД конвейера — отказ (её обслуживает демон); запись в БД
    # песка/стенда проекта — свободно (одноразовый песок).
    if program in ("psql", "mysql", "mongo", "mongosh", "redis-cli"):
        if _DB_WRITE_RE.search(body):
            if _db_protected(tokens, protected_dbs):
                return REFUSE, (f"{program}: запись в живую БД конвейера — её обслуживает демон")
            return ALLOW, f"{program}: запись в БД вне защищённых (песок/стенд)"
        return ALLOW, ""
    for pattern in ask:
        if re.search(pattern, body):
            return ASK, f"{program}: рискованная команда — нужно согласие человека"
    return ALLOW, ""


def decide_command(
    command: str,
    refuse: tuple[str, ...] = REFUSE_DEFAULT,
    ask: tuple[str, ...] = ASK_DEFAULT,
    trusted_hosts: frozenset[str] | set[str] = frozenset(),
    task_prefix: str | None = None,
    protected_ports: frozenset[int] | set[int] = frozenset(),
    protected_dbs: tuple = (),
) -> tuple[str, str]:
    """Решение по команде целиком: строгий из стадий (refuse > ask > allow).
    Присваивания переменных разворачиваются в следующих стадиях («B=http://…;
    curl "$B/x"») и в подстановках («X=$(curl "$B/…")» — $(…) оценивается в
    момент своей стадии, с уже накопленными присваиваниями). Тела heredoc не
    анализируются как команды; heredoc-стадия считается явно-скриптовой для
    интерпретатора/оболочки. Содержимое подстановок (`…` / $(…)) оценивается
    той же политикой — read-only подстановки не спрашивают, разрушительные
    отказывают."""
    if _CURL_PIPE_SHELL.search((command or "").strip()):
        return REFUSE, "скачивание и выполнение скрипта из сети одной командой"
    stripped, inners = _split_substitutions(command or "")
    rank = {ALLOW: 0, ASK: 1, REFUSE: 2}
    verdict, reason = ALLOW, ""
    env: dict[str, str] = {}
    seen = 0  # оболочка вычисляет $(…) в момент исполнения стадии, с
    # присваиваниями предыдущих («B=http://…; X=$(curl "$B/…")» — запрос
    # оценивается по разёрнутому хосту, а не по «неизвестному» $B)
    for stage, after_pipe in split_stages(stripped):
        for _ in range(stage.count("_SUB_")):
            if seen >= len(inners):
                break
            v, r = decide_command(
                _expand_vars(inners[seen], env),
                refuse,
                ask,
                trusted_hosts=trusted_hosts,
                task_prefix=task_prefix,
                protected_ports=protected_ports,
                protected_dbs=protected_dbs,
            )
            seen += 1
            if rank[v] > rank[verdict]:
                verdict, reason = v, r
            if verdict == REFUSE:
                return verdict, reason
        v, r = _classify_stage(
            stage,
            refuse,
            ask,
            trusted_hosts,
            env,
            from_pipe=after_pipe,
            task_prefix=task_prefix,
            protected_ports=protected_ports,
            protected_dbs=protected_dbs,
        )
        if rank[v] > rank[verdict]:
            verdict, reason = v, r
        if verdict == REFUSE:
            break
        env.update(_collect_env(stage))
    # подстановки, чьи плейсхолдеры вырезаны вместе с heredoc-телом (внутри
    # «<< EOF … EOF»), стадий не увидели — оцениваются с накопленным env
    for inner in inners[seen:]:
        v, r = decide_command(
            _expand_vars(inner, env),
            refuse,
            ask,
            trusted_hosts=trusted_hosts,
            task_prefix=task_prefix,
            protected_ports=protected_ports,
            protected_dbs=protected_dbs,
        )
        if rank[v] > rank[verdict]:
            verdict, reason = v, r
        if verdict == REFUSE:
            break
    return verdict, reason


def _split_substitutions(text: str) -> tuple[str, list[str]]:
    """`…` и $(…) → плейсхолдер _SUB_ в тексте + список внутренностей
    (первый уровень вложенности). Детект по сырому тексту: normalize съедает
    «RESP=$(…» как присваивание."""
    if "`" not in text and "$(" not in text:
        return text, []
    out: list[str] = []
    inners: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "`":
            j = text.find("`", i + 1)
            if j == -1:
                out.append(text[i:])
                break
            inners.append(text[i + 1 : j])
            out.append(" _SUB_ ")
            i = j + 1
            continue
        if text.startswith("$(", i):
            depth, j = 1, i + 2
            while j < len(text) and depth:
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                j += 1
            inners.append(text[i + 2 : j - 1])
            out.append(" _SUB_ ")
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out), inners


def _classify_stage(
    stage: str,
    refuse: tuple[str, ...],
    ask: tuple[str, ...],
    trusted_hosts,
    env: dict[str, str],
    from_pipe: bool = False,
    task_prefix: str | None = None,
    protected_ports=frozenset(),
    protected_dbs: tuple = (),
) -> tuple[str, str]:
    expanded = _expand_vars(stage, env)
    stdin_script_ok = "__HEREDOC__" in expanded
    expanded = expanded.replace("__HEREDOC__", "")
    return classify_simple(
        expanded,
        refuse,
        ask,
        trusted_hosts,
        stdin_script_ok=stdin_script_ok,
        from_pipe=from_pipe,
        task_prefix=task_prefix,
        protected_ports=protected_ports,
        protected_dbs=protected_dbs,
    )


def policy_from_settings(
    cfg: dict[str, str],
    allowed_commands: list[str] | None = None,
    trusted_hosts: frozenset[str] | set[str] = frozenset(),
    task_code: str | None = None,
) -> dict:
    """Политика из настроек демона (app_setting): режим, списки, «всегда»,
    доверенные хосты, защищённые зоны (порты/БД живого контура), префикс
    своего песка и время ожидания согласия (для таймаута хука)."""
    mode = (cfg.get("daemon.command_policy") or MODE_ENFORCE).strip().lower()
    # настройка ДОПОЛНЯЕТ встроенные списки (FNR_18 4.1.1); строка «-…»
    # удаляет встроенный паттерн (концепт Б: граница правится владельцем
    # в настройках, без пересборки демона)
    refuse = _merge_patterns(cfg.get("daemon.command_refuse"), REFUSE_DEFAULT)
    ask = _merge_patterns(cfg.get("daemon.command_ask"), ASK_DEFAULT)
    try:
        wait_minutes = float(cfg.get("daemon.question_wait_minutes") or 15)
    except ValueError:
        wait_minutes = 15.0
    task_prefix = None
    if task_code:
        task_prefix = "harness-" + re.sub(r"[^a-z0-9]", "", str(task_code).lower())
    return {
        "mode": mode if mode in (MODE_ENFORCE, MODE_OFF) else MODE_ENFORCE,
        "refuse": refuse,
        "ask": ask,
        "allowed": [normalize_command(c) for c in (allowed_commands or []) if c.strip()],
        "trusted_hosts": frozenset(trusted_hosts),
        "task_prefix": task_prefix,
        "protected_ports": parse_protected_ports(cfg.get("daemon.protected_ports")),
        "protected_dbs": parse_protected_dbs(cfg.get("daemon.protected_dbs")),
        "wait_minutes": wait_minutes,
    }


def _merge_patterns(value: str | None, default: tuple[str, ...]) -> tuple[str, ...]:
    """Настроенный список (регулярное выражение в строке) дополняет встроенный;
    строка с префиксом «-» удаляет встроенный паттерн. Пусто — только
    встроенный. Битое выражение пропускается, чтобы не уронить хук."""
    removed: set[str] = set()
    extra: list[str] = []
    for line in (value or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("-"):
            candidate = line[1:].strip()
            try:
                re.compile(candidate)
            except re.error:
                continue
            removed.add(candidate)
            continue
        if line in default or line in extra:
            continue
        try:
            re.compile(line)
        except re.error:
            continue
        extra.append(line)
    kept = tuple(p for p in default if p not in removed)
    return kept + tuple(extra)


def decide_with_policy(command: str, policy: dict) -> tuple[str, str]:
    """Решение с учётом режима, «всегда разрешать» (точная строка или
    сигнатура), доверенных хостов и защищённых зон."""
    if policy.get("mode") == MODE_OFF:
        return ALLOW, ""
    normalized = normalize_command(command)
    allowed = set(policy.get("allowed") or [])
    if normalized and normalized in allowed:
        return ALLOW, "команда разрешена навсегда для этого проекта"
    signature = command_signature(command)
    if signature and signature in allowed:
        return ALLOW, f"разрешено навсегда по сигнатуре ({signature})"
    return decide_command(
        command,
        tuple(policy.get("refuse") or ()),
        tuple(policy.get("ask") or ()),
        trusted_hosts=policy.get("trusted_hosts") or frozenset(),
        task_prefix=policy.get("task_prefix"),
        protected_ports=policy.get("protected_ports") or frozenset(),
        protected_dbs=policy.get("protected_dbs") or (),
    )


def consent_verdict(text: str) -> tuple[bool, bool]:
    """Единый разбор ответа человека на согласие (API и демон — одна семантика):
    (allow, always). «Разрешить», «да», «yes», «allow» — разрешить;
    «всегда» в тексте — запомнить команду."""
    t = (text or "").strip().lower()
    allow = t.startswith(("разреш", "да", "yes", "allow"))
    always = "всегда" in t
    return allow, always


def describe(verdict: str) -> str:
    return {
        ALLOW: "разрешено",
        ASK: "нужно согласие человека",
        REFUSE: "отказано: разрушительная команда",
    }.get(verdict, verdict)
