"""Инструмент ask_person: вопрос агента человеку на карточку задачи.

Решение владельца 22.12 «не звать и не ждать»: вопрос НЕ блокирует работу —
инструмент сразу отвечает «вопрос выставлен, продолжай по recommended»; ответ
человека доезжает до следующей сессии через контекст задачи. Вопрос читает
системный аналитик: текст — по разделам обращения (domain/model/appeal.py),
подписи вариантов — короткие. Первый вопрос с недочётами возвращается агенту;
повторный в том же прогоне выставляется как есть — вопрос не теряется.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from domain.model.appeal import (
    QUESTION_SECTIONS,
    QUESTION_TEMPLATE,
    appeal_problems,
    choices_problems,
)

if TYPE_CHECKING:
    from daemon.runner.agent_runner import RunRequest


def _text(payload: dict) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}


def ask_person_impl(req: RunRequest):
    async def ask_person(args, ctx=None):
        question = str((args or {}).get("question") or "").strip()
        choices = (args or {}).get("choices") or []
        if isinstance(choices, str):
            choices = [c.strip() for c in choices.split("\n") if c.strip()]
        if not question:
            return {"content": [{"type": "text", "text": "question обязателен"}]}
        choices = [str(c).strip() for c in choices if str(c).strip()][:8]
        recommended = str((args or {}).get("recommended") or "").strip()[:200] or None
        problems = appeal_problems(
            question, QUESTION_SECTIONS if choices else QUESTION_SECTIONS[:3]
        )
        problems += choices_problems(choices, recommended)
        rejects = req.turn_state.get("ask_rejects", 0)
        if problems and rejects < 1:
            req.turn_state["ask_rejects"] = rejects + 1
            return _text(
                {
                    "ok": False,
                    "error": (
                        "Вопрос читает человек — системный аналитик, не разработчик. Исправь: "
                        + "; ".join(problems)
                        + ". Текст вопроса — по шаблону:\n"
                        + QUESTION_TEMPLATE
                        + "\nchoices — короткие подписи кнопок (до 120 знаков) в том же порядке, "
                        "recommended — один из них (текстом или номером)."
                    ),
                }
            )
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
            return _text(result)
        return _text(
            {
                **result,
                "note": (
                    "Вопрос выставлен на карточку — ответа НЕ ждём. Продолжай работу по "
                    f"рекомендованному сценарию: {recommended or 'твоё лучшее предположение'}. "
                    "Выбор явно укажи в отчёте (summary_md/claims с confidence=inferred). "
                    "Ответ человека увидит следующая сессия в контексте задачи."
                ),
            }
        )

    return ask_person
