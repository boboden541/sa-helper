"""Парсинг Bash-команды для политики (концепт Б): стадии с учётом кавычек и
heredoc, разворот присваиваний, HTTP-метод/хост curl-wget. Чистый слой —
никаких вердиктов; импортируется и политикой, и зонами ресурсов."""

from __future__ import annotations

import re
import shlex

# «скачать и выполнить» — отказ без вариантов
CURL_PIPE_SHELL = re.compile(r"^(curl|wget)\b.*\|\s*(ba|z|da)?sh\b", re.S)

# обёртки, не меняющие смысла вложенной команды
WRAPPERS = {"nohup", "time", "nice", "env", "command"}

# значение присваивания — без пробелов или в кавычках целиком; иначе
# «PG="docker exec x psql …"» рвалось на «exec …» и давало ложный вопрос.
# [^\s"']* не съедает кавычку: бэктрекинг альтернативы ломал парсинг
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|[^\s\"']*)\s+")
_VAR_RE = re.compile(r"\$\{(\w+)\}|\$(\w+)")
_HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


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


def tokens(part: str) -> list[str]:
    try:
        return shlex.split(part, posix=True)
    except ValueError:
        return part.split()


def collect_env(part: str) -> dict[str, str]:
    """Присваивания стадии («B=http://…», PG="docker exec …") — для разворота
    $VAR в следующих стадиях. Значение может быть в кавычках с пробелами:
    shlex снимает кавычки, токен «PG=docker exec …» остаётся одним."""
    try:
        toks = shlex.split((part or "").strip(), posix=True)
    except ValueError:
        toks = (part or "").split()
    env: dict[str, str] = {}
    for tok in toks:
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", tok)
        if not m:
            break
        env[m.group(1)] = m.group(2)
    return env


def expand_vars(part: str, env: dict[str, str]) -> str:
    """$VAR и ${VAR} → значения присваиваний из предыдущих стадий той же
    команды. Неизвестная переменная остаётся как есть (доверия не будет)."""

    def repl(m: re.Match) -> str:
        name = m.group(1) or m.group(2)
        return env.get(name, m.group(0))

    return _VAR_RE.sub(repl, part)


def curl_method(tokens_: list[str]) -> str:
    """HTTP-метод curl/wget: -X METHOD или неявные флаги данных/загрузки."""
    for i, t in enumerate(tokens_):
        if t in ("-X", "--request") and i + 1 < len(tokens_):
            return tokens_[i + 1].upper()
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
    if any(t in data_flags for t in tokens_):
        return "POST"
    return "GET"


def curl_host(tokens_: list[str]) -> tuple[str, int] | None:
    """(host, port) первого http(s)/схемного адреса в curl/wget."""
    from urllib.parse import urlparse

    for t in tokens_:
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


def split_substitutions(text: str) -> tuple[str, list[str]]:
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
