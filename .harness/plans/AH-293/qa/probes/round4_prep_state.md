# AH-293 — пробы состояния стенда при подготовке раунда 4 (qa_prep_v3)

Дата: 13.12.2026 · Тестировщик-подготовщик. Все пробы READ-ONLY (GET/inspect/ls),
ни одного мутационного вызова, ни одного контейнера не создано и не остановлено.

## 1. Docker-ресурсы песка

- Контейнеры: `harness-ah293-daemon` и `harness-ah293-backend` — **Up ~18 мин**;
  postgres/litellm/frontend песка — **отсутствуют** (нет ни в `docker ps -a`).
- Конфиг backend: image `ai-harness-backend:latest`, порт `127.0.0.1:24000->8000`,
  сеть `harness-ah293_default`, DATABASE_URL `...@postgres:5432/ai_harness_ah293`.
- Конфиг daemon: image `ai-harness-daemon:latest`, `DAEMON_TICK_SECONDS=30`,
  `DAEMON_FAKE_RUNNER=1`, `BRIDGE_CONTAINER=harness-ah293-litellm`, `LITELLM_URL=http://litellm:4000`.
- Лог backend: uvicorn слушает 0.0.0.0:8000, последние `GET /api/v1/pipeline-status → 200 OK`.
- Лог daemon: повторяющийся `socket.gaierror: Name or service not known`
  (нет резолва `postgres`/`litellm` — контейнеров нет).
- Томa `harness-ah293_pgdata` и `harness-ah293_bridge` — **на месте** (засеянная база раундов 2–3).
- Сеть `harness-ah293_default` — на месте (в ней backend и daemon).
- Образы `harness-ah293-*` (сборка раунда 3) — **удалены**; в системе есть
  `ai-harness-backend:latest` / `ai-harness-daemon:latest` — именно на них живут
  текущие backend/daemon (оракул №19 на них dev уже прогонял, dev_report_v4).

## 2. Доступность эндпоинтов (из среды агента)

| Адрес | Результат |
|---|---|
| `http://host.docker.internal:24000/api/v1/pipeline-status` | **HTTP 500** «Internal Server Error» — backend жив, но БД (postgres) отсутствует |
| `http://127.0.0.1:24000/...` | connection refused (порт забинден на хост-стороне, не в netns агента) |
| `http://127.0.0.1:8000/...` (форвардер) | молчит — per-session процесс не запущен |
| `http://127.0.0.1:4173/` (preview) | молчит — per-session процесс не запущен |
| **`http://host.docker.internal:8000/api/v1/pipeline-status`** | **HTTP 200** — ЖИВОЙ СТЕК: `{"paused":false,"daemonAlive":true,"activeRuns":4,"stoppingRuns":0,"pausedProjects":0,"stopGraceSeconds":180,"warnings":[...]}` |
| `http://host.docker.internal:8088/` | **HTTP 200** — живой фронтенд на месте |

Вывод по живому стеку: он **работает**; прежние пробы «connection refused»
(dev_report_v4, review_report_v4, unknown U-0dd7cdc4) били в `localhost:8000`
внутри контейнера агента — а этот порт в среде агента зарезервирован форвардером
песка (per-session, сейчас не запущен). Адрес живого стека из среды агента —
**только `host.docker.internal`**, чем пункт №24 real-smoke исполним.
`daemonAlive` в живом статусе присутствует (в раунде 1 поле отсутствовало —
живой бэкенд обновился; ограничение qa_report v2 «Границы» больше не актуально).
`activeRuns=4` — живой демон ведёт сторонние задачи; базлайн №24 сверяется
по 200 и `paused=false`, не по числу прогонов.

## 3. Якоря маршрута e2e (перепроверены в worktree, HEAD 43eebaf)

- `qa/port8000-forward.mjs:18-19` — цель по умолчанию `host.docker.internal:24000`,
  бинды 127.0.0.1 и ::1 на :8000 (строки 20-24).
- `ai-harness/frontend/e2e/pipeline-button.spec.ts` — ровно 13 `test(`; диалоговые
  мок-тесты на строках :159 («подтверждение называет N и M…») и :187 («снятие паузы
  предупреждает…»); восстановление флага — beforeAll/afterAll :51-62.
- `ai-harness/.env.sandbox` — `AH_BACKEND_PORT=24000`, `AH_POSTGRES_PORT=24333`,
  `DAEMON_FAKE_RUNNER=1` на месте (env песка не потерян).
- `scripts/sandbox.sh:24-26` — `up` выполняет `docker compose ... up -d` для ВСЕХ
  сервисов (аргументов сервисов нет): в текущем состоянии (имена backend/daemon
  заняты живыми контейнерами, бинд-монты в путях контейнера агента) голый
  `sandbox.sh up` для backend/daemon/frontend упадёт — предписание dev_report_v4 «Стенд».
- `.harness/plans/AH-293/qa/round3_setup.sh:22-28` — `run_if_absent`: создаёт только
  отсутствующие контейнеры, существующие пропускает → безопасно дополняет текущий
  частично-живой песок (postgres+litellm), не трогая работающие backend/daemon.
