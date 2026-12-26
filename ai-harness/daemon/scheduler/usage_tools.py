"""Фабрики watermark-миграции контекста (FNR-21 FR-6.2/6.3): снимок расхода
прогона для хука-монитора окна и запись handoff-капсулы. Отдельный миксин —
лимит 800 строк на файл (проверка длины барьера)."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Task


class UsageMixin:
    # --- фабрики watermark-миграции (usage_snapshot / save_handoff) ---

    def _usage_snapshot_factory(self, task, run_id):
        """usage_snapshot() для watermark-хука (FNR-21 FR-6.2): заполненность окна
        последнего хода + токены прогона и задачи (по PK — тот же паттерн, что
        канал остановки; вызывается на каждый инструмент, запрос должен быть
        дешёвым). None-строка — прогон уже закрыт."""

        async def usage_snapshot() -> dict | None:
            async with self._maker() as s:
                row = (
                    await s.execute(
                        sa.text(
                            "SELECT tr.last_context_tokens, "
                            "tr.input_tokens + tr.output_tokens + tr.cache_tokens, "
                            "coalesce((SELECT sum(t2.input_tokens + t2.output_tokens "
                            "+ t2.cache_tokens) FROM task_run t2 "
                            "WHERE t2.task_id = tr.task_id), 0) "
                            "FROM task_run tr WHERE tr.id = :r"
                        ),
                        {"r": str(run_id)},
                    )
                ).first()
            if row is None:
                return None
            return {
                "last_context": int(row[0] or 0),
                "run_tokens": int(row[1] or 0),
                "task_tokens": int(row[2] or 0),
            }

        return usage_snapshot

    def _save_handoff_factory(self, task, agent_id):
        """save_handoff(sections) для раннера (FNR-21 FR-6.3): валидация капсулы
        (лимиты секций, сумма ≤6000 — ValueError агенту) и запись тем же
        сохранителем, что stop-документы: task_artifact kind=handoff v(max+1)
        + файл .harness/handoffs/<код>.md."""

        async def save_handoff(sections: dict) -> dict:
            from daemon.scheduler.handoff import build_capsule_md, capsule_owner_lines
            from daemon.scheduler.owner_source import check_owner_sources, format_error

            text = build_capsule_md(sections if isinstance(sections, dict) else {})
            async with self._maker() as s:
                fresh = await s.get(Task, task.id)
                if fresh is None:
                    raise ValueError("задача прогона не найдена")
                # СТ FNR-22 4.1.4: «решение владельца» — только с источником
                errs = await check_owner_sources(
                    s, fresh, {"капсула": text}, capsule_owner_lines(sections)
                )
                if errs:
                    raise ValueError("капсула не принята: " + format_error(errs))
                file_path, ver, _note = await self._save_handoff_document(s, fresh, text, agent_id)
                await s.commit()
            return {
                "ok": True,
                "version": ver,
                "chars": len(text),
                "file": str(file_path) if file_path else None,
            }

        return save_handoff
