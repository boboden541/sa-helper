"""AH-307 — репродукция бага «дельта-регистрация тянет пустые группы-фантомы».

Наблюдение Планировщика 16.12.2026 на голове ветки task/AH-307 (обе ветки бага
подтверждены, RED до фикса; вывод прогона — dossier.md §4):

  cd ai-harness
  cp ../.harness/plans/AH-307/repro.py tests/backend/test_repro_ah307.py
  TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test \
    python3 -m pytest tests/backend/test_repro_ah307.py -q -s
  # после снятия репро файл tests/backend/test_repro_ah307.py удалить
  # (боевые тесты разработчик пишет в tests/backend/test_fnr15.py)

Сценарии:
1. Полная перерегистрация — payload покрывает ВСЕ linked-коды v1. Ожидание
   (после фикса): заголовки = секциям payload (2), фантомов нет. До фикса:
   4 заголовка — 2 старых перенесены как пустые группы.
2. Частичная дельта — затронута только задача из Г1. Ожидание: заголовок
   опустевшей Г1 исчезает целиком; Г2 переносится с заголовком и пунктом.
   До фикса: заголовок Г1-фантом остаётся.
"""

from __future__ import annotations

from tests.backend.test_fnr15 import _mk_story_with_child


async def _psi_items(client, story: str):
    r = await client.get(f"/api/v1/stories/{story}/psi")
    assert r.status_code == 200, r.text
    return r.json()["items"]


async def test_repro_full_recoverage_phantom_headings(client, _test_db):
    story, child1 = await _mk_story_with_child(client)
    r = await client.post(
        "/api/v1/tasks",
        json={
            "projectId": "AH",
            "type": "common_task",
            "title": "Ребёнок 2",
            "priority": "medium",
            "authorTag": "by_human",
            "storyCode": story,
        },
    )
    assert r.status_code == 200
    child2 = r.json()["code"]

    v1 = [
        {
            "heading": "Г1. Первая секция",
            "items": [
                {"action": "Пункт про первого ребёнка", "expected": "Ок", "taskCode": child1},
                {"action": "Ещё пункт", "expected": "Ок", "taskCode": child2},
            ],
        },
        {"heading": "Г2. Вторая секция", "items": [{"action": "Пункт Г2", "expected": "Ок"}]},
    ]
    r = await client.post(f"/api/v1/stories/{story}/psi", json={"sections": v1})
    assert r.status_code == 200, r.text

    # полная перерегистрация: payload покрывает ВСЕ linked-коды (child1, child2)
    v2 = [
        {
            "heading": "Г1 (новая редакция)",
            "items": [{"action": "Пункт про первого v2", "expected": "Ок", "taskCode": child1}],
        },
        {
            "heading": "Г2 (новая редакция)",
            "items": [{"action": "Пункт про второго v2", "expected": "Ок", "taskCode": child2}],
        },
    ]
    r = await client.post(f"/api/v1/stories/{story}/psi", json={"sections": v2})
    assert r.status_code == 200, r.text

    items = await _psi_items(client, story)
    heads = [i["text"] for i in items if i["kind"] == "heading"]
    print("\nHEADINGS AFTER FULL RECOVERAGE:", heads)
    assert heads == ["Г1 (новая редакция)", "Г2 (новая редакция)"], "фантомы старых заголовков"


async def test_repro_partial_delta_phantom_heading(client, _test_db):
    story, child1 = await _mk_story_with_child(client)
    v1 = [
        {
            "heading": "Г1. Секция с задачей",
            "items": [{"action": "Пункт про ребёнка", "expected": "Ок", "taskCode": child1}],
        },
        {"heading": "Г2. Секция без задач", "items": [{"action": "Общий пункт", "expected": "Ок"}]},
    ]
    r = await client.post(f"/api/v1/stories/{story}/psi", json={"sections": v1})
    assert r.status_code == 200, r.text

    # дельта: затронут только child1 → все пункты Г1 заменяются, Г2 переносится
    v2 = [
        {
            "heading": "Г1 (переработка)",
            "items": [{"action": "Пункт про ребёнка v2", "expected": "Ок v2", "taskCode": child1}],
        },
    ]
    r = await client.post(f"/api/v1/stories/{story}/psi", json={"sections": v2})
    assert r.status_code == 200, r.text

    items = await _psi_items(client, story)
    heads = [i["text"] for i in items if i["kind"] == "heading"]
    texts = [i["text"] for i in items if i["kind"] == "item"]
    print("\nHEADINGS AFTER PARTIAL DELTA:", heads, "| ITEMS:", texts)
    assert "Г1 (переработка)" in heads
    assert "Г2. Секция без задач" in heads, "переносимая секция сохраняет заголовок"
    assert heads.count("Г1. Секция с задачей") == 0, "заголовок-фантом опустевшей секции"
    assert "Общий пункт" in texts, "нетронутый пункт перенесён"
