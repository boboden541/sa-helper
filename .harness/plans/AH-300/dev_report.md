# AH-300 — отчёт этапа «В работе» (сценарий 4.7.3: стоп, экспорт, каскад)

Дата: 2026-12-12 · Этап: разработка (`developer-methodology`) · Ветка `task/AH-300`, HEAD 9b0767d

## Реализованные изменения

- **Эндпоинты**: `DELETE /api/v1/projects/{project_id}` — новое тело
  `{confirm, acknowledgeCrossProject?}` (pydantic `extra="forbid"` по образцу
  ProjectPauseIn; тело опционально в схеме — отсутствие confirm проверяет сценарий,
  400 канона вместо 422, DELETE без тела с мусорным UUID остаётся 400);
  коды 400/409/500/503; ответ 200 `{ok, deleted: {mnemonic, tasks, runs,
  stoppedRuns, exportFile}}`.
- **Таблицы/схема**: БЕЗ миграций (0026/0027 уже в main); используются колонка
  `task_run.project_deleting` (пишется), `project.paused*` (4 поля), каскад 0026,
  `dead_mnemonic`, `notification.code` (коды задач + мнемоника), ключ
  `app_setting` `policy.allowed_commands:<id>`.
- **Изменённые файлы**:
  - `ai-harness/backend/src/usecase/settings/projects.py` — rewrite
    `delete_project` (4 шага канона §4.7.3.2): `STOP_WAIT_SECONDS=75`,
    `DELETE_PAUSE_REASON`, `ProjectDeleteError`, `_pause_for_delete`,
    `_wait_runs_stopped` (async-поллинг, короткие сессии `get_sessionmaker`),
    `_unlink_foreign_tasks` (В-1 + хроника), `_delete_project_notifications`,
    `_delete_project_command_key`; запрет «есть задачи» убран.
  - `ai-harness/backend/src/usecase/settings/project_export.py` — НОВЫЙ модуль:
    22 среза §8.2 (`EXPORT_TABLES`), `{meta, data}`, выборка по таблицам,
    `HARNESS_EXPORTS_DIR` читается при вызове (дефолт `/app/host-harness/exports`),
    запись целиком tmp+`os.replace`, chronicle без колонки `message`.
  - `ai-harness/backend/src/api/controllers/settings/projects.py` — тело
    `ProjectDeleteIn`, маппинг DomainError→400 и ProjectDeleteError→409/500/503.
  - `ai-harness/tests/backend/test_project_delete_scenario.py` — НОВЫЙ:
    16 тестов, покрывают AC-4.7.3.1…AC-4.7.3.13 (имена из досье §1.5).
  - `ai-harness/tests/backend/test_settings_rest.py` — `test_project_lifecycle`
    под новое тело (confirm + каталог экспорта).
  - `.harness/stand.json` (главный чекаут, git-ignored) — описание DELETE
    дописано (пункт чеклиста №13).
  - `.harness/plans/AH-300/dev_notes.md` — рабочие заметки прогона.

## Как делалось (TDD)

1. Baseline: tests/backend 403 passed, tests/daemon 239 passed (БД стенда
   `host.docker.internal:5433`; прогон на изолированной БД `_ah300` — общая
   `ai_harness_test` держалась чужим процессом).
2. RED: 16 тестов написаны по контракту СТ §4.7.3.4 до реализации — падали
   («Удаление невозможно…» вместо 400-канона, `TypeError: … unexpected keyword
   argument 'json'` у httpx — заменено на `client.request("DELETE", …)`).
   Коммит 537bf6c.
3. GREEN: реализация; циклы итераций — async-функция вместо query-фабрики,
   выборка срезов `model.__table__` вместо моделей (ORM-объект не сериализуется),
   канонический текст 503 «…за 75 секунд» дословно (не f-string от подменяемой
   константы). Коммит 6c63470.
4. Детерминизм: помощник-«демон» в тестах ждёт пометки сценария (поллинг
   `project_deleting`) вместо фиксированного sleep — устранена гонка
   stoppedRuns=0 при медленном старте обработчика. Коммит 9b0767d.

## Верификация

- tests/backend + tests/daemon: **658 passed** (два полных прогона; единичный
  отказ daemon path-tick в первом — помеха параллельной сессии, изолированный
  повтор 15/15 и следующий полный прогон зелёные).
- Новые тесты прогнаны дважды подряд: 16 passed ×2 (стабильность).
- ruff check (backend+tests): All checks passed; ruff format применён.
- Coverage-инструмента в репо нет — **skipped** (покрытие 13 AC обеспечено
  тестами сценария: 16 тестов на один модуль).
- НФТ §4.7.3.6: параллельный GET /pipeline-status ≤2 с во время ожидания
  (тест 3.13a); экспорт+удаление 12 000 строк и файл ≤50 МБ — тест 3.13b
  проходит с запасом; предел 75 с пинится ассертом `STOP_WAIT_SECONDS == 75`.

## Что не вошло (границы досье §6)

- UI-диалог 5.4.1; восстановление из экспорта (вручную, СТ §7.2.9); удаление
  папки/веток на диске (не выполняется); код демона не менялся; live-пробы
  против стенда — QA (свежие образы backend+daemon после слияния, риск 9).
