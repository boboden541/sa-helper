"""Сборка in-process MCP-сервера «harness» (0021): реестр инструментов прогона
и их схемы. Сами имплементации — в harness_tools/migration_tools/psi_tools.
Отдельный модуль — лимит 800 строк на файл (барьер)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from daemon.runner.ask_tool import ask_person_impl
from daemon.runner.harness_tools import (
    checklist_sync_impl,
    create_tasks_impl,
    resource_register_impl,
    self_check_impl,
    submit_report_impl,
    verify_claims_impl,
)
from daemon.runner.migration_tools import save_handoff_impl
from daemon.runner.psi_tools import psi_register_impl

if TYPE_CHECKING:
    from daemon.runner.agent_runner import RunRequest


def _busy_tracking(tool, req: RunRequest):
    """Декоратор инструментов, считающий вызовы в полёте (turn_state["busy"]):
    пока исполняется инструмент демона, раннер не принимает тишину CLI за
    молчание модели и не обрывает сессию таймаутом простоя."""

    def register(name, *args, **kwargs):
        decorate = tool(name, *args, **kwargs)

        def wrap(handler):
            async def tracked(*a, **kw):
                busy = req.turn_state.setdefault("busy", {})
                busy[name] = busy.get(name, 0) + 1
                try:
                    return await handler(*a, **kw)
                finally:
                    busy[name] -= 1
                    if not busy[name]:
                        del busy[name]

            return decorate(tracked)

        return wrap

    return register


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
        and getattr(req, "register_psi", None) is None
    )
    if tool is None or create is None or no_tools:
        return None
    tool = _busy_tracking(tool, req)
    tools: list = []
    names: list[str] = []
    if getattr(req, "checklist_sync", None) is not None:
        tools.append(
            tool(
                "checklist_sync",
                "Обновить живой чеклист этапа в БД/UI (mode: set|append|update, "
                "kind: developer|reviewer|tester|psi, items: [{text, status, reason?, "
                "position?}]). status: todo|in_progress|done|failed|closed|not_done; "
                "не выполнил — not_done с reason (почему), а не done: гейт not_done не "
                "пропускает; closed (неактуален) — тоже с reason",
                {"kind": str, "mode": str, "items": list},
            )(checklist_sync_impl(req))
        )
        names.append("checklist_sync")
    if getattr(req, "validate_report", None) is not None:
        tools.append(
            tool(
                "submit_report",
                "Сдать структурированный итог этапа. ОБЯЗАТЕЛЬНЫ только status и "
                "summary_md — остальные поля опциональны и передаются по мере "
                "надобности (proposed_transition, comments, artifact_kind, "
                "artifact_md/artifact_file, claims, unknowns, checklist_updates, "
                "relations_updates, tasks_create, dossier_path, handoff_md, "
                "stack_op, psi_verdict, psi_note, blocked_reason, choices, "
                "recommended). При status=blocked заполни blocked_reason (≤300 "
                "знаков) — короткая причина «что мешает и что нужно от человека», "
                "попадает на карточку целиком, и решение для человека: choices — "
                "2–4 короткие подписи вариантов, recommended — один из них "
                "(текстом или номером); выбор человека вернёт задачу в работу "
                "сам. Отсутствующее поле передавать не нужно: "
                "пустые значения (null/{}) означают «без перехода».",
                {
                    "type": "object",
                    "properties": {
                        "status": {"type": "string", "enum": ["success", "failed", "blocked"]},
                        "summary_md": {"type": "string"},
                        "proposed_transition": {
                            "oneOf": [
                                {"type": "null"},
                                {
                                    "type": "object",
                                    "properties": {
                                        "to": {"type": "string"},
                                        "reason": {"type": "string"},
                                    },
                                },
                            ]
                        },
                        "comments": {"type": "array", "items": {"type": "string"}},
                        "artifact_kind": {"type": "string"},
                        "artifact_md": {"type": "string"},
                        "artifact_file": {"type": "string"},
                        "checklist_updates": {"type": "array"},
                        "relations_updates": {"type": "array"},
                        "tasks_create": {"type": "array"},
                        "claims": {"type": "array"},
                        "unknowns": {"type": "array"},
                        "dossier_path": {"type": "string"},
                        "handoff_md": {"type": "string"},
                        "stack_op": {"type": "object"},
                        "psi_verdict": {"type": "boolean"},
                        "psi_note": {"type": "string"},
                        "blocked_reason": {"type": "string"},
                        "choices": {"type": "array", "items": {"type": "string"}},
                        "recommended": {"type": "string"},
                    },
                    "required": ["status", "summary_md"],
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
                "workspace_state (≤500). Сумма ≤6000 симв. Плюс code_map (≤2500, "
                "сверх суммы) — КАРТА КОДА «файл:строки — что там»: следующая сессия "
                "читает нужное адресно, а не перечитывает файлы целиком. Плюс "
                "decisions {owner, session} (≤1000, в сумме): owner — каждая строка "
                "с источником (постановка vN / comment:<id> / question:<id> / "
                "канон:<навык>), session — решения сессии с обоснованием. Капсулу "
                "получает свежая сессия после миграции",
                {"sections": dict},
            )(save_handoff_impl(req))
        )
        names.append("save_handoff")
    if getattr(req, "register_psi", None) is not None:
        tools.append(
            tool(
                "register_psi",
                "Зарегистрировать версию ПСИ истории (ПСИ регистрирует агент — "
                "решение владельца 22.12). Аргументы: payload_file — путь к json из "
                ".harness/plans/<код>/, записанный при составлении документа, ИЛИ "
                "sections[] + preamble_md инлайн. Возвращает версию документа.",
                {"payload_file": str, "sections": list, "preamble_md": str},
            )(psi_register_impl(req))
        )
        names.append("register_psi")
    if req.ask_person is not None:
        tools.append(
            tool(
                "ask_person",
                "Выставить человеку вопрос на карточку задачи (НЕ блокирует работу: "
                "ответа ждать не нужно). Читатель — системный аналитик: question по "
                "разделам «Что случилось», «Почему нужен ваш ответ», «Корень», "
                "«Варианты» (каждый — к чему приведёт), «Рекомендую», «Технические "
                "детали» (жаргон — только там); choices — короткие подписи кнопок; "
                "recommended — один из них. Продолжай работу по recommended и явно "
                "укажи выбор в отчёте; ответ человека доедет до следующей сессии.",
                {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string"},
                        "choices": {"type": "array", "items": {"type": "string"}},
                        "recommended": {"type": "string"},
                    },
                    "required": ["question"],
                },
            )(ask_person_impl(req))
        )
        names.append("ask_person")
    if req.self_check is not None:
        tools.append(
            tool(
                "harness_check",
                "Программные проверки проекта перед отчётом в пределах бюджета сессии; "
                "не уложившиеся отложены демону (deferred) — их не перезапускай",
                {},
            )(self_check_impl(req))
        )
        names.append("harness_check")
    if req.create_tasks is not None:
        tools.append(
            tool(
                "create_tasks",
                "Создать подзадачи истории (список {title, description_md, priority, "
                "type_key, tags, depends_on, file_scope}); description_md — полная постановка по "
                "шаблону Планировщика (неполная вернётся в failed с перечнем); tags — "
                "контур ui|backend|db обязателен; depends_on — заголовки соседей или "
                "коды: связь «заблокирована до»; возвращает коды созданных задач. У "
                "ребёнка истории — заявка на проверки приёмки или до двух связанных задач, "
                "которых он будет ждать",
                {"tasks": list},
            )(create_tasks_impl(req))
        )
        names.append("create_tasks")
    tools.append(
        tool(
            "verify_claims",
            "Проверить доказательства до отчёта. Формат claims — список ОБЪЕКТОВ "
            '{"text": "...", "evidence": ["путь:строка", …]}; строки и объекты '
            "без text не проверяются — инструмент вернёт их списком skipped с "
            "причиной, а не молчаливый пустой результат. Утверждение о выполненной "
            "проверке доказывается ссылкой на результат: check:<пачка>[/<id проверки>] "
            "(пачку даёт harness_check и блок проверок контекста) или artifact:<вид>/v<N>.",
            {
                "type": "object",
                "properties": {"claims": {"type": "array"}},
                "required": ["claims"],
            },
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
