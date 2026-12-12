# Досье AH-304 — e2e-спеки зависят от данных dev-БД и устаревшего контракта transitions

Дата: 12.12.2026. Вход: находка QA AH-293 (прогон 12.12.2026, песок harness-ah293,
35 passed / 11 failed в 5 файлах). Гейт готовности пройден: работы распознаваемы,
критерии проверяемы (AC = «тест зелёный на свежем сиде песка»), системы одна
(frontend/e2e спеки + контракт API, который спеки нарушают).

## Диагноз (проверен по коду на актуальном main)

**Причина 1 — спеки читают данные, которые создаёт только seed_demo (dev-БД), а
свежий сид песка их не создаёт.**
- `db/seeds/seed_dev.py:1` — сид создаёт «alias-колонки, пользователи, типы+flow,
  пресеты провайдеров, проект AH» — задач НЕ создаёт; единственный проект —
  «AI Harness» (AH), `db/seeds/seed_dev.py:343`.
- Демо-данные живут в `db/seeds/seed_demo.py`: «Личный кабинет клиента» (:137),
  «Профиль пользователя» (:146), «Экспорт отчёта в Excel» (:186). На песок идёт
  только seed_dev (`scripts/dev.py:77`).
- Падения: `frontend/e2e/full-sweep.spec.ts:54` ждёт полосу-лейн «Личный кабинет»,
  `:65` — карточку «Экспорт отчёта», `:92` — «Профиль пользователя»;
  `frontend/e2e/collapsed-canceled.spec.ts:112` требует счётчик отменённых > 0,
  `:134` — непустой список в side-page; `frontend/e2e/board-columns.spec.ts:189`
  (шаг 5 AC-T6-1) — тоже непустой список отменённых.

**Причина 2 — story-dnd шлёт переход без комментария.**
- `frontend/e2e/story-dnd.spec.ts:16-19`: POST `/api/v1/tasks/{code}/transitions`
  с телом `{ to }` без comment, ответ ожидается `applied` truthy.
- Бэкенд с ФТ-FNR15-07 требует комментарий: `backend/src/api/controllers/transitions.py:61-62`
  → 400 «Укажите комментарий: что сделано и почему переводите», `applied` в ответе нет.
- Актор в dev-режиме — первый human-пользователь («Алексей» из сида):
  `backend/src/api/deps.py:40-44`; человек вправе проводить ЛЮБЫЕ валидные рёбра,
  включая auto: `backend/src/domain/transition/engine.py:166`. Ребро story
  todo→in_progress помечено auto (M1 children_any_active), но это предикат
  автозеркала, а не жёсткий гейт для человека — `db/seeds/flow_presets/story.yaml:61`,
  `backend/src/domain/mirroring/predicates.py:68`. Значит фикс — только comment в теле.

**Причина 3 (кандидат, уточнить репро) — assertions, чувствительные к дрейфу общего стенда.**
- `frontend/e2e/column-dnd.spec.ts:153` (AC-T3-4): deep-equality всей карты
  id→position между двумя чтениями; файлы e2e гоняются параллельно
  (в `frontend/playwright.config.ts:6-13` workers не задан → дефолт), и мутирующие
  файлы (board-columns, сам column-dnd до afterAll) двигают колонки под ногами.
- `frontend/e2e/collapsed-canceled.spec.ts:191-200` (AC-T5-7): ищет неархивный
  проект без отменённых СКАНИРОВАНИЕМ живой БД — на песке с живым демоном
  (песок harness-ah293 обслуживал сам прогон AH-293) гонка: проект мог обзавестись
  canceled между итерациями, либо список неархивных исчерпан. Точная механика
  фиксируется в пункте 1 чеклиста.

## Доменный срез (4–7 файлов на систему)

Фронт (e2e-спеки — объект работы):
- `frontend/e2e/story-dnd.spec.ts` — 1 тест, DnD карточки истории; правка: comment.
- `frontend/e2e/collapsed-canceled.spec.ts` — 7 тестов AH-191 (T5), 4 падают
  (T5-2/3/5/7); правка: свои canceled-данные + свой «пустой» проект.
- `frontend/e2e/board-columns.spec.ts` — смоук AH-192 (T6), падает шаг 5 (список
  отменённых); правка: свои canceled-данные.
- `frontend/e2e/full-sweep.spec.ts` — сквозной смоук, падают 04/05/07
  (привязка к «Личный кабинет»/«Экспорт отчёта»/«Профиль пользователя»);
  правка: свой проект + свои карточки.
- `frontend/e2e/column-dnd.spec.ts` — DnD колонок AH-189 (T3), падает AC-T3-4;
  правка: устойчивые к дрейфу ассерты.
Бэкенд (контракт, НЕ меняется):
- `backend/src/api/controllers/transitions.py` — TransitionIn {to, comment}, 400 без comment.
- `backend/src/api/controllers/tasks.py` — POST /tasks, GET /tasks?status=&project= (:55).
- `backend/src/api/controllers/settings/projects.py` — POST /projects (:93),
  POST /projects/{id}/archive (:132), DELETE /projects/{id} (:172) — инструменты
  for-specta-песочницы.
Сид/флоу (контекст):
- `db/seeds/seed_dev.py`, `db/seeds/seed_demo.py`, `db/seeds/flow_presets/story.yaml`.

## Golden Reference (по образцу писать, не по вкусу)

- Свои данные через API: `frontend/e2e/full-sweep.spec.ts:78-89` (тест 06 создаёт
  свою задачу POST /api/v1/tasks) и `:285-296` (sandboxTask — «своя песочница для
  мутаций — чужие карточки не трогаем», инцидент 10.11.2026).
- Слепок/восстановление колонок: `frontend/e2e/board-columns.spec.ts:90-107`
  (beforeAll снимает слепок GET /alias-columns, afterAll PATCH по id с label).
- Живой API как оракул вместо хардкода: `frontend/e2e/collapsed-canceled.spec.ts:41-55`
  (эталон = серверный фильтр status=canceled, сверка expect.poll с повторным чтением).
- Протокол мыши dnd-kit: `frontend/e2e/dnd.spec.ts:21-36`, комментарий в
  `frontend/e2e/column-dnd.spec.ts:97-101`.

## Конвенции

- Мутации в e2e — только своя песочница: «свои колонки создавать и удалять, чужие
  не трогать» (правило 10.11.2026, `frontend/e2e/full-sweep.spec.ts:285`).
  Распространяем на задачи/проекты: создавать СВОИ, после прогона — убирать
  (archive или DELETE своего проекта; выбор — на пункте чеклиста, с проверкой
  как GET /tasks?status=canceled относится к архивным).
- Селекторы по data-col/data-code, оракулы из API — не хардкод чисел.
- Стенд общий и живой: «проверки сверяются с ПОВТОРНЫМ чтением API (expect.poll)»
  (`frontend/e2e/collapsed-canceled.spec.ts:7-10`).

## Контракты

- Интерфейсы API не меняются — «не применимо». Спеки подстраиваются под
  существующий контракт transitions (comment обязателен).
- Актуализация `.harness/stand.json` (порты/эндпоинты/схемы) — не применимо:
  ни порты, ни эндпоинты, ни схемы не меняются; e2e-секцию манифеста дополнять
  не требуется.

## Тестовый стенд

- `.harness/stand.json` — есть в корне основного чекаута (backend :8000, frontend
  :8088, postgres 5433/ai_harness; e2e: runner `npx playwright test`, cwd
  `frontend`, `PLAYWRIGHT_BASE_URL`). В worktree манифест не копируется — это
  машинная инфраструктура, не артефакт репозитория; создавать его в worktree
  не нужно.
- Воспроизведение: песочный стек с сидом seed_dev →
  `PLAYWRIGHT_BASE_URL=<песок> npx playwright test story-dnd.spec.ts collapsed-canceled.spec.ts board-columns.spec.ts column-dnd.spec.ts full-sweep.spec.ts`.

## Открытые вопросы (в чеклист, не блокируют план)

1. Точная механика падения AC-T3-4 (column-dnd) на свежем сиде — дрейф
  параллельных файлов vs порядок колонок сида; фиксируется логом репро.
2. Точная механика падения AC-T5-7 — гонка с живым демоном песка; сканирование
  БД заменяется собственным пустым проектом независимо от механики.
3. Cleanup: archive vs DELETE своего проекта (влияние архива на выборку
  GET /tasks?status=canceled — проверить в репро).
