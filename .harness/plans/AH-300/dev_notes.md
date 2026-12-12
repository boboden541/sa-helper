# AH-300 — рабочие заметки разработчика (этап «В работе»)

Дата: 2026-12-12 · Прогон developer · Чеклист: 13 пунктов, все открыты на старте.

## Baseline (этап 0 методологии)
- `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`
- tests/backend: **403 passed** (27.5 с) — зелёный.
- tests/daemon: **239 passed** (33.7 с) — зелёный.
- БД стенда доступна (host.docker.internal:5433).

## Ключевые решения (по досье §1–§7)
1. **Сигнатура сценария**: `delete_project(session, project_id, *, actor_id, actor_name, confirm, acknowledge_cross_project=False)` → `{"ok": True, "deleted": {mnemonic, tasks, runs, stoppedRuns, exportFile}}`.
2. **400 vs 409/500/503**: DomainError остаётся для 400 (не найден / мнемоника); новые ошибки — один класс `ProjectDeleteError(status_code, message, tech)` в usecase, контроллер мапит в ApiError (GR-4/GR-5, usecase-слой не импортирует ApiError — в src/usecase нет ни одного импорта ApiError).
3. **Тело DELETE опционально** (`ProjectDeleteIn | None = None`): `test_uuid_garbage_is_400_not_500` шлёт DELETE БЕЗ тела и ждёт 400 от uuid_or_400 — обязательное тело дало бы 422 и сломало чужой тест (tests/backend/test_analysis_1111.py:114-115). Отсутствие confirm → DomainError «Для удаления введите мнемонику проекта» (400), регистр не учитывается.
4. **Шаг 1 — одна транзакция с commit ДО ожидания**: 4 поля паузы (образец set_paused, БЕЗ записи журнала — журнал только об удалении в шаге 4f) + `project_deleting=true` ВСЕМ незавершённым прогонам (без фильтра чат — риск 10).
5. **Шаг 2 — ожидание**: async-поллинг, короткие сессии `get_sessionmaker()`, интервал 1 с, константа `STOP_WAIT_SECONDS=75`. Условие — нет незавершённых прогонов задач проекта (`finished_at IS NULL`): демон коммитит stopped_at вместе с закрытием прогона (stops.py:167-193 — один commit), поэтому «нет незавершённых» покрывает «у всех помеченных есть stopped_at»; прогон, сам завершившийся до тика демона, остановлен сам — ждать его stopped_at нельзя (ложный 503).
6. **503** — ProjectDeleteError(503, «Агенты проекта не остановились за 75 секунд …», tech=f"runs_without_stop={N}"); пауза/пометки уже закоммичены — повтор безопасен.
7. **Экспорт** (новый `usecase/settings/project_export.py`): 22 таблицы §1.3; `HARNESS_EXPORTS_DIR` читается os.environ ПРИ ВЫЗОВЕ (риск 4); запись целиком — tmp в том же каталоге + os.replace (риск 5); mkdir каталога при записи (OSError → 500); chronicle — БЕЗ колонки `message` (риск 3, payload_id остаётся — chronicle_payload при удалении ЖИВЁТ до ретеншена, ссылка не повисает: test_project_cascade_delete.py:310-311); имя `<MNEMONIC>_<ГГГГММДД_ЧЧММСС>.json` UTC.
8. **Шаг 4 — одна транзакция**: a) отвязка чужих задач + хроника каждой (event_type=agent, author_kind=auto, rule_code="project_deleted"); b) удаление notification по кодам задач И мнемонике; c) удаление `policy.allowed_commands:<id>` (command_policy._key); d) session.delete(project) — каскад 0026; e) DeadMnemonic; f) журнал «Проект X удалён: задач N, прогонов M, остановлено K; экспорт: файл». Ошибка → rollback → 500 (п.9).
9. **Подмены для тестов**: шаг 4 собран из модульных функций (`_unlink_foreign_tasks`, `_delete_project_notifications`, `_delete_project_command_key`, `_delete_project_row`) — тест AC-4.7.3.12 подменяет одну из них (канон §4.7.3.8 п.12).
10. **Тесты**: уникальные мнемоники `DEL*` и коды на тест — cleanup-фикстура не нужна: session-фикстура трёshат операционные таблицы, проектные строки отfailed-удалений не мешают соседям (нет пересечений), БД дропается в конце сессии (_test_db). 503/parallel-тесты подменяют STOP_WAIT_SECONDS (2–6 с) + пин производства `assert STOP_WAIT_SECONDS == 75`.

## Прогресс
- [x] Baseline снят (403+239 green)
- [ ] RED: тесты 13 AC + правка lifecycle
- [ ] GREEN: project_export.py + rewrite delete_project + контроллер
- [ ] stand.json (п.13, главный чекаут)
- [ ] Полный прогон + коммиты
