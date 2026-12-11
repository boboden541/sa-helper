# AH-299 «[FNR_17] 4.7.2 Предпросмотр удаления проекта» — досье этапа «К работе»

Дата: 2026-12-11 · Этап: декомпозиция (`decomposer-methodology`) · История: AH-278 (FNR_17)

## 1. Канон (источник истины)

Постановка — дословный канон СТ §4.7.2 (в карточке задачи). Полный СТ лежит ВНЕ git
(каталог `sa_documentation/` в .gitignore, в worktree отсутствует):
`sa_documentation/FNR/FNR_17/system_requirements.md`, раздел §4.7.2 (строки 2323–2594);
состав каскада — §8.2 (3555–3575). Ниже контракт перенесён из СТ дословно по
существенному — чтобы исполнитель не зависел от файла вне репозитория.

### 1.1 Контракт API — СТ §4.7.2.4 (дословно по существенному)

`GET /api/v1/projects/{project_id}/delete-preview` — масштаб удаления проекта и его
связи с задачами других проектов; данные только для чтения; вход — `project_id`
(обязателен, корректный UUID) в пути.

**Ответ 200** (ключи camelCase, ровно эти четыре):

| Ключ | Тип | Смысл |
|---|---|---|
| `project` | ProjectRef | удаляемый проект: `id`, `mnemonic`, `name`, `path` |
| `counts` | DeleteCounts | масштаб: 7 чисел (см. ниже) |
| `crossProject` | CrossProject | 4 группы межпроектных связей (см. ниже) |
| `hasCrossProject` | boolean | есть связи хотя бы в одной группе (вычисляет сервис по группам) |

**`counts` — ровно 7 чисел:**

| Ключ | Origin |
|---|---|
| `tasks` | `task` — все задачи проекта, включая завершённые и отменённые |
| `openTasks` | `task` — в не терминальных статусах **по актуальной версии flow типа задачи** |
| `runs` | `task_run` — по задачам проекта |
| `chronicle` | `chronicle` — по задачам проекта |
| `psiDocuments` | `psi_document` — по историям проекта |
| `relations` | `task_relation` — где хотя бы одна задача в проекте (с обеих сторон) |
| `activeRuns` | `task_run` — с пустым `finished_at` |

Примечание Планировщика: карточка задачи перечисляет «чеклисты, артефакты» в составе
удаляемого — это описание масштаба УДАЛЕНИЯ (СТ §8.2), а не состав ЧИСЕЛ: состав чисел
закреплен только этими семью ключами контракта §4.7.2.4 — дополнительных ключей не
вводить, недостающих не выбрасывать.

**`crossProject` — ровно 4 группы (все всегда в ответе, даже пустые):**

| Ключ | Группа | Поля элемента |
|---|---|---|
| `relations` | a. связи задач, где РОВНО ОДНА из двух задач в удаляемом проекте | `id` (task_relation.id), `kind` (blocked_by\|do_after), `direction` (outgoing — ребро исходит от задачи проекта; incoming — указывает на неё), `task` (код задачи проекта), `otherTask`, `otherTaskTitle`, `otherProject` (мнемоника) |
| `storyChildrenOutside` | b. задачи других проектов, входящие в истории удаляемого проекта (`task.story_id` → история в проекте, задача вне) | `task`, `taskTitle`, `otherProject`, `story` (код истории проекта) |
| `tasksInOutsideStories` | c. задачи удаляемого проекта, входящие в истории других проектов | `task`, `story`, `storyProject` |
| `psiLinks` | d. пункты ПСИ историй ДРУГИХ проектов, ссылающиеся на задачи удаляемого проекта | `story` (код истории-владелицы чеклиста), `storyProject`, `itemPosition` (checklist_item.position), `linkKind` (`bug_task` — по `bug_task_id`; `coverage` — по `linked_task_id`), `task` |

**Коды ответов:** 200 — собран; 400 — идентификатор не UUID **или** проект не найден
(текст «Проект не найден»); 401 — требуется вход (стандартный `get_actor`, отдельной
работы не требует — покрытие существующим `test_protected_when_auth_required`).

**SQL-образцы сбора групп — СТ §4.7.2.5** (перенесены дословно; адаптировать под ORM/SA
можно, семантика условий — нет):

```sql
-- Задачи других проектов, входящие в истории удаляемого проекта
SELECT t.code, t.title, p.mnemonic AS other_project, s.code AS story
FROM task t
JOIN project p ON p.id = t.project_id
JOIN task s ON s.id = t.story_id
WHERE s.project_id = :project_id AND t.project_id <> :project_id;

-- Задачи удаляемого проекта, входящие в истории других проектов
SELECT t.code, s.code AS story, p.mnemonic AS story_project
FROM task t
JOIN task s ON s.id = t.story_id
JOIN project p ON p.id = s.project_id
WHERE t.project_id = :project_id AND s.project_id <> :project_id;

-- Пункты ПСИ историй других проектов, ссылающиеся на задачи удаляемого проекта
SELECT s.code AS story, ci.position, t.code AS task,
       CASE WHEN ci.bug_task_id = t.id THEN 'bug_task' ELSE 'coverage' END AS link_kind
FROM checklist_item ci
JOIN checklist c ON c.id = ci.checklist_id AND c.kind = 'psi'
JOIN task s ON s.id = c.task_id
JOIN task t ON t.id IN (ci.bug_task_id, ci.linked_task_id)
WHERE t.project_id = :project_id AND s.project_id <> :project_id;
```

Нюанс третьего запроса: `JOIN task t ON t.id IN (bug_task_id, linked_task_id)`
разворачивает пункт в ДВЕ строки, если оба поля указывают на задачи проекта —
сервис возвращает по одной записи на (пункт × задачу проекта), `linkKind`
определяется тем, каким полем задача указана.

### 1.2 AC — СТ §4.7.2.8 (проверяемо тестом, ожидаемые имена в `tests/backend/test_delete_preview.py`)

| AC | Суть | Тест |
|---|---|---|
| AC-4.7.2.1 | каждое из 7 чисел = прямому подсчёту по базе (проект с задачами всех видов) | `test_ac_4_7_2_1_counts_match_direct_sql` |
| AC-4.7.2.2 | каждая из 4 групп заполняется своим случаем (тест на группу); связей нет — группы пусты, `hasCrossProject=false` | `test_cross_relations_*`, `test_story_children_outside`, `test_tasks_in_outside_stories`, `test_psi_links_*`, `test_no_cross_project_empty_groups_flag_false` |
| AC-4.7.2.3 | данные не меняются, обращений к ФС нет | `test_preview_no_fs_and_no_writes` |
| AC-4.7.2.4 | не найден → 400; не UUID → 400 | `test_ac_4_7_2_4_not_found_400`, `test_ac_4_7_2_4_not_uuid_400` |
| AC-4.7.2.5 | НФТ §4.7.2.6: ≤500 мс на ~10 000 связных строк; снапшот таблиц до/после одинаков | `test_preview_under_500ms_on_filled_db` (+ снапшот в `test_preview_no_fs_and_no_writes`) |

## 2. Golden Reference (писать «по образцу», не по вкусу)

| GR | Файл:строка | Что брать |
|---|---|---|
| GR-1 usecase | `ai-harness/backend/src/usecase/settings/projects.py:147-163` | `delete_project` — функция рядом с которой пишется `delete_preview`; образец «не найден → DomainError(«Проект не найден»)», подсчёт задач одним SELECT |
| GR-2 маршрут | `ai-harness/backend/src/api/controllers/settings/projects.py:132-141` | `projects_delete` — маршрут рядом с которым добавляется `GET /projects/{project_id}/delete-preview`; образец `uuid_or_400` + `DomainError → ApiError(400, err.message)` |
| GR-3 подсчёт открытых | `ai-harness/backend/src/api/controllers/settings/projects.py:39-62` | `openTasks`: outerjoin `flow_status` по `current_flow_version_sq(Task.task_type_id)`, условие `is_terminal IS NULL OR FALSE` (решение владельца 28.10.2026 — терминальность всегда по актуальной версии flow) |
| GR-4 тест только-чтения | `ai-harness/tests/backend/test_pipeline_state.py:110-152` | подмена os.path/Path-проверок, роняющая любое обращение к ФС + счётчик запросов на `_test_db.sync_engine` (AsyncEngine событий не принимает); заглушки снимаются ДО ассертов (pytest сам ходит в ФС при падении) |
| GR-5 тест каркаса API | `ai-harness/tests/backend/test_terminal_filter.py:9-45` | создание задач через `POST /api/v1/tasks` (`projectId: "AH"`), прямой UPDATE статусa минуя движок |
| GR-6 единая точка запросов | `ai-harness/backend/src/repository/project_queries.py` | стиль модуля-запроса: докстринг-мотивация «почему одна точка», чистая функция над сессией — сюда класть тяжёлые подсчёты, если контроллер пухнет |

## 3. Доменный срез (файлы, роли, что смотреть)

| Файл | Роль | Что смотреть |
|---|---|---|
| `ai-harness/backend/src/api/controllers/settings/projects.py:132-141` | As-Is: маршрут удаления | рядом добавить GET-маршрут; `ApiError(400)` для DomainError (:95-96, :112-113) |
| `ai-harness/backend/src/usecase/settings/projects.py:147-163` | As-Is: сценарий удаления | рядом функция `delete_preview`; подсчёт задач образцом :153-158 |
| `ai-harness/backend/src/repository/models/task.py:42` | `Task.story_id` — принадлежность истории | основа групп b/c; `:33-45` — project_id, code, title, status_key, task_type_id |
| `ai-harness/backend/src/repository/models/task.py:121-123` | `ChecklistItem.bug_task_id` / `linked_task_id` | основа группы d (linkKind bug_task/coverage); `kind` чеклиста — `:94` (psi) |
| `ai-harness/backend/src/repository/models/task.py:127-138` | `TaskRelation` (from_task, to_task, kind) | основа группы a; направление считает сервис |
| `ai-harness/backend/src/repository/models/task.py:212-255` | `TaskRun` (`finished_at`, `stop_requested_at`/`stopped_at` из 0025) | runs/activeRuns: активный = `finished_at IS NULL` |
| `ai-harness/backend/src/repository/models/journal.py:34-50` | `Chronicle` (task_id) | подсчёт хроники по задачам проекта |
| `ai-harness/backend/src/repository/models/journal.py:53-64` | `PsiDocument` (story_id) | psiDocuments по историям проекта |
| `ai-harness/backend/src/repository/flow_queries.py:18-34` | `current_flow_version_sq` | готовый скалярный подзапрос для openTasks — НЕ дублировать условие |
| `ai-harness/backend/src/api/_params.py:21-24` | `uuid_or_400` | мусор в пути → `ApiError(400, "идентификатор: неверный идентификатор")` (не 500) |
| `ai-harness/backend/src/api/controllers/settings/__init__.py:22,27` | префикс `/api/v1` + `include_router(projects.router)` | новый маршрут попадает в /api/v1 сам, регистрацию добавлять не нужно |
| `ai-harness/tests/conftest.py:42-91` | тестовая БД: миграции + сид, TRUNCATE-изоляция | клиент/сессия фикстуры; project НЕ в TRUNCATE — уборку служебных проектов делать руками (образец test_pipeline_state.py:174-184) |

## 4. Потребители и границы

- Потребитель один — диалог удаления (СТ §5.4.1, задача UI — ВНЕ этой задачи); по
  `hasCrossProject` диалог требует отдельной отметки.
- Сам сценарий удаления — СТ §4.7.3 (отдельная задача, ВНЕ): предпросмотр ничего не
  меняет и ничего не удаляет; экспорт/остановка агентов/отвязка чужих задач — не здесь.
- Межпроектные связи на стенде не встречаются, но входят в ответ ВСЕГДА (СТ §4.7.2.1
  п.3): пустые группы — это тоже контракт, а не оптимизация.
- Модель/схема НЕ меняются: задача только читает (миграций не добавлять). Каскадная
  миграция СТ §4.7.1 (фактически 0026, ветка task/AH-298, в main ещё НЕ смержена) на
  предпросмотр не влияет — он не удаляет ничего.
- `hasCrossProject` вычисляется по группам; «связи обе задачи в проекте» в группы НЕ
  попадает (они внутри проекта) — но входят в `counts.relations`.

## 5. Конвенции

- Тесты: pytest-asyncio, реальный постгрес; из этой среды доступен ТОЛЬКО через
  `host.docker.internal:5433` (localhost отказ — проверено Планировщиком 11.12.2026):
  `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`,
  прогон из каталога `ai-harness` (alembic script_location относительный) — канон
  `ai-harness/.harness/stand.json → unit.backend`.
- Линт: `ruff check ai-harness` (строгий набор, E501 не игнорируется).
- Имена: usecase-функция `delete_preview`, тест-файл `test_delete_preview.py`,
  имена тестов — по AC (§1.2).
- Коммиты: осмысленные, без merge/переключения веток (worktree задачи).
- Ветка `task/AH-299` стоит на HEAD main (4d74e00) — обновление не требуется;
  миграция 0025 (AH-280) в ветке есть.

## 6. Тестовый стенд

Манифест: `ai-harness/.harness/stand.json` — существует в ОСНОВНОМ чекауте
(git-ignored: `ai-harness/.gitignore:9`), в worktree отсутствует. Backend :8000
(`/api/v1/healthz`), frontend :8088, postgres :5433 (live + `ai_harness_test`).
Задача ДОБАВЛЯЕТ эндпоинт → пункт «Актуализировать .harness/stand.json при изменении
портов/эндпоинтов/схем» ОБЯЗАТЕЛЕН в чеклисте (блокирующий): дополнить описание
backend-сервиса новым методом (назначение, 200/400/401). В манифесте уже упоминается
голова миграций 0026 (AH-298) — не трогать: эта задача миграций не добавляет.

## 7. Предусловия и риски

- **blocked_by AH-280 — снято**: миграция 0025 (состояние проекта + стоп-отметки
  task_run) в ветке и main: `ai-harness/db/migrations/versions/0025_project_conveyor_state.py`,
  колонки `ai-harness/backend/src/repository/models/task.py:252-255`. СТ §4.7.2.9
  «после задачи 4.1.1» выполнено.
- **Риск 1 — подсчёт «историй»**: `psiDocuments` считаются по ИСТОРИЯМ проекта
  (`psi_document.story_id` → задача-история проекта), не по всем задачам. В тесте
  AC-4.7.2.1 заведите историю с документом ПСИ и задачу без — числа различатся.
- **Риск 2 — direction**: у `task_relation` хранится from/to; `direction` — вычисляемое
  поле ответа, в базу не пишется. outgoing = from_task в проекте; incoming = to_task
  в проекте (ровно одна сторона).
- **Риск 3 — дубли в psiLinks**: пункт ПСИ с обеими ссылками (bug_task_id И
  linked_task_id) на две задачи проекта даёт ДВЕ записи с разными linkKind —
  сверяйте в тесте по (story, itemPosition, linkKind, task).
- **Риск 4 — NFR-тест времени**: 10 000 связных строк наполнять батч-INSERT (execute
  со списком параметров) и замерять только ответ предпросмотра; порог 500 мс — по СТ
  с запасом на медленной среде не занижать ассерт (СТ: «не более 500 мс»).

## 8. Декомпозиция

Подзадачи НЕ создаются: одна система (backend API), один проверяемый результат
(1 маршрут + 1 usecase-функция + 1 тест-файл), все 5 AC проверяются тестами одного
модуля. Работа переносится developer-чеклистом из 9 пунктов (plan.md рядом).
