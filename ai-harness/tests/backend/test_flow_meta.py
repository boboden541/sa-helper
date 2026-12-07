"""Метаданные статусов для доски и сохранность данных при правке flow.

/all-statuses отдаёт позицию, класс стадии и флаги entry/blocking/terminal — по
ним доска строит представление «этапы типа задачи» и полосы завершённых историй.
Черновик flow обязан копировать из текущей версии position/kind/behaviors и
условия автозеркала (when) на рёбрах — раньше любая правка через редактор
публиковала версию без поведений и предикатов."""

from __future__ import annotations


async def test_all_statuses_carries_stage_meta(client):
    res = await client.get("/api/v1/all-statuses")
    assert res.status_code == 200
    by_type = {t["type"]: t for t in res.json()}
    statuses = by_type["analyse_task"]["statuses"]
    by_key = {s["key"]: s for s in statuses}
    assert by_key["pending"]["entry"] is True
    assert by_key["blocked"]["blocking"] is True
    assert by_key["done"]["terminal"] is True
    assert by_key["done"]["closed"] is True, "терминальный статус — закрытый ребёнок истории"
    assert by_key["todo"]["closed"] is False
    assert by_key["todo"]["kind"] and by_key["todo"]["position"] == 1
    positions = [s["position"] for s in statuses]
    assert positions == sorted(positions), "статусы идут в порядке flow"
    # старые клиенты рассчитывали на эти поля — они остаются
    assert by_key["todo"]["label"] and "aliasColumnId" in by_key["todo"]


async def test_draft_copy_keeps_behaviors_kind_and_predicates(client):
    res = await client.get("/api/v1/flows/story")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["isPublished"] is False, "первое обращение создаёт черновик копией текущей версии"
    status = next(s for s in body["statuses"] if s["key"] == "in_progress")
    assert status["behaviors"] == ["ensure_worktree"]
    assert status["kind"] == "work"
    assert status["position"] == 2
    edge = next(t for t in body["transitions"] if t["from"] == "todo" and t["to"] == "in_progress")
    assert edge["when"] == ["children_any_active"]
    assert edge["rule"] == "M1"
    review = next(s for s in body["statuses"] if s["key"] == "psi_review")
    assert review["behaviors"] == ["naive_review", "acceptance_budget"]
