# AH-294 · проба образов :ah-294r3 и статуса AH-306 (подготовщик, 13.12.2026)

Цель: доказать, что тройка `:ah-294r3` собрана из дерева HEAD 97bc4bd (код = merge 2aa74b8)
и годится для раунда №18; зафиксировать статус AH-306 на момент подготовки.

## 1. Инвентарь образов (docker images, 13.12)

- `ai-harness-backend:ah-294r3` ID=92e1cd8b0154 Created=2026-12-13 10:04:13 UTC
- `ai-harness-frontend:ah-294r3` ID=2dccae9c94f0 Created=2026-12-13 10:01:03 UTC
- `ai-harness-daemon:ah-294r3` ID=f3250d22eb21 Created=2026-12-13 09:34:43 UTC (ID совпадает с daemon:ah-294r2 — пересборка из того же дерева взята кэшем сборки)
- контроль: `frontend:ah-294r2` ID=61b6b5d27584 Created=2026-12-12 14:30:25 — тот же Created, что у `:ah-294` (57f6a394ac74): ретег до-слияного образа 12.12

## 2. Маркеры фич в бандле frontend (docker run --entrypoint sh … grep -rl /usr/share/nginx/html)

- r3 «Путь проекта недоступен» (AH-294) → `/usr/share/nginx/html/assets/index-JQEgNp_-.js` — ЕСТЬ
- r3 «Идёт остановка» (AH-295, ProjectRow.tsx:88) → `assets/index-JQEgNp_-.js` — ЕСТЬ
- r2 «Идёт остановка» → пусто — НЕТ (r2-frontend до-слияная сборка, для HEAD не годится)

## 3. sha256-проба backend/daemon против дерева HEAD 97bc4bd

- дерево `ai-harness/daemon/scheduler/ticks.py` → 2fe883e3db52644b…; в образе r3 `/app/daemon/scheduler/ticks.py` → 2fe883e3db52644b… — СОВПАЛ
- дерево `ai-harness/backend/src/usecase/settings/pipeline.py` → 18a0da04d196e57d…; в образе r3 `/usr/local/lib/python3.11/site-packages/usecase/settings/pipeline.py` → 18a0da04d196e57d… — СОВПАЛ
- r3 backend: `grep -n paused pipeline.py` → строки 20/86/92/99 (ключ daemon.paused, поля paused/pausedProjects — код AH-284) — ЕСТЬ

## 4. AH-306 на момент подготовки (GET http://host.docker.internal:8000/api/v1/tasks/AH-306)

- `"code":"AH-306","title":"Демон: уведомление о пути не снимается после правки (unknown→ok)","priority":"medium","type":"bug","statusKey":"in_testing"`

Вывод: тройка `:ah-294r3` — post-merge сборка HEAD; №18б остаётся условным (AH-306 не
completed), №12 — «ожидает AH-306»; неизвестности U-cc0e6ee8 / U-412a6862 открыты.
Песок на момент подготовки снесён (контейнеров harness-ah294-* нет, порты свободны).
