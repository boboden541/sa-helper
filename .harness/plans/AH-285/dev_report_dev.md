# AH-285 — отчёт этапа разработки · 4.5.2 Состояние конвейера в API (без диска)

Коммит: `25ee40b` «feat(api): состояние конвейера в API без ходьбы по диску (AH-285, СТ FNR_17 §4.5.2)».
Ветка `task/AH-285`, база — merge `726ce73` (task/AH-282), все блокеры сняты (AH-279, AH-281, AH-282).

## Реализованные изменения

- Эндпоинты: `GET /api/v1/pipeline-status` (переписан: только база), `GET /api/v1/projects`
  (расширен), `PATCH /api/v1/projects/{id}` (сброс состояния пути при смене пути);
  `GET /api/v1/pipeline-paused`, `POST /api/v1/pipeline-pause` — без изменений (AC-4.5.2.8).
- Таблицы / Коллекции: новых нет — читаются `app_setting`, `project`, `task_run`, `task`,
  `connection`, `user` (снапшот состояний — AH-281 `project_conveyor_states`).
- Изменённые файлы (коммит 25ee40b, 11 файлов):
  - `backend/src/usecase/settings/pipeline.py` — `status()` собран из базы, ровно 5 запросов;
  - `backend/src/domain/pipeline_state.py` — чистые `daemon_alive` / `stop_grace_seconds` рядом с расчётом 4.1.2;
  - `backend/src/api/controllers/settings/pipeline.py` — контроллер без логики (парсинг входа и ответ);
  - `backend/src/api/controllers/settings/projects.py` — поля паузы/пути в списке проектов;
  - `backend/src/usecase/settings/projects.py` — сброс состояния пути в `update_project`;
  - `tests/backend/test_pipeline_status.py` — новые тесты AC-4.5.2.1–10 (728 строк);
  - `CHANGELOG.md` — запись по образцу соседних разделов;
  - `daemon/scheduler/run.py`, `daemon/scheduler/ticks.py`,
    `tests/daemon/test_project_paths_tick.py`, `tests/daemon/test_stop_hook.py` —
    только `ruff format` (на HEAD гейт `format --check` падает; канонический формат восстановлен).

## Что сделано — по пунктам developer-чеклиста

1. **pipeline-status без ходьбы по диску** (`usecase/settings/pipeline.py:74-98`):
   предупреждения собираются из базы — `project_path_unavailable` по
   `path_blocked` (missing/readonly вне архива) с `project` (мнемоника) и
   `techDetail=path_detail`, текст «Путь проекта X недоступен» без слова
   «приостановлен»; `no_active_connection` при нулевом счётчике активных
   подключений; оба типа появляются одновременно (тест `test_ac_4_5_2_2_no_active_connection_and_both`).
2. **daemonAlive и stopGraceSeconds** (`domain/pipeline_state.py:49-81`):
   пульс `daemon:heartbeat` — наивная UTC ISO-строка, возраст ≤150 с — жив
   (порог = константа `DAEMON_ALIVE_THRESHOLD_SECONDS = 150`, та же, что healthcheck
   контейнера); пульса нет/повреждён → false без исключения. `stop_grace_seconds`:
   0 → 0; отсутствие/нечисловое/отрицательное → 180 (`DEFAULT_STOP_GRACE_SECONDS`,
   арифметика демона AH-286 повторена локально — импорт из daemon/ в backend-образ
   недопустим, решение досье §8).
3. **activeRuns/stoppingRuns/pausedProjects/projects** (`usecase/settings/pipeline.py:35-72,
   99-121`): два агрегата одним SELECT по незавершённым не-чат прогонам
   (`User.is_chat_bot.is_(False)`, `stoppingRuns` — `count(stop_requested_at)`),
   останавливающиеся проекты — GROUP BY `task.project_id`; снапшот AH-281 без
   фильтра архива, архив отфильтрован в Python; пауза и stopGraceSeconds — из
   app_setting одним SELECT (`_DAEMON_KEYS`). Итого **5 запросов** (НФТ ≤6).
4. **НФТ-тесты** (`tests/backend/test_pipeline_status.py:615-726`): бюджет ≤6
   запросов на 20 проектах (`before_cursor_execute` на sync_engine — AsyncEngine
   событий не принимает) и замер `status()` ≤200 мс при 5 проектах/100
   незавершённых прогонах после прогрева. Подмена диска `_fs_denied` (строки
   40-70) ставит ловушки на `os.path.isdir/exists`, `os.access/stat`,
   `Path.is_dir/exists/stat` — любое обращение роняет расчёт: ФС не трогается (AC-4.5.2.1).
5. **GET /projects** (`api/controllers/settings/projects.py:40-46, 71-90`):
   `Project OUTER JOIN User` по `paused_by` (автор удалён — SET NULL → `null`),
   каждый элемент дополнен `isPaused/pausedAt (isoformat, как в
   api/controllers/journal/runs.py:72)/pausedBy/pauseReason/pathStatus/pathDetail`;
   прежний состав и перечень ВСЕХ проектов (включая архивные) сохранены.
6. **update_project** (`usecase/settings/projects.py:139-147`): смена пути —
   только после успешного `prepare_path` — сбрасывает `path_status="unknown"`,
   `path_checked_at=None`, `path_detail=None`; правка названия/описания/ветки
   путь не трогает; `prepare_path` бросает `DomainError` → отказ правки состояние
   не меняет (AC-4.5.2.6).
7. **Регресс AC-4.5.2.8** (`tests/backend/test_pipeline_status.py:573`):
   `GET /pipeline-paused` возвращает прежний `{paused}` из `daemon.paused`;
   `pause()` и обработчик не менялись. `CHANGELOG.md` — запись по образцу соседних разделов.
8. **stand.json**: манифест живёт в главном чекауте (git-ignored, в worktree
   отсутствует) — описание backend-сервиса дополнено контрактом pipeline-status
   по прецеденту AH-291/AH-299 (порты/схемы не менялись — правка только описания).

## Как проверялось

- **TDD**: тесты AC написаны до кода; RED зафиксирован ходом `status()` до правок
  (ответ без `daemonAlive`/`kind`/новых полей проектов, ходьба по диску ловилась
  `_fs_denied`), GREEN — реализацией в 25ee40b.
- **Полный набор**: `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test_ah285 python -m pytest tests -q`
  — **589 passed** (56.8 c; перепрогон в сессии отчёта 12.12.2026; выделенная БД
  создаётся/роняется фикстурой `_test_db`, миграции до головы + seed).
- **Новые тесты**: `tests/backend/test_pipeline_status.py` — 20 тестов
  (AC-4.5.2.1–10 + юнит-контракты daemon_alive/stop_grace_seconds), входят в
  набор 589.
- **Линт**: `ruff check .` — All checks passed; `ruff format --check .` — 275 файлов уже отформатированы.
- **Длина файлов ≤800 строк** — соблюдена (наибольший изменённый — тест, 728 строк).

## Граница с соседями (не тронуто)

- Запись состояний пути (кто пишет path_status) — демон 4.2.1 (AH-282, слит).
- Плашка/кнопка/строка UI — 5.1.1/5.1.2/5.2.1 (фронт не менялся).
- Шаг остановки агентов — AH-286 (не слита): здесь только чтение
  `stop_requested_at` из схемы 0025 и арифметика `stop_grace_seconds`.
