# AH-299 — отчёт тестирования (этап «На тестировании»)

Дата: 2026-12-11 · Агент: Тестировщик (qa-methodology) · Вердикт: **VERIFIED**
Прогоны из worktree `task/AH-299` (ai-harness), изолированная тестовая БД `ai_harness_test_qa299`
(TEST_DATABASE_URL, conftest создаёт/убирает сам). Код — коммит befb94e (ветка без слияний после него).

## 1. Полные прогоны

| Прогон | Команда (каталог ai-harness worktree) | Результат |
|---|---|---|
| Файл предпросмотра (№1) | `TEST_DATABASE_URL=…ai_harness_test_qa299 python3 -m pytest tests/backend/test_delete_preview.py -v` | **10 passed, 0 failed/error** (4.47 c) |
| Полный регресс (№2) | `… pytest tests/backend -q` | **363 passed** = 353 baseline AH-281 + 10 новых; деградаций нет (22.99 c) |
| НФТ ×3 (№18) | `… pytest tests/backend/test_delete_preview.py::test_preview_under_500ms_on_filled_db -q` ×3 | **3/3 passed** (3.37 / 2.94 / 2.90 c); ассерт `elapsed ≤ 0.5` с реальным замером `perf_counter` (test_delete_preview.py:637-647), порог СТ §4.7.2.6 не занижен |

Пункт №1 выполнен строго из worktree задачи (ловушка dev_report №1: cwd в Bash не переживает вызов — каждый прогон одной командой с `cd`-каталогом ai-harness worktree). Общая `ai_harness_test` не использовалась (ловушка dev_report №2 — точка гонки параллельных агентов).

## 2. Контракт §4.7.2.4 — независимые API/SQL-пробы

Помимо автотестов разработчика прогнаны собственные пробы (ASGI-клиент worktree + сырой asyncpg-SQL;
временный файл удалён, worktree чист — только известный артефакт `.claude/**` из dev-прогона).

- **№3 Форма 200:** тело — ровно 4 ключа `project/counts/crossProject/hasCrossProject`; в `project`
  ровно `id, mnemonic, name, path`, `id` совпадает с запрошенным (проект создан реальным POST /api/v1/projects). ✓
- **№4 counts:** ровно 7 чисел `tasks, openTasks, runs, chronicle, psiDocuments, relations, activeRuns`;
  лишних («чеклисты», «артефакты») и недостающих нет; все — int. ✓
- **№5 crossProject:** ровно 4 группы `relations, storyChildrenOutside, tasksInOutsideStories, psiLinks`;
  на пустом проекте все четыре — пустые массивы (не null, не отсутствие ключа). ✓
- **№6 AC-4.7.2.1:** на раскладе «задачи всех видов» (7 задач: истории×2, открытая, done, canceled,
  ребёнок истории, задача в чужой истории; хроника×2; прогоны 2 — активный+завершённый; 2 ПСИ на истории SH, SH2 без ПСИ; связи внутренняя+межпроектная) каждый из 7 чисел ответа сверен с
  **сырым SQL через asyncpg** (мимо ORM-кода предпросмотра; openTasks — NOT EXISTS/EXISTS по
  is_current+is_published версии flow, is_terminal=false): 7/7 совпадений (7/5/2/2/2/2/1).
  Автотест `test_ac_4_7_2_1_counts_match_direct_sql` — passed. ✓
- **№7 группа a:** `direction=outgoing` для ребра DP1→OP2 (from — наш; проба) и `direction=incoming`
  для ребра OPX→DPY (проба); поля `id, kind, task, otherTask, otherTaskTitle, otherProject, direction`
  заполнены (набор сверен на точное равенство с контрактом). Связь «обе задачи в проекте» (DP4→DP1)
  в группу не попала, но входит в `counts.relations=2`. Автотест outgoing/incoming — passed. ✓
- **№8 группа b:** OP1 (чужая) в истории SH → элемент `storyChildrenOutside` с `task, taskTitle,
  otherProject, story`; story — код истории УДАЛЯЕМОГО проекта. Автотест — passed. ✓
- **№9 группа c:** DP5 (наша) в чужой истории OS1 → элемент `tasksInOutsideStories` с
  `task, story, storyProject`. Автотест — passed. ✓
- **№10 группа d:** пункт ПСИ (kind='psi') истории соседа с bug_task_id → запись `linkKind=bug_task`
  с `story, storyProject, itemPosition, linkKind, task`; чеклист kind='tester' с той же ссылкой —
  записей не даёт; ПСИ-история самого проекта — записей не даёт (проба). Автотест — passed. ✓
- **№11 краевой psiLinks (advisory A1):** пункт с обеими ссылками на ДВЕ разные задачи → **2 записи**
  (bug_task по DPA + coverage по DPB); пункт с `bug_task_id == linked_task_id` → **ровно 1 запись**
  `linkKind=bug_task` (семантика JOIN `t.id IN (bug_task_id, linked_task_id)` СТ §4.7.2.5) — проверено
  собственной пробой (автотеста на этот случай нет, A1). ✓
- **№12 пустой случай:** проект без связей → 4 группы — пустые массивы, `hasCrossProject=false`
  (проба + автотест `test_no_cross_project_empty_groups_flag_false`). ✓
- **№13 флаг:** непуста одна/несколько групп → `hasCrossProject=true`; тип boolean; в коде вычисляется
  `any(bool(group) for group in cross.values())` (usecase settings/projects.py:198). ✓

## 3. Только чтение (№14, AC-4.7.2.3)

- Автотест `test_preview_no_fs_and_no_writes` — passed: подмена os.path/os.access/os.stat/Path роняет
  любое обращение к ФС; снапшот количеств строк всех таблиц до/после.
- **Вручную (проба):** count(*) по ВСЕМ таблицам public-схемы (information_schema) до и после **двух**
  запросов предпросмотра — совпадают; файлы каталога проекта (размер+mtime_ns, рекурсивно) — не
  изменились, новых нет. Путь кода — только SELECT (usecase :184-401: нет add/commit/delete/update). ✓

## 4. Негативы и права (№15–№17, AC-4.7.2.4)

- **№15:** GET `/api/v1/projects/not-a-uuid/delete-preview` → **400** «идентификатор: неверный
  идентификатор», не 500 (проба + автотест :559). ✓
- **№16:** GET с корректным UUID несуществующего проекта → **400** «Проект не найден», не 404/500
  (проба + автотест :565). ✓
- **№17:** при `auth.required=true` (app_setting) запрос без сессии → **401** «Требуется вход в
  систему» — **прямая проба нового маршрута** (восстановление setting в finally), плюс зависимость
  `get_actor` на маршруте (controllers/settings/projects.py:146) и passed
  `test_protected_when_auth_required` в регрессе. Advisory A3 закрыт сильнее косвенного. ✓

## 5. Регресс соседней функциональности (№19–№20)

- **№19:** POST /api/v1/projects → DELETE /api/v1/projects/{id} → `{"ok": true}`; проект исчез из
  списка; затем delete-preview по его id → 400 «Проект не найден». Маршрут удаления не сломан. ✓
- **№20:** GET /api/v1/projects — форма прежняя: ровно `id, name, mnemonic, path, baseBranch,
  isArchived, description, openCount`; семантика открытых жива: todo → openCount=1, canceled и
  его хроника/прогон не считаются. Примечание: ключ списка называется `openCount` (в чеклисте
  формулировка «числа openTasks» — о семантике открытых задач GR-3; код списка новым кодом не
  менялся — дифф befb94e: только маршрут предпросмотра, usecase, тесты). ✓

## 6. Манифест стенда (№21)

`ai-harness/.harness/stand.json` ОСНОВНОГО чекаута (проверено чтением файла; `git check-ignore`
подтверждает gitignored, в диффе его нет) содержит фрагмент: «предпросмотр удаления:
GET /api/v1/projects/{project_id}/delete-preview — масштаб удаления и межпроектные связи проекта,
ТОЛЬКО чтение — ни ФС, ни данных (СТ FNR_17 4.7.2); ответ 200 {project{…}, counts{7 чисел},
crossProject{4 группы}, hasCrossProject}; 400 — не UUID либо «Проект не найден» (AH-299, СТ 4.7.2.4)» —
назначение и коды 200/400 на месте. ✓

## 7. Итог

Все 21 пункт tester-чеклиста закрыты; все 5 AC §4.7.2.8 подтверждены (автотесты + независимые
пробы), контракт §4.7.2.4 соблюдён точно (наборы ключей сверены на равенство), только-чтение и
отсутствие обращений к ФС доказаны и автотестом, и ручным снапшотом, НФТ ≤500 мс стабилен 3/3,
негативы/401 — на месте, регрессов нет, stand.json актуализирован. Границы соблюдены: UI диалога
(5.4.1) и сценарий удаления (4.7.3) не тестировались. Дефектов не найдено.
Вердикт: **VERIFIED** — предлагаю переход «На тестировании» → «Готово».
