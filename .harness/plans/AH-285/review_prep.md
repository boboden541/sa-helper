# AH-285 — подготовка к ревью · 4.5.2 Состояние конвейера в API (без диска)

Дата: 2026-12-12 · Ревьюер-подготовщик (`review-preparation`).
Вход: постановка задачи, developer-чеклист (8/8 закрыт), `dev_report_dev.md` (v1),
диф `726ce73..25ee40b` (11 файлов кода, +1299/−81). Само ревью на этом статусе
НЕ проводится — только план проверки; вердикты выносит ревьюер на «На ревью».

## Объём проверки (что в дифе)

| Область | Файлы | Суть |
|---|---|---|
| Контракт pipeline-status | `backend/src/usecase/settings/pipeline.py` (status: 23–121), `backend/src/domain/pipeline_state.py` (daemon_alive: 49–65, stop_grace_seconds: 68–81) | ответ только из базы, ровно 5 запросов; новые поля paused/daemonAlive/activeRuns/stoppingRuns/pausedProjects/stopGraceSeconds + массив projects |
| Контроллер | `backend/src/api/controllers/settings/pipeline.py` (17–25) | только докстринг; логика делегации сохранена |
| Список проектов | `backend/src/api/controllers/settings/projects.py` (38–50, 78–90) | OUTER JOIN User по paused_by; +6 полей isPaused/pausedAt/pausedBy/pauseReason/pathStatus/pathDetail |
| Правка проекта | `backend/src/usecase/settings/projects.py` (139–147) | сброс path_status=unknown + очистка времени/детали после prepare_path |
| Тесты | `tests/backend/test_pipeline_status.py` (новый, 728 строк, 20 тестов) | AC-4.5.2.1–10 + юнит-контракты пульса/грейса |
| Документация | `CHANGELOG.md` (+30) | запись по образцу соседних разделов |
| Переформатирование | `daemon/scheduler/run.py`, `daemon/scheduler/ticks.py`, `tests/daemon/test_project_paths_tick.py`, `tests/daemon/test_stop_hook.py` | заявлено как ruff format — сверить отсутствие логики |

## Чеклист ревьюера (создан, 13 пунктов)

Пункты 1–13 — см. чеклист reviewer в задаче; блоки: контракт §4.5.2.4 (1–5),
список проектов §4.5.2.5 (6), правка пути (7), границы и «ничего лишнего» (8–9),
GR stand.json/CHANGELOG (10), тесты и НФТ (11–12), гейт качества (13).
Каждый пункт — проверяемое утверждение с привязкой к дифу и AC.

## Наблюдения подготовщика (не вердикты — материал ревьюеру)

1. **stand.json — два манифеста.** Обновлён КОРНЕВОЙ `sa-helper/.harness/stand.json`
   (mtime 12.12 00:13; описание backend содержит контракт pipeline-status; именно его
   параметры совпадают с разделом «Параметры тестового стенда» в постановке задачи).
   Досье §9 называло путь `ai-harness/.harness/stand.json` — он НЕ обновлён (там своя
   sandbox-секция и описание схемы 0026). Ревьюеру: подтвердить, что GR-пункт
   «актуализировать stand.json» закрыт каноническим манифестом (пункт 10 чеклиста).
2. **Атомарность сброса пути.** Сброс в ветке смены пути стоит ПОСЛЕ
   `prepare_path` (DomainError → мутаций нет), дальше валидаций, могущих упасть,
   нет (name/description/baseBranch — простые присваивания), коммит в конце —
   частичного состояния не остаётся. Ревьюеру: подтвердить по коду (пункт 7).
3. **Поверхность `_fs_denied`** — 7 точек (os.path.isdir/exists, os.access, os.stat,
   Path.is_dir/exists/stat). Для доказательства «чтения ФС нет» в status() —
   достаточна ( прежний код ходил именно через os.path.isdir/os.access/os.stat и
   host_to_container, все удалены). Ревьюеру: оценить полноту (пункт 11).
4. **U-056e107b (неизвестность, low) — ЗАКРЫТА подготовщиком 12.12.2026.**
   AH-286 слита в origin/main (`58e6474` «…после merge task/AH-286»); арифметика
   демона теперь наблюдаема: `origin/main:ai-harness/daemon/config.py:102-111`
   `stop_grace_seconds` — `0 → 0`, `TypeError/ValueError → 180`, `value < 0 → 180`,
   `return value`. Backend (`domain/pipeline_state.py:68-81`) повторяет её ровно
   и дополнительно перехватывает `OverflowError` (`int(float('inf'))` — у демона
   это падение, у API — 180): строго защитнее, противоречия нет. В ветке
   task/AH-285 `daemon/config.py` ещё старой версии (без этой функции) —
   слияние конфликтов не создаст (файлы не пересекаются по правкам).
   Ревьюеру при проверке пункта 5 чеклиста сверять с origin/main, не с веткой.
5. **daemon-файлы** в дифе — только перенос строк/скобок (визуально сверено),
   логики нет. Ревьюеру подтвердить программно (пункт 9).

## Переход

Материалы для плана достаточны: постановка, dev-отчёт, диф и досье согласованы
(AC-карта §10 досье покрывается пунктами 1–13). Предлагается
`review_ready → in_review`.
