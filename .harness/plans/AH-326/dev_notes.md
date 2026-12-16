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
