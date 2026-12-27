"""PostToolUse-трейнкатор вывода инструментов (FNR-21 FR-8.1).

Длинные выводы Bash/MCP/Read целиком оседают в истории диалога и пересылаются
на каждом следующем ходе (кэш-токены растут O(T) от размера вывода). Хук
заменяет вывод модели на срез «голова 25% + маркер + хвост 75%» лимита,
а полный вывод пишет в файл прогона <проект>/.harness/run-outputs/<run_id>/
<tool_use_id>.log — агент дочитывает нужный диапазон через Read, человек —
через GET /api/v1/runs/{run_id}/outputs/{tool_use_id}.

Любая ошибка хука гасится: обрезка не должна ронять прогон.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_SAFE_TUID = re.compile(r"[^A-Za-z0-9_-]+")
_MARK_RE = re.compile(r"\{shown\}")
_OUTLINE_RE = re.compile(
    r"^\s*(export\s+)?(async\s+)?(def|class|function|const|interface|type)\s+\w+"
    r"|^#{1,3}\s|^\.[\w-]+[\s,{]|^@router\."
)
_SKIP_SUFFIX = (".png", ".jpg", ".jpeg", ".gif", ".pdf", ".webp")


def _outline(path: Path, cap: int = 60) -> str:
    """Карта файла: строки объявлений/заголовков/CSS-правил с номерами."""
    lines: list[str] = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh, start=1):
            if _OUTLINE_RE.search(line):
                lines.append(f"{i}: {line.strip()[:90]}")
                if len(lines) >= cap:
                    break
    return "\n".join(lines)


_SHELL_READ = re.compile(
    r"(?:^|&&|;|\|\|)\s*(cat|head|tail|sed\s+-n|awk\s+'NR)\b[^|;&]*?\s([\w./~-]+\.\w{1,5})\b"
)
_SED_RANGE = re.compile(r"sed\s+-n\s+'?(\d+)\s*,\s*(\d+)p")
_HEAD_N = re.compile(r"(?:head|tail)\s+-n?\s*(\d+)")
_E2E_FULL = re.compile(r"\bplaywright\s+test\b(?P<rest>[^|;&]*)")
_LINK_NAMES = (".claude", "node_modules")
_MUTATORS = re.compile(r"(?:^|[;&|(]|\s)(mv|rm|rmdir|unlink|ln|rsync|truncate|cp)\s")


def shared_link_write_reason(cmd: str, cwd: Any) -> str:
    """.claude и node_modules в копии задачи — ссылки на ОБЩИЕ папки главной
    копии: mv/rm сквозь них ломают инструменты всем агентам (AH-385 26.12:
    `mv .claude/skills/<методология>` вынес 4 методологии из живой папки
    посреди работы конвейера). Срабатывает, только если в cwd или корне копии
    это действительно ссылка; свои настоящие папки — свободно."""
    if not cwd or not _MUTATORS.search(cmd):
        return ""
    root = Path(str(cwd))
    bases = [root, *[p for p in root.parents if (p / ".git").is_file()][:1]]
    linked = {n for b in bases for n in _LINK_NAMES if (b / n).is_symlink()}
    hit = sorted(
        n for n in linked if re.search(rf"(?:^|[\s\"'=]|\./){re.escape(n)}(?:/|[\s\"']|$)", cmd)
    )
    if not hit:
        return ""
    return (
        f"AI-Harness: {', '.join(hit)} в копии задачи — ссылка на ОБЩУЮ папку главной копии; "
        "mv/rm/cp сквозь неё меняют инструменты всем агентам. Конфликт слияния по .claude/* "
        "не разрешай руками: демон сливает с отключённой ссылкой — опиши мешающее в отчёте."
    )


def bash_waste_reason(cmd: str, cwd: Any, max_lines: int) -> str:
    """26.12.2026 (после выкатки: чтение через shell 19% и стенды/e2e 18% токенов
    — агенты обходили Read-охрану cat/sed'ом и гоняли весь набор e2e):
    - cat большого файла целиком / head|tail|sed -n диапазоном > max_lines —
      отказ с картой файла;
    - `playwright test` без указания спеков или -g — отказ: на этапе задачи
      гонять только спеки, затронутые задачей (полный набор — у тестировщика
      истории). Пустая строка — команда не расточительна."""
    m = _E2E_FULL.search(cmd)
    if m:
        rest = m.group("rest")
        tokens = [t for t in rest.split() if not t.startswith("-")]
        has_filter = any(
            t.endswith((".spec.ts", ".spec.js", ".test.ts")) or "/" in t for t in tokens
        )
        if not has_filter and " -g" not in rest and "--grep" not in rest:
            return (
                "AI-Harness: полный набор e2e на этапе задачи не гоняем (каждый прогон — "
                "десятки ходов с контекстом). Запусти только спеки, затронутые задачей: "
                "`npx playwright test e2e/<файл>.spec.ts` или `-g '<тест>'`. Полный "
                "регресс делает тестировщик истории."
            )
    root = Path(str(cwd)) if cwd else None
    for mm in _SHELL_READ.finditer(cmd):
        tool, fname = mm.group(1), mm.group(2)
        path = Path(fname)
        if not path.is_absolute() and root is not None:
            path = root / path
        try:
            if not path.is_file() or path.suffix.lower() in _SKIP_SUFFIX:
                continue
            with path.open("rb") as fh:
                n = sum(1 for _ in fh)
        except OSError:
            continue
        if n <= max_lines:
            continue
        span = n
        seg = cmd[mm.start() : mm.end() + 40]
        r = _SED_RANGE.search(seg)
        h = _HEAD_N.search(seg)
        if r:
            span = int(r.group(2)) - int(r.group(1)) + 1
        elif h and tool in ("head", "tail"):
            span = int(h.group(1))
        elif tool in ("head", "tail"):
            span = 10
        if span <= max_lines // 2:
            continue
        return (
            f"AI-Harness: {path.name} — {n} строк; читать {span} строк через shell — то же, "
            "что Read целиком (контекст оплачивается каждым ходом). Найди место grep -n и "
            "читай узкий диапазон (≤ 80 строк). Карта файла:\n" + _outline(path)
        )
    return ""


def read_guard_hook(req: Any, max_lines: int):
    """B-5.4 (25.12.2026, разбор сессий AH-384: Read — 71% переноса контекста,
    средний результат 8.4k симв., App.tsx прочитан 42 раза): Read файла
    длиннее max_lines строк без offset/limit отклоняется с картой файла —
    агент читает нужный диапазон. Любая ошибка — fail-open."""

    async def hook(input_data, tool_use_id=None, context=None):
        try:
            data = input_data if isinstance(input_data, dict) else {}
            if data.get("tool_name") == "Bash":
                cwd = getattr(req, "worktree_path", None) or getattr(req, "cwd_path", None)
                cmd = str((data.get("tool_input") or {}).get("command") or "")
                reason = shared_link_write_reason(cmd, cwd) or bash_waste_reason(
                    cmd, cwd, max_lines
                )
                if not reason:
                    return {}
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": reason[:4000],
                    }
                }
            if data.get("tool_name") != "Read":
                return {}
            inp = data.get("tool_input") or {}
            outside = _outside_read_root(req, str(inp.get("file_path") or ""))
            if outside:
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": outside,
                    }
                }
            if inp.get("offset") or inp.get("limit"):
                return {}
            path = Path(str(inp.get("file_path") or ""))
            if not path.is_file() or path.suffix.lower() in _SKIP_SUFFIX:
                return {}
            with path.open("rb") as fh:
                n = sum(1 for _ in fh)
            if n <= max_lines:
                return {}
            reason = (
                f"AI-Harness: файл {path.name} — {n} строк; целиком не читаем (каждый "
                "следующий ход оплачивает весь контекст). Найди место Grep'ом или прочитай "
                "диапазон Read(offset, limit). Карта файла:\n" + _outline(path)
            )
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason[:4000],
                }
            }
        except Exception:  # noqa: BLE001 — охранник не роняет прогон
            return {}

    return hook


def _outside_read_root(req: Any, file_path: str) -> str:
    """FNR-22 4.3.3: сессия с read_root (дизайн-ревьюер) читает только свой
    каталог — код, дифф и отчёты исполнителя ей недоступны. Пусто — можно."""
    root = getattr(req, "read_root", None)
    if not root:
        return ""
    p = Path(file_path)
    if not p.is_absolute():
        p = Path(getattr(req, "cwd_path", None) or root) / p
    try:
        if p.resolve().is_relative_to(Path(root).resolve()):
            return ""
    except (OSError, ValueError):
        pass
    return (
        f"AI-Harness: дизайн-ревью читает только каталог отчёта сверки ({root}); "
        f"{file_path} вне его"
    )


def spill_name(tool_use_id: str) -> str:
    """Безопасное имя файла: допустимые символы остаются, остальное — хэш."""
    tid = str(tool_use_id or "")
    cleaned = _SAFE_TUID.sub("_", tid)[:80]
    if not cleaned or cleaned.startswith("."):
        cleaned = hashlib_sha(tid)
    return f"{cleaned}.log"


def hashlib_sha(text: str) -> str:
    import hashlib

    return "t" + hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:24]


def truncate_text(text: str, limit: int, agent_path: str) -> str:
    """Голова 25% лимита + маркер усечения + хвост 75%: итоги тестов и
    трейсбек (конец вывода) остаются в контексте, шапки — тоже."""
    total = len(text)
    head_len = max(1, limit // 4)
    tail_len = max(1, limit - head_len)
    head = text[:head_len]
    tail = text[total - tail_len :]
    shown = len(head) + len(tail)
    marker = _MARK_RE.sub(
        str(shown),
        (
            f"\n\n[Вывод обрезан: показано {{shown}} из {total} симв. "
            f"Полный вывод сохранён в {agent_path} — при необходимости "
            "прочитай нужный диапазон через Read(offset, limit).]"
        ),
    )
    return head + marker + tail


def _rebuild(response: Any, short: str) -> Any:
    """Собирает обновлённый tool_response в схеме исходного вывода."""
    if isinstance(response, dict):
        out = dict(response)
        if "stdout" in out:  # Bash: схема {stdout, stderr, interrupted, ...}
            out["stdout"] = short
            return out
        content = out.get("content")
        if isinstance(content, list) and content:  # MCP: {content: [{type, text}]}
            items = [dict(i) if isinstance(i, dict) else i for i in content]
            replaced = False
            for i in items:
                if isinstance(i, dict) and i.get("type") == "text":
                    i["text"] = short
                    replaced = True
                    break
            if replaced:
                out["content"] = items
                return out
        return None
    if isinstance(response, str):  # Read и строковые выводы MCP
        return short
    return None


def output_truncator_hook(req):
    """Хук PostToolUse (matcher ".*"): режет только Bash / Read / mcp__*;
    Edit/Write/TodoWrite и прочие не трогает. Метаданные обрезки складывает
    в req.truncation_meta[tool_use_id] — их подхватит запись tool_result."""

    async def hook(input_data, tool_use_id=None, context=None):
        try:
            data = input_data if isinstance(input_data, dict) else {}
            response = data.get("tool_response")
            if response is None or not req.outputs_dir or not req.run_id:
                return {}
            name = str(data.get("tool_name") or "")
            if name == "Read":
                limit = int(req.read_output_max_chars or 0)
            elif name == "Bash" or name.startswith("mcp__"):
                limit = int(req.tool_output_max_chars or 0)
            else:
                return {}
            if limit <= 0:
                return {}
            text = None
            if isinstance(response, dict) and isinstance(response.get("stdout"), str):
                text = response["stdout"]
            elif isinstance(response, str):
                text = response
            elif (
                isinstance(response, dict)
                and isinstance(response.get("content"), list)
                and len(response["content"]) == 1
                and isinstance(response["content"][0], dict)
                and isinstance(response["content"][0].get("text"), str)
            ):
                text = response["content"][0]["text"]
            if not text or len(text) <= limit:
                return {}
            tid = str(tool_use_id or data.get("tool_use_id") or "")
            fname = spill_name(tid)
            out_dir = Path(req.outputs_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            full_file = out_dir / fname
            full_file.write_text(text, encoding="utf-8")
            agent_path = (
                f"{req.outputs_agent_root or req.outputs_dir}"
                f"/.harness/run-outputs/{req.run_id}/{fname}"
            )
            db_path = (
                f"{req.outputs_root_host}/.harness/run-outputs/{req.run_id}/{fname}"
                if getattr(req, "outputs_root_host", None)
                else agent_path
            )
            updated = _rebuild(response, truncate_text(text, limit, agent_path))
            if updated is None:
                return {}
            if tid:
                req.truncation_meta[tid] = {
                    "truncated": True,
                    "original_chars": len(text),
                    "full_output_path": db_path,
                }
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    "updatedToolOutput": updated,
                }
            }
        except Exception:
            return {}  # обрезка не должна ломать прогон ни при какой форме вывода

    return hook
