"""Политика команд агента: безопасные проходят сами, рискованные спрашивают
человека, разрушительные отказывают с объяснением.

Заимствовано у craft-anything (стратегия согласий): решение принимает программа
по словам команды, а не по тексту промпта; составная команда («a && b»)
оценивается по строгой из частей; «всегда разрешать» запоминается на точную
команду. Режим: daemon.command_policy = enforce (по умолчанию) | off.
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
    r"^docker\s+compose\b.*\sdown\b.*\s-v\b",
    r"^rm\s+-[A-Za-z]*[rR][A-Za-z]*f?[A-Za-z]*\s+(/|~|\*|/\*|~/|\.\./)\s*$",
    r"^rm\s+-[A-Za-z]*f[A-Za-z]*[rR][A-Za-z]*\s+(/|~|\*|/\*|~/|\.\./)\s*$",
    r"^dropdb\b",
    r"^crontab\s+-r\b",
    r"^chmod\s+-R\s+[0-7]*[77][0-7]*\s+/\s*$",
    r"^chown\s+-R\b.*\s/\s*$",
    r"^(npm|pnpm|yarn)\s+publish\b",
    r"^psql\b.*\bDROP\s+(DATABASE|SCHEMA)\b",
    r"^(python|python3|node)\s+-c\s+.*shutil\.rmtree\(\s*['\"]?/",
)

# Рискованные действия: спросить человека (публикация, сеть, удаление, привилегии)
ASK_DEFAULT: tuple[str, ...] = (
    r"^git\s+(push|remote\s+(add|remove|set-url|rename)|tag\s+-d|stash\s+(drop|clear)|"
    r"branch\s+-[dD]|config\b.*--global|submodule\s+(deinit|update|--remote))\b",
    r"^rm\s+-[A-Za-z]*[rR]",
    r"^rmdir\b",
    r"^docker\s+(rm|rmi|volume|system|kill|cp|network\s+rm|load|import)\b",
    r"^(sudo|chmod|chown|pkill|killall|ssh|scp|rsync|systemctl|service|launchctl)\b",
    r"^(apt|apt-get|yum|dnf|brew|pacman)\b",
    r"^pip3?\s+uninstall\b",
    r"^(npm|pnpm|yarn)\s+(unpublish|deprecate|owner)\b",
    r"^(psql|mysql|mongo|mongosh|redis-cli)\b",
    r"^(curl|wget)\b.*(\s-X\s*(POST|PUT|DELETE|PATCH)|--request\s*(POST|PUT|DELETE|PATCH))",
    r"^(eval|exec)\b",
    r"^git\s+gc\b",
    r"^git\s+filter-(branch|repo)\b",
    r"^git\s+reflog\s+expire\b",
)

# Текст, влитый в оболочку/интерпретатор конвейером: «… | sh», «… | python»
_PIPE_TO_SHELL = re.compile(r"\|\s*(ba|z|da)?sh\b|\|\s*python3?\b|\|\s*xargs\b")
# «скачать и выполнить» — отказ без вариантов
_CURL_PIPE_SHELL = re.compile(r"^(curl|wget)\b.*\|\s*(ba|z|da)?sh\b", re.S)

_WRAPPERS = {"nohup", "time", "nice", "env", "command", "xargs"}
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*\s+")
_OPERATORS = {"&&", "||", ";", "|", "&"}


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
    """Разбивает «a && b; c | d» на простые команды с учётом кавычек."""
    text = command.replace("\n", " ; ")
    try:
        tokens = _shell_tokens(text)
    except ValueError:
        parts = re.split(r"&&|\|\||;|(?<!\|)\|(?!\|)", text)
        return [p.strip() for p in parts if p.strip()]
    parts: list[list[str]] = [[]]
    for tok in tokens:
        if tok in _OPERATORS:
            parts.append([])
        else:
            parts[-1].append(tok)
    return [" ".join(p) for p in parts if p]


def _tokens(part: str) -> list[str]:
    try:
        return shlex.split(part, posix=True)
    except ValueError:
        return part.split()


def classify_simple(part: str, refuse: tuple[str, ...], ask: tuple[str, ...]) -> tuple[str, str]:
    """Решение по одной простой команде: (вердикт, причина)."""
    text = normalize_command(part)
    if not text:
        return ALLOW, ""
    tokens = _tokens(text)
    while tokens and tokens[0] in _WRAPPERS:
        tokens = tokens[1:]
        while tokens and tokens[0].startswith("-"):
            # флаги обёртки (env -i, xargs -n1); у xargs следующее слово — команда
            if tokens[0] in ("-n", "-P", "-I", "-s", "-d", "-E", "-e"):
                tokens = tokens[1:]
            tokens = tokens[1:]
    if not tokens:
        return ALLOW, ""
    program = tokens[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    # повышение привилегий: всегда вопрос человеку, а вложенная команда
    # оценивается сама и побеждает строгий вердикт (sudo rm -rf / — отказ)
    if program in ("sudo", "doas") and len(tokens) > 1:
        inner_verdict, inner_reason = decide_command(" ".join(tokens[1:]), refuse, ask)
        rank = {ALLOW: 0, ASK: 1, REFUSE: 2}
        if rank[inner_verdict] >= rank[ASK]:
            return inner_verdict, f"под {program}: {inner_reason}"
        return ASK, f"{program}: повышение привилегий — нужно согласие человека"
    # shell-обёртки: решение принимает вложенная команда
    if program in ("sh", "bash", "zsh", "dash", "fish") and "-c" in tokens:
        inner = " ".join(tokens[tokens.index("-c") + 1 :]).strip().strip("'\"")
        verdict, reason = decide_command(inner, refuse=refuse, ask=ask)
        return verdict, (f"внутри {program} -c: {reason}" if reason else "")
    body = program + " " + " ".join(tokens[1:])
    for pattern in refuse:
        if re.search(pattern, body):
            return REFUSE, f"{program}: разрушительная команда"
    for pattern in ask:
        if re.search(pattern, body):
            return ASK, f"{program}: рискованная команда — нужно согласие человека"
    return ALLOW, ""


def decide_command(
    command: str, refuse: tuple[str, ...] = REFUSE_DEFAULT, ask: tuple[str, ...] = ASK_DEFAULT
) -> tuple[str, str]:
    """Решение по команде целиком: строгий из частей (refuse > ask > allow)."""
    if _CURL_PIPE_SHELL.search((command or "").strip()):
        return REFUSE, "скачивание и выполнение скрипта из сети одной командой"
    rank = {ALLOW: 0, ASK: 1, REFUSE: 2}
    verdict, reason = ALLOW, ""
    if _PIPE_TO_SHELL.search(command or ""):
        verdict, reason = ASK, "конвейер вливает текст в оболочку/интерпретатор"
    for part in split_compound(command):
        v, r = classify_simple(part, refuse, ask)
        if rank[v] > rank[verdict]:
            verdict, reason = v, r
        if verdict == REFUSE:
            break
    return verdict, reason


def policy_from_settings(cfg: dict[str, str], allowed_commands: list[str] | None = None) -> dict:
    """Политика из настроек демона (app_setting): режим, списки, «всегда»."""
    mode = (cfg.get("daemon.command_policy") or MODE_ENFORCE).strip().lower()
    refuse = _patterns(cfg.get("daemon.command_refuse"), REFUSE_DEFAULT)
    ask = _patterns(cfg.get("daemon.command_ask"), ASK_DEFAULT)
    return {
        "mode": mode if mode in (MODE_ENFORCE, MODE_OFF) else MODE_ENFORCE,
        "refuse": refuse,
        "ask": ask,
        "allowed": [normalize_command(c) for c in (allowed_commands or []) if c.strip()],
    }


def _patterns(value: str | None, default: tuple[str, ...]) -> tuple[str, ...]:
    """Настроенный список (по регулярному выражению в строке) заменяет дефолт;
    пусто — дефолт. Битое выражение пропускается, чтобы не уронить хук."""
    if not (value or "").strip():
        return default
    out: list[str] = []
    for line in value.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            re.compile(line)
        except re.error:
            continue
        out.append(line)
    return tuple(out) or default


def decide_with_policy(command: str, policy: dict) -> tuple[str, str]:
    """Решение с учётом режима и списка «всегда разрешать»."""
    if policy.get("mode") == MODE_OFF:
        return ALLOW, ""
    normalized = normalize_command(command)
    if normalized and normalized in set(policy.get("allowed") or []):
        return ALLOW, "команда разрешена навсегда для этого проекта"
    return decide_command(
        command, tuple(policy.get("refuse") or ()), tuple(policy.get("ask") or ())
    )


def describe(verdict: str) -> str:
    return {
        ALLOW: "разрешено",
        ASK: "нужно согласие человека",
        REFUSE: "отказано: разрушительная команда",
    }.get(verdict, verdict)
