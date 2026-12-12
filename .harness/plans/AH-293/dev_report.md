# AH-293 — отчёт этапа «В работе» (developer)

Дата: 12.12.2026 · Разработчик (`developer-methodology`) · Ветка `task/AH-293`,
коммиты `1b8dd5b` (реализация), `883bedd` (e2e + CHANGELOG). База — `a8680f0`
(досье планировщика), блокеры AH-284/AH-285/AH-279 сняты до старта.

## Реализованные изменения
- Эндпоинты: НОВЫХ НЕТ — фронтенд потребляет готовые контракты AH-284/AH-285
  (`GET /api/v1/pipeline-status`, `POST /api/v1/pipeline-pause`, SSE `/api/v1/activity/stream`).
- Таблицы / Коллекции: нет (бэкенд и демон не тронуты — граница задачи).
- Изменённые файлы:
  - `ai-harness/frontend/src/features/pipeline/model.ts` — НОВЫЙ: чистые функции
    (машина состояний `pipelineStateKey` с приоритетом СТ §8.1, подписи, aria-подсказки,
    метка пауз проектов, тексты подтверждений §5.1.1.2.8, `daemonLineKey` §5.1.1.2.12);
  - `ai-harness/frontend/src/features/pipeline/PipelineButton.tsx` — НОВЫЙ: презентационный
    компонент (значок, индикатор, подпись состояния, число прогонов, «весь конвейер»,
    метка «пауза в N проектах» под кнопкой; `data-state`/`data-paused-projects` для e2e);
  - `ai-harness/frontend/src/features/pipeline/usePipeline.ts` — НОВЫЙ: машина состояний
    и оркестрация обновления (смена экрана, live-дебаунс 800 мс ≤1 c, опрос 60 c,
    мгновенно из ответа паузы, offline-фаза «нет связи»);
  - `ai-harness/frontend/src/api/client.ts` — полный тип `PipelineStatus` по контракту
    AH-285 (`:108`), каст `(r as {paused?: boolean}).paused` из каркаса удалён;
  - `ai-harness/frontend/src/app/App.tsx` — boolean `pipelinePaused` → `usePipeline(view)`
    (`:183`), кнопка `:361-378` → `<PipelineButton>` (`:358`), строка демона `:297-301` →
    три вида по `daemonLineKey` (`:293`), плашка предупреждений (5.1.2) читает тот же
    ответ — вид не менялся;
  - `ai-harness/frontend/src/styles.css` — цвета состояний R-08 (красный/янтарный/серый/
    зелёный) по `data-state`, `.pipeline-wrap`/`.pipeline-pp` (метка под кнопкой,
    «пауза: N» ≤1360px), спокойная анимация `.dot.calm` (`:1427`), гашение обеих анимаций
    в `@media (prefers-reduced-motion: reduce)` (`:1260`), подпись состояния прячется
    только ≤1120px (было ≤1360px — подпись теперь носитель состояния);
  - `ai-harness/frontend/src/tests/pipelineButton.test.tsx` — НОВЫЙ: 26 юнит-кейсов;
  - `ai-harness/frontend/e2e/pipeline-button.spec.ts` — НОВЫЙ: 12 e2e-сценариев;
  - `ai-harness/frontend/package.json`/`package-lock.json` — devDependency `@types/node`
    (для чтения styles.css в юнит-тесте reduced-motion);
  - `ai-harness/CHANGELOG.md` — запись «Кнопка конвейера: три достоверных состояния».

## Как проверялось
1. **Baseline до правок**: 123 теста passed (19 файлов), build OK, lint чисто.
2. **TDD RED**: тест-файл на 26 кейсов написан ДО реализации; красный подтверждён
   (модулей ещё нет — vitest падает на импорте).
3. **TDD GREEN**: `npm test` → **149 passed (20 файлов)** = 123 старых + 26 новых,
   чужие тесты не тронуты; circuit breaker не понадобился (3 короткие итерации:
   дефолт-мок pipelinePause, чтение styles.css — `?raw` в vitest пуст → node:fs +
   devDep @types/node).
4. **Сборка и линт**: `npm run build` (tsc -b + vite) OK; `npm run lint` чисто.
5. **Живой смоук в chromium** (vite preview :4173 без бэкенда): приложение рендерится,
   кнопка в «нет связи» — неактивна, aria корректна; с route-моками pipeline-status —
   все четыре состояния (скриншоты: running/paused/daemon-down/stopping), метка под
   кнопкой («пауза: N» на 1280px — короткая форма), строка демона «Демон не отвечает»,
   переход running→paused по живому слою (фолбэк-поллинг /queue → дебаунс → перечитывание).
6. **E2E-спека компилируется** (`npx playwright test --list` — 12 тестов в файле);
   прогон — этап QA (:8088 или preview :4173), в dev-прогоне не выполнялся сознательно:
   кейс «пауза» мутирует глобальный флаг живого стенда.

## Пункт 1 (R-08, NEEDS_INVESTIGATION СТ §5.1.1.1.3) — закрыт ДО вёрстки
ask_person владельцу с составом §5.1.1.2.1 и цветами R-08 → ответ **«Утверждаю: состав
и цвета как предложено»** (зафиксирован в dossier.md §9). Исполнительские решения в
границах СТ: число прогонов показывается и в «пауза» (исключение «без числа» в СТ —
только для «демон не отвечает»); подпись состояния прячется ≤1120px, не ≤1360px.

## Границы соблюдены
Плашка предупреждений (5.1.2), строка проекта и проектный рубильник (5.2.1), бэкенд,
демон, stand.json (эндпоинты/порты не менялись) — не тронуты.

## Что дальше (QA)
- Прогнать `frontend/e2e/pipeline-button.spec.ts` на стенде :8088 (или preview :4173):
  NFT ≤2 c проверяется моком /queue с abort SSE; NFT ≤60 c — `test.setTimeout` на
  реальном опросе при желании; reduced-motion — emulateMedia.
- ПСИ: ручной сценарий §5.1.1 — три состояния, подтверждения с N и M, метка проектов.

## Открытое (не блокирует)
- U-1de6be21 (stopGraceSeconds=0 → «до 0 минут») — фиксированный шаблон СТ, вне задачи,
  оставлено открытым как было (severity low).
- U-d468b362 (коды соседей 5.1.2/5.2.1 не названы) — вне задачи; в e2e-моках
  `projects: []` — контракты проектов не задействованы.
