# AH-300 — журнал проб песка (прицельный перепрогон, 12.12.2026)

Назначение: наблюдаемые доказательства для снятия неизвестности U-938ec4cf и
закрытия пунктов №1–№3 чеклиста тестировщика. Все команды выполнены из среды
агента (worktree AH-300); песок — стек harness-ah300, описанный env-файлом
ai-harness/.env.sandbox ворктри. Код задачи не менялся.

## 1. Причина отказа гейта — путь к scripts/sandbox.sh

- Файл `ai-harness/scripts/sandbox.sh` НЕ существует: каталог ai-harness/scripts/
  содержит acceptance.py, api-sweep.py, backup.sh, dev.py, smoke.py — sandbox.sh
  там нет (ls; потому прошлая ссылка «ai-harness/scripts/sandbox.sh:27» не резолвилась).
- Реальный путь — `scripts/sandbox.sh` в КОРНЕ репозитория, 41 строка, файл
  трекнут git и идентичен в ворктри и главном чекауте (diff пуст).
- Вызовы compose по строкам: `up` — строка 25
  (`docker compose --env-file "$ENV_FILE" -p "$PROJECT" --profile daemon up -d`),
  `down` — строка 30 (`... down -v --remove-orphans`), `ps` — строка 35.

## 2. Образы и стек песка (docker images / docker ps / docker inspect)

- docker images: ai-harness-backend:ah300qa — создан 2026-12-12 20:08:50 UTC;
  ai-harness-daemon:ah300qa — 2026-12-12 20:31:35 UTC.
- Живые теги :latest этой сессией не собирались и не менялись:
  ai-harness-backend:latest 19:31:02, ai-harness-daemon:latest 20:51:30 (12.12).
- docker ps: harness-ah300-backend (образ ai-harness-backend:ah300qa) Up 39 мин
  (healthy), 127.0.0.1:22000->8000; harness-ah300-daemon (ai-harness-daemon:ah300qa)
  Up 39 мин (healthy); harness-ah300-postgres 127.0.0.1:22033->5432;
  harness-ah300-frontend 127.0.0.1:22088->80.
- docker inspect harness-ah300-backend: IMAGE=ai-harness-backend:ah300qa,
  HEALTH=healthy; монтирование ворктри: .../worktrees/AH-300/ai-harness/.harness
  -> /app/host-harness.
- env песка (worktree ai-harness/.env.sandbox): COMPOSE_PROJECT_NAME=harness-ah300;
  порты AH_POSTGRES_PORT=22033, AH_BACKEND_PORT=22000, AH_FRONTEND_PORT=22088;
  AH_BACKEND_IMAGE=ai-harness-backend:ah300qa; AH_DAEMON_IMAGE=ai-harness-daemon:ah300qa;
  DAEMON_FAKE_RUNNER=1; POSTGRES_DB=ai_harness_sandbox. Причина своего префикса
  в комментарии env: устаревший песок AH-292 держит имена harness-sandbox-* и порты 21xxx.

## 3. API песка — http://host.docker.internal:22000/api/v1

- GET /healthz → {"status":"ok"}, http=200.
- POST /auth/login {"name":"Алексей","password":"harness"} →
  {"user":"Алексей","user_type":"human"}, http=200, cookie сессии сохранён.
- DELETE /projects/11111111-2222-3333-4444-555555555555 (без тела, с сессией) →
  {"message":"Проект не найден","techDetail":null}, http=400 — не 404/500 и не
  старый контракт «Удаление невозможно».
- DELETE /projects/a6343cc5-…(EMPTY, существует) без тела →
  {"message":"Для удаления введите мнемонику проекта","techDetail":"confirm=None"},
  http=400; сразу после — GET /projects/{EMPTY}/delete-preview → 200 (проект не
  изменён и не удалён: данные не меняются при отказе валидации).

## 4. БД песка — docker exec harness-ah300-postgres psql -U harness -d ai_harness_sandbox

- alembic_version → 0028. В ветке есть файлы 0027_task_run_project_deleting.py и
  0028_qa_resource_stack_op.py (обе трекнуты git; 0027 IDENTICAL в обоих корнях) —
  схема песка на голове миграций ветки (бэкенд применяет их при старте).
- app_setting daemon:heartbeat = 2026-12-12T21:14:52.798563 при текущем времени
  2026-12-12T21:15:21Z → возраст 29 с (< 150 с — свежий).
- app_setting policy.allowed_commands:05c1d20a-…(DELQA) = ["ls","cat"] —
  тест-данные для будущего зонда №12 (чистка ключа каскадом).
- project: DELQA (05c1d20a-3beb-41ca-a835-c3a5bec0ba3c, paused=f), KEEP
  (53141ef7-38c7-42a8-b32b-51c1e0784dea), EMPTY (a6343cc5-2ae1-4b1b-ad81-4d11282a1049),
  плюс seed-проект AH; пути DELQA/KEEP — .../worktrees/AH-300/qa300-projects/.

## 5. Предпросмотр удаления vs прямой подсчёт БД (пункт №3 чеклиста)

- GET /projects/{DELQA}/delete-preview → 200: counts {tasks:2, openTasks:2, runs:0,
  chronicle:4, psiDocuments:0, relations:1, activeRuns:0}; hasCrossProject=true;
  crossProject.relations: blocked_by, task DELQA-1, otherTask KEEP-1, otherProject
  KEEP, direction incoming; storyChildrenOutside: KEEP-1 — ребёнок истории DELQA-1.
- GET /projects/{EMPTY}/delete-preview → hasCrossProject=false, counts все нули.
- Прямой подсчёт по БД песка (project_id=DELQA): tasks=2, task_run=0, chronicle=4,
  task_comment=1, task_check=0, task_relation=1, checklist=1 — совпадает с counts
  предпросмотра; psiDocuments=0 подтверждён схемой psi_document (ключ story_id):
  записей по истории DELQA нет.
- Задачи DELQA: DELQA-1 «История DELQA: сценарий удаления» (id 39f7fad5-a835-44d0-
  bf7b-2a0baeced78a), DELQA-2 «DELQA задача: удалить меня». KEEP-1 (ab313568-…) имеет
  story_id=39f7fad5-… = id DELQA-1 — межпроектная связь «чужая задача в истории
  удаляемого проекта» на месте (материал для пунктов №7 и №14).

Итог: пункты №1–№3 чеклиста тестировщика закрыты наблюдаемыми пробами;
неизвестность U-938ec4cf снята — канал песка работает: образы :ah300qa собраны,
стек harness-ah300 поднят штатным env, контракт удаления 4.7.3 живой в песке.
