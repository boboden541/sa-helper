# AH-305 — досье этапа «К работе» · [bug] Демон: зависшие слоты `_active` глушат max_parallel

Дата: 2026-12-12 · Планировщик (прогон v2; v1 остановлен человеком на фазе анализа — механизм
описан в handoff v1 `.harness/handoffs/AH-305.md`, здесь верифицирован по коду).
Задача атомарна: подзадачи НЕ создаются (решение прогона v1) — вся работа переносится
developer-чеклистом из 6 пунктов.

## 1. Канон постановки (перенос из карточки)

1. Гарантированная чистка `self._active`/`self._runs` на ЛЮБОМ исходе прогона —
   try/finally вокруг `_go()` в launch.py: чтобы asyncio-таска не могла остаться в слотах
   после завершения/отмены.
2. Свип-страховка в тике: записи `_active`, чья asyncio-таска `done()` или чей task_run
   в БД finished/не существует — вычищать автоматически.
3. Наблюдаемость: `len(_active) >= max_parallel` N тиков подряд при отсутствии живых
   task_run в БД → уведомление «слоты запусков зависли» (по образцу flap-watch).
4. Регресс-тест: симулировать завершение/отмену/зависание прогона — `_launch_ready`
   после этого запускает новых агентов.

Готовность: остановка/зависание прогона не уменьшают доступные слоты; после смерти всех
прогонов `_launch_ready` запускает кандидатов на первом тике; при упоре в max_parallel
без живых прогонов в БД — уведомление владельцу; гейты зелёные.

## 2. Доменный срез (номера строк верифицированы чтением в этом прогоне)

| Файл | Роль | Что смотреть |
|---|---|---|
| `ai-harness/daemon/scheduler/scheduler.py` | класс Daemon, склейка миксинов, порядок тика | слоты: `_active: dict[str, asyncio.Task]` (:62), `_runs: dict[str, dict]` (:63); порядок шагов тика: `_touch_active` → `_sweep_dead_runs` (:76-77), `_tick_stops` до ветки паузы (:82-85), flap-watch-троттлинг (:163-175), `_launch_ready` (:196) → `_check_interrupts` (:197) — точка вставки свипа и алерта |
| `ai-harness/daemon/scheduler/launch.py` | отбор кандидатов и занесение слотов | `_launch_ready` (:23); молчаливый стоп: `if len(self._active) >= int(cfg.get("daemon.max_parallel", "4")): break` (:371-372) — без лога/хроники/уведомления; занесение слотов: `_runs[run_id]` (:399-404), замыкание `_go` (:406-407), `self._active[run_id] = asyncio.create_task(_go())` (:409) — БЕЗ локальной страховки (add_done_callback в планировщике нет вовсе); образец raise_event (:299-316) |
| `ai-harness/daemon/scheduler/run.py` | жизненный цикл прогона `_run_task` | УТЕЧКА №1: фаза подготовки накрыта `except Exception as err:` (:323); чистка слотов — `finally` (:379-385: `self._active.pop(run_id, None)` :384), привязанный к ВНУТРЕННЕМУ `try` (:339) внутри except-обработчика → CancelledError (BaseException) его не проходит; фаза исполнения — `try:` (:390), `report = await self.runner.run(req)` (:391), безусловный `finally` (:512-514) + `_mark_stopped_at` (:520) |
| `ai-harness/daemon/scheduler/stops.py` | принудительная остановка (`_force_stops`) | консервация зомби: `t = self._active.get(...)`, `if t is None or t.done(): continue` — done-таски пропускаются БЕЗ pop (:134-136); pop только после успешного ожидания живой таски (:163-164: cancel :153 → `asyncio.wait` :154 → pending → лог+continue :156-162) |
| `ai-harness/daemon/scheduler/ticks.py` | пульс и heartbeat-свип | `_touch_active` пульсирует ВСЕМ ключам `_active` без валидации done() (:550-571: UPDATE по `run_ids = list(self._active.keys())` :555-562; task-пульс по `_runs` :563-570); `_sweep_dead_runs` — детектор смерти ДЕМОНА по heartbeat, порог `max(300, tick*3)` (:573-589) — зомби-запись с живым пульсом не забирается никогда |
| `ai-harness/daemon/scheduler/support.py` | перехваты и прерывания | `_check_interrupts` (:236-262) — БЛИЖАЙШИЙ АНАЛОГ свипа: cancel если таска жива (:255-258), pop всегда (:260-261) — чистка по факту БД (`outcome='interrupted'`, finished_at) |
| `ai-harness/backend/src/usecase/journal/notifications.py` | уведомления | `raise_event(session, code, event_key, message, tech_detail=None)` (:32-43) — идемпотент по частичному UNIQUE (code, event_key) при `resolved_at IS NULL` |
| `ai-harness/daemon/config.py` | настройки демона | `load_daemon_settings` (:90) — источник `daemon.max_parallel`, `daemon.tick_seconds` |

Полная карта точек чистки `_active` (grep по репо): занесение — launch.py:399/409;
чистка — run.py:384-385 (внутри except Exception), run.py:513-514 (finally фазы 2),
stops.py:163-164 (после успешной остановки), support.py:260-261 (перехват).
Других точек нет — ни одной страховки на уровне занесения слота.

## 3. Golden Reference

- **Свип-чистка мёртвых слотов** — `_check_interrupts` (`support.py:236-262`):
  ранний return при пустом `_active` (:240-241), запрос к БД по ключам `_active` (:243-252),
  cancel только живых (:255-258), pop всегда (:260-261).
- **Шаг тика с троттлингом и без падения тика** — flap-watch: окно `time.monotonic() >= 300`
  + try/except «сигнал не роняет тик» (`scheduler.py:163-175`); сам алерт —
  `_tick_flap_watch` (`ticks.py:271-306`): порог из cfg с fallback (:279-282),
  `raise_event` (:299-305), commit (:306).
- **Уведомление** — `raise_event` (`notifications.py:32-43`): повтор — no-op по
  частичному UNIQUE, отдельный commit не нужен (шаг тика коммитит сам).
- **Тесты демона** — `ai-harness/tests/daemon/` (41 файл, закрыто неизвестность U-9c5fafd4):
  - герметичность с живыми сопрограммами в слотах: `test_tick_stops.py` — шапка-конвенция
    (:1-9): свой движок на цикле теста, сопрограммы сажаются прямо в `daemon._active`
    (:115-116), раннер не участвует, dispose в finally; свой DSN `TEST_DATABASE_URL`
    (дефолт `postgresql+asyncpg://harness:harness@localhost:5433/ai_harness_test`, :27);
  - прямой вызов `_sweep_dead_runs` — `test_heartbeat_retry.py:124,155` (поставщики
    хелперов `_maker`, `_ready_task` — :25);
  - прямой вызов `_launch_ready` — `test_fixes_regression.py:302,451`,
    `test_parallel_matrix.py:95,175`, `test_run_limit_reset.py:122,169,259`.

## 4. Конвенции

- pytest `tests/daemon` из каталога `ai-harness`, `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test` (stand.json; alembic script_location относительный).
- Имена тестов зафиксированы чеклистом: `test_cancel_during_preparation_leaves_stale_slot`,
  `test_cancel_during_preparation_releases_slot`, `test_sweep_reaps_dead_slots`,
  `test_stuck_slots_raise_notification`, `test_launch_recovers_after_stuck_slots`.
- Комментарии в коде — по-русски, с датой анализа и ссылкой на AH-305 (стиль соседних правок).
- Коммиты осмысленные в ветке `task/AH-305` (активна; удаления `.claude/commands/*.md` в
  статусе — до прогона v1, не коммитить).

## 5. Контракты

Не применимо: внешние интерфейсы (API/схемы/эндпоинты) не меняются — внутренняя механика
демона. Допустимо дополнение `summary` тика новыми плоскими ключами (стиль «ключи — плоские
int: лог главного цикла печатает при truthy», scheduler.py:80-81).

## 6. Тестовый стенд (`.harness/stand.json`)

Манифест прочитан (корень главного чекаута `.harness/stand.json`; в worktree файла нет —
он не в git; снапшот для ссылок — `stand.json.snapshot` в этом каталоге, конвенция
AH-286): backend `http://host.docker.internal:8000`, frontend `:8088`, postgres DSN
`:5433/ai_harness` + test_dsn `:5433/ai_harness_test`; daemon-гейт — `pytest tests/daemon`
из каталога `ai-harness`. Баг портов/эндпоинтов/схем не касается — стенд НЕ меняется,
пункт «актуализировать stand.json» не нужен (закрыто неизвестность U-a585450b).

## 6.1. Базлайн стенда (проверено 12.12.2026 из контейнера агента)

- Живая БД `ai_harness` на `host.docker.internal:5433` доступна (select count(*) from task → 328).
- Тестовая БД `ai_harness_test` на стенде НЕ существует — это норма: её создаёт сама
  session-фикстура `tests/conftest.py:42-64` (`_test_db`: DROP IF EXISTS + CREATE DATABASE
  через admin-DSN `.../ai_harness`, затем alembic upgrade head + seed). Первый прогон
  pytest её провижинит — отдельной подготовки не нужно.
- harness_check: «Проверки не настроены (.harness/checks.json)» — passed; гейты
  pytest/vitest исполняются по конвенциям stand.json на этапе разработки (п.6 чеклиста).

## 7. Решения прогона (границы реализации)

1. **Чистка слота — на ВНЕШНЕМ уровне**: try/finally в замыкании `_go` (launch.py:406-409)
   с `self._active.pop(run_id, None)` / `self._runs.pop(run_id, None)` — покрывает успех,
   Exception, CancelledError/BaseException. Внутренние finally run.py:379-385 и :512-520
   НЕ удалять — они несут release_reservation и `_mark_stopped_at`.
2. **Свип — отдельный шаг тика** до `_launch_ready` (после `_sweep_dead_runs`), обёрнут в
   try/except «шаг не роняет тик» (стиль scheduler.py:99-105); чистит: `task.done()` —
   без БД; запись `_runs` без строки task_run либо с finished_at — по БД (один запрос по
   списку ключей, образец support.py:243-252).
3. **Алерт «слоты запусков зависли»** — счётчик подряд идущих тиков с
   `len(_active) >= max_parallel` И отсутствием живых (не finished) task_run в БД;
   порог тиков — константа с комментарием (например 3); алерт через `raise_event`
   (идемпотентен) с троттлингом по образцу flap-watch; живые прогоны НЕ алертят
   (проверка живости в БД обязательна).
4. Миграций нет, новых подзадач нет, stand.json не меняется.
