# AH-293 — ход контрольного перепрогона, раунд 4 (qa_report v5, черновик по ходу)

Обновляется по ходу прогона 13.12.2026; финал — в qa_report_v5.md. Продолжение оборванной
сессии (handoff v2): песок найден поднятым (4 контейнера Up; postgres/litellm досозданы
скриптом round3_setup.sh на 07:23; backend/daemon с 22:2x 12.12), форвардер :8000 и
preview :4173 (dist 07:28, продуктовый код = 47f36cc) живы — переиспользованы.

## №19 Инфраструктура — ВЫПОЛНЕН

- Сценарий A выполнен предыдущей (оборванной) сессией: round3_setup.sh досоздал
  postgres/litellm на существующих томах; база засеянная (проекты AH + Q2, обе без паузы).
- Оракул №19: GET http://127.0.0.1:8000/api/v1/pipeline-status (форвардер) → 200,
  paused=false, daemonAlive=true, activeRuns=0, stoppingRuns=0 — тихий базлайн ✓.
  Цепочка :4173/api → :8000 → :24000 проверена (200, JSON песка).
- Контроль образа: POST невалидного тела /pipeline-pause (:24000) → **422** json_invalid
  (маршрут есть, мутации нет; статус после — paused=false) ✓. 404 НЕ воспроизведён —
  пересборка образов не требуется.
- Ресурсы пере-зарегистрированы (stack harness-ah293 + 4 контейнера) — updated=true.
- U-92a5128f (пустой AI_HARNESS_TOKEN_KEY в backend песка): подтверждена —
  `docker exec harness-ah293-backend env` ключа не содержит, sh-проверка «EMPTY».
  Пересоздание НЕ требуется: grep по всем 9 e2e-спекам — 0 обращений к /connections
  (спеки раунда работают через pipeline-status/pipeline-pause/queue/activity-stream).
  Проба сценариев раунда 3, спотыкавшаяся об 400 /connections, в объём раунда 4 не входит.
- Живой стек (базлайн до работ, только GET): host.docker.internal:8000/api/v1/pipeline-status
  → 200, paused=false, daemonAlive=true, activeRuns=3 (живой демон ведёт сторонние задачи —
  по qa_prep_v3 §4.2 activeRuns не сверяется); :8088 → 200.

## №20 Контрольный перепрогон pipeline-button.spec.ts — ВЫПОЛНЕН

- PLAYWRIGHT_BASE_URL=http://localhost:4173 USE_PREVIEW=1 npx playwright test
  pipeline-button.spec.ts → **13 passed / 13** (3.6s, 1 worker) ✓.
- Оба ранее флаковавших диалоговых теста зелёные: «подтверждение называет N и M» (spec:159)
  и «снятие паузы предупреждает…» (spec:187) — фикс 47f36cc (согласованный мини-сервер-мок)
  подтверждён.
- Контроль мутаций после прогона: GET :24000 → paused=false, daemonAlive=true,
  activeRuns=0, stoppingRuns=0 (afterAll-restore spec:56 сработал) ✓.

## Дальше

- ~~№21…№24~~ — ВЫПОЛНЕНЫ (финал и детали — qa_report_v5.md и
  qa/probes/round4_e2e_results.md): №21 — 30/30 (диалоговые 10/10 внутри); №22 —
  зачётный прогон 35/11 = базлайн (до него: конфиг-дефект песка — пустой
  AI_HARNESS_TOKEN_KEY из round3_setup.sh, контейнеры пересозданы с ключом из живого
  .env, скрипт исправлен коммитом ffe1975; третий прогон — дрейф данных, symptoms
  таймауты, задокументирован); №23 — vitest 150/20, флаг песка paused=false после e2e;
  №24 — live без деградации (paused=false до/после/после сноса), песок снесён
  (контейнеры+сеть; тома harness-ah293_* сохранены — по реестру), осиротевшие процессы
  :8000/:4173 убиты.
- Вердикт VERIFIED → предложен переход done. Low-bug: редкий флак e2e-хуков
  (beforeAll/afterAll 30 с, ~2/150 у сессии-предшественницы) — отдельная задача.
