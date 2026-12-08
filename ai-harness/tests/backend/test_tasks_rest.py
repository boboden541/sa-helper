"""Параметр status в GET /api/v1/tasks (AH-190, T4 плана AH-185): необязательный
multi-value фильтр по status_key, симметричный type (решение владельца — вариант А).
Значения — ключи статусов flow в нижнем регистре; неизвестный статус — пусто
(валидации перечня нет: IN на чужой ключ просто не матчится)."""


async def _mk(client, title: str, type_: str = "common_task") -> str:
    r = await client.post(
        "/api/v1/tasks",
        json={
            "projectId": "AH",
            "type": type_,
            "title": title,
            "priority": "medium",
            "authorTag": "by_human",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["code"]


async def _force_status(client, code: str, status: str) -> None:
    import sqlalchemy as sa
    from database import get_sessionmaker

    # прямой UPDATE: как в test_terminal_filter.py — терминальные статусы
    # недостижимы движком без гейтов
    maker = get_sessionmaker()
    async with maker() as s:
        await s.execute(
            sa.text("UPDATE task SET status_key = :st WHERE code = :c"), {"st": status, "c": code}
        )
        await s.commit()


async def test_ac_t4_1_status_filter_returns_only_canceled(client, _test_db):
    """AC-T4-1: status=canceled&project=AH → только statusKey=canceled,
    total равен числу отменённых проекта."""
    canceled_a = await _mk(client, "Отменённая первая")
    canceled_b = await _mk(client, "Отменённая вторая")
    await _mk(client, "Живая задача для отсечки")
    await _force_status(client, canceled_a, "canceled")
    await _force_status(client, canceled_b, "canceled")

    r = await client.get("/api/v1/tasks", params={"status": "canceled", "project": "AH"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 2, "total = числу отменённых проекта"
    assert {i["code"] for i in body["items"]} == {canceled_a, canceled_b}, (
        "живые задачи отфильтрованы"
    )
    assert all(i["statusKey"] == "canceled" for i in body["items"]), (
        "все элементы statusKey=canceled"
    )


async def test_ac_t4_2_without_status_unchanged(client, _test_db):
    """AC-T4-2 (регрессия): без status — как до изменения: параметр необязательный,
    SQL без фильтра не меняется, видны все статусы."""
    open_code = await _mk(client, "Без фильтра открытая")
    canceled_code = await _mk(client, "Без фильтра отменённая")
    await _force_status(client, canceled_code, "canceled")

    r = await client.get("/api/v1/tasks", params={"project": "AH"})
    assert r.status_code == 200, r.text
    body = r.json()
    codes = {i["code"] for i in body["items"]}
    assert {open_code, canceled_code} <= codes, "без status видны все статусы"
    statuses = {i["statusKey"] for i in body["items"]}
    assert {"pending", "canceled"} <= statuses, "разные статусы в выдаче вместе"


async def test_ac_t4_3_multiple_statuses_union_no_dupes(client, _test_db):
    """AC-T4-3: status=canceled&status=todo → объединение обоих статусов, без дублей."""
    todo_code = await _mk(client, "Объединение в работе")
    canceled_code = await _mk(client, "Объединение отменённая")
    done_code = await _mk(client, "Объединение завершённая")
    await _force_status(client, todo_code, "todo")
    await _force_status(client, canceled_code, "canceled")
    await _force_status(client, done_code, "done")

    r = await client.get("/api/v1/tasks", params=[("status", "canceled"), ("status", "todo")])
    assert r.status_code == 200, r.text
    body = r.json()
    codes = [i["code"] for i in body["items"]]
    assert len(codes) == len(set(codes)), "без дублей"
    assert sorted(codes) == sorted([todo_code, canceled_code]), (
        "объединение ровно двух статусов, done отсечён"
    )
    assert body["total"] == 2
    assert all(i["statusKey"] in ("todo", "canceled") for i in body["items"])


async def test_ac_t4_4_exclude_terminal_with_status_and_unknown(client, _test_db):
    """AC-T4-4: excludeTerminal=true&status=canceled → пусто (canceled терминальный
    в текущем flow common_task); композиция с живым статусом не ломает выдачу;
    неизвестный статус → 200, total=0."""
    todo_code = await _mk(client, "Композиция живая")
    canceled_code = await _mk(client, "Композиция отменённая")
    await _force_status(client, todo_code, "todo")
    await _force_status(client, canceled_code, "canceled")

    r = await client.get("/api/v1/tasks", params={"excludeTerminal": "true", "status": "canceled"})
    assert r.status_code == 200, r.text
    assert r.json()["items"] == [], "canceled терминальный — excludeTerminal режет"
    assert r.json()["total"] == 0

    r = await client.get("/api/v1/tasks", params={"excludeTerminal": "true", "status": "todo"})
    assert r.status_code == 200, r.text
    codes = {i["code"] for i in r.json()["items"]}
    assert todo_code in codes and canceled_code not in codes, (
        "композиция excludeTerminal+status не ломает живые статусы"
    )

    r = await client.get("/api/v1/tasks", params={"status": "no_such_status"})
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 0 and r.json()["items"] == [], (
        "неизвестный статус — валидация не нужна, IN не матчится"
    )
