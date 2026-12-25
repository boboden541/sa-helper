"""Watermark-миграция контекста (FNR-21 FR-6.2/6.3): PreToolUse-хук-монитор
заполненности окна модели и MCP-инструмент save_handoff (капсула передачи
свежей сессии). Отдельный модуль — лимит 800 строк на файл (барьер)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from daemon.runner.agent_runner import RunRequest


def save_handoff_impl(req: RunRequest):
    """Инструмент mcp__harness__save_handoff (FNR-21 FR-6.3): структурированная
    капсула передачи ≤6000 символов. Пишет task_artifact kind=handoff (версия
    max+1) и файл в .harness/handoffs — следующий прогон получает капсулу
    секцией Handoff без паузы ретрая и без resume старой сессии."""

    async def save_handoff(args, ctx=None):
        if req.save_handoff is None:
            return {"content": [{"type": "text", "text": "инструмент не подключён"}]}
        try:
            result = await req.save_handoff((args or {}).get("sections"))
        except ValueError as err:
            return {"content": [{"type": "text", "text": str(err)[:600]}]}
        except Exception as err:  # noqa: BLE001 — отказ текстом, не сбой прогона
            return {
                "content": [{"type": "text", "text": f"save_handoff не выполнен: {str(err)[:300]}"}]
            }
        await req.emit("handoff", text="капсула миграции принята", data=result)
        return {
            "content": [
                {
                    "type": "text",
                    "text": f"капсула принята (handoff v{result.get('version')}). "
                    "Теперь закрой этап: mcp__harness__submit_report.",
                }
            ]
        }

    return save_handoff


def watermark_hook(req: RunRequest):
    """Хук PreToolUse на ВСЕ инструменты (FNR-21 FR-6.2): монитор заполненности
    окна модели (last_context_tokens). Жёлтый порог — ОДНО внятное предупреждение
    «зафиксируй работу и собери капсулу», инструменты НЕ блокируются (решение
    владельца 22.12: каждый отказ = оплаченный полный круг контекста, инцидент
    AH-374 — 26 отказных ходов на 27 прогонов). Красный порог — жёсткий запрет
    всего, кроме финализации + штатный стоп-кран: прогон закрывается механизмом
    остановки с запасной капсулой демона. Если агент успевает сдать валидный
    отчёт — этап применится обычным порядком; иначе исход context_migration
    продолжится в свежей сессии с капсулы. Без колбэка/порогов — fail-open."""

    _GIT_OK = frozenset({"status", "add", "commit", "diff", "branch", "log"})

    async def hook(input_data, tool_use_id=None, context=None):
        if req.usage_snapshot is None:
            return {}
        try:
            usage = await req.usage_snapshot()
        except Exception:  # noqa: BLE001 — монитор не должен ломать инструменты
            return {}
        if not usage:
            return {}
        thr = req.watermark or {}
        yellow = int(thr.get("handoff") or 0)
        if yellow <= 0:
            return {}
        red = int(thr.get("hard") or 0)
        lc = int(usage.get("last_context") or 0)
        state = req.turn_state
        hard = bool(red and lc >= red) or bool(state.get("hard_migration"))
        if hard:
            state["hard_migration"] = True
        elif lc >= yellow and not state.get("migration_activated"):
            state["migration_activated"] = True
            await req.emit(
                "system",
                text=(
                    f"миграция контекста: окно {lc} ток. ≥ порога {yellow} — "
                    "зафиксируй работу и собери капсулу; инструменты продолжают работать"
                ),
            )
            return {}
        if not hard:
            return {}
        data = input_data if isinstance(input_data, dict) else {}
        tool = str(data.get("tool_name") or "")
        if tool.startswith("mcp__harness__"):
            return {}  # инструменты конвейера доступны всегда (чеклист, капсула, отчёт)
        if tool == "Bash":
            cmd = str((data.get("tool_input") or {}).get("command") or "").strip()
            first = cmd.split(";")[0].split("&&")[0].split("|")[0].strip()
            parts = first.split()
            if len(parts) >= 2 and parts[0] == "git" and parts[1] in _GIT_OK:
                return {}  # фиксация работы разрешена всегда
        if req.request_stop is not None and not state.get("stop_requested"):
            # красный порог — штатный стоп-кран (stop_requested_at): deny-петля
            # лишь множила расход; прогон гасится механизмом остановки с
            # запасной капсулой демона
            state["stop_requested"] = True
            try:
                await req.request_stop()
            except Exception:  # noqa: BLE001 — отказ стоп-крана не роняет хук
                pass
        directive = (
            "AI-Harness: ОКНО КОНТЕКСТА ПЕРЕПОЛНЕНО — новые чтения, правки и "
            "команды запрещены. Немедленно завершай: 1) git add -A && git commit WIP; "
            "2) mcp__harness__save_handoff (если ещё не собирал); 3) mcp__harness__"
            "submit_report со status=success, ЕСЛИ этап фактически завершён; если нет — "
            "собери капсулу и просто заверши сессию БЕЗ отчёта. status=blocked НЕ ставь: "
            "миграция — не блокировка, свежая сессия продолжит по капсуле автоматически."
        )
        await req.emit("system", text=directive[:500])
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": directive,
            }
        }

    return hook


def apply_migration_outcome(report, migration_activated: bool) -> bool:
    """FNR-21 FR-6.2: перекодировка исхода прогона, ушедшего в миграцию
    контекста — плановая смена сессии, не провал и не блок. True — исход
    перекодирован. Инцидент AH-380: агент в миграции честно сдал
    status=blocked («код не написан») — без конвертации гейт оформлял блок
    задачи, хотя капсула собрана и свежая сессия продолжит по ней."""
    if not migration_activated:
        return False
    if report.status == "blocked":
        report.status = "failed"
        report.outcome_code = "context_migration"
        return True
    if report.outcome_code == "no_report":
        report.outcome_code = "context_migration"
        return True
    return False


def migration_stop_instruction() -> str:
    """Стоп-кран окна контекста (красный порог watermark) — НЕ остановка
    человеком: агенту честная причина и разрешённый путь сохраниться
    (25.12.2026: «остановлено человеком» на переносе контекста сбивало агентов,
    а запрет коммита и капсулы терял незакоммиченную работу)."""
    return (
        "Окно контекста переполнено — сессия завершается, это плановый перенос, "
        "а не остановка человеком. Разрешено только: git add <файлы> && git commit "
        "(зафиксируй сделанное), mcp__harness__save_handoff (капсула для следующей "
        "сессии) и mcp__harness__submit_report. Новые чтения, правки и команды "
        "отклоняются. Свежая сессия продолжит по капсуле автоматически."
    )


_MIGRATION_GIT_OK = frozenset({"status", "add", "commit", "diff", "log"})
_MIGRATION_TOOLS_OK = frozenset(
    {"mcp__harness__save_handoff", "mcp__harness__submit_report", "mcp__harness__checklist_sync"}
)


def _migration_allowed(input_data) -> bool:
    data = input_data if isinstance(input_data, dict) else {}
    tool = str(data.get("tool_name") or "")
    if tool in _MIGRATION_TOOLS_OK:
        return True
    if tool == "Bash":
        cmd = str((data.get("tool_input") or {}).get("command") or "")
        for part in cmd.replace("&&", ";").split(";"):
            words = part.strip().split()
            if words and words[0] == "cd":
                continue
            if not (len(words) >= 2 and words[0] == "git" and words[1] in _MIGRATION_GIT_OK):
                return False
        return True
    return False


def turn_guard_hook(req: RunRequest, threshold: int, soft: int):
    """Хук PreToolUse на ВСЕ инструменты (matcher ".*"): на пороге (~80 % мягкого
    лимита) — ОДИН deny с требованием зафиксировать прогресс и вернуть отчёт.
    Ходы — из счётчика раннера (turn_state["turns"], те же единицы, что у
    мягкого лимита): прежний счёт вызовов инструментов не доходил до порога
    раньше лимита, и сессии обрывались без предупреждения (AH-383, 23.12)."""

    async def hook(input_data, tool_use_id=None, context=None):
        data = input_data if isinstance(input_data, dict) else {}
        tool_name = str(data.get("tool_name") or "")
        if tool_name.startswith("mcp__harness__"):
            return {}  # инструменты конвейера не блокируем: отчёт и проверки — ими
        state = req.turn_state
        turns = int(state.get("turns") or 0)
        if turns >= threshold and not state.get("warned"):
            state["warned"] = True
            await req.emit(
                "system",
                text=f"предупреждение о лимите ходов: {turns} ходов (мягкий лимит {soft})",
            )
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": (
                        f"AI-Harness: сессия близка к лимиту ходов ({turns} из {soft}). "
                        "Зафиксируйте прогресс СЕЙЧАС: запишите находки в досье задачи, "
                        "закоммитьте работу, закройте выполненные пункты чеклиста и верните "
                        "итоговый отчёт — на дальнейшие инструменты места почти нет."
                    ),
                }
            }
        return {}

    return hook
