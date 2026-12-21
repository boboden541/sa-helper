"""Волна 3 FNR-21 FR-5.3: пробная среда поднимается демоном до прогона
тестировщика. Решение о среде (клон для истории, песок для needs_e2e),
парсинг профиля, секция контекста, регистрация в реестре с upsert;
подъём скриптом подменяется — docker в юнит-прогоне не зовётся."""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import QaResource, Task

from daemon.scheduler.qa_lifecycle import (
    QaLifecycleMixin,
    parse_env_ports,
    qa_env_block,
    wait_ports_open,
)

# --- чистые функции ---------------------------------------------------------


def test_parse_env_ports():
    text = (
        "# комментарий\n"
        "COMPOSE_PROJECT_NAME=harness-clone-ah-1\n"
        "AH_BACKEND_PORT=21101\n"
        "AH_FRONTEND_PORT=21102\n"
        "POSTGRES_DB=harness_clone_ah_1\n"
        "AH_ADMINER_PORT=21103\n"
    )
    env = parse_env_ports(text)
    assert env["COMPOSE_PROJECT_NAME"] == "harness-clone-ah-1"
    assert env["AH_BACKEND_PORT"] == "21101"
    assert env["AH_FRONTEND_PORT"] == "21102"
    assert env["POSTGRES_DB"] == "harness_clone_ah_1"
    assert "AH_ADMINER_PORT" not in env  # ключ вне списка — не тащим


def test_qa_env_block_clone_rules():
    block = qa_env_block(
        {
            "mode": "clone",
            "project": "harness-clone-ah-1",
            "AH_BACKEND_PORT": "21101",
            "AH_FRONTEND_PORT": "21102",
            "POSTGRES_DB": "harness_clone_ah_1",
        }
    )
    assert "Готовая среда пробы" in block
    assert "21101" in block and "21102" in block
    assert "НА ПАУЗЕ" in block  # клон-канон: распауза — осознанный шаг
    assert "сам не сноси" in block


async def test_wait_ports_open_false_on_deadline(monkeypatch):
    import daemon.scheduler.qa_lifecycle as ql

    async def refuse(host, port):
        raise OSError("refused")

    monkeypatch.setattr(ql.asyncio, "open_connection", refuse)
    assert await wait_ports_open(("127.0.0.1",), (1,), 0.2) is False


# --- решение о среде --------------------------------------------------------


async def _mk_task(session, type_key: str, status_key: str, code: str):
    return (
        await session.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, :code, t.id, 'Т', '', :sk, fv.id, 'medium', "
                'u.id FROM project p, task_type t, flow_version fv, "user" u '
                "WHERE p.mnemonic='AH' AND t.key = :tk AND fv.task_type_id = t.id "
                "AND fv.is_current AND u.name='Алексей' LIMIT 1 RETURNING id"
            ),
            {"code": code, "sk": status_key, "tk": type_key},
        )
    ).scalar_one()


async def test_mode_story_in_testing_is_clone(session):
    tid = await _mk_task(session, "story", "in_testing", "AH-QAL-STORY")
    task = await session.get(Task, tid)
    mgr = QaLifecycleMixin.__new__(QaLifecycleMixin)
    mode = await mgr._qa_lifecycle_mode(session, task, {})
    assert mode is not None and mode["mode"] == "clone"
    assert mode["project"] == "harness-clone-ah-qal-story"


async def test_mode_needs_e2e_tag_is_sandbox(session, actor_id):
    from repository.models import Tag, TaskTag

    tid = await _mk_task(session, "common_task", "in_testing", "AH-QAL-E2E")
    tag_id = (
        await session.execute(sa.text("SELECT id FROM tag WHERE label='needs_e2e' LIMIT 1"))
    ).scalar_one_or_none()
    if tag_id is None:
        tag = Tag(label="needs_e2e")
        session.add(tag)
        await session.flush()
        tag_id = tag.id
    session.add(TaskTag(task_id=tid, tag_id=tag_id))
    await session.commit()
    task = await session.get(Task, tid)
    mgr = QaLifecycleMixin.__new__(QaLifecycleMixin)
    mode = await mgr._qa_lifecycle_mode(session, task, {})
    assert mode is not None and mode["mode"] == "sandbox"
    assert mode["project"].startswith("harness-sbx-")


async def test_mode_none_for_untagged_common_task(session):
    tid = await _mk_task(session, "common_task", "in_testing", "AH-QAL-PLAIN")
    task = await session.get(Task, tid)
    mgr = QaLifecycleMixin.__new__(QaLifecycleMixin)
    assert await mgr._qa_lifecycle_mode(session, task, {}) is None


async def test_mode_none_when_disabled_or_wrong_status(session):
    tid = await _mk_task(session, "story", "in_progress", "AH-QAL-OFF")
    task = await session.get(Task, tid)
    mgr = QaLifecycleMixin.__new__(QaLifecycleMixin)
    assert await mgr._qa_lifecycle_mode(session, task, {}) is None
    await session.execute(
        sa.text("UPDATE task SET status_key='in_testing' WHERE id=:t"), {"t": str(tid)}
    )
    await session.commit()
    task = await session.get(Task, tid)
    assert (
        await mgr._qa_lifecycle_mode(session, task, {"daemon.qa_lifecycle_enabled": "off"}) is None
    )


# --- полный ensure с подменой скрипта ---------------------------------------


def _mgr_with_fake_script(session, rc: int, code: str):
    mgr = QaLifecycleMixin.__new__(QaLifecycleMixin)

    async def fake_script(args, cwd, project=None):
        env = session  # noqa: F841 — заглушка для сигнатуры
        return rc, "clone: поднят"

    mgr._run_sandbox_script = fake_script

    import daemon.scheduler.qa_lifecycle as ql

    async def ports_ok(hosts, ports, deadline):
        return True

    ql.wait_ports_open = ports_ok
    return mgr


async def test_ensure_raises_and_registers(session, tmp_path):

    tid = await _mk_task(session, "story", "in_testing", "AH-QAL-UP")
    task = await session.get(Task, tid)
    (tmp_path / "ai-harness").mkdir(parents=True)
    (tmp_path / "ai-harness" / ".env.clone.ah-qal-up").write_text(
        "COMPOSE_PROJECT_NAME=harness-clone-ah-qal-up\n"
        "AH_BACKEND_PORT=21111\n"
        "AH_FRONTEND_PORT=21112\n"
        "POSTGRES_DB=harness_clone_ah_qal_up\n",
        encoding="utf-8",
    )
    (tmp_path / "scripts").mkdir()
    mgr = _mgr_with_fake_script(session, 0, "AH-QAL-UP")
    block = await mgr._ensure_qa_environment(session, task, None, {}, str(tmp_path))
    assert block is not None and "Готовая среда пробы" in block
    rows = (
        await session.execute(
            sa.text("SELECT kind, ref, run_id FROM qa_resource WHERE task_id = :t"),
            {"t": str(tid)},
        )
    ).all()
    kinds = {r[0] for r in rows}
    assert kinds == {"stack", "database"}
    assert all(r[2] is None for r in rows)
    assert any(r[1] == "harness-clone-ah-qal-up" for r in rows)


async def test_ensure_failed_script_no_rows_but_chronicle(session, tmp_path):
    tid = await _mk_task(session, "story", "in_testing", "AH-QAL-FAIL")
    task = await session.get(Task, tid)
    mgr = _mgr_with_fake_script(session, 1, "AH-QAL-FAIL")
    block = await mgr._ensure_qa_environment(session, task, None, {}, str(tmp_path))
    assert block is None
    rows = (
        await session.execute(
            sa.text("SELECT count(*) FROM qa_resource WHERE task_id = :t"), {"t": str(tid)}
        )
    ).scalar_one()
    assert rows == 0
    note = (
        await session.execute(
            sa.text("SELECT message FROM chronicle WHERE task_id=:t AND rule_code='QA_LIFECYCLE'"),
            {"t": str(tid)},
        )
    ).scalar_one_or_none()
    assert note and "не поднялась" in note


async def test_ensure_upsert_resets_reaped_rows(session, tmp_path):
    tid = await _mk_task(session, "story", "in_testing", "AH-QAL-UPS")
    task = await session.get(Task, tid)
    (tmp_path / "ai-harness").mkdir(parents=True)
    (tmp_path / "ai-harness" / ".env.clone.ah-qal-ups").write_text(
        "COMPOSE_PROJECT_NAME=harness-clone-ah-qal-ups\nAH_BACKEND_PORT=21121\n"
        "AH_FRONTEND_PORT=21122\nPOSTGRES_DB=harness_clone_ah_qal_ups\n",
        encoding="utf-8",
    )
    session.add(
        QaResource(
            task_id=tid,
            kind="stack",
            ref="harness-clone-ah-qal-ups",
            note="старая запись",
            reaped_at=sa.func.now(),
            reaped_by="run_close",
        )
    )
    await session.commit()
    mgr = _mgr_with_fake_script(session, 0, "AH-QAL-UPS")
    block = await mgr._ensure_qa_environment(session, task, None, {}, str(tmp_path))
    assert block is not None
    rows = (
        await session.execute(
            sa.text(
                "SELECT count(*), count(*) FILTER (WHERE reaped_at IS NULL) "
                "FROM qa_resource WHERE task_id = :t AND kind='stack'"
            ),
            {"t": str(tid)},
        )
    ).first()
    assert rows[0] == 1 and rows[1] == 1  # дубля нет, запись переоткрыта
