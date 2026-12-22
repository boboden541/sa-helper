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
    окна модели (last_context_tokens). Жёлтый порог — режим миграции: новые
    исследования отклоняются с директивой зафиксировать работу и собрать
    капсулу; красный порог или исчерпанный грейс — жёсткий запрет всего, кроме
    финализации. Если агент успевает сдать валидный отчёт — этап применится
    обычным порядком; иначе прогон закроется исходом context_migration и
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
        grace = int(thr.get("grace") or 5)
        lc = int(usage.get("last_context") or 0)
        state = req.turn_state
        if red and lc >= red:
            state["hard_migration"] = True
        if lc >= yellow and not state.get("migration_activated"):
            state["migration_activated"] = True
            state["migration_grace"] = 0
            await req.emit(
                "system",
                text=(
                    f"миграция контекста: окно {lc} ток. ≥ порога {yellow} — "
                    "агенту предписано зафиксировать работу и собрать капсулу"
                ),
            )
        if not state.get("migration_activated"):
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
        state["migration_grace"] = int(state.get("migration_grace") or 0) + 1
        hard = bool(state.get("hard_migration")) or (grace and state["migration_grace"] > grace)
        if hard and req.request_stop is not None and not state.get("stop_requested"):
            # красный порог/исчерпанный грейс — штатный стоп-кран: deny-петля
            # лишь множила расход (каждый отказ = полное перечитывание контекста);
            # прогон гасится механизмом остановки с запасной капсулой демона
            state["stop_requested"] = True
            try:
                await req.request_stop()
            except Exception:  # noqa: BLE001 — отказ стоп-крана не роняет хук
                pass
        if hard:
            directive = (
                "AI-Harness: ОКНО КОНТЕКСТА ПЕРЕПОЛНЕНО — новые чтения, правки и "
                "команды запрещены. Немедленно завершай: 1) git add -A && git commit WIP; "
                "2) mcp__harness__save_handoff (если ещё не собирал); 3) mcp__harness__"
                "submit_report со status=success, ЕСЛИ этап фактически завершён; если нет — "
                "собери капсулу и просто заверши сессию БЕЗ отчёта. status=blocked НЕ ставь: "
                "миграция — не блокировка, свежая сессия продолжит по капсуле автоматически."
            )
        else:
            directive = (
                f"AI-Harness: РЕЖИМ МИГРАЦИИ КОНТЕКСТА (окно {lc} ток.). Прекрати новые "
                "исследования и правки: 1) закрой выполненные пункты (checklist_sync); "
                "2) git add -A && git commit WIP; 3) mcp__harness__save_handoff — капсула "
                "≤6000 симв.; 4) mcp__harness__submit_report со status=success, ЕСЛИ этап "
                "фактически завершён. Завершённая работа применится обычным порядком; "
                "незавершённая — уедет капсулой в свежую сессию. status=blocked НЕ ставь: "
                "миграция — не блокировка."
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
