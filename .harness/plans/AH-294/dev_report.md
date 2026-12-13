# AH-294 — отчёт этапа «В работе» v4 (разрешение конфликта слияния с main, диагностика сборки песка)

Дата: 13.12.2026 · Разработчик · Ветка task/AH-294 @ 2aa74b8 (merge main → ветка).
Код фичи (frontend) не менялся относительно одобренного ревью v2 (f0ff10e) — изменилась
ТОЛЬКО интеграция: main принёс чужие слияния AH-305/AH-295/AH-284, конфликт решён
объединением сторон (см. ниже).

## Контекст прогона

Автовозврат из «Заблокировано» (AUTO_UNBLOCK): блокеры AH-279/AH-282/AH-285 сняты.
Демон не смог слить main в ветку — конфликт. Прогон тестировщика (раунд 4) оборван
стоп-запросом на сборке образов `:ah-294r2`, причина «exit 2 на backend» осталась
недиагностированной (unknown U-6935af9b). Этот прогон: разрешить конфликт, погнать
гейты на объединённом коде, закрыть диагноз сборки.

## Что сделано в этом прогоне

1. **Слияние main → task/AH-294 выполнено и закоммичено (2aa74b8)**. Реальные конфликты —
   в двух кодовых файлах фичи (демоновский список `.harness/plans/AH-294/*` не совпал):
   `ai-harness/frontend/src/api/client.ts`, `ai-harness/frontend/src/app/App.tsx`.
   Решение — объединение ОБОИХ сторон (чужие секции не выброшены):
   - client.ts: интерфейсы `PipelineWarning`/`PipelineProject` (AH-294) соседствуют
     с `ProjectInfo`/`ProjectConveyorState` (AH-295); `pipelineStatus()` →
     `{ paused?, warnings: PipelineWarning[], projects?: PipelineProject[] }` —
     состав AH-294 (name обязателен) точен для REST-ответа: backend
     `usecase/settings/pipeline.py:98` всегда кладёт `"name": s.name`.
   - App.tsx: live-машина AH-295 (loadProjects, liveStates, pauseSig, loadPipeline
     с фолбэк-опросом ≤60 с, ProjectRow в сайдбаре) + механизм плашек/уведомлений
     AH-294 (типизация PipelineWarning, state pipelineProjects, projectsByName,
     NotifRow, WarnBar). `projCounts` удалён main-версией — счётчики переехали в
     ProjectInfo/ProjectRow (AH-295); ссылок на projCounts в файле не осталось.
   - Каст `Boolean((r as { paused?: boolean }).paused)` заменён честным
     `Boolean(r.paused)` — тип `paused?` пришёл из main.
2. **Гейты на объединённом HEAD (2aa74b8)**: npm test 152/152 (21 файл — добавились
   тесты AH-295 projectRow), точечно warnings.test.tsx 13/13, eslint 0 проблем,
   vite build ok (tsc -b && vite build). Бэкенд main по-прежнему отдаёт
   kind/level/goto/project/techDetail (pipeline.py:64-82) — контракт плашки цел.
3. **U-6935af9b закрыт — «exit 2 на backend» оказался ошибкой атрибуции**: логи
   сборки 13.12 09:03 (/tmp/ah294r2-backend-build.log, /tmp/ah294r2-frontend-build.log)
   заканчиваются «Successfully built/Successfully tagged» для ОБОИХ образов
   backend:ah-294r2 и frontend:ah-294r2. Exit 2 дал образ ДЕМОНА:
   `/tmp/ah294r2-daemon-build.log` — `pip._vendor.urllib3.exceptions.ReadTimeoutError`
   на files.pythonhosted.org в шаге `pip install --no-cache-dir .` (Dockerfile.daemon,
   шаг 12/14) — сетевой таймаут PyPI, дефекта кода нет. Ретрай сборки daemon из
   объединённого HEAD (2aa74b8) с тем же тегом `:ah-294r2` — успешен (см. Верификация).
4. **AH-306 проверен по API** (GET /api/v1/tasks/AH-306, 13.12): statusKey `in_testing`
   — фикс разрабатывается и тестируется, но в main его ещё нет; в дереве ветки resolve
   демона прежний — только `missing|readonly → ok`
   (ai-harness/daemon/scheduler/ticks.py:403, комментарий 352-353), переход unknown→ok
   по-прежнему пропускается. → №12 остаётся failed «ожидает AH-306», №18б
   неисполним (как и решено в qa_prep v2 / раунде 4).

## Реализованные изменения

- Merge-коммит 2aa74b8: разрешение конфликтов client.ts + App.tsx (объединение сторон,
  см. п.1); остальное — авто-слияние чужих изменений AH-305/AH-295/AH-284 из main.
- Изменённые файлы прогона: `.harness/plans/AH-294/dev_report.md` (v4), дубль в главном
  чекауте. Код фичи по существу (заголовки по kind, техблок, кнопка, клики уведомлений)
  не менялся — дифф с одобренного ревью в `app/warnings.tsx` и тестах пуст.
- Ресурсы: образы `:ah-294r2` (backend/frontend — из оборванного раунда 4; daemon —
  пересобран этим прогоном) зарегистрированы resource_register {kind: image}.

## Верификация

- npm test 152/152 (21 файл), warnings.test.tsx 13/13, eslint чисто, build ok — на HEAD
  2aa74b8 (прогон 13.12 09:29).
- Логи сборки: /tmp/ah294r2-backend-build.log (tail: Successfully tagged
  ai-harness-backend:ah-294r2), /tmp/ah294r2-frontend-build.log (аналогично),
  /tmp/ah294r2-daemon-build.log (tail: ReadTimeoutError files.pythonhosted.org →
  «returned a non-zero code: 2»), /tmp/ah294r2-daemon-build2.log (ретрай: Successfully
  tagged ai-harness-daemon:ah-294r2).
- docker images: ai-harness-backend:ah-294r2, ai-harness-frontend:ah-294r2,
  ai-harness-daemon:ah-294r2 — тройка песка готова из дерева ветки.

## Переход

Предлагаю review_ready: конфликт слияния разрешён, гейты на объединённом HEAD зелёные,
изменения интеграции сосредоточены в 2 кодовых файлах (дельта-ревью по образцу v4:
проверить объединение сторон и отсутствие чужих изменений в диффе задачи).
Тестирование: №18а (регресс плашек на HEAD + собранная тройка образов :ah-294r2) —
после ревью; №12/№18б — ожидает AH-306 (in_testing, фикса в main ещё нет).

---

## Архив: отчёт v3 (12.12.2026)

Дата: 12.12.2026 · Разработчик · Ветка task/AH-294 @ 3e75e86 (auto-sync main→ветка). Код фичи не менялся с f0ff10e (dev_report v2, ревью APPROVED e1461c3).

## Контекст прогона

Задача трижды уходила на «На тестировании» и трижды обрывалась по таймауту/лимиту ходов
(автоблокировка 3/3 → AUTO_UNBLOCK → in_progress). При этом работа тестировщика фактически
выполнена и зафиксирована: `qa_report.md` v2 закоммичен в ветку (849581b, «тестирование —
VERIFIED: 7/7 AC в песке, 16/17 пунктов пройдено»), чекпоинт прогона 2/3 — `qa_checkpoint.md`.
Отчёт по контракту (checklist_updates) оборванные прогоны не вернули — чеклист тестировщика
в трекере остался 0/17, а запланированная bug-задача не была создана.

## Что сделано в этом прогоне

1. **Сверка состояния**: qa_report v2 в ветке == копия в главном чекауте (git diff пуст);
   вердикт VERIFIED, 16/17 пунктов пройдено, №12 FAILED. Frontend-код между 40be93c и HEAD
   (3e75e86) не менялся (git diff --stat пуст) — результаты гейтов прошлых прогонов в силе,
   тем не менее гейты прогнаны заново на HEAD (см. ниже).
2. **Дефект демона подтверждён по коду** (диагноз тестировщика воспроизведён самостоятельно):
   - правка пути сбрасывает `path_status="unknown"` — `ai-harness/backend/src/usecase/settings/projects.py:145`;
   - демон поднимает событие на `(ok,unknown) → (missing,readonly)` — `ai-harness/daemon/scheduler/ticks.py:403`;
   - resolve — только на `(missing,readonly) → ok` — `ai-harness/daemon/scheduler/ticks.py:411-412`;
   - переход `unknown → ok` пропускается обеими ветками — уведомление зависает.
   Нюанс для фикса: тот же kind `provider_or_path_down` поднимает прерыватель провайдера
   (`ai-harness/daemon/runner/circuit.py:101`), resolve по мнемонике снимает весь kind.
3. **Bug-задача создана**: AH-306 «Демон: уведомление о пути не снимается после правки
   (unknown→ok)», priority medium, тип bug, история AH-278, теги from_qa/fnr17/by_ai,
   полный диагноз + шаги проверки в описании. Статус pending (модерация ФТ-ah-19: актор
   dev-режима — человек, история in_progress; это штатный путь для новой задачи).
   Инструмент `create_tasks` неприменим (AH-294 — не история) — создано POST /api/v1/tasks.
4. **Чеклист тестировщика синхронизирован с qa_report v2**: №1–№11, №13–№17 — closed,
   №12 — failed (в тексте пункта — причина и ссылка на AH-306). Пункты не выдуманы —
   каждый вердикт взят из таблицы §1 qa_report.md (коммит 849581b).
5. **Связь**: AH-294 do_after AH-306 — пере-тест чеклист-пункта №12 после фикса демона.
   Не blocked_by: скоуп AH-294 завершён и верифицирован, жёсткая блокировка фронтендовой
   задачи дефектом чужой зоны (демон) не оправдана.

## Реализованные изменения

- Кода в этом прогоне не менялось (доработка/сверка): эндпоинтов, таблиц, файлов src не касался.
- Изменённые файлы: `.harness/plans/AH-294/dev_report.md` (v3), дубликат в главном чекауте.
- Дефект НЕ чинился в AH-294 намеренно: «проверка пути демоном — 4.2.1» — граница задачи
  (постановка §Границы), баги старого функционала — отдельная задача (AH-303/305 — прецедент).

## Верификация

- Гейты на HEAD (3e75e86 + docs-коммит v3, прогон 12.12 22:37): npm test 136/136 (20 файлов),
  warnings.test.tsx 13/13, eslint 0 проблем, vite build ok (tsc -b && vite build).
- Дефект демона: ссылки подтверждены чтением кода в ветке (projects.py:145, ticks.py:403/411-412, circuit.py:101).
- AH-306 создан и прочитан обратно через API (GET /api/v1/tasks/AH-306 — type bug, story AH-278).

## Переход

Предлагаю review_ready: чеклист разработчика 8/8 + пункт доработки закрыт, ревью APPROVED,
тестирование по факту завершено (16/17 + 1 failed вне скоупа с bug-задачей), гейты зелёные.
Ревьюер видит тот же код-дифф (frontend не менялся с одобренного ревью) + документы досье.
