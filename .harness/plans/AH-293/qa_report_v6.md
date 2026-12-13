# AH-293 — отчёт этапа «На тестирование» (qa_report, v6 — прицельный перепрогон слияния main)

Дата: 13.12.2026 · Тестировщик (`qa-methodology`) · Ветка `task/AH-293`, HEAD `e0965e7`.
Прогон посвящён устранению причины отказа слияния демона (хроника: «Рабочая копия
проекта не чиста» на переходе done). Работа этапа не повторялась: qa_report v5
(VERIFIED) в силе, продуктовый код задачи не менялся — дельта прогона только
разрешение конфликтов слияния (4 файла пересечения + 1 директива теста).

## Причина прошлого отказа и её состояние

- Отказ: `_tracked_status_clean` (ai-harness/backend/src/infrastructure/git/worktree.py:210,
  keep_paths = [psi_path, «.harness»] — ai-harness/daemon/scheduler/reports.py:740)
  нашёл в главном чекауте незакоммиченные ai-harness/daemon/* файлы.
- Сейчас эти файлы закоммичены в main (`d290537` «ресурсная модель политики команд»),
  главный чекаут чист: `git status --porcelain --untracked-files=no` пуст.
  Предусловие слияния демона выполняется.

## Слияние main → task/AH-293

merge-base `a822b68`; дельта ветки 33 файла, main — 82 (+ догон `c6822bf`).
Пересечение дельт — 4 файла: `CHANGELOG.md`, `frontend/src/api/client.ts`,
`frontend/src/app/App.tsx`, `frontend/src/styles.css`. Конфликты содержания —
client.ts (2 блока) и App.tsx (2 блока); CHANGELOG и styles.css — авто.

- **client.ts** (`3fd8b06`): сохранены ОБЕ стороны — контракт
  `PipelineStatus`/`PipelineProjectState`/`PipelineWarning` (AH-285, ветка,
  client.ts:94-120) и `ProjectInfo`/`ProjectConveyorState` (AH-284/295, main,
  client.ts:122-141); метод `pipelineStatus` — типизированная версия ветки
  (client.ts:274): `PipelineStatus` — надмножество инлайна main, состав
  `PipelineProjectState` структурно совместим с `ProjectConveyorState`
  (name: string ⊆ name?: string), потребители обеих сторон типопроводимы.
- **App.tsx** (`3fd8b06`): импорты объединены (App.tsx:8 — PipelineWarning +
  ProjectConveyorState + ProjectInfo + TaskCard). Тело: эффект `pauseSig`
  каркаса (App.tsx:186-189, перечитать /projects при смене чужой паузы),
  типизированный `warnings` ветки (App.tsx:190), `loadPipeline` каркаса
  (App.tsx:193-201 — живые состояния строк проектов + плашка; фолбэк-опрос
  ≤60 c в эффекте с cleanup), кнопка ветки (App.tsx:214 `usePipeline`,
  App.tsx:385 `PipelineButton`). Superseded-состояние `pipelinePaused` каркаса
  убрано: его читатели (инлайн-кнопка `pipeline-btn` и `togglePipeline` с
  window.confirm) заменены на PipelineButton/usePipeline ещё в авто-слившихся
  кусках — оставленное состояние было бы мёртвым кодом; `projCounts` каркаса
  вытеснен строкой проекта main (ProjectRow, openCount — App.tsx:313).
- **CHANGELOG.md**: обе записи сохранены (append-only) — «Кнопка конвейера:
  три достоверных состояния» (ветка, CHANGELOG.md:5) поверх записей main
  («Строка проекта», «Гонки паузы», «Eve», «Состояние конвейера в API»).
- **projectRow.test.tsx** (main): снята `@ts-expect-error` над `node:fs`
  (строки 9-11) — TS2578 в свежем окружении: `@types/node` введён веткой AH-293
  (`1b8dd5b`, package.json:34), импорт типопроводим; директива main писалась
  под окружение без этой зависимости.
- **`.claude/skills/qa-methodology/SKILL.md`**: был удалён в worktree
  (незакоммиченно) и изменён в main — merge отказал бы («local changes would be
  overwritten»); файл возвращён `git checkout --`, изменение main вошло в ветку
  как часть слияния. Остальные 114 незакоммиченных удалений `.claude/*` не
  тронуты и в ветку не коммитились.
- **Догон `c6822bf`** (ruff format test_live_streams.py): вошёл вторым merge
  (`e0965e7`) без конфликтов — файл веткой не трогался (первое пересечение было
  артефактом уже выполненного слияния).

## Итог слияния и готовность к переходу

- main (`c6822bf`) — предок HEAD (`e0965e7`): `git merge-base --is-ancestor main HEAD`
  = да → слияние демона при done — fast-forward, конфликтов не будет.
- Главный чекаут чист (tracked), предусловие `_tracked_status_clean` проходит.
- Удаления `.claude/*` живут только в worktree задачи и слияние демона (в главном
  чекауте) не задевают.

## Гейты (на HEAD = `e0965e7`, ai-harness/frontend)

| Гейт | Результат | Сверка с базлайном |
|---|---|---|
| npm test (vitest) | **166 passed / 21 файлов** | ветка 150/20 (qa_report v5) + тесты main (projectRow и др.) — 0 упавших |
| npm run lint | чисто (exit 0) | = базлайн |
| npm run build (tsc -b && vite build) | OK, 1.07 s | = базлайн; чанк-предупреждение известно, вне дельты |

Backend слиянием не тронут (дельта пересечения — только frontend + CHANGELOG);
гейты бэкенда раундов 3–4 в силе. e2e-спека pipeline-button.spec.ts (13 тестов)
и юниты pipelineButton.test.tsx (27 it) не менялись и зелёные в составе 166.

## Границы верификации

- Функциональные проверки qa_report v5 (песок, e2e 13/13, моки 30/30, НФТ) не
  повторялись — продуктовый код задачи с `47f36cc` не менялся; слияние подняло
  версию общего каркаса, не трогая компоненты кнопки.
- Дублирование опроса `/pipeline-status` (usePipeline ветки ≤60 c + loadPipeline
  каркаса ≤60 c) осознанное следствие объединения обеих сторон — каждый питает
  свою подсистему (кнопка vs строки проектов); оптимизация вне задачи.
- node_modules главного чекаута протух относительно package.json ветки
  (нет `@types/node` 26.6.12) — после fast-forward tsc в главном чекауте
  потребует `npm ci`; сам переход done сборку в главном чекауте не запускает
  (merge_task_branch — только git-операции, reports.py:706-760).

## Unknowns

- U-6da0ae54 (пересечение изменённых файлов ветки и main не вычислено) —
  **resolved**: пересечение 4 файла, конфликты client.ts/App.tsx разрешены
  коммитом `3fd8b06`; конфликтные поверхности CHANGELOG/.harness/handoffs
  из прошлого анализа слились без конфликтов.
- U-92a5128f (ключ AI_HARNESS_TOKEN_KEY песка) — **resolved** ранее: backend/
  daemon пересозданы с ключом из живого .env, фикс `ffe1975`, подтверждено
  раундом 4 (qa_report v5, full-sweep 35/11).

## Вердикт

Слияние выполнено, обе стороны сохранены, гейты зелёные. Препятствий для
перехода in_testing → done нет; merge демона в main — fast-forward.
