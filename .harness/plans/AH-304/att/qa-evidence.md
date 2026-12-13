# Доказательства тестировщика AH-304 — прогон 13.12.2026 (песок harness-ah304)

Все прогоны e2e — только против песка `PLAYWRIGHT_BASE_URL=http://host.docker.internal:23088`
(живой стенд :8000/:8088 — только read-only real-smoke, п.11). cwd: ai-harness/frontend,
коммит e5824d2, ветка task/AH-304 (worktree).

## 1. Стенд и пересид (п.1 чеклиста)

- Контейнеры: harness-ah304-backend Up (healthy) 127.0.0.1:23000->8000;
  harness-ah304-frontend Up (healthy) 127.0.0.1:23088->80;
  harness-ah304-postgres Up (healthy) 127.0.0.1:23033->5432;
  harness-ah304-litellm Restarting (известное замечание стенду, для e2e не нужен).
- `GET :23000/api/v1/healthz` → 200; `GET :23088/` → 200.
- Пересид: TRUNCATE всех таблиц кроме alembic_version + `python -m db.seeds.seed_dev`
  → «Seed OK»; `GET /api/v1/tasks` → `{"total":0,"items":[]}`;
  `GET /api/v1/projects` → `[('AH', 'AI Harness')]` — единственный проект.

## 2. Прогоны (пп.2–4)

- П.2, точечный на свежем сиде: story-dnd + collapsed-canceled → **8 passed (3.0s)**,
  exit 0 — att/qa-item2-targeted.log:13. Сигнатур исходных падений нет: «applied» — 0
  вхождений, «Expected: > 0, Received: 0» — 0, «Укажите комментарий» — 0 (grep -ci по логу).
- П.3, полный на свежем сиде (пересид перед прогоном): **46 passed (13.3s)**, exit 0 —
  att/qa-item3-fresh.log:51. 8 файлов / 46 тестов.
- П.4, два полных прогона подряд БЕЗ пересида: **46 passed (12.4s)** —
  att/qa-item4-dirty1.log:51; **46 passed (13.5s)** — att/qa-item4-dirty2.log:51.
  Сигнатур флака нет: «hittable|center of source|TimeoutError» — 0 вхождений в обоих логах.

## 3. Негатив transitions, ФТ-FNR15-07 (п.5)

Своя песочница EEQAQBXWYH (мнемоника из букв), задача EEQAQBXWYH-1 (POST /api/v1/tasks,
Content-Type: application/json):

- POST `/api/v1/tasks/EEQAQBXWYH-1/transitions` `{"to":"todo"}` (БЕЗ comment) →
  **HTTP 400** `{"message":"Укажите комментарий: что сделано и почему переводите"}`.
- Тот же переход С comment → **HTTP 200** `{"applied":true,"reason":null}`.
- Уборка: перевод в canceled с comment → applied:true; проект архивирован
  (POST /archive?archived=true → 200).

Контракт в коде: ai-harness/backend/src/api/controllers/transitions.py:62 —
`raise ApiError(400, "Укажите комментарий: что сделано и почему переводите")`.

## 4. Изоляция и уборка (п.6)

Состояние после трёх полных прогонов (fresh + dirty1 + dirty2):

- Проекты в БД песка (SELECT mnemonic, is_archived, created_at FROM project): AH (f) +
  9 песочниц EE* — ВСЕ is_archived=t (по 3 за прогон: full-sweep, T5, T6);
  created_at 10:32:44–10:33:18 — три группы по три, соответствуют трём прогонам.
- АКТИВНЫХ (is_archived=false) песочниц «E2E …» нет; пустые T5-песочницы удалены
  насовсем (DELETE) — в БД их нет (collapsed-canceled.spec.ts afterAll, sandbox.ts deleteProject).
- Сценарные карточки изменённых спеков в общем проекте AH погашены: AH-3/12/21
  «E2E story dnd …» — statusKey=canceled (story-dnd.spec.ts:94 cancelTask).
- Нюанс (документированное свойство, не дефект данного фикса): глобальный
  `GET /api/v1/tasks` показывает задачи АРХИВНЫХ песочниц full-sweep
  (9 pending «E2E смоук-история/приоритет-меню/чек-лист сценария» внутри архивных
  EEABWEMBAK/EEPRWDXZCT/EEQUBNVPUZ) — GET /tasks архив не фильтрует
  (sandbox.ts:7-11, этот эффект заявлен в п.4 чеклиста как риск «карточки архивных
  песочниц остаются в глобальном скоупе»). На доске проекта AH они не рендерятся,
  устойчивость к ним доказана двумя «грязными» прогонами 46/0.
- В проекте AH остаются незавершённые e2e-задачи НЕИЗМЕНЁННЫХ соседних спеков
  (dnd.spec «E2E DnD», scenarios.spec «E2E песочница сценариев», board-edit-type-filter
  «E2E созданная задача» — 24 шт. за 3 прогона): доведёт до терминального статуса только
  их собственный cleanup, которого в них исторически нет — вне диффа AH-304 (п.7),
  поведение базлайна AH-293.

## 5. Границы диффа (п.7)

`git show --stat e5824d2` (verbatim, хвост):

```
 .harness/plans/AH-304/dossier.md                   | 147 ++++++++++++-
 ai-harness/frontend/e2e/board-columns.spec.ts      |  37 +++-
 ai-harness/frontend/e2e/collapsed-canceled.spec.ts |  51 +++--
 ai-harness/frontend/e2e/column-dnd.spec.ts         | 149 +++++++++----
 ai-harness/frontend/e2e/full-sweep.spec.ts         |  59 ++++-
 ai-harness/frontend/e2e/sandbox.ts                 | 244 +++++++++++++++++++++
 ai-harness/frontend/e2e/story-dnd.spec.ts          |  60 ++++-
 7 files changed, 653 insertions(+), 94 deletions(-)
```

`git show --name-only e5824d2 | grep -E "frontend/src|backend/src|db/seeds"` — пусто:
продукт-код не затронут.

## 6. Соседние спеки и краевые (пп.8–10) — по логам всех трёх прогонов

- П.8: dnd.spec.ts — 2/2 (карточка «На рассмотрении»→«Бэклог»; запрещённая колонка),
  board-edit-type-filter.spec.ts — 4/4 (ac_t2_1..4), scenarios.spec.ts — 5/5 —
  зелёные в qa-item3-fresh.log, qa-item4-dirty1.log, qa-item4-dirty2.log.
- П.9: full-sweep 02 «клик по карточке — site-page поверх доски» и 03 «клик по коду —
  полный экран» (клик по СВОЕЙ карточке песочницы), AC-T5-5 «hash #<code>» — зелёные
  во всех трёх прогонах.
- П.10: story-dnd «В работе» → «Готово к тестированию» (prompt-диалог) и
  column-dnd AC-4/AC-5 (делиметр над целью) — зелёные во всех трёх прогонах,
  включая «грязные» доски.

## 7. real-smoke живого стенда (п.11, read-only)

- `GET :8000/api/v1/healthz` → 200; `GET :8088/` → 200.
- Headless Chromium: открытие :8088 → `.board-scroll` появился; доска рендерится:
  `{"boardScroll":true,"columns":14,"cards":73,"lanes":3}`. Кликов и мутаций нет —
  весь сеанс мутационных прогонов против :8000/:8088 не выполнял (только песок :23088).
