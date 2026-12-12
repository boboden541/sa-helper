# AH-293 — план контрольного перепрогона, раунд 4 QA (актуализация qa_prep_v2)

Дата: 13.12.2026 · Тестировщик-подготовщик (`qa-preparation`). Само тестирование на этом
этапе НЕ проводится. Продуктовый код не менялся с `47f36cc` (дельта раунда `289a624..43eebaf`
— восстановленный форвардер `qa/port8000-forward.mjs` + docs, ревью раунда 4 APPROVED
0 blocking / 0 advisory), поэтому объём проверки остаётся ровно qa_prep_v2: пункты №19–№24.
Этот документ АКТУАЛИЗИРУЕТ стенд и шаги по фактическому состоянию на 13.12 (пробы —
`qa/probes/round4_prep_state.md`) и по рецепту подъёма dev_report_v4 «Стенд».

## 1. Что изменилось с qa_prep_v2 (три факта)

1. **`sandbox.sh up` больше не поднимает песок целиком из среды агента**: postgres/litellm
   создаются, backend/daemon/frontend падают («mounts denied» — compose разрезолвил
   бинд-монты в пути контейнера агента; dev_report_v4 «Стенд»). Рабочий путь — сценарий A/B в п.2.
2. **Живой стек РАБОТАЕТ** (проба 13.12): `host.docker.internal:8000/api/v1/pipeline-status`
   → 200 `paused=false`, `daemonAlive=true`; `host.docker.internal:8088` → 200. Прежние
   «connection refused» били в `localhost` внутри среды агента — там :8000 это форвардер
   песка. Неизвестность U-0dd7cdc4 закрыта, пункт №24 исполним без привлечения владельца.
   НО: живой стек теперь достижим из среды — вся изоляция держится на дисциплине адресов (п.4, риск 2).
3. **Состояние песка — частично живое**: backend/daemon Up (на образах `ai-harness-*:latest`,
   `DAEMON_FAKE_RUNNER=1`), postgres/litellm отсутствуют (backend отвечает 500), тома
   `harness-ah293_pgdata/_bridge` с засеянной базой на месте, сеть на месте; образы
   `harness-ah293-*` раунда 3 удалены.

## 2. №19 — подъём стенда (сценарий A — штатный; B — если реестр-чистка сняла контейнеры)

**Сценарий A (текущее состояние: backend/daemon живы):** поднять ТОЛЬКО отсутствующие
postgres+litellm скриптом `bash .harness/plans/AH-293/qa/round3_setup.sh` (его `run_if_absent`
пропускает существующие backend/daemon, создаёт postgres на томе `pgdata` и litellm на томе
`bridge`, дождётся healthy, проверит backend healthz, напечатает состояние БД и pipeline-status).
НЕ запускать голый `HARNESS_SANDBOX_PROJECT=harness-ah293 scripts/sandbox.sh up` (факт 1).
Ожидание: postgres healthy → backend healthz 200 (backend перестаёт отдавать 500) →
`GET http://127.0.0.1:8000/api/v1/pipeline-status` (через форвардер) → **200, `paused=false`,
`daemonAlive=true`, `activeRuns=0`** (тихий базлайн qa_report v2; первый тик демона ≤30 с
доиграет хвосты очереди песка — ждать `activeRuns=0` после тика).

**Сценарий B (контейнеров backend/daemon нет к началу раунда):** полный рецепт
dev_report_v4 «Стенд»: `sandbox.sh up` (поднимет postgres+litellm) → `docker rename`
созданных-but-Created backend/daemon в `*-stale` (rm запрещён политикой) → `docker run`
backend и daemon с хост-путями монтов и сетевыми алиасами `backend`/`daemon` (полные команды
— dev_report_v4, блок кода). Образы: `ai-harness-backend:latest` / `ai-harness-daemon:latest`
(образы `harness-ah293-*` удалены; работоспособность `ai-harness-*:latest` на этой роли
подтверждена — на них живут текущие контейнеры и оракул dev).

**Контроль образа песка (обязательный шаг обоих сценариев):** `curl -s -X POST
-H 'Content-Type: application/json' -d 'broken' http://127.0.0.1:8000/api/v1/pipeline-pause`
→ ожидаемо **422** (маршрут существует, тело невалидно — мутации НЕТ). Ответ **404** = образ
собран раньше pause-эндпоинтов → пересобрать образы из worktree (практика раунда 3) и
повторить контроль; на неподтверждённом образе №20 не начинать.

**Маршрут e2e целиком:** `node qa/port8000-forward.mjs` фоном (:8000→песок, цель по
умолчанию `host.docker.internal:24000` — qa/port8000-forward.mjs:18-19) → `npm run build`
+ `USE_PREVIEW=1 npm run preview` (:4173) → `GET :4173/api/v1/pipeline-status` → 200,
`paused=false`. Созданные контейнеры и переиспользуемый стек `harness-ah293` —
`resource_register`.

## 3. №20–№23 — без изменений по qa_prep_v2

| № | Пункт | Ожидаемый результат |
|---|---|---|
| 20 | Контрольный перепрогон `pipeline-button.spec.ts` на песке (`PLAYWRIGHT_BASE_URL=http://localhost:4173 USE_PREVIEW=1`) | **13 passed / 13**, включая оба диалоговых мок-теста spec:159 и spec:187 (фикс `47f36cc`) |
| 21 | Стабильность: `--grep «мок» --repeat-each=5` | **10 passed / 10**, ни одного `Expected "running", Received "paused"` (оракул флака qa_report v2) |
| 22 | Смоук остальных 8 e2e-файлов на песке | **35 passed / 11 failed** — все 11 известные (данные dev-БД, story-dnd 400 — AH-304); новая падающая спека = регресс дельты → находка QA |
| 23 | Гейты и контроль мутаций: `npm test` (vitest), флаг песка после e2e, изоляция | vitest **150 passed / 20 файлов** (27 it `pipelineButton.test.tsx`); GET pipeline-status песка после прогона → `paused=false` (afterAll-restore spec:51-62 сработал) |

## 4. №24 — real-smoke живого стенда и снос песка (актуализирован)

1. До работ: `GET http://host.docker.internal:8000/api/v1/pipeline-status` → 200,
   `paused=false` (= базлайну qa_report v2 и пробе подготовки 13.12); `host.docker.internal:8088`
   → 200. **Только GET.** Базлайн сохранять в `qa/probes/` (как 18_live_baseline.json раунда 2).
2. После всех прогонов №20–№23: те же два GET → 200 и `paused=false` — живой стек не мутирован.
   `activeRuns` живого стека может быть любым (живой демон ведёт сторонние задачи) — сверять
   200 и флаг паузы, не число прогонов.
3. Снос песка: `docker stop` + `docker rm` по каждому контейнеру песка и `docker network rm`
   (практика qa_report v2; если хук политики отклонит — оставить зарегистрированными,
   уборку сделает демон по реестру). **Тома `harness-ah293_*` руками НЕ удалять** — по
   реестру qa_resource (демон снимет при закрытии); `sandbox.sh down` не использовать:
   он выполняет `down -v` и удалил бы тома с засеянной базой (решение о томах — не у QA).

## 5. Дисциплина адресов (критично в раунде 4)

| Цель | Адрес из среды агента | Операции |
|---|---|---|
| Песок (API) | `127.0.0.1:8000` (форвардер) или `host.docker.internal:24000` | любые, включая мутации e2e |
| Песок (postgres) | `127.0.0.1:24333` / `docker exec harness-ah293-postgres` | пробы/psql |
| **Живой стек** | **`host.docker.internal:8000` / `:8088`** | **только GET (real-smoke №24)** |
| localhost:8000 в среде агента | форвардер песка | никогда не адресует живой стек |

## 6. Риски и оговорки

1. afterAll-restore спеки (spec:51-62) обязан вернуть `paused=false` — контроль в №23 (риск №3 досье).
2. Живой стек жив и достижим — мутации адресовать только на песок (таблица п.5); любой
   не-GET на `host.docker.internal:8000` запрещён.
3. Образ песка `ai-harness-*:latest` может не содержать pause-эндпоинтов (собран не из ветки)
   — контроль 422-пробой в №19; fallback — пересборка из worktree.
4. `sandbox.sh up` в сценарии A не использовать (mounts denied + конфликт имён с живыми
   контейнерами); в сценарии B — только по рецепту с rename stale.
5. preview до старта форвардера шумит `ECONNREFUSED :8000` — известное, перехватывается
   beforeAll/afterAll спеки.
6. Первый тик демона песка (≤30 с после подъёма postgres) может доиграть хвосты очереди —
   базлайн `activeRuns=0` снимать ПОСЛЕ тика.

## 7. Критерии вердикта (как в qa_prep_v2)

Падение №20–№22 с НОВЫМ симптомом = дефект поставки: вписать точный текст ассерта в пункт
и вернуть задачу «В работе». Успех 13/13 + смоук без новых падений + чистые гейты (№23) +
real-smoke без деградации живого стека (№24) = **VERIFIED → done**.
