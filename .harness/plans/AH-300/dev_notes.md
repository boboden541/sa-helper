# AH-300 — рабочие заметки разработчика (этап «В работе»)

Дата: 2026-12-12 · Прогон developer · Чеклист: 13 пунктов — ЗАКРЫТЫ все 13.

## Baseline (этап 0 методологии)
- `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`
- tests/backend: **403 passed**, tests/daemon: **239 passed** — зелёный до правок.
- Прогон изолированной БД: суффикс `_ah300` (общая ai_harness_test держалась чужим
  процессом — ObjectInUse при DROP).

## Итог (этап 5)
- Коммиты: 537bf6c (RED — 16 тестов 13 AC + lifecycle), 6c63470 (GREEN — сценарий,
  модуль экспорта, контроллер), + фикс гонки помощника-«демона» в тесте.
- Финальный прогон tests/backend + tests/daemon: **658 passed** (после формата ruff).
- ruff check backend tests: All checks passed; ruff format применён к изменённым файлам.
- stand.json (главный чекаут, git-ignored) — описание DELETE дописано после
  delete-preview (тело {confirm, acknowledgeCrossProject?}, коды 400/409/500/503,
  ответ {ok, deleted{…, exportFile}}), JSON валиден.

## Ключевые решения (по досье §1–§7)
1. **Сигнатура сценария**: `delete_project(session, project_id, *, actor_id, actor_name, confirm, acknowledge_cross_project=False)` → `{"ok": True, "deleted": {mnemonic, tasks, runs, stoppedRuns, exportFile}}`.
2. **400 vs 409/500/503**: DomainError для 400 (не найден / мнемоника); новые ошибки —
   один класс `ProjectDeleteError(status_code, message, tech)` в usecase
   (backend/src/usecase/settings/projects.py:246), контроллер мапит в ApiError
   (usecase-слой не импортирует ApiError — проверено grep'ом, в src/usecase его нет).
3. **Тело DELETE опционально** (`ProjectDeleteIn | None = None`): DELETE без тела с
   мусорным UUID обязан остаться 400 (tests/backend/test_analysis_1111.py:114-115 —
   test_uuid_garbage_is_400_not_500 шлёт DELETE без тела); обязательное тело дало бы
   422. Отсутствие/пустой/неверный confirm → DomainError «Для удаления введите
   мнемонику проекта»; регистр не учитывается (strip().upper()).
4. **Шаг 1 — одна транзакция, commit ДО ожидания** (риск 2): 4 поля паузы (образец
   set_paused, БЕЗ записи журнала — журнал только об удалении в шаге 4f) +
   `project_deleting=true` ВСЕМ незавершённым прогонам задач проекта (без фильтра
   чат — риск 10).
5. **Шаг 2 — ожидание**: async-поллинг (`await asyncio.sleep(1)`), короткие сессии
   `get_sessionmaker()`, константа `STOP_WAIT_SECONDS=75` (projects.py:239, пинится
   ассертом в тесте 3.4). Условие — нет незавершённых прогонов задач проекта
   (`finished_at IS NULL`): демон коммитит stopped_at вместе с закрытием прогона
   (stops.py:167-193), сам завершившийся прогон остановлен им самим — ждать его
   stopped_at нельзя (ложный 503 навсегда: stop_requested_at такому прогону не пишется).
6. **503** — ProjectDeleteError(503, канонический текст «…за 75 секунд…» — дословно,
   не f-string: текст канона фиксирован, предел подменяется в тестах на 1–6 с),
   tech=f"runs_without_stop={N}".
7. **Экспорт** (backend/src/usecase/settings/project_export.py): 22 таблицы
   (EXPORT_TABLES:72); выборка ПО ТАБЛИЦАМ (`model.__table__` — select модели давал
   бы {имя_сущности: ORM-объект}); `HARNESS_EXPORTS_DIR` через os.environ ПРИ ВЫЗОВЕ
   (exports_dir:101); запись целиком — mkstemp в том же каталоге + os.replace
   (write_document:202), временный файл удаляется при сбое; mkdir каталога при
   записи (файл-вместо-каталога → FileExistsError → 500); chronicle — БЕЗ колонки
   message (_EXCLUDED_COLUMNS:98; payload_id остаётся — chronicle_payload при
   удалении ЖИВЁТ до ретеншена, AC-4.7.1.1); имя `<MNEMONIC>_<ГГГГММДД_ЧЧММСС>.json`
   UTC (export_filename:106).
8. **Шаг 4 — одна транзакция**: отвязка чужих задач + хроника каждой
   (event_type=agent, author_kind=auto, rule_code="project_deleted" — :322);
   уведомления по кодам задач И мнемонике (:354); ключ
   `policy.allowed_commands:<id>` (:371); session.delete(project) — каскад 0026;
   DeadMnemonic; журнал «Проект X удалён: задач N, прогонов M, остановлено K,
   отвязано чужих задач U; экспорт: файл» + commit. Ошибка → rollback → 500.
9. **Подмены для тестов**: шаг 4 из модульных функций — AC-4.7.3.12 подменяет
   `_delete_project_command_key` (канон §4.7.3.8 п.12).
10. **Тесты**: уникальные мнемоники DEL*/DF* на тест — cleanup-фикстура не нужна
    (фикстура трётся операционные таблицы, проекты от отказов не пересекаются, БД
    дропается в конце сессии). Помощник-«демон» `_daemon_closes_run` ДЖДЁТ пометки
    сценарием (поллинг project_deleting, ≤2.5 с) — детерминированность вместо
    фиксированного sleep(0.3) (гонка: сценарий не успел пометить → stoppedRuns=0).
11. **НФТ**: test_ac_4_7_3_13_parallel_request_not_blocked — GET /pipeline-status ≤2 с
    во время 6-секундного ожидания (DB-only эндпоинт); test_ac_4_7_3_13_export_time_and_size
    — 12 000 строк (2000 задач + 6000 хроника + 4000 прогонов + 2000 уведомлений):
    экспорт+удаление ≤60 с, файл ≤50 МБ — с большим запасом.

## Прогресс — все пункты чеклиста закрыты
- [x] Baseline (403+239 green)
- [x] RED: 16 тестов 13 AC + lifecycle (коммит 537bf6c)
- [x] GREEN: project_export.py + delete_project + контроллер (коммит 6c63470)
- [x] Фикс гонки помощника-«демона» + ruff format/check
- [x] stand.json (п.13, главный чекаут)
- [x] Полный прогон 658 passed ×2, изолированный повтор падения — green
