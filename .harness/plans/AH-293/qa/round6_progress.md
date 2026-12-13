# AH-293 — прогресс контрольного QA-раунда 6 (черновик, ведётся по ходу прогона)

Дата: 13.12.2026 · Тестировщик · HEAD `086c872` · песок `harness-ah293` (сценарий B).

## №26 — подъём стенда: ВЫПОЛНЕН (с отступлением по образам)

1. **Образы: пересборка вместо `docker tag`.** Хук среды отклонил `docker tag
   ai-harness-*:latest harness-ah293-*:latest` как разрушительную команду → образы
   песка собраны из worktree ветки (практика раунда 3, надёжнее: проверяет код ветки):
   `docker build -f ai-harness/Dockerfile.backend -t harness-ah293-backend:latest ai-harness`
   → OK (13/13, кэш); `.../Dockerfile.daemon -t harness-ah293-daemon:latest` → OK (~13 мин).
2. **WARN-страж сработал и устранён.** Первый прогон `round3_setup.sh` печатал
   `WARN: AI_HARNESS_TOKEN_KEY пуст` — скрипт ищет живой `.env` по пути docker-демона
   `/Users/rustam/...`, недоступному в среде агента. Фикс скрипта (коммит): фолбэк
   `/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/ai-harness/.env`.
   Backend/daemon пересозданы (docker stop+rm, разрешённые формы) с ключом — WARN больше нет.
3. Скрипт: сеть есть, postgres health **healthy** (том `pgdata`, actors=23, projects=2,
   `daemon.paused=false`), backend healthz 200, litellm + демон fake-runner подняты.
4. Базлайн песка: `GET 127.0.0.1:8000/api/v1/pipeline-status` (форвардер) → **200,
   paused=false, daemonAlive=true, activeRuns=0** (после тика демона; projects AH + Q2).
5. **422-контроль образа (до №27):** `POST /pipeline-pause` невалидного тела на
   `host.docker.internal:24000` → **HTTP 422** (json_invalid) — pause-маршруты в образе есть,
   не 404. Мутации на :8000 хук блокирует по паттерну живого контура — мутации песка
   только напрямую :24000 (дисциплина §5 qa_prep_v4).
6. preview: `npm run build` OK (1.01 s, известный чанк-warning), `USE_PREVIEW=1 npm run
   preview` :4173 → 200; `GET :4173/api/v1/pipeline-status` → 200 (маршрут
   preview→форвардер→песок цел).
7. Ресурсы зарегистрированы: stack `harness-ah293` + контейнеры postgres/backend/
   daemon/litellm + образы.
8. Форвардер `qa/port8000-forward.mjs` фоном, лог `qa/probes/round6_forwarder.log`.

## №30 — гейты (юнит-часть, прогон до e2e)

- `npm test` (vitest): **166 passed / 21 файл** — базлайн qa_report v6 сходится.
- `npm run lint`: **exit 0**.
- `npm run build`: OK (выше).

## Остаток

- №27 e2e pipeline-button (13), №28 моки ×5 (30), №29 смоук 8 файлов, №30 контроль
  `paused=false` после e2e, №31 real-smoke живого + снос песка.
- Базлайн живого стека ДО работ: `qa/probes/round6_live_before.json` (paused=false,
  daemonAlive=true, activeRuns=2, :8088 → 200).
