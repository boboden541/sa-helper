"""Результат проверки списком случаев (решение владельца 30.12): выдача log.txt и
снимков-доказательств только по объявленным путям; контекст следующего прогона
показывает упавшие случаи (ожидали / получили), а не последнюю строку вывода."""

from __future__ import annotations

import sqlalchemy as sa
from api.controllers.journal.check_artifacts import artifact_paths, resolve_artifact
from repository.models import Task, TaskCheck
from usecase.task.verification_bundle import verification_block

REL = ".harness/reports/AH-1/browser/r1"


def _artifacts() -> dict:
    return {
        "kind": "cases",
        "total": 2,
        "failed": 1,
        "log": f"{REL}/log.txt",
        "cases": [
            {
                "title": "Пустой результат показывает сообщение",
                "passed": False,
                "expected": "«Ничего не найдено»",
                "actual": "пустой список",
                "evidence": [
                    {"kind": "image", "path": f"{REL}/shot.jpg"},
                    {"kind": "text", "text": "фрагмент лога"},
                ],
            },
            {
                "title": "Esc закрывает",
                "passed": True,
                "expected": "",
                "actual": "",
                "evidence": [],
            },
        ],
    }


def _files(root):
    (root / REL).mkdir(parents=True)
    (root / REL / "log.txt").write_text("Running 2 tests\n1 failed", "utf-8")
    (root / REL / "shot.jpg").write_bytes(b"\xff\xd8jpg")
    (root / REL / "notes.txt").write_text("не объявлен", "utf-8")


def test_declared_case_files_only(tmp_path):
    _files(tmp_path)
    declared = artifact_paths(_artifacts())
    assert declared == {f"{REL}/log.txt", f"{REL}/shot.jpg"}
    assert resolve_artifact(str(tmp_path), f"{REL}/log.txt", declared) is not None
    assert resolve_artifact(str(tmp_path), f"{REL}/shot.jpg", declared) is not None
    assert resolve_artifact(str(tmp_path), f"{REL}/notes.txt", declared) is None


async def test_serves_log_and_evidence_and_context_lines(client, session, tmp_path):
    r = await client.post(
        "/api/v1/tasks",
        json={
            "projectId": "AH",
            "type": "common_task",
            "title": "Случаи",
            "priority": "high",
            "authorTag": "by_human",
        },
    )
    code = r.json()["code"]
    task = (await session.execute(sa.select(Task).where(Task.code == code))).scalar_one()
    old = (
        await session.execute(sa.text("SELECT path FROM project WHERE mnemonic='AH'"))
    ).scalar_one()
    await session.execute(
        sa.text("UPDATE project SET path = :p WHERE mnemonic='AH'"), {"p": str(tmp_path)}
    )
    _files(tmp_path)
    check = TaskCheck(
        task_id=task.id,
        origin="daemon",
        check="browser",
        title="Браузерные сценарии",
        passed=False,
        detail="exit 1\n1 passed (3.0s)",
        artifacts=_artifacts(),
    )
    session.add(check)
    await session.commit()
    try:
        url = f"/api/v1/tasks/{code}/checks/{check.id}/artifact"
        log = await client.get(url, params={"path": f"{REL}/log.txt"})
        assert log.status_code == 200 and log.headers["content-type"].startswith("text/plain")
        assert "1 failed" in log.text
        shot = await client.get(url, params={"path": f"{REL}/shot.jpg"})
        assert shot.status_code == 200 and shot.headers["content-type"] == "image/jpeg"
        assert (await client.get(url, params={"path": f"{REL}/notes.txt"})).status_code == 404
        block = await verification_block(session, task)
        assert "✕ Пустой результат показывает сообщение — ожидали: «Ничего не найдено»" in block
        assert "получили: пустой список" in block and "1 passed (3.0s)" not in block
    finally:
        await session.execute(
            sa.text("UPDATE project SET path = :p WHERE mnemonic='AH'"), {"p": old}
        )
        await session.commit()
