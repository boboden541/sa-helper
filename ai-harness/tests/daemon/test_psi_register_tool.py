"""Инструмент mcp__harness__register_psi (решение владельца 22.12 «ПСИ
регистрирует ИИ»): payload из файла/инлайн, доверенный колбэк домена без
HTTP на защищённые порты (щит FNR-18, инцидент AH-374 — 6 отказов на curl).
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from repository.models import Task

from daemon.runner.psi_tools import psi_register_impl


def _req(tmp_path, register=None):
    class _Req:
        cwd_path = str(tmp_path)
        worktree_path = None
        outputs_agent_root = None
        register_psi = register

        async def emit(self, *a, **k):
            return None

    return _Req()


def _impl(req):
    return psi_register_impl(req)


async def test_register_from_payload_file(session, tmp_path):
    tid = (
        await session.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-PSIT', t.id, 'Т', '', 'qa_ready', fv.id, "
                "'medium', u.id FROM project p, task_type t, flow_version fv, \"user\" u "
                "WHERE p.mnemonic='AH' AND t.key='story' AND fv.task_type_id = t.id "
                "AND fv.is_current AND u.name='Алексей' LIMIT 1 RETURNING id"
            )
        )
    ).scalar_one()
    task = await session.get(Task, tid)
    await session.commit()

    (tmp_path / ".harness" / "plans" / "AH-PSIT").mkdir(parents=True)
    payload = {
        "sections": [
            {
                "heading": "Г1",
                "items": [{"action": "шаг", "expected": "ожидание"}],
            }
        ],
        "preambleMd": "преамбула",
    }
    (tmp_path / ".harness" / "plans" / "AH-PSIT" / "psi_payload_v1.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )

    captured: dict = {}

    async def fake_register(sections, preamble_md=None):
        captured["sections"] = sections
        captured["preamble"] = preamble_md
        return {"ok": True, "version": 1}

    req = _req(tmp_path)
    req.register_psi = fake_register
    res = await _impl(req)({"payload_file": ".harness/plans/AH-PSIT/psi_payload_v1.json"})
    text = res["content"][0]["text"]
    assert "версия 1" in text
    assert captured["sections"] == payload["sections"]
    assert captured["preamble"] == "преамбула"


async def test_register_missing_file_reports(session, tmp_path):
    req = _req(tmp_path)

    async def fake_register(sections, preamble_md=None):  # pragma: no cover
        raise AssertionError("не должен вызываться")

    req.register_psi = fake_register
    res = await _impl(req)({"payload_file": ".harness/plans/нет/psi.json"})
    assert "не найден" in res["content"][0]["text"]


async def test_register_callback_error_becomes_text(session, tmp_path):
    tid = (
        await session.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-PSIE', t.id, 'Т', '', 'qa_ready', fv.id, "
                "'medium', u.id FROM project p, task_type t, flow_version fv, \"user\" u "
                "WHERE p.mnemonic='AH' AND t.key='story' AND fv.task_type_id = t.id "
                "AND fv.is_current AND u.name='Алексей' LIMIT 1 RETURNING id"
            )
        )
    ).scalar_one()
    task = await session.get(Task, tid)
    await session.commit()

    async def boom(sections, preamble_md=None):
        raise ValueError("register_psi — только у истории (тип story)")

    req = _req(tmp_path)
    req.register_psi = boom
    res = await _impl(req)(
        {"sections": [{"heading": "Г1", "items": [{"action": "а", "expected": "б"}]}]}
    )
    assert "регистрация не прошла" in res["content"][0]["text"]
