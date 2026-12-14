# AH-293 — план проверки ревьюера, раунд 6 (этап «Готово к ревью» после dev-раунда v6 / qa-раундов v7–v8)

Дата: 14.12.2026 · Ревьюер-подготовщик (`review-preparation`). Само ревью не проводится —
только план. Предыстория: продуктовый код задачи идентичен APPROVED-ревью раунда 3/4
(`47f36cc`, 0 blocking / 0 advisory) и с тех пор не менялся; QA раунда 6 VERIFIED
(qa_report v7), барьер done-merge снят в qa_report v8 (коммит WIP AH-301 `9853c11`) и
dev-раунде v6 (merge main `aa4d47c` — чужая WIP «печать верификации» закоммичена автором
`c819c43`). Чеклист ревьюера закрыт 57/57 в раунде 5 — план раунда 6 продолжает
нумерацию №58+; план раунда 5 (`review_prep_v5.md`, №52–57) не переделывается.

## Состояние на момент подготовки (14.12.2026)

- Ветка `task/AH-293` @ `0731c5a` (dev_report v6), рабочее дерево чисто (untracked —
  только симлинк `.claude` и `node_modules`).
- `git merge-base --is-ancestor main HEAD` → да: слияние при done — fast-forward.
- Главный чекаут чист на `main @ aa4d47c`: оба прежних барьера «нечистой рабочей
  копии» сняты коммитами авторов (WIP AH-301 — `9853c11`, «печать верификации» —
  `c819c43`); новых чужих WIP на момент подготовки нет.

## Гейты, повторённые на HEAD `0731c5a` (мой прогон, 14.12.2026)

`npm test` → **177 passed / 22 файла** (`pipelineButton.test.tsx` — прежние 27 `it`) ·
`npm run lint` → чисто (exit 0) · `npm run build` → OK (1.09 с; известный чанк-warning
вне дельты). Всё совпадает с базлайном qa_report v8 / dev_report v6. `harness_check` —
проверок не настроено (`.harness/checks.json` нет, как во всех раундах).

## Что в дельте раунда (8a4f981..HEAD, до docs-коммита подготовки)

Дельта = qa-раунды v7/v8 (догоны + docs) + dev-раунд v6 (догон main) — **новых
продуктовых правок задачи нет**. Пересечения сторон посчитаны от merge-base каждого
merge:

| Коммит | Merge | Пересечение сторон (от merge-base) | Суть |
|---|---|---|---|
| `4d743f9` | `488bfd0` (AH-304) | пусто (39 × 1) | Принесены `package.json`/`package-lock` (+`@types/node`) и autouse-фикстура экспорта `f861b12` |
| `68beecf` | `c0ccc6c`+`0a94dba` | только `e2e/sandbox.ts` (42 × 2) | Обе стороны внесли идентичную однострочную правку — main-фикс `c0ccc6c` дублирует веточный `4417d69` (уборка неиспользуемого `type Locator`); сантинел троттлинга демона `0a94dba` — веткой не трогался |
| `d0bd722` | `9853c11` (WIP AH-301) | `client.ts` + `styles.css` (41 × 7) | ort объединил обе стороны: pipeline-контракт + DeletePreview в `client.ts`; стили конвейера + `.del-*`/`.proj-hold` в `styles.css` |
| `8ac5d5e` | `aa4d47c` («печать верификации» `c819c43`) | пусто (42 × 13) | Принесены `verify_stamp.py`, `stamp_queue.py`, миграция `0029`, `test_verify_stamp.py` (+266), правки reports/launch/scheduler/ticks |
| `6d4bf4e` | — | — | Только инструменты QA-раунда: `.harness/plans/AH-293/qa/round3_setup.sh` (+11/−2), `qa/round6_progress.md` — не продуктовый код |
| `48fac0c`, `9f6ed35`, `086c872`, `d2eebff`, `0731c5a` | — | — | Только документы досье (qa_prep_v4, qa_report v7/v8, dev_report v6) |

- Чистые носители AC (`features/pipeline/*`, `pipeline-button.spec.ts`,
  `pipelineButton.test.tsx`) — diff к `47f36cc` **пуст**; `App.tsx` и `CHANGELOG.md`
  дельтой раунда не задеты.
- Ветка сверх tip main `aa4d47c` несёт только собственный продуктовый код задачи
  (frontend: носители AC + pipeline-стороны `App.tsx`/`client.ts`/`styles.css` +
  CHANGELOG + `projectRow.test.tsx`) и docs: `ai-harness/backend|daemon|tests` —
  **diff пуст** (расхождений с main нет).
- Маркеров конфликта в коде нет (совпадения grep — строки сообщений демона
  в `helpers.py`/`run.py`).

## Чеклист ревьюера раунда 6 (6 пунктов, №58–63, подан в отчёте)

Блоки: дельта и границы (58) → корректность слияний (59) → принесённый frontend
AH-301 (60) → принесённый backend/daemon main (61) → гейты (62) → готовность done (63).

| № | Проверяемое утверждение |
|---|---|
| 58 | Дельта раунда 6 (`8a4f981..HEAD`, до docs подготовки) не содержит новых продуктовых правок задачи: чистые носители AC — `PipelineButton.tsx`, `usePipeline.ts`, `model.ts`, e2e `pipeline-button.spec.ts` (13 тестов), юниты `pipelineButton.test.tsx` (27 it) — diff-пусты к APPROVED-коммиту `47f36cc`; `App.tsx` и `CHANGELOG.md` дельтой раунда не задеты |
| 59 | Все четыре merge-догона корректны: `4d743f9` (`488bfd0`) — пересечение сторон пусто; `68beecf` (`c0ccc6c`+`0a94dba`) — единственное пересечение `e2e/sandbox.ts` — идентичная однострочная правка обеих сторон (дубликат lint-фикса `Locator`), чужая сторона сохранена; `d0bd722` (`9853c11`, WIP AH-301) — пересечение `client.ts`+`styles.css`: обе стороны живы (pipeline-контракт `client.ts:332–334` + DeletePreview `client.ts:194,350–355`; `.prov-row.proj-hold` и pipeline-стили в `styles.css`); `8ac5d5e` (`aa4d47c`) — пересечение пусто; маркеров конфликта в коде нет |
| 60 | Принесённая merge-коммитами работа AH-301 (frontend, диалог удаления проекта) вошла без правок поверх и не сломана: `ProjectDeleteDialog.tsx` (206 строк), правки `ProjectsTab.tsx`, `projectRowModel.ts` (+7), юниты `projectDelete.test.tsx` (11 it), `DeletePreview`-контракт в `client.ts`, `.del-*`/`.proj-hold` в `styles.css` — присутствуют на HEAD и входят в зелёный прогон 177/22 |
| 61 | Принесённая работа main (backend/daemon «печать верификации») байт-в-байт равна tip main: `verify_stamp.py`, `stamp_queue.py`, миграция `0029_verify_stamp.py`, `test_verify_stamp.py` (266 строк), сантинел троттлинга (`0a94dba`), autouse-фикстура экспорта (`f861b12`); diff `aa4d47c..HEAD` по `ai-harness/backend|daemon|tests` пуст; py_compile 9 смерженных py-файлов — OK (dev_report v6) |
| 62 | Гейты на HEAD `0731c5a` (повторены в подготовке 14.12.2026): vitest 177 passed / 22 файла (`pipelineButton.test.tsx` — прежние 27 it; рост партии 166→177 — принесённые 11 it AH-301), lint exit 0, build OK (~1.1 с; известный чанк-warning) — совпадают с базлайном qa_report v8 / dev_report v6; harness_check — проверок не настроено (`.harness/checks.json` нет) |
| 63 | Готовность done: `main` — предок HEAD `0731c5a` (слияние при done — fast-forward), главный чекаут чист на `main @ aa4d47c` (оба барьера сняты коммитами авторов: WIP AH-301 — `9853c11`, «печать верификации» — `c819c43`); протухший `node_modules` главного чекаута (U-decf5072) done-переход не задевает — слияние демона выполняет git-операции без сборки |

## Переход

`review_ready → in_review` — план готов. Ревью раунда 6 ожидается быстрым: носители AC
не менялись с APPROVED-раунда 3 (`47f36cc`), дельта — четыре merge-догона
main/verify-stamp + инструменты QA + docs. Содержательная часть — корректность слияний
(№59), целостность принесённых чужих работ AH-301 (№60) и main backend/daemon (№61),
повтор гейтов (№62).
