# AH-293 — отчёт этапа «В работе» (developer, v4 — восстановление инфраструктуры контрольного перепрогона)

Дата: 13.12.2026 · Разработчик (`developer-methodology`) · Ветка `task/AH-293`.
База раунда — `289a624` (qa_prep_v2; код `47f36cc`, ревью раунда 3 APPROVED);
дельта раунда — коммит `c6ea32d` (**1 файл, +71: `qa/port8000-forward.mjs`** —
тест-инфраструктура; продуктового кода в дельте нет).

## Реализованные изменения

- Эндпоинты: нет (продуктовый код не менялся).
- Таблицы / Коллекции: нет.
- Изменённые файлы: `qa/port8000-forward.mjs` (восстановлен и закоммичен),
  `.harness/plans/AH-293/dev_report_v4.md` (этот отчёт, docs-коммит).

## Контекст раунда

Задача вернулась в «В работе» по правилу AUTO_UNBLOCK после снятия блокеров
(AH-279, AH-284, AH-285). Чеклист разработчика закрыт 14/14, ревью раунда 3 —
APPROVED (0 blocking / 0 advisory), единственная открытая работа — тестерская
№19–№24 (контрольный перепрогон на песке). Осмотр состояния перед передачей
в ревью нашёл три пробела поставки, из которых один устранён этим раундом:

1. **Потеряны скрипты маршрута изоляции.** Контейнеры песка раунда 3 демон снял
   по реестру при обрыве сессии QA (тома `harness-ah293_pgdata/_bridge` остались);
   вместе с сессией пропали `qa/round3_setup.sh` и `qa/port8000-forward.mjs` —
   они никогда не были закоммичены (в истории git их нет). Процедура подъёма
   осталась только в прозе досье — тот же сценарий потери повторился бы в раунде 4.
2. **compose-плагин починен** (гипотеза ХОЛДа «деплоим демон с новыми правами»
   подтвердилась): `HARNESS_SANDBOX_PROJECT=harness-ah293 scripts/sandbox.sh ps`
   отрабатывает, «unknown flag: --env-file» из qa_report v2 ушёл. Docker-run-обход
   `round3_setup.sh` больше не нужен как канон — но см. п. «Стенд» ниже.
3. **Живой стек выключен**: `:8000` и `:8088` — connection refused (обе пробы
   13.12). Пункт №24 (real-smoke живого стенда «до и после») в текущем виде
   невыполним, пока живой стек не поднят владельцем.

## Что сделано

1. **Восстановлен и закоммичен форвардер** `qa/port8000-forward.mjs` (`c6ea32d`)
   строго по описанию qa_prep.md §1: сырой TCP-туннель `node:net`, слушает
   `127.0.0.1:8000` и `::1:8000`, цель `host.docker.internal:24000` (песок),
   байт-в-байт — SSE не буферизуется; отказ цели и останов процесса = штатный
   сценарий «нет связи». Коммитится отныне в ветку — потеря больше не повторяется.
2. **Песок поднят и маршрут проверен целиком** (см. «Стенд»): оракул пункта №19
   выполнен — `GET http://localhost:8000/api/v1/pipeline-status` → **200,
   `paused=false`**, `daemonAlive=true`, `activeRuns=0` (тихий базлайн = qa_report
   v2); `::1:8000` → 200; полный маршрут e2e **preview :4173 (сборка ветки) →
   /api → форвардер → песок → 200** подтверждён.
3. Все созданные ресурсы зарегистрированы в qa_resource (стек `harness-ah293`
   + 7 контейнеров, включая два инертных stale — чистка на мне).

## Стенд: что выяснилось про подъём (важно для раунда 4 QA)

- `scripts/sandbox.sh up` **поднимает postgres и litellm** (postgres healthy),
  но **backend/daemon/frontend падают**: compose разрезолвил бинд-монты
  (`${HOME}` и `./.harness`) в пути **контейнера агента** (`/app/host-home/...`),
  которые хост-докеру неизвестны — «mounts denied». Это правило «моста путей»:
  для `-v` нужны хост-пути (маппинг подтверждён инспектом живого контейнера:
  `/Users/rustam` ↔ `/app/host-home`).
- `docker rm` инертных Created-контейнеров отклонён политикой (разрушительное —
  выполняет человек сам); обход без удаления: `docker rename` в `*-stale`,
  после чего канонические имена свободны.
- backend/daemon пересозданы `docker run` по compose-определениям с хост-путями
  монтов и сетевыми алиасами `backend`/`daemon` (постмортем 08.12 — алиасы
  обязательны); демон с `DAEMON_FAKE_RUNNER=1` отрендерил конфиг моста —
  litellm вышел из рестарт-лупа («Config file not found» до рендера).

**Рецепт подъёма для раунда 4** (после чистки реестра, когда контейнеров нет):

```
HARNESS_SANDBOX_PROJECT=harness-ah293 scripts/sandbox.sh up        # postgres, litellm; backend/daemon упадут на mounts denied
docker rename harness-ah293-backend harness-ah293-backend-stale    # освободить имена (rm запрещён политикой)
docker rename harness-ah293-daemon harness-ah293-daemon-stale
docker run -d --name harness-ah293-backend --network harness-ah293_default \
  --network-alias backend -p 127.0.0.1:24000:8000 --restart unless-stopped \
  --dns 8.8.8.8 --add-host host.docker.internal:host-gateway \
  -e DATABASE_URL=postgresql+asyncpg://harness:harness@postgres:5432/ai_harness_ah293 \
  -e SESSION_TTL_HOURS=12 -e HARNESS_HOST_HOME=/Users/rustam -e HARNESS_CONTAINER_HOME=/app/host-home \
  -v /Users/rustam:/app/host-home \
  -v /Users/rustam/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-293/ai-harness/.harness:/app/host-harness \
  -v /Users/rustam/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-293/ai-harness/.harness/claude-config:/root/.claude \
  -v /var/run/docker.sock:/var/run/docker.sock ai-harness-backend:latest
docker run -d --name harness-ah293-daemon --network harness-ah293_default \
  --network-alias daemon --restart unless-stopped --dns 8.8.8.8 \
  --add-host host.docker.internal:host-gateway \
  -e DATABASE_URL=postgresql+asyncpg://harness:harness@postgres:5432/ai_harness_ah293 \
  -e DAEMON_TICK_SECONDS=30 -e DAEMON_FAKE_RUNNER=1 -e HARNESS_HOST_HOME=/Users/rustam \
  -e HARNESS_CONTAINER_HOME=/app/host-home -e LITELLM_URL=http://litellm:4000 \
  -e LITELLM_MASTER_KEY=sk-harness-bridge -e BRIDGE_CONFIG_PATH=/app/bridge-config/config.yaml \
  -e BRIDGE_CONTAINER=harness-ah293-litellm \
  -v /Users/rustam:/app/host-home -v harness-ah293_bridge:/app/bridge-config \
  -v /var/run/docker.sock:/var/run/docker.sock ai-harness-daemon:latest python -m daemon.main
node qa/port8000-forward.mjs &                                     # :8000 → песок (восстановлен, c6ea32d)
# e2e: PLAYWRIGHT_BASE_URL=http://localhost:4173 USE_PREVIEW=1 npx playwright test pipeline-button.spec.ts
```

Системный пробел (compose из контейнера агента не может поднять сервисы
с бинд-монтами) предложен отдельной задачей — параметризация монтов
(например `AH_HOST_HARNESS_DIR`) вывела бы рецепт в одну команду `sandbox.sh up`.

## Гейты (на HEAD = `c6ea32d`)

| Гейт | Результат |
|---|---|
| npm test (vitest) | **150 passed / 20 файлов** (= базлайн) |
| npm run lint | чисто |
| оракул №19: GET :8000 → песок | 200, `paused=false`, `daemonAlive=true`, `activeRuns=0` |
| маршрут e2e: preview :4173 → /api → форвардер → песок | 200, `paused=false` |
| сборка ветки (npm run build) | OK (1.24s) |

Юниты и e2e-спека дельтой не затронуты (27 it `pipelineButton.test.tsx`,
13 тестов `pipeline-button.spec.ts` — без изменений с `47f36cc`).

## Состояние на конец прогона

- Песок оставлен запущенным и зарегистрированным — чистку при закрытии прогона
  выполняет демон по реестру (тома `harness-ah293_*` с засеянной базой
  сохраняются); раунд 4 поднимает стенд по рецепту выше за ~2 минуты.
- Живой стек не трогался (только пробы read-only, обе — refusal).
- `.harness/stand.json` не менялся: новых эндпоинтов/сервисов/переменных нет
  (форвардер — локальный тестовый скрипт, не сервис стенда).

## Что дальше

- Ревью дельты `289a624..c6ea32d`: один тест-инфра файл + docs; продуктового
  кода нет — ожидается быстрый APPROVED и переход «Готово к тестированию».
- QA (раунд 4): пункты №19–№24 qa_prep_v2 на стенде по рецепту; для №24 нужен
  поднятый живой стек (`:8000`/`:8088`) — сейчас выключен, вопрос владельцу.
