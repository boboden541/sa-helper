"""Реестр ресурсов проб qa_resource и стековые операции qa_stack_op
(СТ FNR_18 4.2.1/4.2.5): уникальность «тип+ссылка», судьба записей при
удалении прогона/задачи, одна открытая стековая операция на задачу."""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from repository.models import QaResource, QaStackOp
from sqlalchemy.ext.asyncio import async_sessionmaker


def _maker(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


async def _mk_task_run(eng) -> tuple[str, str, str]:
    """Задача common_task + её прогон; (task_id, run_id, agent_id)."""
    async with _maker(eng)() as s:
        await s.execute(
            sa.text(
                "TRUNCATE task, task_run, task_run_log, task_comment, chronicle, "
                "task_artifact, task_question, task_relation, checklist, qa_resource, "
                "qa_stack_op RESTART IDENTITY CASCADE"
            )
        )
        number = (
            await s.execute(
                sa.text(
                    "UPDATE project SET next_number = next_number + 1 "
                    "WHERE mnemonic='AH' RETURNING next_number"
                )
            )
        ).scalar_one()
        code = f"AH-{number - 1}"
        tid, agent = (
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, "
                    "description_md, status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), p.id, :c, tt.id, 'QA-реестр', '', 'in_testing', "
                    "fv.id, 'medium', u.id "
                    'FROM project p, task_type tt, flow_version fv, "user" u '
                    "WHERE p.mnemonic='AH' AND tt.key='common_task' "
                    "AND fv.task_type_id = tt.id AND fv.is_current AND fv.is_published "
                    "AND u.name='Алексей' RETURNING id, "
                    "(SELECT id FROM \"user\" WHERE name='Тестировщик')"
                ),
                {"c": code},
            )
        ).one()
        await s.commit()
    async with _maker(eng)() as s:
        rid = (
            await s.execute(
                sa.text(
                    "INSERT INTO task_run (id, task_id, agent_id, status_key) "
                    "VALUES (gen_random_uuid(), :t, :a, 'in_testing') RETURNING id"
                ),
                {"t": str(tid), "a": str(agent)},
            )
        ).scalar_one()
        await s.commit()
    return str(tid), str(rid), str(agent)


async def test_unique_kind_ref_and_run_delete_sets_null(_test_db):
    tid, rid, _ = await _mk_task_run(_test_db)
    async with _maker(_test_db)() as s:
        s.add(
            QaResource(
                task_id=uuid.UUID(tid), run_id=uuid.UUID(rid), kind="database", ref="ah284_qa"
            )
        )
        await s.commit()
        # дубль «тип + ссылка» отклоняется
        s.add(
            QaResource(
                task_id=uuid.UUID(tid), run_id=uuid.UUID(rid), kind="database", ref="ah284_qa"
            )
        )
        try:
            await s.commit()
            dup_raised = False
        except Exception:
            await s.rollback()
            dup_raised = True
        assert dup_raised
        # удаление прогона: запись выживает, ссылка пустеет (дозор доберёт)
        await s.execute(sa.text("DELETE FROM task_run WHERE id = :r"), {"r": rid})
        await s.commit()
        row = (
            await s.execute(
                sa.text("SELECT run_id, reaped_at FROM qa_resource WHERE ref='ah284_qa'")
            )
        ).first()
        assert row.run_id is None and row.reaped_at is None


async def test_task_delete_cascades_registry(_test_db):
    tid, rid, _ = await _mk_task_run(_test_db)
    async with _maker(_test_db)() as s:
        s.add(
            QaResource(
                task_id=uuid.UUID(tid),
                run_id=uuid.UUID(rid),
                kind="container",
                ref="harness-AH-999-web",
            )
        )
        await s.commit()
        await s.execute(sa.text("DELETE FROM task WHERE id = :t"), {"t": tid})
        await s.commit()
        n = (await s.execute(sa.text("SELECT count(*) FROM qa_resource"))).scalar_one()
    assert n == 0


async def test_stack_op_single_open_per_task(_test_db):
    tid, rid, _ = await _mk_task_run(_test_db)
    async with _maker(_test_db)() as s:
        s.add(QaStackOp(task_id=uuid.UUID(tid), run_id=uuid.UUID(rid), op="restart_daemon"))
        await s.commit()
        # вторая открытая операция той же задачи — частичный уникальный индекс
        s.add(QaStackOp(task_id=uuid.UUID(tid), run_id=uuid.UUID(rid), op="restart_daemon"))
        try:
            await s.commit()
            raised = False
        except Exception:
            await s.rollback()
            raised = True
        assert raised, "одна незавершённая операция на задачу (СТ §4.2.5.2 п.4)"
        # терминальный статус освобождает слот
        await s.execute(
            sa.text("UPDATE qa_stack_op SET status='done', executed_at=now() WHERE task_id=:t"),
            {"t": tid},
        )
        await s.commit()
        s.add(QaStackOp(task_id=uuid.UUID(tid), run_id=uuid.UUID(rid), op="restart_daemon"))
        await s.commit()
        n = (
            await s.execute(
                sa.text("SELECT count(*) FROM qa_stack_op WHERE task_id=:t"), {"t": tid}
            )
        ).scalar_one()
        assert n == 2


async def test_stack_op_invalid_status_rejected(_test_db):
    tid, rid, _ = await _mk_task_run(_test_db)
    async with _maker(_test_db)() as s:
        s.add(QaStackOp(task_id=uuid.UUID(tid), run_id=uuid.UUID(rid), status="running"))
        try:
            await s.commit()
            raised = False
        except Exception:
            await s.rollback()
            raised = True
        assert raised, "CHECK статусов: недопустимое состояние не пишется"
