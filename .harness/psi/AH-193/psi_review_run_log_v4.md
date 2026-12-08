# Журнал прогона ревизии ПСИ v4 (AH-193) — 2026-12-08

Исполнитель: ПСИ-редактор (ревизия «как написано», менеджер без инженерного бэкграунда).
Документ: `.harness/psi/AH-193/psi.md` (v4, 2026-12-08). Стенд: контейнер агента, каталог `ai-harness`,
тестовая база по Шагу 2 (`host.docker.internal:5433/ai_harness_test`). Все команды — дословно из документа.

## П.1 `python3 -m pytest tests/backend -q`

Прогон 1 (до выполнения Шага 2 «Подготовки стенда» — адрес тестовой базы не задан):

```
ERROR tests/backend/test_transition_api.py::test_transition_unknown_task_404 - OSError...
...
1 failed, 12 passed, 310 errors in 10.95s
```

Единичная проверка характера ошибки: `OSError: Multiple exceptions: [Errno 111] Connect call failed
('::1', 5433, 0, 0), [Errno 111] Connect call failed ('127.0.0.1', 5433)` — база недоступна по
адресу 127.0.0.1 из контейнера агента (Шаг 2 задаёт адрес host.docker.internal). Контейнер
`ai-harness-postgres` стенда — Up (healthy), порт 127.0.0.1:5433->5432.
По подсказке «Если расхождение» выполнен Шаг 2 «Подготовки стенда»
(`export TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`)
и команда повторена.

Прогон 2 (после Шага 2, команда повторена — как и предписано):

```
FAILED tests/backend/test_migrations.py::test_upgrade_downgrade_reupgrade - O...
FAILED tests/backend/test_settings_rest.py::test_project_path_created_and_inited
2 failed, 321 passed in 20.15s
```

Итог: «2 failed, 321 passed» — ровно два упавших теста, имена и характер ошибок совпали с
«Замечаниями» п.1 документа дословно (известные падения вне истории) → ✗ по букве ожидания
по правилу самого пункта, решение за владельцем.

## П.2 `python3 -m pytest tests/daemon -q`

```
115 passed in 13.86s
```

Итог: совпадает с ожиданием («… passed», ни одного failed). ✓

## П.3 `python3 -m pytest tests/daemon/test_report_parsing.py -k "tasks_create_valid" -v`

```
tests/daemon/test_report_parsing.py::test_parse_report_tasks_create_valid PASSED [100%]
======================= 1 passed, 8 deselected in 0.01s ========================
```

✓

## П.4 `python3 -m pytest tests/daemon/test_report_parsing.py -k "tasks_create_filters_garbage" -v`

```
tests/daemon/test_report_parsing.py::test_parse_report_tasks_create_filters_garbage PASSED [100%]
======================= 1 passed, 8 deselected in 0.01s ========================
```

✓

## П.5 `python3 -m pytest tests/daemon/test_report_parsing.py -k "forbids_auto_edge" -v`

```
tests/daemon/test_report_parsing.py::test_report_contract_forbids_auto_edge_proposals PASSED [100%]
======================= 1 passed, 8 deselected in 0.01s ========================
```

✓

## П.6 `python3 -m pytest tests/daemon/test_report_tasks_create.py -k "creates_children" -v`

```
tests/daemon/test_report_tasks_create.py::test_report_tasks_create_creates_children PASSED [100%]
======================= 1 passed, 4 deselected in 0.70s ========================
```

✓

## П.7 `python3 -m pytest tests/daemon/test_report_tasks_create.py -k "idempotent" -v`

```
tests/daemon/test_report_tasks_create.py::test_report_tasks_create_idempotent PASSED [100%]
======================= 1 passed, 4 deselected in 0.69s ========================
```

✓

## П.8 `python3 -m pytest tests/daemon/test_report_tasks_create.py -k "bumps_story_ref" -v`

```
tests/daemon/test_report_tasks_create.py::test_report_tasks_create_bumps_story_ref PASSED [100%]
======================= 1 passed, 4 deselected in 0.68s ========================
```

✓

## П.9 `python3 -m pytest tests/daemon/test_report_tasks_create.py -k "ignored_for_non_story" -v`

```
tests/daemon/test_report_tasks_create.py::test_report_tasks_create_ignored_for_non_story PASSED [100%]
======================= 1 passed, 4 deselected in 0.62s ========================
```

✓

## П.10 `python3 -m pytest tests/daemon/test_create_tasks_tool.py -k "creates_children" -v`

```
tests/daemon/test_create_tasks_tool.py::test_create_tasks_tool_creates_children PASSED [100%]
======================= 1 passed, 3 deselected in 0.63s ========================
```

✓

## П.11 `python3 -m pytest tests/daemon/test_create_tasks_tool.py -k "idempotent" -v`

```
tests/daemon/test_create_tasks_tool.py::test_create_tasks_tool_idempotent PASSED [100%]
======================= 1 passed, 3 deselected in 0.63s ========================
```

✓

## П.12 `python3 -m pytest tests/daemon/test_create_tasks_tool.py -k "note_mentions_create_tasks" -v`

```
tests/daemon/test_create_tasks_tool.py::test_harness_tools_note_mentions_create_tasks PASSED [100%]
======================= 1 passed, 3 deselected in 0.05s ========================
```

✓

## П.13 `python3 -m pytest tests/backend/test_engine_auto_hint.py -k "auto_refusal_includes_mirroring_hint" -v`

```
tests/backend/test_engine_auto_hint.py::test_runner_auto_refusal_includes_mirroring_hint PASSED [100%]
======================= 1 passed, 2 deselected in 0.59s ========================
```

✓

## П.14 `python3 -m pytest tests/backend/test_engine_auto_hint.py -k "refusal_unchanged_for_agent_edge" -v`

```
tests/backend/test_engine_auto_hint.py::test_runner_agent_refusal_unchanged_for_agent_edge PASSED [100%]
======================= 1 passed, 2 deselected in 0.60s ========================
```

✓

## Сводка

- Исполнены все 14 пунктов дельты, команды — дословно из документа v4 (системный `python3 -m pytest`).
- П.2 и П.3–П.14: ожидания совпали дословно (имена тестов — как в документе).
- П.1: «2 failed, 321 passed» — документированный случай известных падений («Замечания» п.1), ✗ по букве ожидания.
- Перенесённые пункты для спот-чека контекстом не помечены — спот-чек не проводился (проверены все 14 пунктов дельты).

## Отправка вердикта и состояние истории после него

Команда (согласие владельца получено через карточку задачи: вопрос-разрешение answered
«Разрешить», answeredBy Алексей, 18:57:29 UTC):

```
curl -s -X POST http://host.docker.internal:8000/api/v1/stories/AH-193/psi/review
  -H 'Content-Type: application/json' -d '{"verdict": true, "note": "…"}'
```

Ответ API: `{"version":4,"state":"approved"}` — HTTP 200.

Контрольный GET /api/v1/tasks/AH-193 после вердикта: `"statusKey":"in_testing"` — конвейер
сам двинул историю из psi_review в «На тестировании», как и предписано методологией
(«одобрение → на сквозное тестирование»).

Контрольный GET /api/v1/tasks?project=AH&q=AH-193: в ответе присутствует AH-227
«ПСИ П.1 AH-193: два падения tests/backend вне истории», type=bug, statusKey=pending,
storyCode=AH-193 — развилка по П.1 решена владельцем («завести отдельный баг»), карточка ждёт
перевода в работу.
