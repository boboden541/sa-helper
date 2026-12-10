# AH-281 — отчёт прогона Разработчика v1 (реализация 4.1.2)

Дата: 2026-12-10 ~22:30 · Агент: Разработчик (developer-methodology) · Статус: в работе, чеклист 6/6

## Реализованные изменения
- Эндпоинты: нет (задача 4.5.2 — отдельно). Таблицы: схема не меняется — миграция 0025 только читается.
- Новые файлы (3, коммит 1419a37):
  - `ai-harness/backend/src/domain/pipeline_state.py` — чистый расчёт: `project_conveyor_state(paused, is_archived, path_status)` → `ProjectConveyorState` (признаки паузы/архива/пути + `blocked` + `reasons` в порядке «пауза, архив, путь»; `path_blocked` — свойство для предупреждений 4.5.2). Блокируют пауза, архив, `path_status ∈ {missing, readonly}`; `ok`/`unknown` — нет. ФС не трогает, глобальную паузу `daemon.paused` не читает.
  - `ai-harness/backend/src/repository/project_queries.py` — единая точка `project_conveyor_states(session)` → dict[UUID, ProjectConveyorSnapshot]: ВСЕ проекты (без фильтра архива — архивные нужны 4.2.2) РОВНО одним SELECT, расчёт через доменную функцию.
  - `ai-harness/tests/backend/test_pipeline_state.py` — 10 тестов на все 4 AC.
- Коммит: 1419a37 `feat(AH-281): единый расчёт состояния конвейера проекта (СТ §4.1.2)` (+ docs: этот отчёт).

## TDD и проверки
- RED: тесты написаны ДО кода — упали `ModuleNotFoundError: No module named 'domain.pipeline_state'` (фиктивности нет).
- GREEN: 10/10 новых тестов; `pytest tests/backend` — **353 passed** (baseline до правок: 343 passed; прежний пакет без правок тестов); `ruff check ai-harness` — чисто (2 автоправки импортов).
- Зубья AC-4.1.2.4 проверены мутациями: добавленный в расчёт `os.path.isdir` и второй SELECT — тест ловит оба («расчёт состояния обратился к ФС: os.path.isdir»; «один SELECT, выполнено 2»).
- Impact: моих модулей нет ни в одном импорте демона/юзкейсов (grep — 0 совпадений); `tests/daemon` отдельно от моего кода не зависит, GR `test_pause_freeze.py` в его составе проходит.

## Находки прогона
1. `sa.event.listen` на AsyncEngine запрещён (SQLAlchemy: «asynchronous events are not implemented») — счётчик AC-4.1.2.4 вешается на `_test_db.sync_engine`.
2. Подмена диска (os.stat/Path-проверки) должна сниматься ДО ассертов: при падении теста форматирование отчёта pytest само ходит в ФС (linecache → os.stat, `_pytest/_code` → Path.exists) — активная заглушка роняла сессию вместо отчёта об ошибке. Итог: заглушки активны только на время расчёта, restore — по сохранённым оригиналам.
3. Среда: из контейнера агента постгрес доступен только через `host.docker.internal:5433` (localhost роняет `conftest`) — прогон с `TEST_DATABASE_URL=...@host.docker.internal:5433/ai_harness_test`.
4. Предсуществующее (не от этой задачи): полный пакет `tests/daemon` одним прогоном в этой среде даёт ~70 ошибок изоляции (deadlock/ObjectInUse при drop тестовой БД, FK) — мои файлы daemon-тесты не импортируют, гейт задачи (`tests/backend`) не затронут. Проверка daemon-пакета по одному — зелёная. Вынесено в unknowns как наблюдение вне скоупа.

## Границы соблюдены
Запись состояний не тронута (4.2.1/4.5.1), проверка пути демоном не тронута (4.2.1),
потребители не подключаются (4.2.2/4.5.2 — следующие задачи DAG), глобальная пауза в
расчёт не входит. `stand.json` не актуализируется (нет эндпоинтов/схем/сервисов — dossier §7).

## Чеклист
№2–№6 закрыты этим прогоном (№1 — закрыт Планировщиком).
