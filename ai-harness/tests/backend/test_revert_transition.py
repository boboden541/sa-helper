"""Контракт отката последнего перехода (AH-375): POST /api/v1/tasks/{code}/revert-transition.

Служебный доменный undo мимо рёбер графа: прежний статус восстанавливается из
сообщения хроники «Перевод: «X» → «Y»»/«Форс: …». Все отказы правил — HTTP 200
applied=false с русской причиной; 404 — нет задачи; 403 — актор не человек.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import secrets

import sqlalchemy as sa
from repository.models import Chronicle, Session, Task, TaskArtifact, TaskRun


async def _mk_task(client, **kw) -> str:
    payload = {
        "projectId": "AH",
        "type": "common_task",
        "title": "Откат перехода",
        "priority": "high",
        "authorTag": "by_human",
    }
    payload.update(kw)
    r = await client.post("/api/v1/tasks", json=payload)
    assert r.status_code == 200, r.text
    return r.json()["code"]


async def _task_id(session, code) -> str:
    return (
        await session.execute(sa.text("SELECT id FROM task WHERE code = :c"), {"c": code})
    ).scalar_one()


async def _human_transition(client, code: str, to: str) -> None:
    """Ручной переход человеком по умолчанию (dev-режим: первый human)."""
    r = await client.post(
        f"/api/v1/tasks/{code}/transitions", json={"to": to, "comment": "тестовый переход"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["applied"] is True, r.text


async def _revert(client, code: str):
    return await client.post(f"/api/v1/tasks/{code}/revert-transition")


async def _last_transition(session, code: str) -> Chronicle:
    return (
        await session.execute(
            sa.select(Chronicle)
            .join(Task, Task.id == Chronicle.task_id)
            .where(
                Task.code == code,
                Chronicle.event_type.in_(("transition", "force")),
            )
            .order_by(Chronicle.created_at.desc(), Chronicle.id.desc())
            .limit(1)
        )
    ).scalar_one()


async def test_revert_happy_path(client, session):
    """human pending→todo через API, revert → pending, хроника REVERT, счётчики не тронуты."""
    code = await _mk_task(client)  # pending
    await _human_transition(client, code, "todo")

    agent_id = (
        await session.execute(sa.text("SELECT id FROM \"user\" WHERE user_type='agent' LIMIT 1"))
    ).scalar_one()
    tid = await _task_id(session, code)
    # резерв и счётчик выставлены до отката: revert НЕ должен их трогать
    await session.execute(
        sa.update(Task)
        .where(Task.code == code)
        .values(
            reserved_by=agent_id,
            retry_count=2,
            merge_pending_since=dt.datetime.now(dt.timezone.utc),
        )
    )
    await session.commit()

    r = await _revert(client, code)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["applied"] is True
    assert body["status"] == "pending"
    assert body["reason"] is None

    card = (await client.get(f"/api/v1/tasks/{code}")).json()
    assert card["statusKey"] == "pending"

    revert_row = (
        await session.execute(
            sa.select(Chronicle).where(
                Chronicle.task_id == tid, Chronicle.rule_code == "REVERT"
            )
        )
    ).scalar_one()
    assert revert_row.event_type == "transition"
    assert revert_row.author_kind == "human"
    assert revert_row.message == "Откат: «К работе» → «На рассмотрении» (undo)"

    row = (
        await session.execute(sa.select(Task).where(Task.code == code))
    ).scalar_one()
    assert row.status_key == "pending"
    assert row.reserved_by is not None  # reserved_* не трогаем
    assert row.retry_count == 2  # счётчики не сбрасываем
    assert row.merge_pending_since is not None


async def test_revert_after_force(client, session):
    """Форс-переход тоже откатывается: парс «Форс: «X» → «Y»»."""
    code = await _mk_task(client)  # pending
    r = await client.post(
        f"/api/v1/tasks/{code}/force", json={"to": "in_progress", "reason": "ручное вмешательство"}
    )
    assert r.status_code == 200 and r.json()["applied"] is True

    r = await _revert(client, code)
    assert r.status_code == 200, r.text
    assert r.json()["applied"] is True and r.json()["status"] == "pending"
    card = (await client.get(f"/api/v1/tasks/{code}")).json()
    assert card["statusKey"] == "pending"


async def test_refuse_after_run_started(client, session):
    """После перехода запущен прогон агента → откат отказан."""
    code = await _mk_task(client)
    await _human_transition(client, code, "todo")
    ts = (await _last_transition(session, code)).created_at

    agent_id = (
        await session.execute(sa.text("SELECT id FROM \"user\" WHERE user_type='agent' LIMIT 1"))
    ).scalar_one()
    await session.execute(
        sa.insert(TaskRun).values(
            task_id=await _task_id(session, code),
            agent_id=agent_id,
            status_key="in_progress",
            attempt_no=1,
            started_at=ts + dt.timedelta(seconds=1),
        )
    )
    await session.commit()

    r = await _revert(client, code)
    assert r.status_code == 200
    body = r.json()
    assert body["applied"] is False
    assert "прогон" in body["reason"]
    assert body["status"] is None
    card = (await client.get(f"/api/v1/tasks/{code}")).json()
    assert card["statusKey"] == "todo"  # статус не изменился


async def test_refuse_after_artifact(client, session):
    """После перехода создан отчёт (любой вид) → откат отказан."""
    code = await _mk_task(client)
    await _human_transition(client, code, "todo")
    ts = (await _last_transition(session, code)).created_at

    human_id = (
        await session.execute(sa.text("SELECT id FROM \"user\" WHERE user_type='human' LIMIT 1"))
    ).scalar_one()
    await session.execute(
        sa.insert(TaskArtifact).values(
            task_id=await _task_id(session, code),
            kind="dev_report",
            version=1,
            body_md="отчёт после перехода",
            created_by=human_id,
            created_at=ts + dt.timedelta(seconds=1),
        )
    )
    await session.commit()

    r = await _revert(client, code)
    assert r.status_code == 200
    body = r.json()
    assert body["applied"] is False
    assert "отчёт" in body["reason"]


async def test_refuse_not_last_transition(client, session):
    """Последний переход хроники не приводит в текущий статус → откат отказан."""
    code = await _mk_task(client)
    await _human_transition(client, code, "todo")
    # статус изменили мимо хроники: «К работе» в сообщении ≠ текущий «В работе»
    await session.execute(
        sa.update(Task).where(Task.code == code).values(status_key="in_progress")
    )
    await session.commit()

    r = await _revert(client, code)
    assert r.status_code == 200
    body = r.json()
    assert body["applied"] is False
    assert "не удалось определить прежний статус" in body["reason"].lower()


async def test_refuse_from_terminal(client, session):
    """Текущий статус терминальный (is_terminal по графу) → откат отказан."""
    code = await _mk_task(client)
    await _human_transition(client, code, "todo")
    await _human_transition(client, code, "canceled")  # todo → canceled (human)

    r = await _revert(client, code)
    assert r.status_code == 200
    body = r.json()
    assert body["applied"] is False
    assert "терминальн" in body["reason"]
    card = (await client.get(f"/api/v1/tasks/{code}")).json()
    assert card["statusKey"] == "canceled"


async def test_revert_twice_refused(client, session):
    """Повторный undo: последний переход — уже REVERT → отказ."""
    code = await _mk_task(client)
    await _human_transition(client, code, "todo")
    r1 = await _revert(client, code)
    assert r1.json()["applied"] is True

    r2 = await _revert(client, code)
    assert r2.status_code == 200
    body = r2.json()
    assert body["applied"] is False
    assert "REVERT" in body["reason"] or "откат" in body["reason"].lower()


async def test_no_transitions_refused(client, session):
    """Задача без переходов → отказ «нет переходов».

    Свежая задача — главный случай: событие создания пишется в хронику с
    event_type=transition (create_task.py, «Задача создана, стартовый статус…»),
    но переходом не является — не должно подменять отказ «нет переходов»
    на «не удалось определить прежний статус» (ревью AH-375, A1)."""
    code = await _mk_task(client)

    r = await _revert(client, code)
    assert r.status_code == 200
    body = r.json()
    assert body["applied"] is False
    assert "Нет переходов" in body["reason"]
    assert body["status"] is None

    # и при полностью пустой хронике — тот же отказ
    await session.execute(
        sa.text("DELETE FROM chronicle WHERE task_id = :t"), {"t": await _task_id(session, code)}
    )
    await session.commit()

    r = await _revert(client, code)
    assert r.status_code == 200
    assert r.json()["applied"] is False
    assert "Нет переходов" in r.json()["reason"]


async def test_unknown_task_404(client):
    r = await client.post("/api/v1/tasks/NOPE-9/revert-transition")
    assert r.status_code == 404


async def test_domain_error_maps_to_404(client, monkeypatch):
    """Домен-ошибка usecase → контрактные 404 (ревью AH-375, A2).

    Гонка «задача удалена после предзагрузки»: usecase не находит задачу под
    with_for_update → контроллер обязан поймать DomainError и отдать 404, как
    golden transition_view/card_view, а не 400 глобальным обработчиком."""
    code = await _mk_task(client)  # задача есть на момент предзагрузки…
    from api.controllers import transitions as transitions_mod
    from domain.model.validators import DomainError

    async def _task_vanished(session, actor, code, *, commit=True):
        # …но к моменту with_for_update-загрузки в usecase уже удалена
        raise DomainError(f"Задача {code} не найдена", tech="task not found")

    monkeypatch.setattr(transitions_mod, "revert_last_transition", _task_vanished)

    r = await _revert(client, code)
    assert r.status_code == 404, r.text


async def test_agent_forbidden_403(client, session):
    """Актор — агент (кука сессии агента) → 403, задача не меняется."""
    code = await _mk_task(client)
    await _human_transition(client, code, "todo")

    agent_id = (
        await session.execute(
            sa.text("SELECT id FROM \"user\" WHERE user_type='agent' LIMIT 1")
        )
    ).scalar_one()
    token = secrets.token_urlsafe(32)
    session.add(
        Session(
            user_id=agent_id,
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
            expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1),
        )
    )
    await session.commit()
    client.cookies.set("ai_harness_session", token)

    r = await _revert(client, code)
    assert r.status_code == 403, r.text
    card = (await client.get(f"/api/v1/tasks/{code}")).json()
    assert card["statusKey"] == "todo"


async def test_unparseable_message_refused(client, session):
    """Сообщение последнего перехода не парсится → «не удалось определить прежний статус»."""
    code = await _mk_task(client)
    await _human_transition(client, code, "todo")
    ts = (await _last_transition(session, code)).created_at
    await session.execute(
        sa.insert(Chronicle).values(
            task_id=await _task_id(session, code),
            event_type="transition",
            author_kind="human",
            message="Ручная правка статуса без принятого формата",
            created_at=ts + dt.timedelta(seconds=1),
        )
    )
    await session.commit()

    r = await _revert(client, code)
    assert r.status_code == 200
    body = r.json()
    assert body["applied"] is False
    assert "не удалось определить прежний статус" in body["reason"].lower()


async def test_refuse_author_not_human(client, session):
    """Последний переход выполнен автоматом (AUTO_START) → откат отказан."""
    code = await _mk_task(client)
    await _human_transition(client, code, "todo")
    ts = (await _last_transition(session, code)).created_at
    await session.execute(
        sa.insert(Chronicle).values(
            task_id=await _task_id(session, code),
            event_type="transition",
            author_kind="auto",
            rule_code="AUTO_START",
            message="Перевод: «К работе» → «В работе» (правило AUTO_START) — автомат",
            created_at=ts + dt.timedelta(seconds=1),
        )
    )
    await session.execute(
        sa.update(Task).where(Task.code == code).values(status_key="in_progress")
    )
    await session.commit()

    r = await _revert(client, code)
    assert r.status_code == 200
    body = r.json()
    assert body["applied"] is False
    assert "не человеком" in body["reason"]
