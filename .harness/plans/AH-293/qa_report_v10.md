# AH-293 — qa_report v10 — догон main (AH-294 + soft-limit-harvest) поверх VERIFIED-раунда 7

Дата: 14.12.2026 · Тестировщик (`qa-methodology`) · Ветка `task/AH-293`.
База — `qa_report_v9.md` (раунд 7, VERIFIED, контур №33–№38 выполнен на HEAD `1d08990`,
отчёт закоммичен `e0c5439`, но отчёт прогона не был доставлен — таймаут раннера).
Этот раунд НЕ повторяет подтверждённое: функциональный контур №33–№38 принят по
доказательствам раунда 7 (probes `qa/probes/round7_live_before.json` /
`round7_live_after.json`, `qa/round7_progress.md`), новая работа — второй догон main
по директиве прицельного перепрогона.

**Вердикт: VERIFIED — догоны main завершены (`b249b4b`), пересечение дельт разрешено
с объединением обеих сторон, гейты на смерженном HEAD зелёные, живой стек здоров.
Предлагается done.**

## Почему понадобился раунд

Отчёт раунда 7 не был применён (прогон остановлен «пауза конвейера» на финальном
отчёте — исход `timeout_work`), чеклист №33–№38 остался открытым. Одновременно main
снова ушёл вперёд: `9bf9c3e` (Merge task/soft-limit-harvest) поверх `f868b9e`
(Merge task/AH-294 — плашка предупреждений по типу, СТ 5.1.2). `main` перестал быть
предком HEAD → done-merge снова был бы невозможен.

## Догоны main: пересечение дельт впервые непустое

merge-base `7e9c147`. Дельта main `7e9c147..9bf9c3e`: 37 файлов — досье AH-294,
`daemon/runner/agent_runner.py`, `tests/daemon/test_turns_and_codes.py`,
`frontend/src/app/{store.ts, warnings.tsx, warnings.test.tsx}` (новый) и **три
пересекающихся файла**: `CHANGELOG.md`, `frontend/src/api/client.ts`,
`frontend/src/app/App.tsx` (обе стороны правили одни и те же зоны — контракт
pipeline-status и каркас).

`git merge main` → конфликт в `client.ts` и `App.tsx` (CHANGELOG слился автоматом —
обе записи сохранены). Разрешение — ОБЕ стороны сохранены:

| Файл | Сторона AH-293 (ветка) | Сторона main (AH-294) | Решение |
|---|---|---|---|
| `client.ts:97` | `PipelineWarning` узкий (level/message/goto) | `PipelineWarning` богатый (+kind/project/techDetail) | Один тип — богатый AH-294 (надмножество; потребители AH-293 читают level/message/goto) |
| `client.ts:110` | `PipelineProjectState` (7 полей) | `PipelineProject` (те же 7 полей) | Один тип — имя `PipelineProject` (его используют warnings.tsx/App.tsx AH-294) |
| `client.ts:123` | `PipelineStatus` (полный контракт AH-285: paused/daemonAlive/activeRuns/stoppingRuns/pausedProjects/stopGraceSeconds) | — (инлайн-тип `paused?`) | Мой `PipelineStatus`, поле projects перепрошито на `PipelineProject` |
| `client.ts:349` | `pipelineStatus(): request<PipelineStatus>` | инлайн-тип | Мой метод (полный контракт) |
| `App.tsx:219,329` | `usePipeline` + `PipelineButton` + трёхзначная строка демона | — | Моя сторона целиком |
| `App.tsx:192,236,377,401` | — | `pipelineProjects`/`projectsByName`, `NotifRow`, `WarnBar` | Их сторона целиком; `setPipelineProjects` добавлен в мой `loadPipeline` |
| `App.tsx` (было у AH-294) | `pipelinePaused` удалён (пауза живёт в usePipeline) | `pipelinePaused` оставлен | Моё удаление — их состояние/сеттер не вошли (неиспользуемая переменная) |
| `CHANGELOG.md:5,46` | запись «Кнопка конвейера: три достоверных состояния» | запись «Плашка предупреждений по типу» | Обе записи (append-only) |

Методическая ловушка раунда 7 учтена: пересечение считалось из worktree (не из
главного чекаута). Маркеров `<<<<<<<`/`>>>>>>>` в коде после разрешения — 0.

## Гейты на смерженном HEAD `b249b4b`

| Гейт | Результат | Расчёт базлайна |
|---|---|---|
| `npm test` (vitest) | **190 passed / 23 файла** (pipelineButton — прежние 27 it, projectDelete — 11 it, warnings — новые 13 it AH-294) | 177 (qa_report v9) + 13 it `warnings.test.tsx` = 190; 22 + 1 новый файл = 23 — совпадает |
| `npm run lint` | чисто (exit 0) | совпадает |
| `npm run build` | OK (1.24 с; известный чанк-warning) | совпадает |
| py_compile принесённых py-файлов | OK (`agent_runner.py`, `test_turns_and_codes.py`) | санити, как в v9 |

`harness_check`: «Проверки не настроены (.harness/checks.json)» — гейты командами,
как во всех раундах.

## Состояние на конец прогона

- `git merge-base --is-ancestor main HEAD` → **да**: слияние демона при done —
  fast-forward.
- Главный чекаут чист: `git status --porcelain` без изменённых файлов на
  `main @ 9bf9c3e` (барьер «рабочая копия не чиста» снят — в четвёртый раз автор
  успел закоммитить WIP сам).
- Рабочая копия ветки после docs-коммита отчёта — чиста (только untracked
  `.claude`-симлинк и `node_modules`).
- Песок раунда 7 снесён: контейнеров `ah293` нет (проверено `docker ps -a`);
  сеть/тома `harness-ah293_*` оставлены зарегистрированными (уборка демоном).
- Живой стек (финальная проба раунда, только GET): `:8000/api/v1/pipeline-status`
  → 200, `paused=false, daemonAlive=true, activeRuns=2`; `:8088` → 200. Ответ несёт
  полный контракт AH-285 (все 8 ключей) — тот же контракт, что объявлен в
  `PipelineStatus`; живой стек за раунд не мутирован.

## Принятие контура №33–№38 раунда 7 (без повтора)

Все шесть пунктов выполнены и задокументированы в `qa_report_v9.md` на HEAD
`1d08990`: песок на образах HEAD (миграции 0028→0029→0030 автоматом, 422-контроль
pause-маршрутов), e2e `pipeline-button.spec.ts` 13/13, моки 30/30 без оракула флака,
смоук 8 файлов без новых семей в носителях AC, гейты 177/22 + lint + build,
живой стек не мутирован (probes до/после), песок снесён. Продуктовые носители AC
не менялись с `47f36cc` (проверено ревью раунда 6 и qa_prep_v5); догон main их не
задел — носители ветки (`src/features/pipeline/*`, e2e-спека, юниты) дельтой main
не тронуты (в `7e9c147..main` их нет).

## Находки

Blocking: нет. Advisory: нет.

## Переход

`in_testing → done`: раунд 7 VERIFIED (qa_report_v9), догон main `b249b4b` без
потерь обеих сторон, гейты на смерженном HEAD зелёные (190/23 + lint + build),
main — предок HEAD, главный чекаут чист → слияние демона при done — fast-forward.
