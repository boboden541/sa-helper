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

from daemon.runner.migration_tools import (
    _migration_allowed,
    migration_stop_instruction,
    turn_guard_hook,
    watermark_hook,
)
from daemon.runner.tool_truncator import output_truncator_hook, read_guard_hook

if TYPE_CHECKING:
    from daemon.runner.agent_runner import RunRequest


def _tool_reject(error: str) -> dict:
    """Единый формат отказа MCP-инструмента: ok=False + текст ошибки в content."""
    body = json.dumps({"ok": False, "error": error}, ensure_ascii=False)
    return {"content": [{"type": "text", "text": body}]}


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
            "- mcp__harness__submit_report — сдача отчёта этапа. ОБЯЗАТЕЛЬНЫ только "
            "status и summary_md; остальные поля (proposed_transition, comments, "
            "artifact_kind/artifact_md/artifact_file, claims, unknowns) — по мере "
            "надобности, пустые не передавай. Переход валидируется сразу внутри "
            "сессии. При status='blocked' заполни blocked_reason (≤500 знаков) — "
            "короткая причина «что мешает и что нужно от человека», она попадёт "
            "на карточку целиком. Двойной отказ формы — уходи на резервный "
            "JSON-канал (последняя строка ответа), не ретраи."
        )
    if getattr(req, "register_psi", None) is not None:
        lines.append(
            "- mcp__harness__register_psi — регистрация версии ПСИ истории "
            "(payload_file из .harness/plans/<код>/ или sections[]). ПСИ регистрирует "
            "агент: человека на регистрацию не зовут — curl на :8000 запрещён политикой."
        )
    if getattr(req, "save_handoff", None) is not None:
        lines.append(
            "- mcp__harness__save_handoff — капсула передачи свежей сессии (sections: "
            "goal_and_constraints/done_and_verified/next_step/pitfalls_and_dead_ends/"
            "workspace_state, сумма ≤6000 симв.; плюс code_map ≤2500 — карта кода "
            "«файл:строки — что там»). Вызывай по сигналу миграции контекста "
            "или при завершении большого этапа."
        )
    if req.ask_person is not None:
        lines.append(
            "- mcp__harness__ask_person — выставить человеку вопрос на карточку "
            "(question + choices + recommended). НЕ ждёт ответа: продолжай работу "
            "по recommended (или лучшему предположению) и укажи выбор в отчёте "
            "(claims с confidence=inferred). Ответ человека доедет до следующей "
            "сессии. Не додумывай молча решения, которые принадлежат человеку: "
            "порты, удаление данных, внешние публикации, выбор между вариантами "
            "постановки."
        )
    if req.self_check is not None:
        lines.append(
            "- mcp__harness__harness_check — программные проверки проекта в пределах бюджета "
            "сессии. Вызови перед отчётом; красные — исправь и повтори; отложенные (deferred) "
            "демон прогонит сам после отчёта — ради них не повторяй, сдавай submit_report."
        )
    if req.create_tasks is not None:
        lines.append(
            "- mcp__harness__create_tasks — создать подзадачи истории по ходу работы "
            "(список {title, description_md, priority, type_key, tags, depends_on, "
            "file_scope}); всех детей — одним вызовом; у ребёнка истории — только "
            "заявка на исправление проверок приёмки (один элемент, тег acceptance); "
            "демон вернёт коды. description_md — ПОЛНАЯ постановка по шаблону "
            "decomposer-methodology (разделы: как сейчас/как будет, что сделать, "
            "контракты, эталон интерфейса для ui, затрагиваемые компоненты, критерии "
            "приёмки, границы) — неполная вернётся в failed с перечнем недостающего. "
            "tags: обязателен контур ui|backend|db (+ needs_e2e для e2e в AC). "
            "depends_on: заголовки соседей этого вызова или коды задач — демон заведёт "
            "связь «заблокирована до», и автостарт подождёт. file_scope: шаблоны путей, "
            "которые задача меняет (обязателен). Первый ребёнок — «Проверки приёмки» с тегом "
            "acceptance; каждый критерий истории — «AC истории N» у ребёнка или «уровень "
            "истории» в плане."
        )
    lines.append(
        "- mcp__harness__verify_claims — ПРОВЕРЬ доказательства (claims) этим "
        "инструментом ПЕРЕД отчётом: битые ссылки путь:строка чинятся сразу, "
        "а не отклоняют переход гейтом и не сжигают прогон. «Проверено/пройдено» "
        "на ревью и тестировании — только со ссылкой check:<пачка> или artifact:<вид>/v<N>."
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
    "Bash-команды проверяет программа. Человека на командах НЕ ждём (владелец не "
    "дежурит): в своей зоне — досье .harness/plans/<код>/, рабочая копия задачи, "
    "свой стенд harness-<код>-* — можно всё, включая rm -rf и docker. Разрушительное "
    "вне зоны, push, живой конвейер (:8000/:8088/:5433, контейнеры ai-harness-*) — "
    "отказ сразу, без вопроса: выбери путь в своей зоне или опиши нужное действие в "
    "отчёте. ask_person для команд не вызывай. Коммиты, тесты, сборка, установка "
    "зависимостей, API стенда задачи — свободно.\n"
    "# Чтение файлов — адресно\n"
    "Каждый ход оплачивает весь накопленный контекст: большой файл целиком не читай "
    "(Read отклонит его с картой файла) — найди место Grep'ом и читай диапазон "
    "Read(offset, limit). Независимые чтения делай одним ходом (несколько вызовов).\n"
    "# Свой стол — свои операции\n"
    "Трекер конвейера — твой рабочий стол: все записи в него делай MCP-инструментами "
    "(checklist_sync, submit_report, register_psi, create_tasks, resource_register, "
    "save_handoff) — это санкционированный канал мимо HTTP, дубликатов и согласий. "
    "HTTP-записи на порты живого контура (:8000/:8088) остаются закрытыми.\n"
    "# Рабочие файлы — в досье\n"
    "Всё, что должно пережить сессию (payload-сборщики, черновики, протоколы "
    "самопроверки), пиши ТОЛЬКО в досье задачи (.harness/plans/<код>/). /tmp — ящик "
    "на час: ночью его прибирают, файлы из него сессию не переживают."
)


def ask_person_impl(req: RunRequest):
    """Инструмент ask_person (решение владельца 22.12 «не звать и не ждать» +
    автовыбор рекомендованного сценария): вопрос пишется на карточку и НЕ
    блокирует работу — инструмент сразу отвечает «вопрос выставлен, продолжай
    по recommended». Ответ человека доезжает до следующей сессии через
    контекст задачи (секция «Открытые вопросы»)."""

    async def ask_person(args, ctx=None):
        question = str((args or {}).get("question") or "").strip()
        choices = (args or {}).get("choices") or []
        if isinstance(choices, str):
            choices = [c.strip() for c in choices.split("\n") if c.strip()]
        if not question:
            return {"content": [{"type": "text", "text": "question обязателен"}]}
        choices = [str(c).strip() for c in choices if str(c).strip()][:8]
        recommended = str((args or {}).get("recommended") or "").strip()[:200] or None
        await req.emit(
            "question",
            text=question[:500],
            data={"choices": choices, "recommended": recommended},
        )
        result = await req.ask_person(question, choices)
        if result.get("answered"):
            # колбэк дождался ответа (легаси-режим ожидания) — вернём как есть
            await req.emit(
                "answer",
                text=str(result.get("answer") or "")[:300] or None,
                data={"answered": True},
            )
            return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}
        result = {
            **result,
            "note": (
                "Вопрос выставлен на карточку — ответа НЕ ждём. Продолжай работу по "
                f"рекомендованному сценарию: {recommended or 'твоё лучшее предположение'}. "
                "Выбор явно укажи в отчёте (summary_md/claims с confidence=inferred). "
                "Ответ человека увидит следующая сессия в контексте задачи."
            ),
        }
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
                        "{title, description_md, priority, type_key, tags}",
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
    полного повтора этапа. В БД не пишет (официальная запись — у демона).
    Неправильный формат заявки НЕ пропускается молча (инцидент AH-374:
    строковые заявки давали «0 parsed» без объяснения) — попадает в skipped
    с причиной и образцом формата."""

    async def verify_claims(args, ctx=None):
        from pathlib import Path

        from domain.verification.citations import claims_summary, verify_claims

        claims = (args or {}).get("claims")
        if not isinstance(claims, list) or not claims:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": "claims обязателен: список ОБЪЕКТОВ "
                        '{"text": "...", "evidence": ["путь:строка", …]}. '
                        "Пример: "
                        '[{"text": "эндпоинт существует", '
                        '"evidence": ["ai-harness/backend/src/api/controllers/x.py:97"]}]. '
                        "Утверждение о выполненной проверке доказывается ссылкой на "
                        "результат: check:<пачка>[/<id проверки>] или artifact:<вид>/v<N>.",
                    }
                ]
            }
        skipped: list[dict] = []
        clean: list[dict] = []
        for i, raw in enumerate(claims[:60]):
            text = str((raw or {}).get("text") or "").strip() if isinstance(raw, dict) else ""
            if not text:
                skipped.append(
                    {
                        "position": i,
                        "reason": "заявка не объект или пустой text",
                        "expected": '{"text": "...", "evidence": ["путь:строка"]}',
                    }
                )
            else:
                clean.append(raw)
        root = str(req.cwd_path or req.worktree_path or ".")
        # FNR-22 4.1.5: ссылки check:/artifact: резолвит демон по реестрам; на
        # ревью/тестировании «проверено» без ссылки на результат — расхождение
        resolved = await req.resolve_records(clean) if req.resolve_records else {}
        verifications = verify_claims(
            clean,
            Path(root),
            records=resolved.get("records") if req.resolve_records else None,
            strict=bool(resolved.get("strict")),
        )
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
        if skipped:
            payload["skipped"] = skipped
            payload["note"] = (
                f"{len(skipped)} заявок пропущено из-за формата — исправь и повтори вызов; "
                "формат: список объектов {text, evidence}."
            )
        await req.emit(
            "check",
            text=f"самопроверка claims: {payload['summary']}"
            + (f", пропущено {len(skipped)}" if skipped else ""),
            data=payload,
        )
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
    raw = rel_path.strip()
    target = (root / raw).resolve()
    # досье задачи — в главной копии (канон «рабочие файлы — в досье»), а
    # рабочая копия — .harness/worktrees/<код>: прежняя проверка отклоняла
    # досье как «вне рабочей копии» (AH-387/390 25.12 — отчёты не сдавались)
    roots = [root]
    if req.outputs_agent_root:
        roots.append(Path(str(req.outputs_agent_root)) / ".harness" / "plans" / req.task_code)
        if not target.is_file():
            alt = (Path(str(req.outputs_agent_root)) / raw).resolve()
            if alt.is_file():
                target = alt
    if not any(r.resolve() == target or r.resolve() in target.parents for r in roots):
        return None, f"artifact_file выходит за пределы рабочей копии и досье задачи: {rel_path}"
    if not target.is_file():
        return None, f"artifact_file не найден: {rel_path}"
    try:
        return target.read_text(encoding="utf-8")[:120_000], None
    except OSError as err:
        return None, f"не удалось прочитать artifact_file: {err}"


def submit_report_impl(req: RunRequest):
    """Инструмент mcp__harness__submit_report (FNR-21 FR-3.2): структурированная
    сдача отчёта с мгновенной проверкой перехода внутри сессии. Предохранитель
    (инцидент AH-374 22.12: 7–10 попыток сдачи одной формы жгли по полному
    кругу контекста): та же ошибка дважды или три любые за сессию — ответ
    требует уйти на резервный JSON-канал, а не ретраить форму."""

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
                error_text = str(verdict.get("error") or "")[:300]
                req.submit_errors.append(error_text)
                reserve_directive = ""
                if verdict.get("semantic"):
                    # FNR-22: требование к содержанию резервный канал не снимает —
                    # демон проверяет его же при применении отчёта
                    reserve_directive = (
                        " Это требование к содержанию отчёта: резервный канал проверяется "
                        "теми же правилами — без исправления переход не применится."
                    )
                same = sum(1 for e in req.submit_errors if e == error_text)
                if same >= 2 or len(req.submit_errors) >= 3:
                    reserve_directive += (
                        " ПОВТОРНЫЙ ОТКАЗ — НЕ ретраи submit_report: сдай отчёт резервным "
                        "каналом — один JSON-объект ПОСЛЕДНЕЙ строкой ответа без markdown "
                        "(status, summary_md, comments; при blocked ещё blocked_reason) — "
                        "и заверши сессию. Форма уже корректна настолько, насколько нужно "
                        "демону; разбор делает демон."
                    )
                    await req.emit(
                        "system",
                        text=f"предохранитель сдачи: {len(req.submit_errors)} отказов "
                        "submit_report — агент направлен на резервный JSON-канал",
                    )
                verdict = {**verdict, "reserve": reserve_directive}
                return {
                    "content": [{"type": "text", "text": json.dumps(verdict, ensure_ascii=False)}]
                }

        status = str(payload.get("status") or "").strip()
        if status not in ("success", "failed", "blocked"):
            return _tool_reject("status должен быть success|failed|blocked")
        # AH-379: blocked = причина в blocked_reason (канон harness-contract).
        # Ошибка прямо в сессии — агент чинит за 1 ход, прогон не горит. Fallback
        # «хвост summary» остаётся только отчётам мимо инструмента (легаси).
        br = payload.get("blocked_reason")
        if status == "blocked" and not (isinstance(br, str) and br.strip()):
            return _tool_reject(
                "status=blocked требует blocked_reason — короткая "
                "человеческая причина «что мешает и что нужно от "
                "человека» (≤500 знаков, одна связная фраза). Без поля "
                "причина на карточке вырезается из хвоста summary и "
                "теряет начало. Заполни blocked_reason и вызови "
                "submit_report снова."
            )
        raw_text = json.dumps(payload, ensure_ascii=False)
        report = _report_from(payload, raw_text)
        report.via_tool = True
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
    колбэка или при сбое опроса — {} : ничего не блокируется (fail-open).
    Исключение — стоп-кран окна контекста (turn_state.stop_requested ставит
    watermark-хук): коммит и капсула разрешены, причина — честная."""

    async def hook(input_data, tool_use_id=None, context=None):
        if not await _stop_requested(req):
            return {}
        if req.turn_state.get("stop_requested"):
            if _migration_allowed(input_data):
                return {}
            instruction = migration_stop_instruction()
            req.stop_state["instruction"] = instruction
            await req.emit("stop", text=instruction, data={"cause": "context_window"})
            return _stop_denial(instruction)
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
            if req.turn_state.get("stop_requested") and _migration_allowed(input_data):
                return {}  # перенос контекста: коммит разрешён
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
        if verdict == ASK and policy.get("no_wait"):
            # решение владельца 25.12: конвейер не ждёт человека на командах —
            # синхронный вопрос ночью сжигал попытки (turn_idle) и блокировал
            # задачи. Рискованное вне своей зоны — отказ с причиной и обходом
            reason = (
                f"{reason}; конвейер не ждёт человека на командах — выбери путь в "
                "своей зоне (досье .harness/plans/<код>, рабочая копия, свой стенд "
                "harness-<код>) или опиши нужное действие в отчёте"
            )
        elif verdict == ASK and req.command_ask is not None:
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


def attach_harness(sdk, req: RunRequest, options, fields: set[str]) -> None:
    """Крепит к опциям SDK сервер инструментов и хук политики команд."""
    from daemon.runner.harness_server import harness_server  # лениво: цикл импорта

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
    guarded = bool(getattr(req, "path_guard", None))  # FNR-22 4.2.4: охрана путей
    hooked = policy_active or req.soft_turns or stop_cb is not None or truncator_active
    if not (hooked or guarded) or "hooks" not in fields:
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
    if int(getattr(req, "read_full_max_lines", 0) or 0) > 0:
        # B-5.4 + 26.12: адресное чтение (Read и cat/sed большого файла) и
        # e2e только по затронутым спекам
        guard = read_guard_hook(req, req.read_full_max_lines)
        additions.append(matcher_cls(matcher="Read", hooks=[guard], timeout=15))
        additions.append(matcher_cls(matcher="Bash", hooks=[guard], timeout=15))
    if guarded:
        from daemon.runner.path_guard import guard_matcher

        additions.append(guard_matcher(matcher_cls, req))
    existing["PreToolUse"] = additions + list(existing.get("PreToolUse", []))
    if truncator_active:
        # FNR-21 FR-8.1: PostToolUse-трейнкатор (Bash/MCP лимит и Read — свои);
        # таймаут маленький: хук только пишет файл и режет строку
        existing["PostToolUse"] = [
            matcher_cls(matcher=".*", hooks=[output_truncator_hook(req)], timeout=15)
        ]
    options.hooks = existing
