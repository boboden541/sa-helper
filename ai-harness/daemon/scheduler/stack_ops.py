"""Стековые операции из отчётов QA (СТ FNR_18 4.2.5): приём запроса операции
над живым стеком в очередь — исполняет ДЕМОН при пустом конвейере, агент сам
живой стек не трогает. Вынесено из reports.py (лимит 800 строк, пуш-барьер
16.12.2026); поведение не менялось. Миксин StackOpsMixin подключается в Daemon.

Приём при включённом ключе daemon.stack_op_enabled, отчёте прогона QA-статуса
(in_testing), отсутствии открытой операции у задачи; неизвестная операция или
отказ приёма — запись в хронику (п.6 правил СТ)."""

from __future__ import annotations

import uuid

import sqlalchemy as sa


class StackOpsMixin:
    async def _apply_stack_op(self, task, run_id, report) -> None:
        """Стековая операция из отчёта QA (FNR_18 4.2.5): приём при включённом
        ключе, отчёте прогона QA-статуса (in_testing), отсутствии открытой
        операции у задачи; неизвестная операция или отказ приёма — запись в
        хронику (п.6 правил СТ)."""
        from repository.models import QaStackOp

        from daemon.scheduler.helpers import _chronicle

        requested = report.stack_op or {}

        def _chron(session, tid, text: str) -> None:
            session.add(_chronicle(tid, "auto", text))

        async with self._maker() as s:
            enabled = (
                await s.execute(
                    sa.text("SELECT value FROM app_setting WHERE key = 'daemon.stack_op_enabled'")
                )
            ).scalar_one_or_none()
            if enabled == "false":
                _chron(
                    s,
                    task.id,
                    "Стековая операция отклонена: приём выключен "
                    f"(daemon.stack_op_enabled=false): {requested.get('op')}",
                )
                await s.commit()
                return
            run_status = (
                (
                    await s.execute(
                        sa.text("SELECT status_key FROM task_run WHERE id = :r"),
                        {"r": str(run_id)} if run_id else {"r": None},
                    )
                ).scalar_one_or_none()
                if run_id
                else None
            )
            if run_status != "in_testing":
                _chron(
                    s,
                    task.id,
                    f"Стековая операция отклонена: отчёт не QA-прогона (статус {run_status})",
                )
                await s.commit()
                return
            op = requested.get("op")
            open_row = (
                await s.execute(
                    sa.text(
                        "SELECT id FROM qa_stack_op WHERE task_id = :t "
                        "AND status IN ('requested','deferred','executing')"
                    ),
                    {"t": str(task.id)},
                )
            ).scalar_one_or_none()
            if open_row is not None:
                _chron(
                    s,
                    task.id,
                    f"Стековая операция отклонена: у задачи уже есть незавершённая ({op})",
                )
                await s.commit()
                return
            if op not in ("restart_daemon",):
                _chron(s, task.id, f"Стековая операция неизвестна — отказ: {op}")
                await s.commit()
                return
            s.add(
                QaStackOp(
                    task_id=task.id,
                    run_id=uuid.UUID(str(run_id)) if run_id else None,
                    op=op,
                    status="requested",
                    note=requested.get("note"),
                )
            )
            _chron(
                s, task.id, f"Стековая операция принята в очередь: {op} (окно — пустой конвейер)"
            )
            await s.commit()
