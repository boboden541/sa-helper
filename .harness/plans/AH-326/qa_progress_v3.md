# AH-326 — ход тестирования цикла 3 (qa_progress_v3, обновляется по ходу)

Дата: 16.12.2026 · Тестировщик · Цель: перепроверка НАХОДКА-1 на коде доработки v2
(фикс c519099 — cwd составителя force-документа = host_to_container(task_repo_root(...))).

## План цикла (qa_prep_v2.md)
№15 песок v2 + маркер → №16 НАХОДКА-1 на ~-пути (главный) → №17 краевые ветки
force-пути (абсолютный путь / п.9 путь-файл / п.10 пустой путь) → №18 приём-путь +
лимит 20000 + негатив п.2 → №8 состав документа (4 факта + «открытых пунктов нет»)
→ №19 автотесты (25 passed + полный регресс + ruff) → №20 real-smoke + уборка.

## Выполнено (контрольная точка 2)

- **№15 ЗАКРЫТ.** Образ пересобран (20:45:34 UTC, ID 19eafdffc922), маркер v2
  `host_to_container(task_repo_root` = 1 В ОБРАЗЕ и в работающем контейнере
  демона; стек поднят скриптом /tmp/ah326_sandbox_up.sh (4 контейнера Up);
  GET :21200/api/v1/healthz → {"status":"ok"}; DAEMON_FAKE_RUNNER=1 в логе
  демона; daemon.tick_seconds=5. resource_register: stack harness-ah326,
  том harness-ah326_pgdata, образ, demo_data ~/ah326-proj (обновлены/записаны).
- БД песка пережила циклы: проекты AHR (~/ah326-proj), AHRB (~/ah326-ro),
  AHRN (~/ah326-empty), AHRX (/app/host-home/ah326-abs); daemon.paused=false,
  НИ ОДИН проект не в паузе (урок qa_progress); фон — 9 handoff-записей
  25176 зн. (негатив-фон «versions не растут вне остановок»).
- POST-маршрута чеклиста в API нет (только GET/PUT, PUT заменяет список
  целиком) — прогресс доставляется checklist_updates финального отчёта,
  контрольные точки — этим файлом (вывод подтверждает ход цикла 2).
- №19 частично: стоп-стек 25 passed (8.80с); ruff clean; полный регресс — фон.

## Выполнено (контрольная точка 1)

- Дерево ветки: HEAD 21864b9, продукт c519099 в истории; stops.py:225 содержит
  `cwd = host_to_container(task_repo_root(project.path, task.repo_path))` —
  дельта v2 на месте (git log: ec444ca RED → c519099 fix → c4769ed changelog).
- **№19 частично: стоп-стек 25 passed (8.80с)** — test_force_stop_handoff +
  test_handoff_document + test_tick_stops (24 цикла 2 + новый
  test_force_stop_handoff_cwd_converted_to_container_path). Полный регресс
  tests/daemon tests/backend запущен фоном. ruff check (stops.py, тест) —
  All checks passed.
- Старый образ harness-ah326-daemon:ah-326 (19:06:26 UTC) — STALE (до RED
  19:51): пересборка из дерева ветки запущена фоном (docker build -f
  Dockerfile.daemon, контекст — контейнерный путь worktree).
- Контейнеры песка отсутствуют (убраны демоном по реестру в конце цикла 2);
  тома harness-ah326_pgdata / harness-ah326_ai_harness_bridge и демо-каталоги
  ~/ah326-proj, ~/ah326-abs, ~/ah326-ro УЦЕЛЕЛИ. Скрипт-реплика
  /tmp/ah326_sandbox_up.sh на месте.
