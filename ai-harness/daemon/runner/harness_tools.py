"""Инструменты прогона «harness» и политика команд для раннера агента (0021).

In-process MCP-сервер с ask_person (вопрос человеку посреди работы) и
harness_check (программные проверки до отчёта); хук PreToolUse на Bash
оценивает команды программой (разрешить / спросить / отказать). Подключаются
только когда SDK данной версии их поддерживает и запрос раннера их просит.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

from domain.verification.command_policy import (
    ALLOW,
    ASK,
    MODE_OFF,
    decide_with_policy,
    normalize_command,
)

from daemon.runner.tool_truncator import output_truncator_hook

if TYPE_CHECKING:
    from daemon.runner.agent_runner import RunRequest


def harness_tools_note(req: RunRequest) -> str:
    """Подсказка об инструментах прогона — только когда они реально подключены."""
    lines: list[str] = []
    if getattr(req, "checklist_sync", None) is not None:
        lines.append(
            "- mcp__harness__checklist_sync — живой чеклист этапа (видят в UI сразу): "
            "mode='set'|'append'|'update', kind='developer|reviewer|tester|psi', "
            "items=[{text, status, position?}]. Задай план в начале и закрывай шаги по ходу."
        )
    if getattr(req, "validate_report", None) is not None:
        lines.append(
            "- mcp__harness__submit_report — сдача отчёта этапа (status, summary_md, "
            "proposed_transition, comments, artifact_kind/artifact_md/artifact_file, "
            "claims, unknowns). Переход валидируется сразу внутри сессии."
        )
    if getattr(req, "save_handoff", None) is not None:
        lines.append(
            "- mcp__harness__save_handoff — капсула передачи свежей сессии (sections: "
            "goal_and_constraints/done_and_verified/next_step/pitfalls_and_dead_ends/"
            "workspace_state, сумма ≤6000 симв.). Вызывай по сигналу миграции контекста "
            "или при завершении большого этапа."
        )
    if req.ask_person is not None:
        lines.append(
            "- mcp__harness__ask_person — задать человеку вопрос ПОСРЕДИ работы "
            "(question + choices). Инструмент ждёт ответа. Нет ответа — действуй с "
            "лучшим предположением и укажи его в claims (confidence=inferred). "
            "Не додумывай молча решения, которые принадлежат человеку: порты, удаление "
            "данных, внешние публикации, выбор между вариантами постановки."
        )
    if req.self_check is not None:
        lines.append(
            "- mcp__harness__harness_check — программные проверки проекта (сборка, "
            "тесты, линт) теми же командами, что запустит демон. Вызови ПЕРЕД отчётом; "
            "непройденные проверки блокируют переход — исправь и повтори."
        )
    if req.create_tasks is not None:
        lines.append(
            "- mcp__harness__create_tasks — создать подзадачи истории по ходу работы "
            "(список {title, description_md, priority, type_key}); демон вернёт коды — "
            "используй их для relations_updates."
        )
    lines.append(
        "- mcp__harness__verify_claims — ПРОВЕРЬ доказательства (claims) этим "
        "инструментом ПЕРЕД отчётом: битые ссылки путь:строка чинятся сразу, "
        "а не отклоняют переход гейтом и не сжигают прогон."
    )
    if req.resource_register is not None:
        lines.append(
            "- mcp__harness__resource_register — СОЗДАЛ ресурс (docker-контейнер/стек "
            "проекта, базу данных, образ, демо-данные в системе) — СРАЗУ зарегистрируй: "
            "{kind: container|stack|database|image|demo_data, ref: имя/тег, note}. "
            "По реестру демон сам чистит созданное при любом исходе; незарегистрированное "
            "остаётся мусором и считается дефектом прогона."
        )
    if not lines:
        return ""
    return "# Инструменты конвейера (вызывай, не полагайся на текст)\n" + "\n".join(lines)


COMMAND_POLICY_NOTE = (
    "# Политика команд\n"
    "Bash-команды проверяет программа: разрушительные (принудительный push, сброс "
    "истории, удаление вне проекта) отклоняются; на редкие рискованные (push, "
    "публикация, привилегии, запросы на недоверенные хосты) хук сам запросит "
    "согласие человека в карточке задачи — ЗАПУСКАЙ команду и жди ответа хука, "
    "ask_person для команд НЕ вызывай (чтобы не спрашивать дважды). Если человек "
    "выбрал «Разрешить всегда» — команда и её варианты уже разрешены. Коммиты, "
    "тесты, сборка, установка зависимостей, обращения к API стенда — свободно."
)


def ask_person_impl(req: RunRequest):
    """Инструмент ask_person: событие в лог прогона → вопрос в БД → ожидание
    ответа (демон) → ответ агенту текстом."""

    async def ask_person(args, ctx=None):
        question = str((args or {}).get("question") or "").strip()
        choices = (args or {}).get("choices") or []
        if isinstance(choices, str):
            choices = [c.strip() for c in choices.split("\n") if c.strip()]
        if not question:
            return {"content": [{"type": "text", "text": "question обязателен"}]}
        choices = [str(c).strip() for c in choices if str(c).strip()][:8]
        await req.emit("question", text=question[:500], data={"choices": choices})
        result = await req.ask_person(question, choices)
        await req.emit(
            "answer",
            text=str(result.get("answer") or "")[:300] or None,
            data={"answered": bool(result.get("answered"))},
        )
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}

    return ask_person


def self_check_impl(req: RunRequest):
    """Инструмент harness_check: проверки проекта с записью результата
    (origin=agent) — агент правит до отчёта, раунд не тратит."""

    async def harness_check(args, ctx=None):
        result = await req.self_check()
        await req.emit("check", text=str(result.get("summary") or "")[:500], data=result)
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}

    return harness_check


def create_tasks_impl(req: RunRequest):
    """Инструмент create_tasks (AH-196): дети истории создаются ПО ХОДУ РАБОТЫ —
    колбэк демона зовёт доменный create_task от агента прогона (та же логика, что
    у блока tasks_create отчёта, AH-195). Ответ несёт коды детей — агент сразу
    использует их в relations_updates. Ошибка колбэка (задача прогона не история,
    проект не найден) — текстом агенту, не падение прогона."""

    async def create_tasks(args, ctx=None):
        tasks = (args or {}).get("tasks")
        if not isinstance(tasks, list) or not tasks:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": "tasks обязателен: непустой список "
                        "{title, description_md, priority, type_key}",
                    }
                ]
            }
        try:
            result = await req.create_tasks(tasks)
        except Exception as err:  # noqa: BLE001 — отказ инструмента текстом, не сбой прогона
            return {
                "content": [{"type": "text", "text": f"create_tasks не выполнен: {str(err)[:300]}"}]
            }
        failed_n = len(result.get("failed") or [])
        await req.emit(
            "create_tasks",
            text=(
                f"создано {len(result.get('created') or [])}, "
                f"пропущено дублей {len(result.get('skipped') or [])}"
                + (f", не создано {failed_n}" if failed_n else "")
            ),
            data=result,
        )
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}

    return create_tasks


def verify_claims_impl(req: RunRequest):
    """Инструмент verify_claims: самопроверка доказательств ДО отчёта —
    агент чинит битые ссылки сам, вместо отказа гейта evidence_mismatch и
    полного повтора этапа. В БД не пишет (официальная запись — у демона)."""

    async def verify_claims(args, ctx=None):
        from pathlib import Path

        from domain.verification.citations import claims_summary, verify_claims

        claims = (args or {}).get("claims")
        if not isinstance(claims, list) or not claims:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": 'claims обязателен: список {text, evidence: ["путь:строка", …]}',
                    }
                ]
            }
        root = str(req.cwd_path or req.worktree_path or ".")
        verifications = verify_claims(claims[:60], Path(root))
        payload = {
            "summary": claims_summary(verifications),
            "results": [
                {
                    "text": v.text,
                    "status": v.status,
                    "checks": [{"ref": c.ref, "ok": c.ok, "detail": c.detail} for c in v.checks],
                }
                for v in verifications
            ],
        }
        await req.emit("check", text=f"самопроверка claims: {payload['summary']}", data=payload)
        return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}

    return verify_claims


def resource_register_impl(req: RunRequest):
    """Инструмент resource_register (FNR_18 4.2.2): «создал ресурс — зарегистрируй».
    Одно обращение — одна запись реестра qa_resource; пара «тип + ссылка»
    уникальна, повторная регистрация обновляет (updated=true). Прогон и задача
    подставляются колбэком из контекста прогона — агент их не передаёт.
    Отказ инструмента — текстом агенту, не падение прогона (по образцу create_tasks)."""

    async def resource_register(args, ctx=None):
        data = args or {}
        kind = str(data.get("kind") or "").strip()
        ref = str(data.get("ref") or "").strip()
        note = data.get("note")
        if not kind or not ref:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": "kind и ref обязательны: тип ресурса "
                        "(container|stack|database|image|demo_data) и ссылка "
                        "(имя контейнера/стека, имя базы, тег образа)",
                    }
                ]
            }
        try:
            result = await req.resource_register(
                kind=kind, ref=ref, note=str(note) if note else None
            )
        except Exception as err:  # noqa: BLE001 — отказ текстом, не сбой прогона
            return {
                "content": [
                    {"type": "text", "text": f"resource_register не выполнен: {str(err)[:300]}"}
                ]
            }
        await req.emit(
            "resource",
            text=f"ресурс зарегистрирован: {kind} {ref}"
            + (" (обновлён)" if result.get("updated") else ""),
            data=result,
        )
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}

    return resource_register


def checklist_sync_impl(req: RunRequest):
    """Инструмент mcp__harness__checklist_sync (FNR-21 FR-1.3): живая запись
    плана и отметок чеклиста напрямую в БД в ходе работы агента."""

    async def checklist_sync(args, ctx=None):
        data = args or {}
        kind = str(data.get("kind") or "").strip() or None
        mode = str(data.get("mode") or "set").strip().lower()
        items = data.get("items")
        if not isinstance(items, list) or not items:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": "items обязателен: непустой список {text, status, position?}",
                    }
                ]
            }
        try:
            result = await req.checklist_sync(kind=kind, mode=mode, items=items)
        except Exception as err:  # noqa: BLE001
            return {
                "content": [
                    {"type": "text", "text": f"checklist_sync не выполнен: {str(err)[:300]}"}
                ]
            }
        await req.emit(
            "checklist",
            text=(
                f"чеклист {result.get('kind', kind or '')}: "
                f"{result.get('done', 0)}/{result.get('total', 0)} закрыто"
            ),
            data=result,
        )
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}

    return checklist_sync


def _read_artifact_file(req: RunRequest, rel_path: str) -> tuple[str | None, str | None]:
    """Безопасно читает artifact_file относительно worktree/cwd (без выхода за корень)."""
    from pathlib import Path

    root = Path(str(req.cwd_path or req.worktree_path or ".")).resolve()
    target = (root / rel_path.strip()).resolve()
    if root != target and root not in target.parents:
        return None, f"artifact_file выходит за пределы рабочей копии: {rel_path}"
    if not target.is_file():
        return None, f"artifact_file не найден: {rel_path}"
    try:
        return target.read_text(encoding="utf-8")[:120_000], None
    except OSError as err:
        return None, f"не удалось прочитать artifact_file: {err}"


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
        if hard:
            directive = (
                "AI-Harness: ОКНО КОНТЕКСТА ПЕРЕПОЛНЕНО — новые чтения, правки и "
                "команды запрещены. Немедленно завершай: 1) git add -A && git commit WIP; "
                "2) mcp__harness__save_handoff (если ещё не собирал); "
                "3) mcp__harness__submit_report. Дальнейшая работа — в свежей сессии."
            )
        else:
            directive = (
                f"AI-Harness: РЕЖИМ МИГРАЦИИ КОНТЕКСТА (окно {lc} ток.). Прекрати новые "
                "исследования и правки: 1) закрой выполненные пункты (checklist_sync); "
                "2) git add -A && git commit WIP; 3) mcp__harness__save_handoff — капсула "
                "≤6000 симв.; 4) mcp__harness__submit_report. Завершённая работа применится "
                "обычным порядком; незавершённая — уедет капсулой в свежую сессию."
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


def submit_report_impl(req: RunRequest):
    """Инструмент mcp__harness__submit_report (FNR-21 FR-3.2): структурированная
    сдача отчёта с мгновенной проверкой перехода внутри сессии."""

    async def submit_report(args, ctx=None):
        from daemon.runner.report_contract import _report_from

        payload = dict(args or {})
        art_file = payload.get("artifact_file")
        if isinstance(art_file, str) and art_file.strip() and not payload.get("artifact_md"):
            content, err = _read_artifact_file(req, art_file)
            if err:
                body = json.dumps({"ok": False, "error": err}, ensure_ascii=False)
                return {"content": [{"type": "text", "text": body}]}
            payload["artifact_md"] = content

        if getattr(req, "validate_report", None) is not None:
            try:
                verdict = await req.validate_report(payload)
            except Exception as err:  # noqa: BLE001
                verdict = {"ok": False, "error": f"ошибка валидации: {str(err)[:300]}"}
            if not verdict.get("ok"):
                return {
                    "content": [{"type": "text", "text": json.dumps(verdict, ensure_ascii=False)}]
                }

        status = str(payload.get("status") or "").strip()
        if status not in ("success", "failed", "blocked"):
            return {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {"ok": False, "error": "status должен быть success|failed|blocked"},
                            ensure_ascii=False,
                        ),
                    }
                ]
            }
        raw_text = json.dumps(payload, ensure_ascii=False)
        report = _report_from(payload, raw_text)
        req.submitted_report = report
        await req.emit(
            "system",
            text=f"отчёт принят через submit_report (status={report.status})",
            data={"status": report.status, "proposed_transition": report.proposed_transition},
        )
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "ok": True,
                            "message": "Отчёт принят. Заверши ответ короткой финальной фразой.",
                        },
                        ensure_ascii=False,
                    ),
                }
            ]
        }

    return submit_report


def harness_server(sdk, req: RunRequest):
    """In-process MCP-сервер «harness»; None — SDK без поддержки или без инструментов."""
    tool = getattr(sdk, "tool", None)
    create = getattr(sdk, "create_sdk_mcp_server", None)
    no_tools = (
        req.ask_person is None
        and req.self_check is None
        and req.create_tasks is None
        and req.resource_register is None
        and getattr(req, "checklist_sync", None) is None
        and getattr(req, "validate_report", None) is None
        and getattr(req, "save_handoff", None) is None
    )
    if tool is None or create is None or no_tools:
        return None
    tools: list = []
    names: list[str] = []
    if getattr(req, "checklist_sync", None) is not None:
        tools.append(
            tool(
                "checklist_sync",
                "Обновить живой чеклист этапа в БД/UI (mode: set|append|update, "
                "kind: developer|reviewer|tester|psi, items: [{text, status, position?}])",
                {"kind": str, "mode": str, "items": list},
            )(checklist_sync_impl(req))
        )
        names.append("checklist_sync")
    if getattr(req, "validate_report", None) is not None:
        tools.append(
            tool(
                "submit_report",
                "Сдать структурированный итог этапа (status, summary_md, proposed_transition, "
                "comments, artifact_kind, artifact_md/artifact_file, claims, unknowns, "
                "checklist_updates, relations_updates, tasks_create, dossier_path, "
                "handoff_md, stack_op, psi_verdict, psi_note)",
                {
                    "status": str,
                    "summary_md": str,
                    "proposed_transition": dict,
                    "comments": list,
                    "artifact_kind": str,
                    "artifact_md": str,
                    "artifact_file": str,
                    "checklist_updates": list,
                    "relations_updates": list,
                    "tasks_create": list,
                    "claims": list,
                    "unknowns": list,
                    "dossier_path": str,
                    "handoff_md": str,
                    "stack_op": dict,
                    "psi_verdict": bool,
                    "psi_note": str,
                },
            )(submit_report_impl(req))
        )
        names.append("submit_report")
    if getattr(req, "save_handoff", None) is not None:
        tools.append(
            tool(
                "save_handoff",
                "Собрать Handoff-капсулу миграции контекста (FNR-21): sections с 5 "
                "строками — goal_and_constraints (≤600), done_and_verified (≤1500), "
                "next_step (≤1200, с файл:строка), pitfalls_and_dead_ends (≤1200), "
                "workspace_state (≤500). Сумма ≤6000 симв. Капсула получает свежая "
                "сессия после миграции",
                {"sections": dict},
            )(save_handoff_impl(req))
        )
        names.append("save_handoff")
    if req.ask_person is not None:
        tools.append(
            tool(
                "ask_person",
                "Задать человеку вопрос посреди работы и дождаться ответа "
                "(choices — варианты ответа)",
                {"question": str, "choices": list},
            )(ask_person_impl(req))
        )
        names.append("ask_person")
    if req.self_check is not None:
        tools.append(
            tool(
                "harness_check",
                "Запустить программные проверки проекта (сборка/тесты/линт) перед отчётом",
                {},
            )(self_check_impl(req))
        )
        names.append("harness_check")
    if req.create_tasks is not None:
        tools.append(
            tool(
                "create_tasks",
                "Создать подзадачи истории по ходу работы (список {title, description_md, "
                "priority, type_key}); возвращает коды созданных задач",
                {"tasks": list},
            )(create_tasks_impl(req))
        )
        names.append("create_tasks")
    tools.append(
        tool(
            "verify_claims",
            "Проверить доказательства (ссылки путь:строка) до отчёта: битые ссылки "
            "чинятся сразу, а не отклоняют переход",
            {"claims": list},
        )(verify_claims_impl(req))
    )
    names.append("verify_claims")
    if req.resource_register is not None:
        tools.append(
            tool(
                "resource_register",
                "Зарегистрировать ресурс, созданный тобой в ходе пробы (контейнер, "
                "стек, база, образ, демо-данные): по реестру демон сам убирает "
                "созданное при любом исходе прогона. Незарегистрированное остаётся "
                "мусором в системе",
                {"kind": str, "ref": str, "note": str},
            )(resource_register_impl(req))
        )
        names.append("resource_register")
    return create("harness", tools=tools), names


# НФТ §4.3.2.4 (AH-287): сбор фактов инструкции остановки — не дольше 2 с;
# задержка/сбой источника не срывают доставку команды (AC-4.3.2.3)
STOP_FACTS_TIMEOUT = 2.0
STOP_FACT_FAIL = "не удалось получить"


async def _stop_requested(req: RunRequest) -> bool:
    """Опрос запроса на остановку: колбэка нет — False; сбой опроса — False
    (fail-open, AC-4.3.2.4: неисправный канал не блокирует инструменты).
    Флаг активной остановки — общий для хуков на req (читает guard bash_hook)."""
    cb = getattr(req, "stop_requested", None)
    if cb is None:
        return False
    try:
        flag = bool(await cb())
    except Exception:  # noqa: BLE001 — сбой опроса не должен блокировать работу
        return False
    if flag:
        req.stop_state["active"] = True
    return flag


async def _stop_facts_safe(req: RunRequest) -> dict:
    """Сбор 4 фактов инструкции с пределом времени (НФТ-2 ≤ 2 с): сбой или
    задержка источника — пустой словарь, каждый факт заменит пометка."""
    cb = getattr(req, "stop_facts", None)
    if cb is None:
        return {}
    try:
        facts = await asyncio.wait_for(cb(), timeout=STOP_FACTS_TIMEOUT)
    except Exception:  # noqa: BLE001 — команда уходит и без фактов (СТ §4.3.2.2 п.6)
        return {}
    return facts if isinstance(facts, dict) else {}


def _fact_line(label: str, value, empty_note: str | None = None) -> str:
    """Строка факта: список — построчно; пустой список — empty_note (факт собран,
    но пуст); отсутствует/None — пометка «не удалось получить» (AC-4.3.2.3)."""
    if isinstance(value, list):
        if not value:
            return f"- {label}: {empty_note or STOP_FACT_FAIL}"
        return "- " + label + ":" + "".join(f"\n  - {str(v)[:200]}" for v in value[:12])
    if value is None or not str(value).strip():
        return f"- {label}: {STOP_FACT_FAIL}"
    return f"- {label}: {str(value)[:300]}"


def stop_instruction(facts: dict) -> str:
    """Инструкция остановки (СТ §4.3.2.2 п.4) с 4 фактами прогона (п.5):
    остановлено человеком; не продолжать и не повторять вызовы; описать
    состояние в handoff_md; завершить отчётом БЕЗ proposed_transition."""
    facts = facts if isinstance(facts, dict) else {}
    body = "\n".join(
        [
            _fact_line("Время работы прогона", facts.get("run_elapsed")),
            _fact_line(
                "Открытые пункты чеклиста (с них продолжит следующий прогон)",
                facts.get("open_checklist"),
                empty_note="открытых пунктов нет",
            ),
            _fact_line("Рабочая копия", facts.get("worktree")),
            _fact_line(
                "Последние действия агента",
                facts.get("recent_actions"),
                empty_note="в логе ещё нет действий",
            ),
        ]
    )
    return (
        "Работа остановлена человеком: у прогона есть запрос на остановку, "
        "вызов инструмента отклонён и НЕ выполнен.\n"
        "НЕ продолжать работу и НЕ повторять вызовы инструментов.\n"
        "Опиши текущее состояние в документе передачи (поле handoff_md отчёта) "
        "и заверши работу итоговым отчётом БЕЗ предложенного перехода "
        "(без proposed_transition).\n"
        "Факты прогона:\n" + body
    )


def _stop_denial(instruction: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": f"AI-Harness: {instruction}",
        }
    }


def stop_hook(req: RunRequest):
    """Хук PreToolUse на ВСЕ инструменты (matcher ".*") — канал доставки команды
    остановки (СТ §4.3.2): пока у прогона есть запрос на остановку, ЛЮБОЙ вызов
    инструмента отклоняется с инструкцией и 4 фактами; каждый следующий вызов —
    снова. Канал работает независимо от политики команд. Без запроса, без
    колбэка или при сбое опроса — {} : ничего не блокируется (fail-open)."""

    async def hook(input_data, tool_use_id=None, context=None):
        if not await _stop_requested(req):
            return {}
        facts = await _stop_facts_safe(req)
        instruction = stop_instruction(facts)
        req.stop_state["instruction"] = instruction
        await req.emit("stop", text=instruction, data={"facts": facts})
        return _stop_denial(instruction)

    return hook


def bash_hook(req: RunRequest, policy: dict):
    """Хук PreToolUse на Bash: allow — пропустить; ask — спросить человека через
    command_ask (вопрос в карточке); refuse/не отвечено — deny с объяснением."""

    async def hook(input_data, tool_use_id=None, context=None):
        data = input_data if isinstance(input_data, dict) else {}
        if data.get("tool_name") not in (None, "Bash"):
            return {}
        # приоритет команды остановки над вопросом согласия (СТ §4.3.2.2 п.8,
        # AC-4.3.2.5): при активной остановке ЛЮБАЯ команда отклоняется с
        # инструкцией остановки, вопрос человеку не создаётся. Порядок вызова
        # хуков SDK не гарантирован — опрос здесь свой, а не надежда на stop_hook
        if await _stop_requested(req):
            instruction = req.stop_state.get("instruction")
            if not instruction:
                instruction = stop_instruction(await _stop_facts_safe(req))
                req.stop_state["instruction"] = instruction
                await req.emit("stop", text=instruction, data={})
            return _stop_denial(instruction)
        cmd = str((data.get("tool_input") or {}).get("command") or "")
        verdict, reason = decide_with_policy(cmd, policy)
        if verdict == ALLOW:
            if reason.startswith("auto_mode:"):
                await req.emit("policy", text=f"auto_mode разрешил: {cmd[:200]} — {reason}")
            return {}
        if verdict == ASK and req.command_ask is not None:
            await req.emit("policy", text=f"запрос согласия на команду: {cmd[:200]}")
            res = await req.command_ask(cmd)
            if res.get("allow"):
                if res.get("always"):
                    # «всегда» действует СРАЗУ в текущем прогоне: policy-словарь
                    # общий с decide_with_policy (замыкание хука)
                    policy["allowed"] = list(policy.get("allowed") or []) + [normalize_command(cmd)]
                await req.emit("policy", text=f"человек разрешил: {cmd[:200]}")
                return {}
            reason = "человек не разрешил команду"
            if res.get("answer"):
                reason += f" ({str(res['answer'])[:200]})"
        await req.emit("policy", text=f"команда отклонена: {cmd[:200]} — {reason}")
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    f"AI-Harness: {reason}. Разрушительные команды выполняет человек "
                    "сам; рискованные команды хук отправит на согласие сам."
                ),
            }
        }

    return hook


def turn_guard_hook(req: RunRequest, threshold: int, soft: int):
    """Хук PreToolUse на ВСЕ инструменты (matcher ".*"): счёт вызовов; на пороге
    (~80 % мягкого лимита) — ОДИН deny с требованием зафиксировать прогресс и
    вернуть отчёт. Раньше сессия обрывалась лимитом без предупреждения и
    исследование (30–86 минут чтения) умирало без единого артефакта."""

    async def hook(input_data, tool_use_id=None, context=None):
        data = input_data if isinstance(input_data, dict) else {}
        tool_name = str(data.get("tool_name") or "")
        if tool_name.startswith("mcp__harness__"):
            return {}  # инструменты конвейера не блокируем: отчёт и проверки — ими
        state = req.turn_state
        state["calls"] = int(state.get("calls") or 0) + 1
        if state["calls"] == threshold and not state.get("warned"):
            state["warned"] = True
            await req.emit(
                "system",
                text=f"предупреждение о лимите ходов: {state['calls']} вызовов инструментов "
                f"(мягкий лимит {soft})",
            )
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": (
                        f"AI-Harness: сессия близка к лимиту ходов ({state['calls']} из {soft}). "
                        "Зафиксируйте прогресс СЕЙЧАС: запишите находки в досье задачи, "
                        "закоммитьте работу, закройте выполненные пункты чеклиста и верните "
                        "итоговый отчёт — на дальнейшие инструменты места почти нет."
                    ),
                }
            }
        return {}

    return hook


def attach_harness(sdk, req: RunRequest, options, fields: set[str]) -> None:
    """Крепит к опциям SDK сервер инструментов и хук политики команд."""
    server = harness_server(sdk, req)
    if server is not None and "mcp_servers" in fields:
        srv, names = server
        servers = dict(getattr(options, "mcp_servers", None) or req.mcp_servers or {})
        servers["harness"] = srv
        options.mcp_servers = servers
        options.allowed_tools = list(options.allowed_tools or []) + [
            f"mcp__harness__{n}" for n in names
        ]
    policy = req.command_policy
    policy_active = bool(policy) and policy.get("mode") != MODE_OFF
    # канал остановки (СТ §4.3.2, AH-287) крепится ВСЕГДА, когда подключён
    # колбэк, — независимо от режима политики команд и soft_turns
    stop_cb = getattr(req, "stop_requested", None)
    # FNR-21 FR-8.1: обрезка длинных выводов активна при заданном каталоге
    # spill и ненулевых лимитах
    truncator_active = bool(
        getattr(req, "outputs_dir", None)
        and (
            int(getattr(req, "tool_output_max_chars", 0) or 0) > 0
            or int(getattr(req, "read_output_max_chars", 0) or 0)
        )
    )
    if (
        not policy_active and not req.soft_turns and stop_cb is None and not truncator_active
    ) or "hooks" not in fields:
        return  # без канала остановки, политики, лимита ходов и обрезки хуки не крепятся
    matcher_cls = getattr(sdk, "HookMatcher", None)
    if matcher_cls is None:
        return
    existing = dict(getattr(options, "hooks", None) or {})
    additions: list = []
    if stop_cb is not None:
        # хук остановки — ПЕРВЫМ в списке PreToolUse (сбор фактов ≤ 2 с + опрос
        # по PK — таймаута 30 с хватает с запасом)
        additions.append(matcher_cls(matcher=".*", hooks=[stop_hook(req)], timeout=30))
    if getattr(req, "usage_snapshot", None) is not None and (req.watermark or {}).get("handoff"):
        # FNR-21 FR-6.2: watermark-монитор окна модели — сразу после остановки
        additions.append(matcher_cls(matcher=".*", hooks=[watermark_hook(req)], timeout=30))
    if policy_active:
        # хук ждёт согласия человека — таймаут хука не должен обрывать ожидание
        # (wait_minutes кладёт policy_from_settings из daemon.question_wait_minutes;
        # раньше ключа в политике не было и таймаут всегда был 16 минут)
        timeout = float(policy.get("wait_minutes") or 15) * 60 + 60
        additions.append(
            matcher_cls(matcher="Bash", hooks=[bash_hook(req, policy)], timeout=timeout)
        )
    if req.soft_turns:
        # предупреждение о близости лимита ходов — matcher ".*" явно (SDK шлёт
        # null для отсутствующего matcher, схема CLI ожидает строку)
        threshold = max(1, int(req.soft_turns * 0.8))
        additions.append(
            matcher_cls(
                matcher=".*", hooks=[turn_guard_hook(req, threshold, req.soft_turns)], timeout=30
            )
        )
    existing["PreToolUse"] = additions + list(existing.get("PreToolUse", []))
    if truncator_active:
        # FNR-21 FR-8.1: PostToolUse-трейнкатор (Bash/MCP лимит и Read — свои);
        # таймаут маленький: хук только пишет файл и режет строку
        existing["PostToolUse"] = [
            matcher_cls(matcher=".*", hooks=[output_truncator_hook(req)], timeout=15)
        ]
    options.hooks = existing
