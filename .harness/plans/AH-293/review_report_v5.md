# AH-293 — отчёт этапа «На ревью», раунд 5 (reviewer)

Дата: 13.12.2026 · Ревьюер (`reviewer-methodology`) · HEAD `a8fa85a`, ветка `task/AH-293`.
Дельта раунда — `ba67eab..HEAD` (до docs-коммитов подготовки): три merge-догона main
(`f120508`, `22e223c`, `446d55f`) + однострочный lint-фикс `4417d69` + docs досье.
База — qa_report v6 (`ba67eab`, QA VERIFIED) и APPROVED-ревью раунда 3/4 (`47f36cc`,
0 blocking / 0 advisory).

**Вердикт: APPROVED — 0 blocking / 0 advisory.** Новых продуктовых правок задачи нет;
вся кодовая дельта раунда — принесённая сторона main плюс одна удалённая строка
неиспользуемого импорта.

## №52 — дельта без новых продуктовых правок задачи

- Чистые носители AC байт-в-байт равны APPROVED-коммиту: `git diff --stat
  47f36cc..HEAD -- ai-harness/frontend/src/app/features/pipeline/
  ai-harness/frontend/e2e/pipeline-button.spec.ts` — пусто; то же для
  `*pipelineButton.test.tsx` — пусто. Пять носителей: `PipelineButton.tsx`,
  `usePipeline.ts`, `model.ts`, e2e-спека (13 тестов), юниты (27 it).
- Раунд 5 не менял `client.ts`/`App.tsx`/`styles.css` вовсе: `git diff --stat
  ba67eab..HEAD -- ai-harness/frontend/` — ровно 6 e2e-файлов (+514/−86), все
  принесены дельтой main. Объединение сторон этих трёх файлов выполнено в
  qa-раунде v6 и с тех пор не трогалось.
- Вся кодовая дельта раунда = сторона main + lint-фикс: diff дельты e2e ветки
  (`ba67eab..a8fa85a`) против main-стороны (`c6822bf..9435372`) расходится
  ровно на одну строку — импорт без `Locator` (`e2e/sandbox.ts:12`).

## №53 — три merge-догона корректны

| Merge | Родители | База | Пересечение дельт | Принесено (result vs ветка) |
|---|---|---|---|---|
| `f120508` | `ba67eab` + `9435372` | `c6822bf` | ровно `ai-harness/CHANGELOG.md` (полные пути) | сторона main AH-300/304/306: backend `command_parse/zones/policy`, `project_export`, daemon `ticks.py`, e2e-спеки + `sandbox.ts`, backend-тесты |
| `22e223c` | `f305c49` + `c8c1463` | `9435372` | пусто (все пути) | ровно один файл `tests/daemon/test_bridge_scope.py` (+6/−1) |
| `446d55f` | `82c81d2` + `0b17a71` | `c8c1463` | пусто (все пути) | ровно 2 backend-теста: `test_project_delete_scenario.py` (−310) + `test_project_delete_scenario_more.py` (+347) |

- CHANGELOG append-only: запись задачи «Кнопка конвейера… (12.12.2026)» сверху
  (`CHANGELOG.md:5`), записи main живы (`:46` «Демон снимает path-уведомление
  (13.12.2026)» и далее), даты в заголовках сохранены.
- Маркеров конфликта нет: `git grep -E '^<{7} ' HEAD -- ai-harness
  .harness/plans/AH-293` — 0 совпадений; grep по рабочему дереву — 0.
- Уточнение к формулировкам prep/dev-отчётов: `f120508` слил main на
  `9435372` («Merge task/AH-304»), а не на `ca5ae7c`, как в таблице
  review_prep_v5 / dev_report_v5. На пересечение это не влияет (всё равно
  только CHANGELOG), принесённая сторона — те же работы AH-300/304/306;
  e2e-дельта (`sandbox.ts`, спеки) пришла именно с `9435372`.

## №54 — lint-фикс минимален и честен

- `git show 4417d69 --stat`: 1 файл, +1/−1 — только импортная строка
  `e2e/sandbox.ts`; `type Locator` убран из импорта (`sandbox.ts:12` на HEAD).
- Остальной файл байт-в-байт равен main: `diff` версии `4417d69` с main-tip
  `0b17a71` — единственная строка 12.
- «Чужое не чинилось» сверх импорта: на самом main `Locator` остаётся в
  импорте и не используется → lint красен и на main tip; файл пришёл из
  дельты main (AH-304, коммит `e5824d2`).

## №55 — принесённая работа main не сломана

- Ветка backend/daemon/tests не трогала: `git diff --stat main..HEAD` не
  содержит ни одного `ai-harness/backend/*`, `daemon/*`, `tests/*` файла —
  только AC-носители frontend, `CHANGELOG.md`, docs досье и `qa/`.
- Тесты main в зелёном прогоне: 166 = 150 (ветка, 20 файлов) + 16 `it`
  `projectRow.test.tsx` — файл стороны main (есть на `c6822bf`, 16 `it`,
  на HEAD те же 16 `it`), 21-й файл прогона.
- Обе стороны живы: `CHANGELOG.md` (см. №53); `App.tsx:7` — объединённый
  импорт (`PipelineWarning` ветки AH-285 + `ProjectInfo`/`ProjectConveyorState`
  main AH-284/295), `App.tsx:14` — `PipelineButton`.

## №56 — гейты на HEAD `a8fa85a` (прогон ревьюера, 13.12.2026)

| Гейт | Результат | Сверка с базлайном (qa_report v6 / dev_report v5) |
|---|---|---|
| npm test (vitest) | **166 passed / 21 файл**, `pipelineButton.test.tsx` — 27 it | совпадает |
| npm run lint | чисто (exit 0) | совпадает |
| npm run build | OK (1.07 s; чанк-предупреждение — известное, вне дельты) | совпадает |

`git diff 22e223c..446d55f -- ai-harness/frontend/` пуст (frontend между
догонами не менялся). `harness_check`: проверок не настроено
(`.harness/checks.json` нет) — гейты командами, как во всех раундах.

## №57 — готовность done

- `git merge-base --is-ancestor main HEAD` → да: main (`0b17a71`) — предок
  HEAD `a8fa85a`, слияние при done — fast-forward.
- Протухший `node_modules` главного чекаута (U-decf5072) done-переход не
  задевает — `merge_task_branch` выполняет git-операции без сборки.
- ⚠️ На момент ревью (13.12.2026 ~11:45) главный чекаут **снова не чист** —
  новая чужая WIP: изменены `frontend/e2e/sandbox.ts`, `src/api/client.ts`,
  `src/features/projects/projectRowModel.ts`,
  `src/features/settings/tabs/ProjectsTab.tsx`, `src/styles.css`; untracked
  `ProjectDeleteDialog.tsx`, `tests/projectDelete.test.tsx` (чья-то работа над
  диалогом удаления проекта). Три из изменённых файлов входят в diff
  `main..HEAD`, т.е. fast-forward обновит именно их — merge откажет по
  чистоте рабочей копии и автомат повторит его после коммита автора
  (прецеденты: WIP `command_policy.py` → `c6f77a3`, WIP `test_bridge_scope.py`
  → `f17a1f6`). Это внешнее состояние, дефектом ветки не является; работу
  чужой WIP ревьюер не трогал.

## Находки

Blocking: нет. Advisory: нет. Наблюдение вне дефектов ветки — чужая WIP в
главном чекауте (см. №57), зафиксировано в unknowns прогона.

## Переход

`in_review → qa_ready`: ревью раунда 5 APPROVED (0/0), гейты зелёные на HEAD,
носители AC идентичны APPROVED-раунду 3. Дальше — контрольный QA на песке по
рецепту qa_prep_v2/dev_report_v4; для done нужен коммит чужой WIP автором.
