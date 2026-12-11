# AH-284 — отчёт разработчика: сценарии паузы — глобальная и по проекту (СТ FNR_17 §4.5.1)

Этап «В работе» (`developer-methodology`, 10.12.2026, ветка `task/AH-284`, коммит `78e1828`).
Рецепты исполнения — досье планировщика `plan.md` §6–§8; все решения §3 соблюдены.

## Реализованные изменения

- **Эндпоинты**:
  - `POST /api/v1/pipeline-pause` — изменённый контракт (СТ §4.5.1.4): ответ
    `{ok, paused, stopRequested}`; прогоны не закрываются;
  - `POST /api/v1/projects/{project_id}/pause` — новый (СТ §4.5.1.5):
    `{paused, reason?}` → `{ok, paused, stopRequested}`.
- **Таблицы**: схема НЕ менялась — миграций нет (0025 из AH-280 уже даёт
  paused/paused_at/paused_by/pause_reason); пишутся `app_setting` (ключ
  `daemon.paused`), `project` (4 поля паузы), `settings_journal` (entity `flow`/`project`).
- **Изменённые файлы**:
  - `ai-harness/backend/src/usecase/settings/pipeline.py` — `pause()` переписана
    (MODIFY): удалён блок закрытия прогонов (finished_at/outcome/reserve/Chronicle);
    добавлена валидация причины ≤ 500 (`DomainError(field="reason")`); счёт
    незавершённых не-чат прогонов при установке (0 при снятии); журнал по
    формулировке СТ «Конвейер приостановлен/возобновлён: <причина|причина не указана>»;
    возврат `stopRequested` вместо `interrupted` (строки 58–103);
  - `ai-harness/backend/src/usecase/settings/projects.py` — `set_paused()` (ADD,
    рядом с `set_archived`, строки 147–211): 4 поля паузы, снятие очищает все
    четыре до commit (CHECK `ck_project_pause_state`), журнал entity=`project`,
    счёт прогонов по задачам проекта;
  - `ai-harness/backend/src/api/controllers/settings/pipeline.py` — docstring
    маршрута под новый контракт (прерываний нет);
  - `ai-harness/backend/src/api/controllers/settings/projects.py` —
    `ProjectPauseIn` (`extra="forbid"`) + маршрут `projects_pause` (строки 132–152);
    `DomainError` НЕ перехватывается (решение досье §3.3 — иначе теряется `field`);
  - `ai-harness/frontend/src/api/client.ts:214-216` — тип ответа
    `{ok, paused, stopRequested}`; App.tsx значение не потребляет — UI не тронут;
  - `ai-harness/tests/backend/test_pause_scenarios.py` — НОВЫЙ, 11 тестов;
  - `ai-harness/.harness/stand.json` (главный checkout, gitignored) — описание
    сервиса backend дополнено эндпоинтами паузы (чеклист №7, GR манифеста стенда).

## Прогон методологии

1. **Baseline**: `pytest tests/backend` — 343 passed; `tests/daemon` — 138 passed
   (тестовая БД `postgres:5432/ai_harness_test`, `TEST_DATABASE_URL` — в контейнере
   агента localhost:5433 недоступен).
2. **TDD RED**: `test_pause_scenarios.py` — 11/11 упали на исходном коде
   (404 маршрута проекта, `interrupted` в ответе, причина без ограничения).
3. **TDD GREEN**: реализация по рецептам досье §6–§7 — 11/11 зелёные (1 итерация,
   circuit breaker не понадобился).
4. **Гейты**: `ruff check ai-harness` — чисто (2 замечания по свежему коду —
   I001-импорты и F841-неиспользуемая — исправлены); полный прогон
   `pytest tests/backend tests/daemon` — **492 passed** (AC-4.5.1.8: прежние
   тесты зелёные; старый контракт API паузы ни один тест не пинил — проверено
   grep'ом, daemon-тесты ставят `daemon.paused` напрямую SQL'ем).
   Coverage-инструмента в репо нет — skipped. Фронтендовый tsc/vitest —
   недоступен (node_modules пуст, сети нет): изменение — тип-литерал в client.ts,
   значение ответа UI не потребляет (observed).
5. **Манифест стенда**: `.harness/stand.json` актуализирован в главном checkout
   (файл gitignored — в worktree его нет, как и планировал досье §9).

## Трассировка AC → тесты (`tests/backend/test_pause_scenarios.py`)

| AC | Тест | Что закреплено |
|---|---|---|
| 4.5.1.1 | `test_global_pause_sets_flag_without_closing_runs` | флаг `daemon.paused`="true"; прогоны `finished_at IS NULL`, резерв не снят; журнал «Конвейер приостановлен: <причина>» автором «Алексей»; stopRequested=2 из 3 (прогон Eve не считается) |
| 4.5.1.1 | `test_global_pause_without_reason_says_not_specified` | «…: причина не указана» (СТ §4.5.1.2.6) |
| 4.5.1.2 | `test_global_resume_clears_flag_zero_requested` | флаг "false", stopRequested=0 при живом незавершённом прогоне, журнал «Конвейер возобновлён…» |
| 4.5.1.3 | `test_project_pause_records_all_fields` | paused/paused_at/paused_by/pause_reason записаны; соседний проект не тронут; журнал entity=project; stopRequested по прогонам проекта |
| 4.5.1.4 | `test_project_resume_clears_fields` | 4 поля очищены, CHECK не нарушен, журнал «Проект … возобновлён» |
| 4.5.1.5 | `test_project_pause_unknown_id_400`, `test_project_pause_bad_uuid_400` | 400 «Проект не найден»; 400 на мусорный UUID |
| 4.5.1.6 | `test_project_pause_reason_501_rejected_500_ok` | 501 → 400 + `field=="reason"`; 500 → 200, причина сохранена целиком |
| 4.5.1.7 | `test_project_pause_on_archived_project` | архивный проект: пауза и снятие 200, поля пишутся/очищаются |
| 4.5.1.8 | `test_global_pause_response_contract` + полный прогон | `interrupted` нет, `stopRequested` есть; 492 passed |

Дополнительно `test_global_pause_reason_501_rejected` — тот же предел 500 у
глобальной паузы (СТ §4.5.1.4, алгоритм) и отказ до записи флага.

## Решения по досье §3 — соблюдены

422 (pydantic: лишнее поле/тип) сохранена как во всём API; 400 — только
семантические отказы с `DomainError`; «возобновлён» с «ё»; журнал глобальной
паузы всегда с суффиксом причины; проектная при снятии — без суффикса;
stopRequested считается только при установке.

## Границы и риски (для человека)

- **Согласованное окно СТ §4.5.1.1.2**: после слияния кнопка/пауза проекта
  перестанут закрывать прогоны, а демон ещё не ставит `stop_requested_at`
  (AH-286/287, 4.3.1–4.3.3 — todo в DAG AH-278): прогоны продолжат работать до
  первого тика демона с логикой остановки. Это поведение по СТ, но окно стоит
  помнить при приёмке.
- Eve по-прежнему ставит глобальный флаг напрямую и без журнала
  (`usecase/assistant/eve.py:615-627`) — выравнивание последствий в задаче 4.6.1.
- UI рубильников (5.1.1/5.2.1) и проектный рубильник в UI — вне задачи.
