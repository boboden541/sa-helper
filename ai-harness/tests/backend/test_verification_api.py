"""API верификации и диалога (миграция 0021): вопросы агента (ответ, «всегда
разрешать»), реестр неизвестностей (закрытие), история проверок и доказательств,
данные оракулов в карточке задачи."""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from repository.models import Task, TaskCheck, TaskClaim, TaskQuestion, TaskRun, Unknown, User
from usecase.journal.notifications import raise_event


async def _mk_task(client, **kw):
    payload = {
        "projectId": "AH",
        "type": "common_task",
        "title": "API верификации",
        "priority": "high",
        "authorTag": "by_human",
    }
    payload.update(kw)
    r = await client.post("/api/v1/tasks", json=payload)
    assert r.status_code == 200, r.text
    return r.json()["code"]


async def _task_id(session, code):
    return (await session.execute(sa.select(Task.id).where(Task.code == code))).scalar_one()


async def _agent(session):
    agent = (
        await session.execute(sa.select(User).where(User.name == "Разработчик"))
    ).scalar_one_or_none()
    if agent is None:
        agent = User(name="Разработчик", user_type="agent")
        session.add(agent)
        await session.flush()
    return agent


async def test_question_lifecycle_and_card(client, session):
    code = await _mk_task(client)
    tid = await _task_id(session, code)
    agent = await _agent(session)
    q = TaskQuestion(
        task_id=tid,
        agent_id=agent.id,
        question="Какой порт: 8080 или 8088?",
        choices=["8080", "8088"],
    )
    session.add(q)
    await raise_event(session, code, "agent_question", "Агент ждёт ответа")
    await session.commit()
    qid = str(q.id)

    # карточка несёт вопрос сверху; список — тоже
    card = (await client.get(f"/api/v1/tasks/{code}")).json()
    assert card["questions"][0]["question"].startswith("Какой порт")
    assert card["questions"][0]["status"] == "open"
    items = (await client.get(f"/api/v1/tasks/{code}/questions")).json()["items"]
    assert len(items) == 1

    # повторный ответ на закрытый вопрос — 409; чужой id — 404; мусорный id — 400
    r = await client.post(f"/api/v1/tasks/{code}/questions/{qid}/answer", json={"answer": "8080"})
    assert r.status_code == 200 and r.json()["question"]["status"] == "answered"
    assert r.json()["question"]["answer"] == "8080"
    assert (await client.get(f"/api/v1/tasks/{code}/questions")).json()["items"][0]["status"] == (
        "answered"
    )
    assert (
        await client.post(f"/api/v1/tasks/{code}/questions/{qid}/answer", json={"answer": "ещё"})
    ).status_code == 409
    assert (
        await client.post(
            f"/api/v1/tasks/{code}/questions/{uuid.uuid4()}/answer", json={"answer": "x"}
        )
    ).status_code == 404
    assert (
        await client.post(f"/api/v1/tasks/{code}/questions/not-a-uuid/answer", json={"answer": "x"})
    ).status_code == 400
    # уведомление снято
    await session.rollback()
    notes = (
        await session.execute(
            sa.text(
                "SELECT count(*) FROM notification WHERE code = :c "
                "AND event_key = 'agent_question' AND resolved_at IS NULL"
            ),
            {"c": code},
        )
    ).scalar_one()
    assert notes == 0


async def test_command_consent_remembered_as_always_allowed(client, session):
    code = await _mk_task(client)
    tid = await _task_id(session, code)
    agent = await _agent(session)
    q = TaskQuestion(
        task_id=tid,
        agent_id=agent.id,
        kind="command",
        question="Агент запрашивает разрешение выполнить команду:\ngit push origin task/AH-9",
        choices=["Разрешить", "Разрешить всегда (эта команда)", "Запретить"],
    )
    session.add(q)
    await session.commit()
    r = await client.post(
        f"/api/v1/tasks/{code}/questions/{str(q.id)}/answer",
        json={"answer": "Разрешить всегда (эта команда)"},
    )
    assert r.status_code == 200
    out = r.json()["question"]
    assert out["allow"] is True and out["always"] is True
    allowed = (await client.get(f"/api/v1/tasks/{code}/allowed-commands")).json()["items"]
    assert allowed == ["git push origin task/AH-9"]
    card = (await client.get(f"/api/v1/tasks/{code}")).json()
    assert card["allowedCommands"] == ["git push origin task/AH-9"]
    # запрет — не запоминается
    q2 = TaskQuestion(
        task_id=tid, agent_id=agent.id, kind="command", question="команда:\nrm -rf build"
    )
    session.add(q2)
    await session.commit()
    r2 = await client.post(
        f"/api/v1/tasks/{code}/questions/{str(q2.id)}/answer", json={"answer": "Запретить"}
    )
    assert r2.json()["question"]["allow"] is False
    assert (await client.get(f"/api/v1/tasks/{code}/allowed-commands")).json()["items"] == [
        "git push origin task/AH-9"
    ]
    # забыть команду
    r3 = await client.request(
        "DELETE",
        f"/api/v1/tasks/{code}/allowed-commands",
        json={"command": "git push origin task/AH-9"},
    )
    assert r3.status_code == 200 and r3.json()["removed"] is True
    assert (await client.get(f"/api/v1/tasks/{code}/allowed-commands")).json()["items"] == []


async def test_unknowns_resolve_and_checks_claims_views(client, session):
    code = await _mk_task(client)
    tid = await _task_id(session, code)
    agent = await _agent(session)
    run = TaskRun(
        task_id=tid, agent_id=agent.id, status_key="in_progress", finished_at=sa.func.now()
    )
    session.add(run)
    await session.flush()
    session.add(
        Unknown(task_id=tid, question="Куда пишет cron?", question_hash="h1", severity="high")
    )
    session.add(Unknown(task_id=tid, question="Мелочь", question_hash="h2", severity="low"))
    batch = uuid.uuid4()
    session.add(
        TaskCheck(
            task_id=tid,
            run_id=run.id,
            batch_id=batch,
            origin="daemon",
            check="build",
            title="Сборка",
            passed=False,
            detail="exit 2\nerror: expected `;`",
        )
    )
    session.add(
        TaskClaim(
            task_id=tid,
            run_id=run.id,
            text="утверждение",
            confidence="observed",
            evidence=["a.py:1"],
            verification=[{"ref": "a.py:1", "ok": False, "detail": "нет"}],
            status="mismatch",
        )
    )
    await session.commit()

    card = (await client.get(f"/api/v1/tasks/{code}")).json()
    assert [u["severity"] for u in card["unknowns"]] == ["high", "low"]
    assert card["checks"][0]["title"] == "Сборка" and card["checks"][0]["passed"] is False
    assert card["claims"][0]["status"] == "mismatch"
    assert card["claims"][0]["verification"][0]["ok"] is False

    uid = card["unknowns"][0]["id"]
    r = await client.post(
        f"/api/v1/tasks/{code}/unknowns/{uid}/resolve", json={"resolution": "cron не используется"}
    )
    assert r.status_code == 200 and r.json()["unknown"]["status"] == "resolved"
    assert (
        await client.post(
            f"/api/v1/tasks/{code}/unknowns/{uid}/resolve", json={"resolution": "снова"}
        )
    ).status_code == 409
    assert (
        await client.post(
            f"/api/v1/tasks/{code}/unknowns/{uuid.uuid4()}/resolve", json={"resolution": "x"}
        )
    ).status_code == 404
    chron = (await client.get(f"/api/v1/tasks/{code}/chronicle")).json()["items"]
    assert any("Неизвестность закрыта человеком" in c["message"] for c in chron)

    history = (await client.get(f"/api/v1/tasks/{code}/checks")).json()
    assert len(history["items"]) == 1 and history["latest"][0]["check"] == "build"
    claims = (await client.get(f"/api/v1/tasks/{code}/claims")).json()["items"]
    assert claims[0]["text"] == "утверждение"


async def test_unknown_task_404(client):
    assert (await client.get("/api/v1/tasks/NOPE-9/questions")).status_code == 404
    assert (await client.get("/api/v1/tasks/NOPE-9/unknowns")).status_code == 404
    assert (await client.get("/api/v1/tasks/NOPE-9/checks")).status_code == 404
    assert (await client.get("/api/v1/tasks/NOPE-9/claims")).status_code == 404
    assert (await client.get("/api/v1/tasks/NOPE-9/allowed-commands")).status_code == 404
