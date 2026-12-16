# Отчёт разработки AH-326 v2 — доработка после тестирования (НАХОДКА-1)

Дата: 2026-12-16. Ветвь task/AH-326 (HEAD c4769ed). Возврат с «На тестирования»
(qa_report v2, NOT_VERIFIED): единственное препятствие — НАХОДКА-1, дефект фикса
v1. Полный текст v1 — .harness/plans/AH-326/dev_report.md (не менялся).

## Реализованные изменения
- Эндпоинты: нет (изменений API нет).
- Таблицы / Коллекции: нет (схема не менялась).
- Изменённые файлы: ai-harness/daemon/scheduler/stops.py (cwd составителя),
  ai-harness/tests/daemon/test_force_stop_handoff.py (новый тест),
  ai-harness/CHANGELOG.md (пункт доработки).

## Что сделано

НАХОДКА-1 (qa_report v2): force-ветка (`stops.py`) передавала составителю
запасного документа cwd = СЫРОЙ хост-путь `task_repo_root(project.path,
task.repo_path)` — `project.path` в БД хранится «как на компьютере»
(paths.py:3), в контейнере демона этого пути нет → git падал и мандатный факт
СТ §4.3.3.2 п.8 «Состояние рабочей копии» систематически деградировал до
«неизвестно (git недоступен)» на стандартных ~-/Users-путях. Асимметрия: файл
документа тот же путь конвертирует (`_document_path`, handoff.py:59), cwd
реального прогона тоже (`run.py:326`).

- Фикс (c519099): `cwd = host_to_container(task_repo_root(project.path,
  task.repo_path))` — та же формула, что у файла документа и cwd прогона;
  значение снимается строкой до savepoint (урок AH-303). Приём-путь
  (`_accept_stopped_run`) не менялся — его cwd приходит готовым из run.py.
- Тест (ec444ca): `test_force_stop_handoff_cwd_converted_to_container_path` —
  среда «как в демоне»: HARNESS_HOST_HOME/HARNESS_CONTAINER_HOME, project.path
  = хост-путь, репозиторий существует ТОЛЬКО по контейнерному пути (сырой путь
  — несуществующий каталог) → до фикса факт «неизвестно (git недоступен)»
  (RED 19:51), после — настоящий `git status` («не отслеживаются 1», draft.py)
  и файл документа по контейнерному пути.
- CHANGELOG (c4769ed): пункт доработки в существующую запись AH-326. СТ
  FNR_17 §4.3.3.2 и naming_conventions не меняются (предписывают факт, а не
  механику пути); .harness/stand.json не менялся — эндпоинтов/таблиц/сервисов
  новых нет.

## TDD и проверка

- RED (ec444ca): новый тест падал ровно на дефакте — «состояние рабочей копии
  неизвестно (git недоступен)» в теле записи (воспроизведение НАХОДКА-1).
- GREEN (c519099): стоп-стек test_force_stop_handoff + test_handoff_document +
  test_tick_stops → **25 passed** (было 24, +1 новый).
- Гейты: ruff check — чисто (stops.py, тест); ruff format — stops.py чист,
  в тесте хвост AC-2 не форматируем ещё с v1 (не трогал, CI гоняет ruff check).
- Полный регресс tests/daemon tests/backend: **728 passed / 6 failed** (2:16) —
  все 6 побитово baseline main (test_analysis_1111, test_flow_settings ×3,
  test_project_conveyor_state, test_tools_registry), новых нет; 728 = 727
  (регресс v1) + 1 новый тест.

## Коммиты
ec444ca test(daemon) RED · c519099 fix(daemon) · c4769ed docs(changelog).

## Открытое
- U-4507ab42 / U-d2a105ec / U-fdf02c4e (low): свип `_sweep_dead_runs` остался
  вне объёма — как прежде, рекомендуется отдельной задачей.
- Advisory ревью v1 (ветка в _worktree_state) не входит в НАХОДКА-1 — не
  трогал, решение за планировщиком (одной задачей на оба пути приёма).
