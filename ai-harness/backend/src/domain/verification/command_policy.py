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

Слои: парсинг — command_parse, зоны ресурсов — command_zones; здесь —
вердикты. Режим: daemon.command_policy = enforce (по умолчанию) | off.
"""

from __future__ import annotations

import re

from domain.verification.command_parse import CURL_PIPE_SHELL as _CURL_PIPE_SHELL
from domain.verification.command_parse import WRAPPERS as _WRAPPERS
from domain.verification.command_parse import collect_env as _collect_env
from domain.verification.command_parse import curl_host as _curl_host
from domain.verification.command_parse import curl_method as _curl_method
from domain.verification.command_parse import expand_vars as _expand_vars
from domain.verification.command_parse import (
    normalize_command,
    split_compound,
    split_stages,
)
from domain.verification.command_parse import split_substitutions as _split_substitutions
from domain.verification.command_parse import tokens as _tokens
from domain.verification.command_zones import (
    _LOCAL_HOST_ALIASES,
    command_signature,
    parse_protected_dbs,
    parse_protected_ports,
)
from domain.verification.command_zones import db_protected as _db_protected
from domain.verification.command_zones import docker_cross_guard as _docker_cross_guard
from domain.verification.command_zones import host_trusted as _host_trusted

__all__ = [
    "ALLOW",
    "ASK",
    "MODE_AUTO",
    "MODE_ENFORCE",
    "MODE_INTERACTIVE",
    "MODE_OFF",
    "REFUSE",
    "command_signature",
    "consent_verdict",
    "decide_command",
    "decide_with_policy",
    "describe",
    "normalize_command",
    "parse_protected_dbs",
    "parse_protected_ports",
    "policy_from_settings",
    "split_compound",
    "split_stages",
]

ALLOW = "allow"
ASK = "ask"
REFUSE = "refuse"

MODE_AUTO = "auto"
MODE_INTERACTIVE = "interactive"
MODE_ENFORCE = "enforce"
MODE_OFF = "off"

_VALID_MODES = (MODE_AUTO, MODE_INTERACTIVE, MODE_ENFORCE, MODE_OFF)

# Бесконечные dev-серверы / вотчеры в foreground без timeout/nohup/& (из craft-anything):
# такой процесс никогда не завершается и молча сжигает весь бюджет времени прогона.
_DEV_SERVER_FG_RE = re.compile(
    r"^(?:"
    r"(?:npm|pnpm|yarn)\s+(?:run\s+)?(?:dev|start|watch)\b"
    r"|(?:npx\s+)?vite(?:\s|$)(?!.*--version)(?!.*\bbuild\b)(?!.*\bpreview\b)"
    r"|(?:npx\s+)?next\s+dev\b"
    r"|uvicorn\b.*--reload\b"
    r"|(?:npx\s+)?(?:pytest|vitest)\b.*--watch\b"
    r"|cargo\s+watch\b"
    r"|(?:pytest-watch|ptw|nodemon)\b"
    r")"
)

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

# запись/админ в БД через клиентские утилиты — по зонам (концепт Б); SELECT,
# инроспекция information_schema и чтение — свободны
_DB_WRITE_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|GRANT|REVOKE|COPY|"
    r"VACUUM|REINDEX|pg_terminate_backend|pg_reload_conf|pg_drop|pg_resetwal)\b",
    re.IGNORECASE,
)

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


def _rm_operands_in_zones(operands: list[str], zones: tuple[str, ...]) -> bool:
    """Все операнды rm -r лежат внутри своих зон задачи (абсолютные пути:
    досье .harness/plans/<код>, рабочая копия задачи). Относительные пути и
    «..» не считаются: зона проверяется только по явному абсолютному пути."""
    if not operands:
        return False
    for op in operands:
        if not op.startswith("/") or "/../" in op or op.endswith("/.."):
            return False
        path = op.rstrip("/")
        if not any(path == z or path.startswith(z + "/") for z in zones):
            return False
    return True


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
    own_zones: tuple[str, ...] = (),
) -> tuple[str, str]:
    """Решение по одной простой команде (стадия конвейера без |): (вердикт, причина).
    stdin_script_ok — стадия питает stdin явно-скриптовым heredoc.
    Ресурсные зоны (концепт Б): task_prefix — «harness-<код>» своего песка,
    protected_ports — порты живого контура, protected_dbs — его БД."""
    text = normalize_command(part)
    if not text:
        return ALLOW, ""
    raw_tokens = _tokens(text)
    # фоновый запуск (&) или явная обёртка nohup/timeout — dev-сервер не повесит прогон
    bounded_or_bg = text.rstrip().endswith("&") or (
        bool(raw_tokens)
        and raw_tokens[0].replace("\\", "/").rsplit("/", 1)[-1].lower() in ("nohup", "timeout")
    )
    tokens = list(raw_tokens)
    while tokens and tokens[0] in _WRAPPERS:
        tokens = tokens[1:]
        while tokens and tokens[0].startswith("-"):
            if tokens[0] in ("-n", "-P", "-I", "-s", "-d", "-E", "-e"):
                tokens = tokens[1:]
            tokens = tokens[1:]
    if not tokens:
        return ALLOW, ""
    program = tokens[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    if not bounded_or_bg:
        fg_body = program + (" " + " ".join(tokens[1:]) if len(tokens) > 1 else "")
        if _DEV_SERVER_FG_RE.search(fg_body):
            return (
                REFUSE,
                f"{program}: бесконечный dev-сервер/вотчер в foreground зависнет — "
                "запусти в фоне (nohup … &) с timeout или используй harness_check",
            )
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
            own_zones=own_zones,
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
            own_zones=own_zones,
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
            own_zones=own_zones,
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
        if own_zones and _rm_operands_in_zones(operands, own_zones):
            return ALLOW, "рекурсивное удаление в своей зоне задачи (досье/копия/песок)"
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
    own_zones: tuple[str, ...] = (),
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
                own_zones=own_zones,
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
            own_zones=own_zones,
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
            own_zones=own_zones,
        )
        if rank[v] > rank[verdict]:
            verdict, reason = v, r
        if verdict == REFUSE:
            break
    return verdict, reason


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
    own_zones: tuple[str, ...] = (),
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
        own_zones=own_zones,
    )


def policy_from_settings(
    cfg: dict[str, str],
    allowed_commands: list[str] | None = None,
    trusted_hosts: frozenset[str] | set[str] = frozenset(),
    task_code: str | None = None,
    own_zones: tuple[str, ...] = (),
) -> dict:
    """Политика из настроек демона (app_setting): режим, списки, «всегда»,
    доверенные хосты, защищённые зоны (порты/БД живого контура), префикс
    своего песка, свои зоны задачи (абсолютные пути досье и рабочей копии)
    и время ожидания согласия (для таймаута хука)."""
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
        "mode": mode if mode in _VALID_MODES else MODE_ENFORCE,
        "refuse": refuse,
        "ask": ask,
        "allowed": [normalize_command(c) for c in (allowed_commands or []) if c.strip()],
        "trusted_hosts": frozenset(trusted_hosts),
        "task_prefix": task_prefix,
        "protected_ports": parse_protected_ports(cfg.get("daemon.protected_ports")),
        "protected_dbs": parse_protected_dbs(cfg.get("daemon.protected_dbs")),
        "own_zones": tuple(z.rstrip("/") for z in own_zones if z and z.startswith("/")),
        "wait_minutes": wait_minutes,
        # решение владельца 25.12: синхронного ожидания человека на командах нет —
        # класс ASK отказывается сразу с объяснением (interactive — старое поведение)
        "no_wait": mode != MODE_INTERACTIVE
        and str(cfg.get("daemon.command_ask_wait") or "off").strip().lower()
        not in ("on", "true", "1"),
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
    сигнатура), доверенных хостов и защищённых зон.

    В режиме `auto` (FNR-21 FR-4): железный щит (`REFUSE` — живой контур,
    разрушительные операции, foreground dev-серверы) работает всегда, а класс
    `ASK` разрешается автоматически без пауз ожидания человека."""
    mode = policy.get("mode")
    if mode == MODE_OFF:
        return ALLOW, ""
    normalized = normalize_command(command)
    allowed = set(policy.get("allowed") or [])
    if normalized and normalized in allowed:
        return ALLOW, "команда разрешена навсегда для этого проекта"
    signature = command_signature(command)
    if signature and signature in allowed:
        return ALLOW, f"разрешено навсегда по сигнатуре ({signature})"
    verdict, reason = decide_command(
        command,
        tuple(policy.get("refuse") or ()),
        tuple(policy.get("ask") or ()),
        trusted_hosts=policy.get("trusted_hosts") or frozenset(),
        task_prefix=policy.get("task_prefix"),
        protected_ports=policy.get("protected_ports") or frozenset(),
        protected_dbs=policy.get("protected_dbs") or (),
        own_zones=tuple(policy.get("own_zones") or ()),
    )
    if verdict == ASK and mode == MODE_AUTO:
        return ALLOW, f"auto_mode: {reason} (разрешено автоматически)"
    return verdict, reason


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
