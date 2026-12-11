# AH-286 — подготовка ревью: smart-чеклист ревьюера (этап «Готово к ревью»)

Дата: 2026-12-11 · Дифф: `main...HEAD` · Коммиты ветки: e97b6f5 (sync main), 876a731 (фича), bc86660 (dev-отчёт)
Вход: план `.harness/plans/AH-286/plan.md` (+ аддендум v2), отчёт `dev_report_dev.md`, СТ §4.3.1.

## 1. Объём проверки (что затронуто)

| Файл | Изменение | Роль в задаче |
|---|---|---|
| `ai-harness/daemon/scheduler/stops.py` | NEW (216 строк) | Ядро: фаза A разметки трёх зон + фаза B принудительной остановки + `_mark_stopped_at` |
| `ai-harness/daemon/scheduler/scheduler.py` | +10 | Подключение StopsMixin; вызов `_tick_stops` после свипа, до ветки паузы/`_launch_ready` |
| `ai-harness/daemon/scheduler/ticks.py` | +52/−18 | Ветвление `_sweep_dead_runs` по `stop_requested_at` |
| `ai-harness/daemon/scheduler/run.py` | +35/−18 | finally `_run_task` → `_mark_stopped_at` (строки 517); **2 хунка — чистое переформатирование** |
| `ai-harness/daemon/config.py` | +17 | `_DEFAULTS["daemon.stop_grace_seconds"]="180"` + толерантный хелпер |
| `ai-harness/db/migrations/versions/0027_task_run_project_deleting.py` | NEW | Столбец `task_run.project_deleting` (0026 занят на main каскадным удалением) |
| `ai-harness/backend/src/repository/models/task.py` | +4 | Поле `project_deleting` в TaskRun (стр. 273) |
| `ai-harness/tests/daemon/test_tick_stops.py` | NEW (611 строк) | 12 тестов: карта AC досье §7 + парсинг конфига |
| `ai-harness/tests/backend/test_migrations.py`, `test_project_conveyor_state.py` | правки пинов | Голова цепочки «0026»→«0027» + проверки столбца |
| `.harness/plans/AH-286/*` | NEW | Досье: план, аддендум, сверки, ref-main снапшоты |

**Не затронуто (границы диффа — пустой diff):** `backend/src/usecase/settings/pipeline.py`
(сценарий паузы — переписан AH-284 на main, эта ветка его не трогает), `support.py`
(`_check_interrupts`, ФТ-ah-32), `handoff.py` (AH-288), раннеры (`can_deliver_stop` — AH-287:
`agent_runner.py:217` True / `fake_runner.py:23` False без изменений).

## 2. Smart-чеклист ревьюера (от общего к частному)

1. **Порядок в тике**: `_tick_stops` вызван после `_sweep_dead_runs` (scheduler.py:76→84),
   до ветки глобальной паузы и до `_launch_ready` — шаг исполняется в обеих ветках паузы
   и до отбора кандидатов (AC-4.3.1.9, СТ §4.3.1.2 п.1).
2. **Фаза A — зоны**: три зоны (все при `daemon.paused`="true" — консистентно с
   launch.py:27/scheduler.py:101; иначе `Project.paused` ∨ `TaskRun.project_deleting`),
   только `finished_at IS NULL` и не-чат (`User.is_chat_bot = false`) (AC-4.3.1.1/2, СТ п.2).
3. **Идемпотентность разметки**: запрос ставится условным UPDATE
   `WHERE stop_requested_at IS NULL`; повторные тики не меняют время и не дублируют
   хронику (гонка соседнего демона, СТ п.2).
4. **Причина и хроника**: приоритет «удаление проекта <мнемоника>» > «пауза проекта
   <мнемоника>» > «пауза конвейера»; текст «Работа остановлена человеком: <причина>»;
   хроника на задачу (первое попадание), не на каждый прогон (СТ п.3).
5. **Фаза B — кого**: только прогоны `self._active` ЭТОГО демона; чужие с запросом не
   принуждаются (правило 11; тест `test_foreign_run_with_request_not_forced`); мусорные
   ключи `_active` не роняют шаг (stops.py:117-120).
6. **Фаза B — когда**: force_now = ¬`can_deliver_stop` ∨ `project_deleting` ∨ grace=0 ∨
   `now ≥ запрос + grace` (AC-4.3.1.3/4/8); grace читается из cfg, переданного тиком
   (перечитывается каждый тик — НФТ §4.3.1.5).
7. **Ожидание выхода**: `cancel()` + `asyncio.wait(≤60 с)`; не вышла — log.error,
   stopped_at не ставится, повтор на следующем тике (правило 13); транзакция закрыта
   commit'ом ДО ожиданий — нет idle-in-transaction (урок 29.10.2026).
8. **Время фактической остановки**: finally `_run_task` → `_mark_stopped_at` (run.py:517,
   stops.py:196-217 — отдельная короткая сессия, try/except, best-effort) + фолбэк в шаге
   (stops.py:170-174), оба идемпотентны (`stopped_at IS NULL`, `stop_requested_at IS NOT
   NULL`); не раньше запроса (AC-4.3.1.5 — тест с задержкой 0.3 c в finally).
9. **Закрытие остановленного прогона**: перепроверка `finished_at IS NULL` (гонка «отчёт ↔
   cancel»), `close_open_questions` + `release_reservation(interrupted, reason_code=paused,
   commit=False)`; `retry_count` НЕ растёт; резерв снимается, когда активных прогонов не
   осталось (AC-4.3.1.3, СТ п.7).
10. **Свип по потере пульса**: ветвление по `stop_requested_at` (ticks.py:226) — с запросом:
    interrupted/paused, `stopped_at` = момент закрытия, вопросы закрыты, попытка НЕ
    списывается (запрос переживает перезапуск демона, AC-4.3.1.7/12); без запроса — прежнее
    поведение (failed, `retry_count += 1`) (AC-4.3.1.11).
11. **Конфиг-параметр**: дефолт «180» (config.py:41); хелпер (config.py:85-96): «0» → 0
    (сразу принудительно), нечисловое/отрицательное → 180, тик не падает (AC-4.3.1.10,
    образец `retry_pauses_minutes`).
12. **Миграция 0027**: down_revision=«0026» (цепь линейна 0025→0026→0027, голова
    уникальна); `project_deleting` boolean NOT NULL server_default false; downgrade
    drop_column; поле модели task.py:273; CHECK `ck_task_run_stop_state` из 0025 не
    задет (все писатели stopped_at соблюдают stopped_at ⇒ stop_requested_at).
13. **Границы**: сценарий паузы (pipeline.py), ручной перехват (support.py/_check_interrupts),
    приём отчёта при стоп-запросе (handoff.py/AH-288), контракт раннеров (AH-287) — вне
    диффа; чтение признака доставки через `getattr` (stops.py:113) — без правок раннеров.
14. **Тесты**: 12 тестов = карта AC досье §7 (11 AC-тестов + синхронизация парсинга);
    герметичность по образцу test_pause_freeze.py (живые сопрограммы в `_active`, dispose +
    terminate idle-in-transaction в finally, сброс паузных флагов); регресс tests/daemon (183)
    и tests/backend (383) зелёный по dev-отчёту.
15. **Лишние изменения**: 2 хунка переформатирования в run.py (select флага доставки,
    выборка open_checklist) — чистый ruff format, поведение не меняется; dossier-артефакты
    (ref-main снапшоты, план) — принятая практика `.harness/plans`.

## 3. Точки особого внимания (найдено при подготовке — проверить ревью)

- **Недетерминизм причины первой хроники**: в фазе A выборка без ORDER BY; у задачи с
  прогонами в разных зонах (один с `project_deleting`, другой нет) причина хроники зависит
  от порядка строк. Время запроса при этом детерминировано. Оценить: приемлемо ли.
- **Фаза B выбирает строки без фильтра `finished_at IS NULL`** — компенсируется
  `t.done()` (выход сопрограммы) и перепроверкой `finished` перед закрытием; убедиться,
  что отмена сопоставима с уже отчитавшимся прогоном безвредна.
- **`_mark_stopped_at` в finally выполняется при ЛЮБОМ выходе `_run_task`** (не только
  при стоп-запросе) — гвард в SQL (`stop_requested_at IS NOT NULL`); стоимость — один
  UPDATE на каждый завершённый прогон. Оценить накладные расходы.
- **Счётчик `stopped` не включает свип-закрытия** (потеря пульса) — в summary тика
  отражаются только принудительные остановки фазы B. Оценить полноту наблюдаемости.

## 4. Готовность к ревью

- Ветка синхронизирована с main (merge-base = main HEAD 3520354), конфликтов нет.
- Чеклист разработчика 11/11 закрыт; dev-отчёт v3 согласован с кодом (строки сверены).
- Блокер перехода AH-287 закрыт (done, ветка влита в main) — причина прошлого отказа
  перехода устранена.
- Открытая неизвестность U-d0ec4925 (AC-4.3.1.6 — осмотр /proc на живом стенде) — не для
  ревью кода: приёмка уровня ПСИ, остаётся этапу тестирования.
