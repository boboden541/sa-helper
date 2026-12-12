# AH-305 — отчёт этапа «В работе» · [bug] Демон: зависшие слоты `_active` глушат max_parallel

Дата: 2026-12-12 · Разработчик. Ветка `task/AH-305`, коммит **802b3c0**.

## Реализованные изменения

- Эндпоинты: нет (внутренняя механика демона, API/схемы не менялись)
- Таблицы / Коллекции: нет (миграций нет)
- Изменённые файлы:
  - `ai-harness/daemon/scheduler/launch.py` — гарант чистки слота на уровне
    посадки: try/finally в замыкании `_go` (:406-421) — ЛЮБОЙ исход прогона
    (успех, Exception, CancelledError/BaseException) вычищает `_active[run_id]`
    и `_runs[run_id]`. Внутренние finally `_run_task` (run.py:379-385, :512-520)
    сохранены — несут release_reservation и _mark_stopped_at.
  - `ai-harness/daemon/scheduler/ticks.py`:
    - константы алерта `_STUCK_SLOTS_TICKS = 3`, `_STUCK_SLOTS_NOTIFY_WINDOW =
      300.0` (:24-25);
    - `_touch_active` пульсирует только слоты с живой (не done) asyncio-таской
      (:566), task-пульс — тоже только по живым слотам;
    - новый шаг `_sweep_stale_slots(session) -> int` (:587) — свип: done()-таски
      (без обращения к БД) + слоты, чей task_run закрыт (finished_at) или не
      существует (один запрос по ключам, образец `_check_interrupts`); мусорные
      ключи (не UUID) вычищаются; warning-лог и число вычищенных в возврате;
    - новый шаг `_tick_stuck_slots(session, cfg) -> bool` (:637) — алерт
      «слоты запусков зависли»: `len(_active) >= max_parallel` при нуле живых
      task_run в БД N=3 тика подряд → `raise_event(session, "DAEMON",
      "stuck_slots", …)` с окном троттлинга 300 с (по образцу flap-watch);
      живые прогоны не алертят (счётчик сбрасывается).
  - `ai-harness/daemon/scheduler/scheduler.py` — в `tick()`: свип сразу после
    `_sweep_dead_runs` (:83, работает и на паузе, до `_tick_stops` и отбора
    кандидатов), алерт перед `_launch_ready` (:211); оба шага обёрнуты
    try/except «шаг не роняет тик»; ключи summary `slots_reaped`, `stuck_slots`.
  - `ai-harness/tests/daemon/test_stale_slots.py` — НОВЫЙ, 5 тестов (имена из
    чеклиста): `test_cancel_during_preparation_leaves_stale_slot` (:75),
    `test_cancel_during_preparation_releases_slot` (:112),
    `test_sweep_reaps_dead_slots` (:135),
    `test_stuck_slots_raise_notification` (:217),
    `test_launch_recovers_after_stuck_slots` (:288).

## TDD-след

- Baseline до правок: pytest tests/daemon — зелёный (одна флака-ошибка
  test_b1_hung_checks_leave_default_executor_alive под `-x`-нагрузкой, в
  изоляции 15 passed; чужой тест, вне скоупа).
- RED (до правок): `4 failed, 1 passed` — №2 упал на утечке (слот не вычищен),
  №3 — на «пульсе мёртвого слота» (`assert True is False`: старый
  `_touch_active` пульсировал зомби), №4/№5 — AttributeError на отсутствующие
  шаги. №1 (характеризация) прошёл — так задумано: он документирует баг
  (утечку) и закрепляет контракт «слот освобождает уровень посадки (_go),
  _run_task сам слот не гарантирует».
- GREEN (после правок): 5 passed.

## Гейты

| Гейт | Результат |
|---|---|
| ruff (4 изменённых файла) | All checks passed |
| pytest tests/daemon | **246 passed** (включая 5 новых) |
| pytest tests/backend | 408 passed, 1 флака `test_preview_under_500ms_on_filled_db` (перф-бюджет 500 мс под нагрузкой прогона; в изоляции 10 passed — вне скоупа задачи, API удаления проектов демоном не трогается) |
| vitest (`npm test`, frontend) | 123 passed (19 файлов); диф фронтенд не трогает |
| harness_check | «Проверки не настроены (.harness/checks.json)» — passed; гейты исполнены вручную по конвенциям stand.json |
| e2e | поверхность e2e не задета: диф только daemon/* + тесты (API/фронтенд/схемы не менялись); e2e-смоук гоняет собранный образ :8088, который из ветки задачи не пересобирается |

## Решения реализации

1. Гарант чистки — на уровне посадки (`_go` в launch.py), по решению досье п.1:
   симметрично занесению слота, защищает от любых будущих путей `_run_task`.
   Прямой вызов `_run_task` (мимо посадки) слот НЕ чистит — это закреплено
   characterize-тестом №1 как контракт, а не как дефект.
2. Свип — страховка, а не замена гаранту: чистит то, что могло протечь мимо
   `_go` (наследие/будущие регрессии/сбой БД в finally-путях).
3. Алерт — только сигнал (как flap-watch): условие «лимит занят И живых
   прогонов в БД нет» отфильтровывает штатный занятый max_parallel; после
   рабочего свипа состояние практически недостижимо — алерт и ловит «свип
   сломался». Код уведомления — «DAEMON» (Notification.code String(16),
   задача-истец отсутствует), event_key `stuck_slots`, снимается человеком
   в колоколе.
4. Манифест стенда не менялся (порты/эндпоинты/схемы не затронуты).
5. В worktree создан симлинк `frontend/node_modules` → node_modules главного
   чекаута (node_modules не переносится в worktree; тот же приём, что у корня
   worktree) — для прогона vitest-гейта. Не коммитится (gitignore).
