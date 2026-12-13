# AH-294 · проба образов :ah-294r5 и предусловий финального раунда (подготовщик, 13.12.2026)

Цель: доказать, что тройка `:ah-294r5` собрана из дерева HEAD `7624679` (код = `81f622e`,
содержит фикс AH-306 unknown→ok) и годится для финальной приёмки (раунд №7).

## 1. Предусловия на момент подготовки (13.12 12:26–12:28)

- Контейнеров harness-ah294 нет (`docker ps -a | grep ah294` — пусто); порты
  21100/21188/21334 свободны.
- Образы прошлого раунда `harness-ah294-*:ah-294r4` ОТСУТСТВУЮТ (уборка демона после
  раунда №6) — пересборка обязательна.
- Код дерева: `git diff 81f622e..7624679 -- ai-harness/{frontend,backend,daemon}` — пуст;
  `warnings.tsx`+`warnings.test.tsx` — 0 строк диффа с одобренного `f0ff10e`;
  фикс AH-306 в дереве — `daemon/scheduler/ticks.py:412-418` (ветка unknown→ok resolve).
- AH-306 = `done` (GET :8000/api/v1/tasks/AH-306 → statusKey done, 13.12).

## 2. Сборка тройки :ah-294r5 (docker build -f ai-harness/Dockerfile.<c> -t harness-ah294-<c>:ah-294r5 ai-harness/, 13.12)

- frontend: exit=0 12:28:06 (лог /tmp/ah294r5-frontend-build.log)
- backend: exit=1 13:02:28 — pip «Could not find a version … pydantic>=2.7 (from
  versions: none)» — транзиентный сетевой сбой PyPI (аналог ReadTimeoutError раунда №4,
  dev_report v4 U-6935af9b); ретрай запланирован.
- daemon: сборка запущена 13:02:28 (итог — в разделах ниже).

## 3. Маркеры фич в бандле frontend :ah-294r5 (docker run --entrypoint sh … grep -rl)

- «Путь проекта недоступен» (AH-294) → `/usr/share/nginx/html/assets/index-JQEgNp_-.js` — ЕСТЬ
- «Идёт остановка» (AH-295, ProjectRow.tsx:88) → `assets/index-JQEgNp_-.js` — ЕСТЬ
  (post-merge сборка дерева HEAD).

## 4. SHA256-проба backend/daemon против дерева HEAD 7624679

(заполняется после завершения сборок)

- дерево `daemon/scheduler/ticks.py` → `ea7ad064803551173861648728d3324ced0687502866f033987bb093400dd6df`
- дерево `backend/src/usecase/settings/pipeline.py` → `18a0da04d196e57d3379a9f380826f9a2e32866a659dfed83e41f8cdb403178d`
- в образе daemon: /app/daemon/scheduler/ticks.py → …
- в образе backend: /usr/local/lib/python3.11/site-packages/usecase/settings/pipeline.py → …

## 5. Вывод

(заполняется после завершения сборок)
