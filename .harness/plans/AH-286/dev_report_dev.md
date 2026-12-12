# Отчёт этапа «В работе» AH-286 — реализация шага остановки прогонов (СТ FNR_17 §4.3.1)

Коммиты: e97b6f5 (синхронизация с main), 876a731 (реализация). План v1/v2 в силе, отклонений от плана нет.

## Выполнено (по чеклисту)

| № | Пункт | Где |
|---|-------|-----|
| 1 | Миграция 0027 `task_run.project_deleting` (boolean NOT NULL default false) + поле в модели | `db/migrations/versions/0027_task_run_project_deleting.py`, `backend/src/repository/models/task.py:273` |
| 2 | `daemon.stop_grace_seconds` в `_DEFAULTS` («180») + хелпер `stop_grace_seconds()`: 0 = сразу принудительно; нечисловое/отрицательное = 180 | `daemon/config.py:41,85-96` |
| 3 | stops.py (StopsMixin), фаза A — разметка трёх зон, запрос один раз, хроника «Работа остановлена человеком: <причина>» (удаление проекта > пауза проекта > пауза конвейера) | `daemon/scheduler/stops.py:60-104` |
| 4 | Фаза B — принудительная остановка только прогонов `self._active`: без can_deliver_stop / project_deleting / grace=0 / срок истёк → cancel + ожидание ≤60 с; не вышла — ошибка в журнал демона, stopped_at не ставится, повтор; вышла — stopped_at по факту, закрытие «прерван»/paused, резерв снят, вопросы закрыты, попытка не списана | `daemon/scheduler/stops.py:106-194` |
| 5 | Вызов шага в tick() после `_sweep_dead_runs`, до ветки глобальной паузы и до `_launch_ready`; счётчики stop_requested/stopped — плоские int в summary | `daemon/scheduler/scheduler.py:78-84,137` |
| 6 | Внешний finally `_run_task`: best-effort `UPDATE task_run SET stopped_at=now() WHERE stop_requested_at IS NOT NULL AND stopped_at IS NULL`, отдельная короткая сессия, try/except | `daemon/scheduler/stops.py:196-217`, `daemon/scheduler/run.py:517` |
| 7 | `_sweep_dead_runs` ветвится по stop_requested_at: с запросом — очистка «прерван»/paused, stopped_at = момент закрытия, попытка НЕ списывается, вопросы закрыты; без запроса — прежнее поведение | `daemon/scheduler/ticks.py:226-259` |
| 8 | can_deliver_stop не менялся (AH-287): шаг читает `getattr(self.runner, "can_deliver_stop", False)` | `daemon/scheduler/stops.py:115` |
| 9 | Тесты test_tick_stops.py — 12: 11 из досье §7 + синхронизация парсинга конфига | `tests/daemon/test_tick_stops.py:227-615` |
| 10 | Регресс зелёный; stand.json актуализирован (голова 0027, project_deleting) | ai-harness/.harness/stand.json (gitignored — копия в досье) |
| 11 | Ветка синхронизирована с main (merge e97b6f5, merge-base = main HEAD), регресс после синхронизации зелёный | git log |

## Проверки

- `pytest tests/daemon` — 183 passed (включая test_pause_freeze.py — AC-4.3.1.9 и handoff/stop_hook-тесты AH-287/288).
- `pytest tests/backend` — 383 passed; test_migrations.py поднятие/понижение/повторное поднятие с головой 0027 (дополнен проверками столбца project_deleting: дефолт false после подъёма, снят понижением до 0025), test_project_conveyor_state.py — голова 0027.
- ruff check + ruff format --check — чисто (формат применён к stops.py и тестам).
- test_tick_stops.py — 12 passed, герметично (свой движок, живые сопрограммы в daemon._active, dispose в finally).

## Границы и швы

- AC-4.3.1.6 (осмотр /proc на стенде) — условие приёмки релиза, не покрывается юнит-тестами; проверяется на живом стенде этапом тестирования (в worktree-тестах процесс агентов не порождается — FakeRunner/заглушки).
- Доставка команды агенту (4.3.2, AH-287) и handoff-документ (4.3.3) — не трогались; ветка «агент вернул отчёт при стоп-запросе» закрыта AH-288 (`_accept_stopped_run`), в объём не входила.
- AH-283 (4.2.2 заморозка отбора) — todo: без него паузный проект может быть перезапущен отбором кандидатов того же тика; AH-297/AH-300 ждут этот шаг (project_deleting готов).

## Отклонения от плана

Нет. Единственное уточнение против v2: тесты test_migrations.py / test_project_conveyor_state.py на main пинуют голову цепочки («0026») — поднята на «0027» с проверками столбца (изменение предсказуемое, относится к пункту №1/№10).
