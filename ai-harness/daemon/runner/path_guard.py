"""Охрана путей агента (СТ FNR-22 4.2.4 п.4, 4.3.1 п.9).

- `.harness/acceptance/<код истории>/` — проверки приёмки истории: меняет только
  агент задачи «Проверки приёмки» этой истории; остальные — отказ (проверку
  составляет и меняет не тот, кого она судит);
- `.harness/attachments/` — хранилище вложений: версии снимает демон, агенты
  его не меняют никогда;
- чужие рабочие копии `.harness/worktrees/<код>` (ветка истории, другие задачи) —
  git-команды, меняющие состояние, отклоняются: в ветку истории вливает только
  демон, после пакета приёмки истории.

Хук PreToolUse на Edit/Write/MultiEdit/NotebookEdit и Bash. Чтение и запуск
проверок свободны: отклоняются только записи — правка файла, перенаправление
вывода, rm/mv/cp/tee/sed -i/git checkout и запись из встроенного скрипта.
Обход эвристик ловят защита вливания и исполнение проверок из ветки истории.
"""

from __future__ import annotations

import fnmatch
import logging
import posixpath
import re
import shlex
from typing import Any

ACCEPTANCE = "acceptance"
ATTACHMENTS = "attachments"
PROJECT_CHECKS = "project_checks"
_EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
GUARD_TOOLS = "Edit|Write|MultiEdit|NotebookEdit|Bash"
_ACC_RE = re.compile(r"(?:^|/)\.harness/acceptance(?:/([^/]+))?(?:/|$)")
_ATT_RE = re.compile(r"(?:^|/)\.harness/attachments(?:/|$)")
# настройки проверок и паспорт проекта: по ним конвейер судит задачи
_CHECKS_RE = re.compile(r"(?:^|/)\.harness/(?:checks|passport)\.json$")
_MENTION = re.compile(r"acceptance|attachments|\.harness")
_SCRIPT_PATH = re.compile(
    r"[^\s\"'`()=,]*(?:acceptance|attachments|\.harness/(?:checks|passport)\.json)"
    r"[^\s\"'`(),]*"
)
_REDIRECT = re.compile(r"(?:^|[^<0-9&>])(?:[0-9]?>>?|&>>?)\s*([^\s;|&<>]+)")
_WRAPPERS = frozenset({"sudo", "env", "command", "nohup", "time", "exec", "xargs"})
_ANY_ARG = frozenset({"rm", "rmdir", "unlink", "truncate", "touch", "mkdir", "chmod", "chown"})
_ANY_ARG |= frozenset({"shred", "mv", "tee", "patch"})
_DEST_ARG = frozenset({"cp", "rsync", "install", "ln"})
_GIT_WRITE = frozenset({"checkout", "restore", "rm", "mv", "clean", "stash", "reset"})
# чтение (log, diff, status, branch, show) в чужой копии свободно
_GIT_FOREIGN_WRITE = _GIT_WRITE | {
    "merge",
    "commit",
    "rebase",
    "cherry-pick",
    "revert",
    "switch",
    "pull",
    "am",
    "apply",
    "update-ref",
}
_WORKTREE = re.compile(r"/\.harness/worktrees/([^/]+)")
_GIT_WORD = re.compile(r"\bgit\b")
_INTERP = frozenset({"python", "python3", "node", "ruby", "perl", "bash", "sh", "zsh"})
_SCRIPT_WRITE = re.compile(
    r"write|['\"][wax]\+?b?['\"]|unlink|remove\(|rmtree|rename|replace\(|"
    r"appendFile|rmSync|copyFile|cpSync|truncate|mkdir|chmod|\bmv\b|\brm\b"
)  # «>» в коде — сравнение; перенаправления оболочки ловит _REDIRECT

log = logging.getLogger("daemon")


def guard_config(
    task_code: str,
    story_code: str | None,
    is_acceptance_task: bool,
    story_branch: str | None = None,
) -> dict:
    """Конфиг охраны прогона: чей прогон, какой каталог приёмки ему разрешён и
    ветка истории — возврат каталога к её версии разрешён всем (поручение
    остановки вливания, infrastructure/git/frozen_paths.py)."""
    return {
        "task": task_code,
        "story": story_code,
        "acceptance_owner": bool(is_acceptance_task and story_code),
        "story_branch": story_branch,
    }


def _norm(path: str, cwd: Any) -> str:
    p = str(path or "").strip().strip("\"'")
    if p.startswith("~"):
        return p
    if not p.startswith("/") and cwd:
        p = posixpath.join(str(cwd), p)
    return posixpath.normpath(p)


def protected_kind(path: str, cwd: Any) -> tuple[str, str | None] | None:
    """(вид, код истории) для защищённого пути; None — путь свободен."""
    norm = _norm(path, cwd)
    if _ATT_RE.search(norm):
        return ATTACHMENTS, None
    if _CHECKS_RE.search(norm):
        return PROJECT_CHECKS, None
    m = _ACC_RE.search(norm)
    if m:
        return ACCEPTANCE, m.group(1)
    return None


def _ancestor_hit(path: str, cwd: Any) -> tuple[str, str | None] | None:
    """rm -r .harness / .harness/* — удаление предка защищённых каталогов."""
    raw = str(path or "").strip().strip("\"'").rstrip("/")
    norm = _norm(raw, cwd)
    for kind, name in ((ACCEPTANCE, ".harness/acceptance"), (ATTACHMENTS, ".harness/attachments")):
        if raw in (".harness", "./.harness") or norm.endswith("/.harness"):
            return kind, None
        glob = raw.removeprefix("./")
        if "*" in raw and (fnmatch.fnmatch(name, glob) or fnmatch.fnmatch(norm, "*/" + name)):
            return kind, None
    return None


def _denial(hit: tuple[str, str | None], cfg: dict) -> str:
    kind, code = hit
    if kind == PROJECT_CHECKS:
        return (
            "AI-Harness: .harness/checks.json и .harness/passport.json — настройки проверок "
            "проекта: по ним конвейер судит задачи, меняет их только человек через PR. Если "
            "проверка неверна или устарела — опиши это в обращении к человеку (раздел "
            "«Корень»: правило или инструмент) и предложи правку вариантом."
        )
    if kind == ATTACHMENTS:
        return (
            "AI-Harness: .harness/attachments/ — хранилище вложений конвейера, его версии "
            "снимает демон; агенты его не меняют (СТ FNR-22 4.3.1). Работай с копией "
            "вне хранилища, нужное изменение материала опиши в отчёте."
        )
    if cfg.get("acceptance_owner") and code and code == cfg.get("story"):
        return ""
    where = f".harness/acceptance/{code}/" if code else ".harness/acceptance/"
    return (
        f"AI-Harness: {where} — проверки приёмки истории; их готовит и меняет только "
        "задача «Проверки приёмки» этой истории (СТ FNR-22 4.2.4: проверку составляет "
        "не тот, кого она судит). Запускать и читать можно. Если проверка неверна или "
        "устарела — опиши это в отчёте: изменить её можно только возвратом задачи приёмки."
    )


def path_denial_reason(path: str, cwd: Any, cfg: dict) -> str:
    hit = protected_kind(path, cwd)
    return _denial(hit, cfg) if hit else ""


def _split_simple(cmd: str) -> list[str]:
    """Простые команды по ; && || | и переводу строки — вне кавычек."""
    parts: list[str] = []
    buf: list[str] = []
    quote = ""
    i = 0
    while i < len(cmd):
        ch = cmd[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
            elif ch == "\\" and quote == '"' and i + 1 < len(cmd):
                buf.append(cmd[i + 1])
                i += 1
        elif ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch in ";|\n" or (ch == "&" and cmd[i + 1 : i + 2] == "&"):
            parts.append("".join(buf))
            buf = []
            if cmd[i : i + 2] in ("&&", "||"):
                i += 1
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def _tokens(simple: str) -> list[str]:
    try:
        return shlex.split(simple, posix=True)
    except ValueError:
        return simple.split()


def _first_hit(args: list[str], cwd: Any, cfg: dict, ancestors: bool = False) -> str:
    for a in args:
        if a.startswith("-") and "=" not in a:
            continue
        value = a.split("=", 1)[1] if a.startswith("-") else a
        hit = protected_kind(value, cwd) or (_ancestor_hit(value, cwd) if ancestors else None)
        if hit:
            reason = _denial(hit, cfg)
            if reason:
                return reason
    return ""


def _simple_reason(simple: str, cwd: Any, cfg: dict) -> str:
    for target in _REDIRECT.findall(simple):
        reason = path_denial_reason(target, cwd, cfg)
        if reason:
            return reason
    toks = _tokens(simple)
    while toks and (toks[0] in _WRAPPERS or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0])):
        toks = toks[1:]
    if not toks:
        return ""
    name = posixpath.basename(toks[0])
    args = toks[1:]
    if name in _ANY_ARG:
        return _first_hit(args, cwd, cfg, ancestors=name in ("rm", "mv"))
    if name in _DEST_ARG:
        for i, a in enumerate(args):
            if a in ("-t", "--target-directory") and i + 1 < len(args):
                return _first_hit([args[i + 1]], cwd, cfg)
            if a.startswith("--target-directory="):
                return _first_hit([a], cwd, cfg)
        plain = [a for a in args if not a.startswith("-")]
        return _first_hit(plain[-1:], cwd, cfg) if len(plain) >= 2 else ""
    if name in ("sed", "perl") and any(
        a.startswith("-i") or a.startswith("-pi") or a == "--in-place" for a in args
    ):
        return _first_hit(args, cwd, cfg)
    if name == "dd":
        return _first_hit([a[3:] for a in args if a.startswith("of=")], cwd, cfg)
    if name == "find" and any(a in ("-delete", "-exec", "-execdir") for a in args):
        return _first_hit(args, cwd, cfg)
    if name == "git" and args:
        sub = next((a for a in args if not a.startswith("-")), "")
        if sub in _GIT_WRITE:
            rest = args[args.index(sub) + 1 :]
            if _restores_from_story(sub, rest, cfg):
                return ""  # вернуть каталог к версии ветки истории — можно всем
            if sub == "rm":  # удалить добавленное, чего нет в ветке истории, — можно
                rest = [a for a in rest if not _absent_in_story(a, cwd, cfg)]
            return _first_hit(rest, cwd, cfg)
    if name in _INTERP:
        code = _inline_code(args)
        if code is None:
            return ""  # запуск файла-сценария — чтение, не запись
        if name in ("bash", "sh", "zsh"):
            return command_denial_reason(code, cwd, cfg)
        return _script_reason(code, cwd, cfg) if _SCRIPT_WRITE.search(code) else ""
    return ""


def _worktree_name(path: Any) -> str | None:
    m = _WORKTREE.search(_norm(str(path or ""), None) + "/") if path else None
    return m.group(1) if m else None


def _git_where(args: list[str], cur: Any) -> tuple[str, str]:
    """(подкоманда git, каталог исполнения) с учётом -C и --work-tree."""
    where = str(cur or "")
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-C", "--work-tree") and i + 1 < len(args):
            where = _norm(args[i + 1], where)
            i += 2
        elif a.startswith("--work-tree="):
            where = _norm(a.split("=", 1)[1], where)
            i += 1
        elif a in ("-c", "--git-dir", "--namespace") and i + 1 < len(args):
            i += 2
        elif a.startswith("-"):
            i += 1
        else:
            return a, where
    return "", where


def _foreign_copy_reason(simple: str, cur: Any, own: set[str]) -> str:
    toks = _tokens(simple)
    while toks and (toks[0] in _WRAPPERS or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0])):
        toks = toks[1:]
    if not toks or posixpath.basename(toks[0]) != "git":
        return ""
    sub, where = _git_where(toks[1:], cur)
    name = _worktree_name(where)
    if sub not in _GIT_FOREIGN_WRITE or not name or name in own:
        return ""
    return (
        f"AI-Harness: .harness/worktrees/{name} — чужая рабочая копия (ветка истории или "
        f"другая задача); git {sub} в ней запрещён. В ветку истории вливает только демон — "
        "после VERIFIED и пакета приёмки истории; свою работу веди и коммить в своей копии, "
        "читать чужую (log, diff, status) можно."
    )


def _inline_code(args: list[str]) -> str | None:
    """Текст встроенного скрипта: python -c, node -e/-p, perl/ruby -e, sh -c."""
    for i, a in enumerate(args):
        if a in ("-c", "-e", "-p", "--eval", "--print") and i + 1 < len(args):
            return args[i + 1]
    return None


def _restores_from_story(sub: str, rest: list[str], cfg: dict) -> bool:
    """git checkout <ветка истории> [--] <пути> / git restore --source=<ветка истории>."""
    sb = cfg.get("story_branch")
    if not sb:
        return False
    if sub == "checkout":
        head = rest[: rest.index("--")] if "--" in rest else rest[:1]
        return [a for a in head if not a.startswith("-")] == [sb]
    if sub == "restore":
        return any(
            a == f"--source={sb}" or (a in ("-s", "--source") and rest[i + 1 : i + 2] == [sb])
            for i, a in enumerate(rest)
        )
    return False


def _absent_in_story(arg: str, cwd: Any, cfg: dict) -> bool:
    """Путь каталога приёмки, которого нет в ветке истории (добавлен задачей)."""
    sb = cfg.get("story_branch")
    hit = protected_kind(arg, cwd) if not arg.startswith("-") else None
    if not sb or not cwd or not hit or hit[0] != ACCEPTANCE:
        return False
    rel = posixpath.relpath(_norm(arg, cwd), str(cwd))
    if rel.startswith(".."):
        return False
    import subprocess

    try:
        res = subprocess.run(
            ["git", "ls-tree", "-r", "--name-only", sb, "--", rel],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return res.returncode == 0 and not res.stdout.strip()


def _script_reason(text: str, cwd: Any, cfg: dict) -> str:
    for m in _SCRIPT_PATH.finditer(text):
        reason = path_denial_reason(m.group(0), cwd, cfg)
        if reason:
            return reason
    return ""


def command_denial_reason(cmd: str, cwd: Any, cfg: dict) -> str:
    """Причина отказа Bash-команды; пустая строка — команда не пишет в защищённое."""
    if not cmd or not (_MENTION.search(cmd) or _GIT_WORD.search(cmd)):
        return ""
    own = {n for n in (cfg.get("task"), _worktree_name(cwd)) if n}
    cur = cwd
    for simple in _split_simple(cmd):
        toks = _tokens(simple)
        if toks and toks[0] in ("cd", "pushd"):
            target = toks[1] if len(toks) > 1 else ""
            if target and not target.startswith(("~", "-")) and "$" not in target:
                cur = _norm(target, cur)  # cd внутри команды меняет точку отсчёта путей
            continue
        reason = _foreign_copy_reason(simple, cur, own) or _simple_reason(simple, cur, cfg)
        if reason:
            return reason
    # встроенный скрипт через heredoc: тело — отдельными строками после команды
    if "<<" in cmd and _SCRIPT_WRITE.search(cmd):
        head = cmd.split("\n", 1)[0]
        if any(posixpath.basename(t) in _INTERP for t in _tokens(head.split("<<", 1)[0])):
            return _script_reason(cmd, cur, cfg)
    return ""


def _deny(reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason[:4000],
        }
    }


def path_guard_hook(req: Any):
    """Хук охраны путей; конфиг — req.path_guard (guard_config)."""

    async def hook(input_data, tool_use_id=None, context=None):
        cfg = getattr(req, "path_guard", None) or {}
        try:
            data = input_data if isinstance(input_data, dict) else {}
            name = data.get("tool_name")
            inp = data.get("tool_input") or {}
            cwd = getattr(req, "worktree_path", None) or getattr(req, "cwd_path", None)
            if name in _EDIT_TOOLS:
                path = inp.get("file_path") or inp.get("notebook_path") or inp.get("path")
                reason = path_denial_reason(str(path or ""), cwd, cfg) if path else ""
            elif name == "Bash":
                reason = command_denial_reason(str(inp.get("command") or ""), cwd, cfg)
            else:
                return {}
            if not reason:
                return {}
            await req.emit("policy", text=f"охрана путей: {reason[:200]}")
            return _deny(reason)
        except Exception:  # noqa: BLE001 — охранник не роняет прогон
            log.warning("path guard failed", exc_info=True)
            return {}

    return hook


def guard_matcher(matcher_cls, req: Any):
    """Матчер SDK для attach_harness: инструменты правки файлов и Bash."""
    return matcher_cls(matcher=GUARD_TOOLS, hooks=[path_guard_hook(req)], timeout=15)
