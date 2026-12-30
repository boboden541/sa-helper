"""Живые MCP-колбэки демона (FNR-21 FR-1.3 checklist_sync, FR-3.2 submit_report)."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Task, User


def default_checklist_kind(status_key: str | None) -> str:
    """Чеклист этапа по умолчанию по текущему статусу задачи."""
    sk = (status_key or "").strip()
    # psi_review — ревизия документа: шаги ревизора, не план ПСИ (план меняет
    # только регистрация версии)
    if sk in ("in_review", "review_ready", "psi_review"):
        return "reviewer"
    if sk in ("in_testing", "qa_ready"):
        return "tester"
    return "developer"


def checklist_sync_factory(maker, task_id, default_kind: str):
    """Колбэк для mcp__harness__checklist_sync и авто-моста TodoWrite:
    пишет пункты напрямую в Postgres, чтобы UI обновлялся через SSE в реальном времени."""

    async def checklist_sync(
        *, kind: str | None = None, mode: str = "set", items: list[dict] | None = None
    ) -> dict:
        from usecase.journal.checklists import sync_checklist_items

        eff_kind = (kind or "").strip() or default_kind
        async with maker() as s:
            task = await s.get(Task, task_id)
            if task is None:
                return {"ok": False, "error": "Задача не найдена"}
            return await sync_checklist_items(s, task, eff_kind, mode=mode, items=items)

    return checklist_sync


def validate_report_factory(maker, task_id, agent_id, status_key: str):
    """Колбэк валидации для mcp__harness__submit_report (FNR-21 FR-3.2):
    проверяет proposed_transition прямо внутри сессии по FlowGraph задачи,
    возвращая список допустимых переходов при ошибке (0 сгоревших прогонов)."""

    async def validate_report(payload: dict) -> dict:
        status = str(payload.get("status") or "").strip()
        if status not in ("success", "failed", "blocked"):
            return {
                "ok": False,
                "error": f"Недопустимый status={status!r}; ожидается success | failed | blocked",
            }
        summary = str(payload.get("summary_md") or "").strip()
        if not summary:
            return {"ok": False, "error": "summary_md обязателен (опиши итог работы)"}

        # AH-380: канон «комментарии задачи никогда не пустые» — сдача этапа
        # (success/blocked) обязана нести ≥1 комментарий первого лица: итог
        # этапа, что сделано, что дальше. Валидируется сырой payload ДО
        # парсинга: строка вместо массива допустима (парсер разворачивает её
        # в один элемент). failed не трогаем — пустоту закроет страховка
        # демона (_apply_report_txn публикует итог из summary_md).
        raw_comments = payload.get("comments")
        comments = [raw_comments] if isinstance(raw_comments, str) else list(raw_comments or [])
        comments_ok = any(str(c).strip() for c in comments)

        # AH-379 (инцидент AH-377): blocked = причина в blocked_reason, а не выжимка
        # из хвоста summary — на карточке она начиналась с оборванного полуслова.
        # Слияние с AH-380: blocked сдают с ОБА полями (blocked_reason + comments),
        # единая ошибка называет всё недостающее — агент чинит за один повторный
        # вызов, прогон не горит.
        br = payload.get("blocked_reason")
        reason_ok = isinstance(br, str) and bool(br.strip())
        if status == "blocked" and not (reason_ok and comments_ok):
            missing: list[str] = []
            if not reason_ok:
                missing.append(
                    "blocked_reason — одна-две фразы без жаргона (≤300 знаков): что "
                    "случилось и что нужно от человека; видна на доске"
                )
            if not comments_ok:
                missing.append(
                    "comments — комментарий-обращение к человеку по разделам «Что "
                    "случилось», «Почему задача не может продолжить сама», «Корень», «Что "
                    "нужно от вас», «Технические детали» (скилл harness-contract)"
                )
            return {
                "ok": False,
                "error": "status=blocked требует оба поля: " + "; ".join(missing) + ".",
            }

        if status == "blocked":
            from daemon.scheduler.appeal_check import block_appeal_error

            appeal_err = await block_appeal_error(maker, task_id, payload)
            if appeal_err:
                return {"ok": False, "error": appeal_err}

        if status == "success" and not comments_ok:
            return {
                "ok": False,
                "error": (
                    "comments обязателен при success/blocked: ≥1 комментарий от первого "
                    "лица — итог этапа, что сделано, что дальше (карточка задачи не должна "
                    "молчать). Комментировать нечего — продублируй выжимку summary_md "
                    "одним элементом массива."
                ),
            }

        # СТ FNR-22 4.1.4 и 4.1.1: требования к содержанию (semantic) — резервный
        # канал их не обходит, предохранитель сдачи на него не отправляет
        from daemon.scheduler.owner_source import report_owner_error

        owner_err = await report_owner_error(maker, task_id, payload)
        if owner_err:
            return {"ok": False, "error": owner_err, "semantic": True}

        if payload.get("checklist_updates") and maker is not None:
            from usecase.journal.checklist_rules import check_report_updates

            async with maker() as s:
                bad = await check_report_updates(s, payload.get("checklist_updates"))
            if bad:
                return {"ok": False, "error": bad, "semantic": True}

        if status == "success" and maker is not None:
            from usecase.story.psi import unresolved_psi_rejection

            async with maker() as s:
                task = await s.get(Task, task_id)
                rejected = await unresolved_psi_rejection(s, task) if task else None
            if rejected is not None:
                # AH-384 26.12: составитель отчитался «v3 утверждён» поверх
                # отказа — success без новой версии крутил пустые круги
                return {
                    "ok": False,
                    "error": (
                        f"ПСИ v{rejected[0]} отклонён ПСИ-редактором, новой версии нет: "
                        f"исправь документ по причинам отказа (они в контексте) и "
                        f"зарегистрируй v{rejected[0] + 1} (mcp__harness__register_psi), "
                        "потом сдай отчёт. Не можешь исправить — status=blocked с причиной."
                    ),
                }

        pt = payload.get("proposed_transition")
        if status != "success" or pt is None or pt == {}:
            # Пустые формы (null, {}) = «без перехода» — легальный отчёт, задача
            # остаётся на статусе (инцидент AH-374 22.12: клиентская схема
            # обязывала передавать поле, сервер отвергал пустоту — тупик).
            return {"ok": True}
        if not isinstance(pt, dict):
            return {
                "ok": False,
                "error": (
                    'proposed_transition должен быть объектом {"to": "<статус>", "reason": "..."} '
                    "ИЛИ быть опущен (пустое значение = отчёт без перехода)."
                ),
            }
        target = str(pt.get("to") or "").strip()
        if not target:
            # {"to": null} / {"to": ""} — тоже «без перехода»
            return {"ok": True}

        from domain.transition.graph import load_graph
        from usecase.task.transition import task_flow_version_id

        async with maker() as s:
            task = await s.get(Task, task_id)
            if task is None:
                return {"ok": True}
            graph = await load_graph(s, await task_flow_version_id(s, task))
            cur = task.status_key or status_key
            allowed_agent = [
                e.to_status
                for e in graph.edges_from(cur)
                if e.runner in ("agent", "auto_or_agent") and e.to_status != "canceled"
            ]
            edge = graph.edge(cur, target)
            if edge is None:
                return {
                    "ok": False,
                    "error": (
                        f"Нет перехода «{cur}» → «{target}» в flow задачи. "
                        f"Допустимые переходы агента: {', '.join(allowed_agent) or 'нет'}"
                    ),
                    "allowed_transitions": allowed_agent,
                }
            if edge.runner == "auto":
                # Авто-ребро исполняет автозеркало ПОСЛЕ применения отчёта:
                # принимать отчёт (поле игнорируется), а не отвергать — раньше
                # это был тупик «сдай без поля ↔ поле обязательно по схеме».
                return {
                    "ok": True,
                    "note": (
                        f"Переход «{cur}» → «{target}» выполняет автозеркало после "
                        "применения отчёта — поле proposed_transition проигнорировано."
                    ),
                }
            if edge.runner == "human" or target == "canceled":
                return {
                    "ok": False,
                    "error": (
                        f"Переход «{cur}» → «{target}» недоступен агенту (только человек). "
                        f"Допустимые переходы: {', '.join(allowed_agent) or 'нет'}. "
                        "Сдай отчёт БЕЗ proposed_transition — задача останется на статусе, "
                        "человек сделает переход."
                    ),
                    "allowed_transitions": allowed_agent,
                }
            agent = await s.get(User, agent_id)
            if agent is None:
                return {"ok": True}
            # 26.12.2026 (ночь AH-384: 9 прогонов / 30.5M отклонены гейтом «не
            # закрыт пункт чеклиста» уже ПОСЛЕ сдачи): гейт чеклиста — в сессии.
            # Пункт, закрываемый этим же отчётом (checklist_updates), не считается
            open_items = await _open_gate_items(s, task, edge, payload)
            if open_items:
                return {
                    "ok": False,
                    "error": (
                        f"Переход «{cur}» → «{target}» отклонит гейт: не закрыты пункты "
                        f"чеклиста — {'; '.join(open_items[:6])}. Выполни их и отметь "
                        "(mcp__harness__checklist_sync mode=update, status=done; проверка "
                        "не прошла — failed). Не выполнено — status=not_done с reason и отчёт "
                        "без перехода: гейт not_done не пропускает."
                    ),
                }
        return {"ok": True}

    return validate_report


async def _open_gate_items(session, task, edge, payload: dict) -> list[str]:
    """Открытые пункты чеклиста этапа, которые заблокируют переход гейтом:
    только при cond_checklist у ребра и заданном checklist_gate статуса."""
    if not getattr(edge, "cond_checklist", True):
        return []
    gate = (
        await session.execute(
            sa.text(
                "SELECT fs.checklist_gate FROM flow_status fs JOIN flow_version fv "
                "ON fv.id = fs.flow_version_id WHERE fv.task_type_id = :tt "
                "AND fv.is_current AND fs.status_key = :sk"
            ),
            {"tt": str(task.task_type_id), "sk": task.status_key},
        )
    ).scalar_one_or_none()
    if not gate:
        return []
    closing = {
        int(u.get("item_position"))
        for u in (payload.get("checklist_updates") or [])
        if isinstance(u, dict)
        and u.get("checklist_kind") == gate
        and str(u.get("new_status") or "") in ("done", "closed", "failed")
        and str(u.get("item_position") or "").lstrip("-").isdigit()
    }
    rows = (
        await session.execute(
            sa.text(
                "SELECT ci.position, ci.text FROM checklist_item ci JOIN checklist c "
                "ON c.id = ci.checklist_id WHERE c.task_id = :t AND c.kind = :k "
                "AND ci.kind = 'item' AND ci.status IN ('todo', 'in_progress', 'not_done') "
                "ORDER BY ci.position"
            ),
            {"t": str(task.id), "k": gate},
        )
    ).all()
    return [f"№{pos}: {str(text)[:80]}" for pos, text in rows if pos not in closing]
