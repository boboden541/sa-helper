# AH-299 — отчёт прогона Разработчика v2 (реализация 4.7.2, продолжение после обрыва)

Дата: 2026-12-11 ~09:00 · Агент: Разработчик (developer-methodology) · Статус: чеклист 9/9 закрыт

## Контекст прогона

Прогон v1 (предыдущая сессия) выполнил реализацию и тесты, закоммитил `befb94e`
(3 файла: контроллер +13, usecase +240, тесты +647) и оборвался на финальной
актуализации `stand.json`. Прогон v2 ничего не переписывал: сверился с открытыми
пунктами чеклиста (все 9 ещё `todo` в карточке), доверифицировал каждый пункт по
коду и завершил хвост — stand.json + полные проверки + этот отчёт.

## Реализованные изменения (коммит befb94e, ветка task/AH-299)

- **Маршрут** `ai-harness/backend/src/api/controllers/settings/projects.py:144-154` —
  `GET /projects/{project_id}/delete-preview` рядом с `projects_delete` (:132-141):
  `uuid_or_400` на пути, `DomainError` → `ApiError(400, err.message)` (не UUID → 400,
  не найден → 400 «Проект не найден»); 401 покрывает существующий `test_protected_when_auth_required`.
- **Usecase** `ai-harness/backend/src/usecase/settings/projects.py:179-199` —
  `delete_preview(session, project_id)`: `project{id, mnemonic, name, path}` +
  `counts` (7 чисел) + `crossProject` (4 группы) + `hasCrossProject`. Проекта нет —
  `DomainError("Проект не найден")` (:186).
- **counts** (`:202-261`): tasks; openTasks — не терминальные по АКТУАЛЬНОЙ версии
  flow (`current_flow_version_sq`, образец контроллера :39-62); runs; chronicle;
  psiDocuments — по ИСТОРИЯМ проекта (`psi_document.story_id`), не по всем задачам;
  relations — обе стороны считаются; activeRuns — `finished_at IS NULL` (:259).
- **crossProject** (`:264-401`): (a) relations — ровно одна сторона в проекте,
  `direction` вычисляет сервис: outgoing/incoming (:286), связи «обе в проекте»
  в группу не входят (учтены в counts.relations); (b) storyChildrenOutside —
  задачи чужих проектов в историях удаляемого (:304-319); (c) tasksInOutsideStories
  — задачи удаляемого в историях чужих (:321-332); (d) psiLinks — пункты
  `kind='psi'` историй ЧУЖИХ проектов с ссылками `bug_task_id`/`linked_task_id`
  на задачи проекта, linkKind bug_task|coverage, пункт с обеими ссылками даёт
  2 записи (JOIN `sa.or_`, :340-364). Все 4 группы всегда в ответе — контракт
  (СТ §4.7.2.1 п.3).
- **hasCrossProject** — вычисляет сервис: `any(bool(group) for group in cross.values())` (:198).
- **Тесты** `ai-harness/tests/backend/test_delete_preview.py` — 10 тестов:
  AC-4.7.2.1 `test_ac_4_7_2_1_counts_match_direct_sql` (:233, 7 чисел vs прямой
  подсчёт, проект с задачами всех видов); AC-4.7.2.2 — по тесту на группу
  (:356 outgoing/incoming, :394 storyChildrenOutside, :411 tasksInOutsideStories,
  :428 psiLinks bug/coverage/двойная ссылка) + пустой случай (:474, группы пусты,
  hasCrossProject=false); AC-4.7.2.3 `test_preview_no_fs_and_no_writes` (:508 —
  подмена os.path/os/Path роняет обращение к ФС, снапшот строк таблиц до/после,
  заглушки сняты в `finally` ДО ассертов — образец test_pipeline_state.py:110-152);
  AC-4.7.2.4 (:559 не UUID → 400, :565 не найден → 400); AC-4.7.2.5
  `test_preview_under_500ms_on_filled_db` (:574 — батч-INSERT ~12 000 связных
  строк, assert `elapsed <= 0.5` :647, порог не занижен).

## Проверки прогона v2

- `pytest tests/backend` из worktree — **363 passed** (353 baseline AH-281 + 10 новых).
- Файл отдельно: `test_delete_preview.py` — **10 passed**; НФТ-тест 3/3 подряд
  (assert ≤500 мс проходит стабильно).
- `ruff check ai-harness` — All checks passed.
- `harness_check` — passed (проверки не настроены, .harness/checks.json отсутствует).
- `verify_claims` — 9/10 verified, 1 mismatch исправлен (см. Находки №3).
- Тестовая БД: `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test_ah299` —
  изолированная БД (общая `ai_harness_test` занята параллельной сессией другого агента,
  конфтест создаёт/роняет изолированную сам).

## stand.json — актуализирован (блокирующий пункт №9)

`ai-harness/.harness/stand.json` в ОСНОВНОМ чекауте (манифест gitignored — в
worktree его нет, коммит не требуется). В описание сервиса `backend` добавлен
предпросмотр удаления, фрагмент:

> «предпросмотр удаления: GET /api/v1/projects/{project_id}/delete-preview —
> масштаб удаления и межпроектные связи проекта, ТОЛЬКО чтение — ни ФС, ни данных
> (СТ FNR_17 4.7.2); ответ 200 {project{id, mnemonic, name, path}, counts{tasks, …»

## Находки прогона v2

1. **Ловушка cwd**: `cd` в Bash не переживает вызов — неосторожный прогон из
   `cd /app/.../sa-helper/ai-harness` выполняет тесты в ОСНОВНОМ чекауте (там
   ветка без befb94e, 353 passed — результат для задачи пустой). Правильно:
   `cd <worktree>/ai-harness` (cd внутрь worktree — да, наружу — нет). Оба финальных
   прогона (363 passed, 10 passed) выполнены из worktree.
2. Общая тестовая БД `ai_harness_test` — разделяемый ресурс стенда: параллельные
   сессии других задач сталкиваются на drop/create (ObjectInUseError у прогона v1).
   Изолированная БД `ai_harness_test_ah299` снимает проблему; conftest сам создаёт
   и убирает её (проекты фикстурой `projects_cleanup` — вне TRUNCATE).
3. `verify_claims` не резолвит ссылки на gitignored-файлы вне worktree
   (`ai-harness/.harness/stand.json` — «файл не найден»): факт актуализации
   stand.json зафиксирован цитатой в этом отчёте (`.harness/plans/AH-299/dev_report.md`),
   который коммитится и резолвится.

## Границы соблюдены

UI диалога не тронут (5.4.1), сценарий удаления не тронут (4.7.3): предпросмотр
только читает — ни ФС, ни записи (тест AC-4.7.2.3), экспорт/остановку активных
прогонов делает сценарий 4.7.3. Межпроектные связи на стенде не встречаются,
но группы входят в ответ всегда.

## Чеклист

№1–№9 закрыты (№1–№6 реализация v1 + верификация v2 по коду, №7–№9 тесты и
проверки v2; stand.json — v2).
