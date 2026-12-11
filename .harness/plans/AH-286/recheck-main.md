# Акт сверки AH-286 (прицельный перепрогон, 11.12.2026)

Причина: переход todo→in_progress был отклонён 10.12.2026 21:58 UTC — «жёсткая связь
blocked by AH-287 не закрыта». Сверка живого состояния трекера и main.

## Живое состояние трекера (read-only запрос к БД, 11.12.2026)

- AH-286 «[FNR_17] 4.3.1 Запрос остановки прогонов в тике демона» — status **todo**.
- AH-287 «[FNR_17] 4.3.2 Доставка команды остановки агенту» — status **done** (закрыт
  после отклонения перехода) → **причина отказа устранена**: гейт блокирует только
  рёбра blocked_by на задачи не в done/canceled (worktree `ai-harness/backend/src/usecase/task/gates.py:34-45`).
- Исходящие рёбра AH-286: blocked_by AH-279 (done), AH-280 (done), AH-287 (done) —
  открытых блокеров нет.
- Входящие рёбра (кто ждёт AH-286): AH-297 «Закрытие Р1» (todo, blocked_by), AH-300
  «4.7.3 Удаление» (todo, blocked_by), AH-288 (do_after, done).
- Статусы смежных FNR_17: AH-283 4.2.2 — **todo** (шов «заморозка отбора» ещё открыт);
  AH-284 4.5.1, AH-287 4.3.2, AH-288 4.3.3, AH-296 5.3.1 — **done**.
- Чеклист developer AH-286: 10 пунктов, все todo (работа не начиналась).
- Хроника подтверждает: «Переход отклонён: жёсткая связь blocked by AH-287 …»,
  до этого — артефакт dev_report v1, чеклист 10 пунктов, связи (1 шт.).

## Ветка task/AH-286 позади main

- HEAD ветки: `526ee37` (досье v1); ahead 1 / **behind 87** относительно `main`
  (`git rev-list --count`).
- В main влились после форка ветки: AH-284 (4.5.1), AH-296 (5.3.1), AH-287 (4.3.2),
  AH-288 (4.3.3) и их регресс-тесты (test_handoff_*.py, test_stop_hook.py).

## Что изменилось в main (снапшоты — `ref-main/`, номера строк сохранены)

1. **Миграция 0026 занята** — `0026_project_cascade_delete.py:30-31`
   (`revision: str = "0026"`, `down_revision: str | None = "0025"`). Новая миграция
   AH-286 = **0027**. В модели TaskRun поля `project_deleting` нет — только
   `stop_requested_at` / `stopped_at` (`ref-main/.../models/task.py:268-269`).
2. **`can_deliver_stop` уже существует** (AH-287): `agent_runner.py:216-217`
   — `can_deliver_stop = True` (ClaudeCodeRunner, комментарий «Имя флага закреплено
   планом AH-286 — их тик читает getattr(runner, "can_deliver_stop", False);
   не переименовывать»); `fake_runner.py:22-23` — `can_deliver_stop = False`
   (FakeRunner, комментарий «4.3.1 остановит такой прогон принудительно.
   Имя флага — контракт AH-286»).
3. **Путь «агент вернул отчёт при стоп-запросе» уже реализован** (AH-288,
   `daemon/scheduler/handoff.py`): `_accept_stopped_run` (handoff.py:240-249) —
   fresh-чтение `stop_requested_at`; закрытие «прерван» + код `handoff`|`paused`,
   `stopped_at` ставится, «статус задачи и retry_count НЕ меняются»
   (handoff.py:365-386, UPDATE … `WHERE id = :r AND stop_requested_at IS NOT NULL`).
4. **Тик и свип не менялись**: `scheduler.py:62` tick, ветка глобальной паузы
   `daemon.paused` (scheduler.py:89-95), `_launch_ready` (scheduler.py:127);
   `_sweep_dead_runs` по-прежнему сжигает попытку всем мёртвым прогонам без
   ветвления по стоп-запросу (ticks.py:207-241).

## Вывод

Ребро снялось само (AH-287 done); связи не правлю. План v1 в силе по сути, но
№1 (номер миграции), №6 (охват AH-288), №8 (перевёрнутый смысл флага), №9 (источники
веток для тестов) уточнены, добавлен №11 (синхронизация ветки с main до кода).
Подробности — `plan_addendum_v2.md`.
