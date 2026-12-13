"""Политика команд агента: безопасные проходят сами, рискованные спрашивают
человека, разрушительные отказывают с объяснением.

Решение принимает программа по разобранной команде, а не по тексту промпта.
Составная команда («a && b; c | d») разбирается на стадии с учётом кавычек и
heredoc; вердикт — строгий из стадий. Принципы (аудит 09.12.2026, шторм из
219 согласий за два дня):

1. Явный скрипт — это данные: «curl … | python3 -c "<разбор JSON>"» — поток
   данных через фиксированный код; спрашивает только интерпретатор/оболочка,
   читающий КОД из конвейера («| sh», «| python3» без -c/-m/файла/heredoc,
   «| xargs sh»). Риск определяет граница «код или данные», не наличие пайпа.
2. Доверенные хосты: адреса, которые конвейер сам вручил агенту (манифест
   стенда .harness/stand.json — только внутренние адреса, обязательно с
   портом, + настройка daemon.command_trusted_hosts); loopback-алиасы
   (127.0.0.1/localhost/host.docker.internal) — одна локальная машина.
   curl/wget GET/POST/PATCH/PUT на доверенный хост не спрашивают; DELETE
   свободен только на портах доверенного ДИАПАЗОНА «host:lo-hi» (песок задач
   21000–29999 — там нечего разрушать), а на точных адресах продуктивного
   стенда и на недоверенных хостах — вопрос человеку (принцип согласий
   13.12: вопрос только на разрушительное для продуктивного стенда).
3. Рекурсивное удаление разрешено только для восстановимых артефактов
   (node_modules, dist, …) и системного temp — остальное как прежде вопрос.
4. «Разрешить всегда» действует сразу в текущем прогоне (хук пополняет
   policy["allowed"]) и хранится на проект (usecase/settings/command_policy).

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
    r"^git\s+branch\b.*\s-D\b",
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
)

# Рискованные действия: спросить человека (публикация, сеть с записью, привилегии)
ASK_DEFAULT: tuple[str, ...] = (
    r"^git\s+(push|remote\s+(add|remove|set-url|rename)|tag\s+-d|stash\s+(drop|clear)|"
    r"branch\s+-[dD]|config\b.*--global|submodule\s+(deinit|update|--remote))\b",
    r"^rmdir\b",
    r"^docker\s+(rm|rmi|volume|system|kill|cp|network\s+rm|load|import)\b",
    r"^(sudo|chmod|chown|pkill|killall|ssh|scp|rsync|systemctl|service|launchctl)\b",
    r"^(apt|apt-get|yum|dnf|brew|pacman)\b",
    r"^pip3?\s+uninstall\b",
    r"^(npm|pnpm|yarn)\s+(unpublish|deprecate|owner)\b",
    r"^(psql|mysql|mongo|mongosh|redis-cli)\b",
    r"^(eval|exec)\b",
    r"^git\s+gc\b",
    r"^git\s+filter-(branch|repo)\b",
    r"^git\s+reflog\s+expire\b",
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
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*\s+")
_ASSIGN_ONLY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(\S*)$")
_OPERATORS = {"&&", "||", ";", "|", "&"}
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


def _shell_tokens(text: str) -> list[str]:
    """Токены оболочки: операторы (&& || ; | &) — отдельные токены, «;» внутри
    кавычек остаётся в слове (python -c "…; …")."""
    lex = shlex.shlex(text, posix=True, punctuation_chars="();<>|&;")
    lex.whitespace_split = True
    lex.commenters = ""
    return list(lex)


def split_compound(command: str) -> list[str]:
    """Разбивает «a && b; c | d» на простые команды с учётом кавычек.
    Тела heredoc вырезаются ДО разбора — иначе payload разрезался на «команды»
    и ложные REFUSE/ASK приходили из текста данных."""
    return [stage for stage, _after_pipe in split_stages(command)]


def split_stages(command: str) -> list[tuple[str, bool]]:
    """Стадии команды с флагом «стадия после пайпа» (код из конвейера).
    Тела heredoc вырезаются до разбора; кавычки учитываются."""
    text = _blank_heredocs(command.replace("\r", ""))
    text = text.replace("\n", " ; ")
    try:
        tokens = _shell_tokens(text)
    except ValueError:
        parts = re.split(r"&&|\|\||;|(?<!\|)\|(?!\|)", text)
        return [(p.strip(), False) for p in parts if p.strip()]
    parts: list[list[str]] = [[]]
    pipe_flags: list[bool] = [False]
    for tok in tokens:
        if tok in _OPERATORS:
            parts.append([])
            pipe_flags.append(tok == "|")
        else:
            parts[-1].append(tok)
    return [(" ".join(p), pipe_flags[i]) for i, p in enumerate(parts) if p]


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
    """Присваивания стадии («B=http://…») — для разворота $VAR в следующих."""
    text = normalize_command(part)
    m = _ASSIGN_ONLY_RE.match(text)
    return {m.group(1): m.group(2).strip("'\"")} if m else {}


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


def classify_simple(
    part: str,
    refuse: tuple[str, ...],
    ask: tuple[str, ...],
    trusted_hosts: frozenset[str] | set[str] = frozenset(),
    stdin_script_ok: bool = False,
    from_pipe: bool = False,
) -> tuple[str, str]:
    """Решение по одной простой команде (стадия конвейера без |): (вердикт, причина).
    stdin_script_ok — стадия питает stdin явно-скриптовым heredoc."""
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
    # повышение привилегий: всегда вопрос человеку, а вложенная команда
    # оценивается сама и побеждает строгий вердикт (sudo rm -rf / — отказ)
    if program in ("sudo", "doas") and len(tokens) > 1:
        inner_verdict, inner_reason = decide_command(
            " ".join(tokens[1:]), refuse, ask, trusted_hosts=trusted_hosts
        )
        rank = {ALLOW: 0, ASK: 1, REFUSE: 2}
        if rank[inner_verdict] >= rank[ASK]:
            return inner_verdict, f"под {program}: {inner_reason}"
        return ASK, f"{program}: повышение привилегий — нужно согласие человека"
    # shell-обёртки: решение принимает вложенная команда
    if program in _SHELLS and "-c" in tokens:
        inner = " ".join(tokens[tokens.index("-c") + 1 :]).strip().strip("'\"")
        verdict, reason = decide_command(inner, refuse=refuse, ask=ask, trusted_hosts=trusted_hosts)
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
            " ".join(tokens[1:]), refuse, ask, trusted_hosts, stdin_script_ok=False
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
        trust = (
            _host_trusted(host_port[0], host_port[1], trusted_hosts)
            if host_port is not None
            else None
        )
        if trust == "range":
            # порты доверенного диапазона — одноразовый песок задачи (FNR_18):
            # разрушать там нечего, даже DELETE — технический вызов проб
            return ALLOW, f"доверенный диапазон песочниц {host_port[0]}:{host_port[1]}"
        if method == "DELETE":
            # точный адрес продуктивного стенда или недоверенный хост:
            # удаляются живые данные — вопрос человеку
            return ASK, "curl/wget DELETE — нужно согласие человека"
        if trust == "exact":
            return ALLOW, f"доверенный хост стенда {host_port[0]}:{host_port[1]}"
        if method in ("POST", "PUT", "PATCH"):
            return ASK, f"{method}-запрос на недоверенный хост"
        return ALLOW, ""
    if program == "rm" and any(t.startswith("-") and re.search(r"[rR]", t[1:]) for t in tokens[1:]):
        operands = [t for t in tokens[1:] if not t.startswith("-")]
        if _rm_operands_recyclable(operands):
            return ALLOW, "рекурсивное удаление восстановимых артефактов"
        return ASK, "rm -r: не восстановимые операнды"
    if program in ("chmod", "chown"):
        # права на свои скрипты проб — техническая операция QA (принцип
        # согласий 13.12.2026: «chmod +x /tmp/probe.sh» не должен ждать
        # человека); системные/абсолютные вне temp — по-прежнему вопрос
        operands = [t for t in tokens[1:] if not t.startswith("-")]
        if operands and all(
            o.startswith(("/tmp/", "./", "../")) or not o.startswith("/") for o in operands
        ):
            return ALLOW, "chmod/chown во temp/относительных путях песка"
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
    # DB-клиенты (принцип согласий 13.12.2026: чтение — свободно, запись —
    # вопрос человеку): инроспекция схем и SELECT — рутина QA-проб; запись,
    # DDL и админ-функции — сознательное действие. Живая БД не выделяется
    # портом: запись в ЛЮБУЮ базу агент делает осознанно.
    if program in ("psql", "mysql", "mongosh", "redis-cli"):
        if _DB_WRITE_RE.search(body):
            return ASK, f"{program}: запись/админ в БД — нужно согласие человека"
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
                _expand_vars(inners[seen], env), refuse, ask, trusted_hosts=trusted_hosts
            )
            seen += 1
            if rank[v] > rank[verdict]:
                verdict, reason = v, r
            if verdict == REFUSE:
                return verdict, reason
        v, r = _classify_stage(stage, refuse, ask, trusted_hosts, env, from_pipe=after_pipe)
        if rank[v] > rank[verdict]:
            verdict, reason = v, r
        if verdict == REFUSE:
            break
        env.update(_collect_env(stage))
    # подстановки, чьи плейсхолдеры вырезаны вместе с heredoc-телом (внутри
    # «<< EOF … EOF»), стадий не увидели — оцениваются с накопленным env
    for inner in inners[seen:]:
        v, r = decide_command(_expand_vars(inner, env), refuse, ask, trusted_hosts=trusted_hosts)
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
    )


def policy_from_settings(
    cfg: dict[str, str],
    allowed_commands: list[str] | None = None,
    trusted_hosts: frozenset[str] | set[str] = frozenset(),
) -> dict:
    """Политика из настроек демона (app_setting): режим, списки, «всегда»,
    доверенные хосты и время ожидания согласия (для таймаута хука)."""
    mode = (cfg.get("daemon.command_policy") or MODE_ENFORCE).strip().lower()
    # настройка ДОПОЛНЯЕТ встроенные списки (FNR_18 4.1.1): прежняя семантика
    # «замещают дефолт» снимала встроенную защиту первой же правкой настроек
    refuse = _merge_patterns(cfg.get("daemon.command_refuse"), REFUSE_DEFAULT)
    ask = _merge_patterns(cfg.get("daemon.command_ask"), ASK_DEFAULT)
    try:
        wait_minutes = float(cfg.get("daemon.question_wait_minutes") or 15)
    except ValueError:
        wait_minutes = 15.0
    return {
        "mode": mode if mode in (MODE_ENFORCE, MODE_OFF) else MODE_ENFORCE,
        "refuse": refuse,
        "ask": ask,
        "allowed": [normalize_command(c) for c in (allowed_commands or []) if c.strip()],
        "trusted_hosts": frozenset(trusted_hosts),
        "wait_minutes": wait_minutes,
    }


def _merge_patterns(value: str | None, default: tuple[str, ...]) -> tuple[str, ...]:
    """Настроенный список (регулярное выражение в строке) дополняет встроенный;
    пусто — только встроенный. Битое выражение пропускается, чтобы не уронить
    хук. Порядок: встроенные, затем настроенные (рефьюз без дублей)."""
    extra: list[str] = []
    for line in (value or "").splitlines():
        line = line.strip()
        if not line or line in default or line in extra:
            continue
        try:
            re.compile(line)
        except re.error:
            continue
        extra.append(line)
    return tuple(default) + tuple(extra)


def decide_with_policy(command: str, policy: dict) -> tuple[str, str]:
    """Решение с учётом режима, «всегда разрешать» и доверенных хостов."""
    if policy.get("mode") == MODE_OFF:
        return ALLOW, ""
    normalized = normalize_command(command)
    if normalized and normalized in set(policy.get("allowed") or []):
        return ALLOW, "команда разрешена навсегда для этого проекта"
    return decide_command(
        command,
        tuple(policy.get("refuse") or ()),
        tuple(policy.get("ask") or ()),
        trusted_hosts=policy.get("trusted_hosts") or frozenset(),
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
