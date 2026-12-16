# Журнал разработки AH-326 (прогон Разработчика)

Дата: 2026-12-16. Ветвь: task/AH-326 (worktree AH-326).

## П.1 Догон origin/main + baseline — ВЫПОЛНЕНО

- Догон: `git merge origin/main` → merge-коммит b301b81
  (родители c42d289 ← ветвь задачи, 2f4f971 ← origin/main). КОНФЛИКТОВ НЕ
  ВОЗНИКЛО: git смержил auto (stack_ops.py — новый файл main, psi.py/summaries
  — правки только на одной из сторон). Маркеров конфликтов нет (git grep).
  Особенность среды: `.claude` в worktree — симлинк на главный checkout, из-за
  него трекаемые `.claude/*` выглядят «удалёнными»; merge шёл после
  `git update-index --skip-worktree` на эти 115 путей (флаги индексные, в
  коммит не попадают; после merge оставлены — убирают шум статуса).
- Baseline ПОСЛЕ merge (точка отсчёта AC-5), `pytest tests/daemon tests/backend -q`:
  **720 passed, 6 failed, 1 error** (~2.5 мин).
- Сверка с чистым origin/main (временный worktree на 2f4f971): **те же 6 failed**
  (test_analysis_1111::test_publish_rejects_bad_migration_target,
  test_flow_settings×3, test_project_conveyor_state::test_existing_rows_get_defaults,
  test_tools_registry::test_tools_write_roundtrip) + 1 error (test_project_freeze::test_ac_422_1…) —
  **падения наследуются от main, не внесены слиянием**. Подмножество падающих
  тестов по отдельности зелёное И на main, И на ветви → порядокозависимое
  загрязнение БД в полном прогоне (справочники не чистятся TRUNCATE),
  к носителю бага (handoff/stops/run) отношения не имеет.
- Отдельно по стоп-стеку: test_tick_stops.py, test_handoff_document.py —
  зелёные в baseline (входят в 720 passed).

## П.2–4 TDD RED — ВЫПОЛНЕНО (16.12.2026)

Новый файл `ai-harness/tests/daemon/test_force_stop_handoff.py`, 4 теста:
1. test_force_stop_composes_fallback_handoff (AC-1) — RED: force-stop
   отрабатывает (`requested=1, stopped=1`, прогон закрыт), но записи handoff
   НЕТ → `NoResultFound: No row was found when one was required` (файл тоже).
2. test_force_stop_second_stop_makes_v2_and_overwrites_file (AC-2) — RED:
   тот же NoResultFound на первой версии.
3. test_force_stop_unavailable_dir_record_without_file (п.9) — RED:
   NoResultFound (записи нет и при недоступном каталоге).
4. test_force_stop_no_project_path_record_only (п.10) — RED: NoResultFound.

Все 4 RED ровно на отсутствии записи/файла (носитель бага подтверждён).
Нюанс против формулировки чеклиста: `project.path` — NOT NULL
(backend/src/repository/models/core.py:28), «нет пути» в тесте п.10 —
пустая строка (ветка `not project.path` в handoff.py ловит её); NULL ставит
IntegrityError. Паттерн посаженных сопрограмм — из test_tick_stops
(_plant/_run_step/_maker/_ready_task…), путь/файл/хроника — из
test_handoff_document (_set_project_path).

Наблюдение по среде: `.claude` в worktree — симлинк; skip-worktree флаги
оставлены, чтобы merge/статус не спотыкались (в коммит не попадают).

## П.5 TDD GREEN — ВЫПОЛНЕНО (коммит 2eca58f)

- Общий сохранитель `HandoffMixin._save_handoff_document` (handoff.py:260):
  файл `_document_path` с ветвлениями п.9 (OSError → file_note)/п.10
  (`not project.path` → file_note), запись TaskArtifact kind=handoff версии
  max+1 через `_record_body` (лимит 20000 с пометкой обрезки). Возвращает
  (путь|None, версия, пометка о файле) — вызывающий пишет хронику.
- Приём-путь `_accept_stopped_run` переведён на сохранитель БЕЗ смены
  поведения (handoff.py:410) — все 8 тестов test_handoff_document зелёные.
- Force-ветка `_force_stops` (stops.py:184, finished is None): перед
  `release_reservation` вызывается `_force_stop_handoff`
  (stops.py:200) — `_fallback_document(session, task, run,
  task_repo_root(project.path, task.repo_path), None)`, создающий записи =
  run.agent_id, хроника «Документ передачи составлен демоном (принудительная
  остановка: <причина>) — запись handoff vN» + пометка о файле. Сбой
  составления — savepoint `begin_nested` (образец reservation.py:36–47,
  урок AH-303: id/код/агент сняты строками до составления, ORM-объекты после
  отката не читаются), `except Exception` только логирует — закрытие прогона
  `release_reservation` и коммит шага stops.py:192–193 не блокирует.
- Причина в хронику — исходный `reason` свипа («paused», «deleting»,
  «grace_expired»), не перепутан с stop-запросом.

## П.6 Регресс — ВЫПОЛНЕНО

- Целевой стоп-стек: test_force_stop_handoff (4) + test_handoff_document
  (8) + test_tick_stops (12) = **24 passed**.
- Полный `pytest tests/daemon tests/backend`: **725 passed, 6 failed** — те
  же 6 наследованных от main (список идентичен baseline п.1: analysis_1111,
  flow_settings×3, conveyor_state, tools_registry; +1 error project_freeze
  в baseline; на этом прогоне без error). Новых падений нет.
- Нюанс среды: из контейнера агента `localhost:5433` не открыт (публикация
  порта — на хосте), postgres доступен по имени сервиса `postgres:5432` —
  прогон с `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@postgres:5432/ai_harness_test`
  (тот же сервер ai-harness-postgres, та же тестовая БД).
- Ручной перехват (ФТ-ah-32) без документа — тесты приём-пути зелёные.

## П.7 Документация — ВЫПОЛНЕНО

- CHANGELOG.md: запись «Незаголовочное» → «Принудительная остановка
  составляет запасной документ передачи (AH-326, 16.12.2026)» по образцу
  соседних AH-307/AH-306.
- СТ FNR_17 §4.3.3.2 п.8–12 и naming_conventions «Документ передачи»
  сверены по sa_documentation — НЕ меняются: формулировки уже предписывают
  фиксируемое поведение («остановка была принудительной → составляет
  демон»; «без отчёта — демон («Составлен демоном»)»).

## П.8 stand.json — ВЫПОЛНЕНО (сверка, изменений нет)

- Фикс не меняет порты/эндпоинты/схемы: правки только в daemon/scheduler
  (stops.py, handoff.py) и тестах; миграций нет. Live `.harness/stand.json`
  главного чекаута остаётся прежним.
- Снапшот в досье обновлён дословной копией live-манифеста
  (прежний был копией снапшота AH-306 с чужой пометкой).

## П.9 Финал

- Коммиты: test(daemon) 7032805 (RED, 4 теста), fix(daemon) 2eca58f
  (GREEN), docs(changelog) — CHANGELOG + досье. Маркеров конфликтов нет
  (git grep <<<<<<<). Отчёт разработки — dev_report.md в досье.
- П.1–9 чеклиста закрыты; предлагается переход → review_ready.

