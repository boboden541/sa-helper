"""FNR-22 4.3.2 / 5.2: артефакты визуальной сверки в карточке и выдача снимков —
только файлы, объявленные проверкой, и только из .harness/reports."""

from __future__ import annotations

import sqlalchemy as sa
from api.controllers.journal.check_artifacts import artifact_paths, resolve_artifact
from repository.models import Task, TaskCheck

REL = ".harness/reports/AH-1/vis/r1"


def _artifacts() -> dict:
    return {
        "kind": "visual",
        "state": "done",
        "report": f"{REL}/report.json",
        "images": [
            {
                "scenario": "card · light · 1440",
                "ref": f"{REL}/png/a-ref.png",
                "svc": f"{REL}/png/a-svc.png",
                "diff": f"{REL}/png/a-diff.png",
            }
        ],
        "scenarios": [{"id": "card", "images": {"ref": f"{REL}/png/a-ref.png"}}],
    }


def _files(root):
    (root / REL / "png").mkdir(parents=True)
    for k in ("ref", "svc", "diff"):
        (root / REL / "png" / f"a-{k}.png").write_bytes(b"\x89PNG" + k.encode())
    (root / REL / "report.json").write_text("{}", "utf-8")
    (root / "secret.png").write_bytes(b"no")
    (root / ".harness" / "reports" / "x.sh").write_text("echo", "utf-8")


def test_resolve_only_declared_media_inside_reports(tmp_path):
    _files(tmp_path)
    declared = artifact_paths(_artifacts())
    assert f"{REL}/png/a-diff.png" in declared and f"{REL}/report.json" in declared
    assert resolve_artifact(str(tmp_path), f"{REL}/png/a-ref.png", declared) is not None
    assert resolve_artifact(str(tmp_path), "secret.png", declared | {"secret.png"}) is None
    sneaky = f"{REL}/../../../../secret.png"
    assert resolve_artifact(str(tmp_path), sneaky, declared | {sneaky}) is None
    assert (
        resolve_artifact(
            str(tmp_path), ".harness/reports/x.sh", declared | {".harness/reports/x.sh"}
        )
        is None
    )
    assert resolve_artifact(str(tmp_path), f"{REL}/png/other.png", declared) is None


async def test_card_exposes_artifacts_and_serves_images(client, session, tmp_path):
    r = await client.post(
        "/api/v1/tasks",
        json={
            "projectId": "AH",
            "type": "common_task",
            "title": "Сверка",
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
        check="vis",
        title="Вид",
        passed=False,
        detail="РАСХОЖДЕНИЯ",
        artifacts=_artifacts(),
    )
    session.add(check)
    await session.commit()
    try:
        card = (await client.get(f"/api/v1/tasks/{code}")).json()
        assert card["checks"][0]["artifacts"]["kind"] == "visual"
        url = f"/api/v1/tasks/{code}/checks/{check.id}/artifact"
        ok = await client.get(url, params={"path": f"{REL}/png/a-diff.png"})
        assert ok.status_code == 200 and ok.headers["content-type"] == "image/png"
        assert ok.content == b"\x89PNGdiff"
        for bad in ("secret.png", f"{REL}/../../../../secret.png", f"{REL}/png/none.png"):
            assert (await client.get(url, params={"path": bad})).status_code == 404
        other = f"/api/v1/tasks/AH-99999/checks/{check.id}/artifact"
        assert (
            await client.get(other, params={"path": f"{REL}/png/a-diff.png"})
        ).status_code == 404
        assert (
            await client.get(f"/api/v1/tasks/{code}/checks/xx/artifact", params={"path": "a.png"})
        ).status_code == 400
    finally:
        await session.execute(
            sa.text("UPDATE project SET path = :p WHERE mnemonic='AH'"), {"p": old}
        )
        await session.commit()
