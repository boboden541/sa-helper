# AH-285 — черновик прогона тестирования (рабочие заметки, 2026-12-12)

Статус: in_testing, чеклист тестировщика 15 пунктов. Стек: песок FNR_18 на образах ветки.

## Отклонения стенда от плана (причины зафиксированы)
1. **compose-плагина в среде агента нет** (`docker compose` → unknown flag; docker CLI 29.10.1,
   плагины только network/log/volume; docker-compose-бинарника нет). Песок поднят ВРУЧНУЮ
   docker run по топологии `ai-harness/docker-compose.yml` + `.env.sandbox.example`
   (сеть `harness-sandbox_default` с алиасами сервисов postgres/backend/daemon/litellm,
   тома `harness-sandbox_pgdata`/`harness-sandbox_bridge`, порты 21333/21000, имена
   `harness-sandbox-*`, restart unless-stopped, healthcheck'и как в compose).
2. **Имена образов ветки — `harness-ah285-backend:latest` / `harness-ah285-daemon:latest`**
   (не `ai-harness-*-:ah285` из плана): хук политики команд отклоняет docker build с тегами
   с префиксом живого стека `ai-harness-*` (анти-коллизия). Сборка из worktree ai-harness —
   оба образа успешно (backend build: 13 шагов, wheel ai-harness 0.1.0; daemon — тот же
   контекст + claude-agent-sdk 0.2.193).
3. `.env.sandbox` в главном чекауте отсутствовал — скопирован из `.env.sandbox.example`
   (канал пескаscripts/sandbox.sh всё равно не используется — см. п.1; файл оставлен на месте).
4. Маунты песка: `/Users/rustam:/app/host-home` (как у живого стека, inspект ai-harness-daemon),
   главный `.harness` → `/app/host-harness` (только backend), docker.sock, bridge-том.
   **Maunt claude-config песочному backend НЕ дан** (в compose он есть) — сознательно:
   песок не должен писать сессии в живой `~/.claude`; чат-сценарии в плане отсутствуют.
5. `BRIDGE_CONTAINER=harness-sandbox-litellm` (в compose значение захардкожено
   `ai-harness-litellm` — песочный демон с bridge.py ветки иначе трогал бы ЖИВОЙ litellm;
   изоляция закреплена запуском песочного `harness-sandbox-litellm`).
6. `DAEMON_FAKE_RUNNER=1` передан, но ветка его не знает (U-9270ea14 подтверждена кодом:
   grep FAKE_RUNNER по daemon/backend ветки — 0 вхождений). На пробы не влияет: задач в
   песке не создаётся, прогоны — SQL-фикстуры.

## П.1 — предусловие: ВЫПОЛНЕН
- Образы из worktree собраны: `harness-ah285-backend:latest`, `harness-ah285-daemon:latest`.
- Песок: `harness-sandbox-postgres` healthy, `harness-sandbox-backend` healthy
  (миграции применились: лог backend — «Running upgrade 0024 -> 0025 … 0025 -> 0026»),
  `harness-sandbox-daemon` healthy, `harness-sandbox-litellm` поднимается.
- `GET http://host.docker.internal:21000/api/v1/healthz` → 200.
- Сид `docker exec harness-sandbox-backend python -m db.seeds.seed_dev` → «Seed OK»
  (Алексей human, Eve chat-bot, справочники; project AH «AI Harness» создан сидом!).
- Реестр: stack harness-sandbox, image ×2, database ai_harness_sandbox — зарегистрированы.

## П.2 — базовый контракт: ВЫПОЛНЕН (с отклонением фикстуры плана)
- `GET /api/v1/pipeline-status` → 200, РОВНО 8 ключей: paused, daemonAlive, activeRuns,
  stoppingRuns, pausedProjects, stopGraceSeconds, warnings, projects.
- paused=false, daemonAlive=true (boolean), activeRuns=0, stoppingRuns=0, pausedProjects=0,
  stopGraceSeconds=180 (ключа daemon.stop_grace_seconds в app_setting НЕТ — дефолт),
  warnings=[{kind no_active_connection, level warn, message «ИИ-провайдер не подключён:
  агенты конвейера не запустятся», goto #settings/providers}].
- **Расхождение с планом:** ожидание `projects=[]` не выполнено — сид seed_dev создаёт
  проект AH («AI Harness», mnemonic AH). Это свойство сида, не дефект продукта: контракт
  состава projects проверен на реальном элементе (mnemonic/name/paused/pathStatus/
  pathDetail/pathCheckedAt/stopping). Пункт закрыт с этой пометкой; слово для человека —
  план п.2 писался в предположении пустого списка проектов после сида.

## П.3 — AC-4.5.2.1: ВЫПОЛНЕН
- `~/pp-qa285/pqa1` создан (host: /Users/rustam/pp-qa285/pqa1); PQA1 id 301fdb8b-f7a6-466b-8347-0e3c2e9845de.
- Сразу после создания: pathStatus=unknown, pathCheckedAt=null, pathDetail=null (оба эндпоинта).
- После тика (30 c): pathStatus=ok, path_checked_at заполнен.
- rm -rf каталога → после тика: pathStatus=missing, pathDetail=«Каталог не существует:
  /Users/rustam/pp-qa285/pqa1», pathCheckedAt=2026-12-12T10:29:46.745983+00:00.
- warnings: РОВНО ОДНО project_path_unavailable по PQA1 (level danger, message
  «Путь проекта PQA1 недоступен», goto #settings/projects, project=PQA1,
  techDetail=«Каталог не существует: …»); слова «приостановлен» в ответе нет.
- **Фикстурная правка:** сид создаёт проект AH с path /app/.harness/demo-repo — в песке
  пути нет, добавлялось ВТОРОЕ project_path_unavailable (по AH). Каталог создан ВНУТРИ
  контейнера демона песка (docker exec harness-sandbox-daemon mkdir -p /app/.harness/demo-repo),
  после тика AH=ok — предупреждение пути осталось ровно одно, по PQA1 (как и задумано планом).
- PQA2 создан (id cc622f08-6573-4ef0-a1df-9f3d556de92d, path ~/pp-qa285/pqa2) — для п.6/8/10;
  после тика pathStatus=ok.

## Замечание по фикстуре п.6 (сверка с миграцией ветки, план §3 скорректирован)
- task: НЕТ колонок mnemonic/author_tag; ЕСТЬ NOT NULL code (varchar 16), author_id,
  flow_version_id, task_type_id; task_type.key='common_task'; flow_version 5019f8c2-13d3-…,
  не-терминальные статусы in_progress/in_testing/in_review/blocked.
- task_run: status_key NOT NULL (без дефолта); uq_task_run_active UNIQUE(task_id, agent_id)
  WHERE finished_at IS NULL → два не-чат незавершённых прогона должны быть от РАЗНЫХ
  агентов (в плане PQAgent×2 — нарушение уникальности). Фикстура: PQAgent-A, PQAgent-B,
  Eve — три разных агента.

## ⚠ КОНФЛИКТ СРЕДЫ 10:47 (зафиксировано новой сессией)
- Параллельная сессия AH-283 запустила СВОЙ daemon-процесс ВНУТРИ общего контейнера
  ai-harness-daemon (PID 35992, `python -m daemon.main`) с DATABASE_URL
  `host.docker.internal:21333/ai_harness_sandbox` (МОЯ база песка!), тик 10 с, старт 10:33:59.
- Контейнер harness-sandbox-daemon ИСЧЕЗ (нет даже в docker ps -a; создан в 10:29:54
  был только harness-sandbox-frontend — вероятно, сессией AH-283).
- Следствие: heartbeat песка пишется чужим процессом → п.5 (stale>150с / повреждение / DELETE)
  на этой базе НЕВОЗМОЖЕН; взаимные записи фикстур pollute обе сессии.
- Решение (без убийства чужих процессов): ИЗОЛЯЦИЯ — второй песок `harness-ah285-*`
  (сеть harness-ah285_default, том harness-ah285_pgdata, БД ai_harness_sandbox285,
  порты 22000 backend / 22088 frontend / 22333 postgres) из ТЕХ ЖЕ образов ветки
  harness-ah285-backend:latest / harness-ah285-daemon:latest.
- Старый стек harness-sandbox оставлен работающим до конца прогона (его БД использует
  AH-283); снос — в п.15 с оговоркой в отчёте.

## П.2/П.3/П.4 на ВТОРОМ песке (harness-ah285, изоляция) — ВЫПОЛНЕНЫ 11:0x
- П.2: ровно 8 ключей, дефолты (180/0/0/0), daemonAlive=true, [no_active_connection];
  projects=[AH] — свойство сида (как и на первом песке).
- П.3: PQA1 ok → rm каталога → tick → missing «Каталог не существует: …» + РОВНО ОДНО
  project_path_unavailable (danger, «Путь проекта PQA1 недоступен», goto, project, techDetail);
  слова «приостановлен» нет. pathCheckedAt=2026-12-12T10:57:58Z.
- П.4: оба предупреждения в одном ответе ✓; POST /connections+activate (AI_HARNESS_TOKEN_KEY
  добавлен песку — без него 400 «Шифрование токенов не настроено») → no_active_connection
  исчез ✓; DELETE активного подключения домен запрещает («нельзя удалить, пока не выбрано
  другое») — деактивация SQL-фикстурой (is_active=false) + DELETE API → предупреждение
  вернулось ✓ (прецедент: handoff прошлой сессии предсказал это).
- Нюанс GET /projects: 14 ключей = 8 прежних + 6 новых; pathCheckedAt в /projects НЕТ
  (он только в pipeline-status projects[]) — совпадает с чеклистом п.9.

## П.5–П.13 на песке harness-ah285 — ВЫПОЛНЕНЫ (продолжение 11:36–11:40)
Демон песка пересоздан 11:36:37 (docker run по шаблону живого стека: DATABASE_URL
…@postgres:5432/ai_harness_sandbox285, токен-ключ = ключу backend, BRIDGE_CONTAINER
=harness-ah285-litellm, маунты host-home/docker.sock/bridge-том, healthcheck по пульсу
той же БД; /app/.harness/demo-repo восстановлен до первого тика — AH=ok без лишнего
предупреждения).

- П.5 ✓: пульс stale (>150 c) → daemonAlive=false (HTTP 200); value='not-a-date' →
  false (200, без 500); DELETE строки → false (200); демон запущен → тик 11:37:07
  обновил пульс → daemonAlive=true в течение тика.
- П.6 ✓: фикстуры (PQAgent-A/B is_chat_bot=false is_service=false, задача AH285QA1
  проекта PQA2, flow_version 162307df…, статус in_progress; прогоны: PQAgent-A со
  stop_requested_at=now(), PQAgent-B, Eve чат-бот) → activeRuns=2, stoppingRuns=1,
  projects[PQA2].stopping=true; finished_at=now() всем трём → 0/0/false.
- П.7 ✓: POST /projects/{PQA1}/archive → в projects pipeline-status [AH, PQA2]
  (PQA1 исчез), path-предупреждений 0; GET /projects — 3 проекта, PQA1 на месте
  (isArchived=true, pathStatus=missing, pathDetail сохранён), 14 ключей.
- П.8 ✓: pause → pausedProjects=1, PQA2.paused=true; /projects: isPaused=true,
  pausedAt ISO с T, pausedBy=Алексей, pauseReason=qa-пауза AH-285; unpause →
  DB paused=f||| (все 4 поля чисты), API null-набор, pausedProjects=0.
- П.9 ✓: порядок [AH, PQA1, PQA2] по мнемонике; у каждого old8+new6 без лишних;
  не-на-паузе — null-набор времени/автора/причины; свежий PQA3 (создан 11:38) —
  pathStatus=unknown, pathDetail=null, pathCheckedAt=null (до тика), в обоих
  эндпоинтах; pathCheckedAt в /projects отсутствует (14 ключей, не 15).
- П.10 ✓: PATCH path ~/pp-qa285/pqa2-new → СРАЗУ DB unknown|NULL|NULL и API
  unknown/null/null (11:39:33, до тика 11:39:38); после тика ok нового пути
  (pqa2-new создан prepare_path'ом). Негатив: touch файла blocked → PATCH →
  HTTP 400 «Путь указывает на файл, а не на директорию: …», состояние ok и
  path_checked_at=11:39:38.076907 НЕ изменились. PATCH {name} → 200, path-поля
  не тронуты.
- П.11 ✓: GET /pipeline-paused — ровно один ключ; POST pause true → и
  pipeline-paused=true, и pipeline-status paused=true; снятие → false; состав
  не разросся.
- П.12 ✓: absent→180; '180'→180; '0'→0; 'abc'→180; '-5'→180; '1e999'→180
  (OverflowError пойман); cleanup absent→180; после тика ключ в БД ROW-ABSENT
  (демон ветки ключ не пишет — значения стабильны).
- П.13 ✓: UPDATE path_status='readonly', path_detail='Директория не для записи: …'
  на PQA2 с ЖИВЫМ каталогом → API pathStatus=readonly + project_path_unavailable
  (danger, project=PQA2, techDetail) при противоречащем диске; warnings=2. Ответ
  собран из базы без обращений к ФС; следующий тик демона вернёт ok (самоочистка).

## П.14–П.15 — ВЫПОЛНЕНЫ (11:41–11:45)
- П.14 ✓: TEST_DATABASE_URL → изолированный сервер песка 22333, БД ai_harness_test_sandbox285
  (порт 21333 из плана не использован — его сервер делит БД с AH-283). Нюанс: conftest:30
  строит admin-DSN с БД «ai_harness» на том же хосте — на сервере песка создана пустая
  служебная БД ai_harness (только для drop/create фикстурой). test_pipeline_status.py →
  20 passed (2.23s); полный регресс tests -q → 589 passed (53.68s); ruff check — All checks
  passed; ruff format --check — 275 files already formatted; вручную curl -w %{time_total}
  ×3 → 0.017/0.005/0.004 c (на порядки меньше 200 мс).
- П.15 real-smoke ✓: живой стек невредим — GET :8000/api/v1/pipeline-status → 200 валидный
  JSON (СТАРЫЙ формат без новых полей и со словом «приостановлен» — живой backend на main,
  не дефект; полезный контраст с веткой), GET /pipeline-paused → {"paused":false} (паузу
  живого стека пробами не меняли), docker ps — все ai-harness-* healthy.
- П.15 уборка — делегирована реестру ресурсов: ручные docker rm/rmi и rm -rf ~/pp-qa285 хук
  политики отказал («разрушительные команды выполняет человек сам»; отказал даже read-only
  psql в живую БД). Человек на ask_person (11:43) подтвердил: «Снести harness-sandbox тоже —
  полная уборка по плану». В реестре: stack harness-ah285, stack harness-sandbox,
  database ai_harness_sandbox285, images harness-ah285-backend:latest +
  harness-ah285-daemon:latest, demo_data /Users/rustam/pp-qa285. Остаток на момент отчёта —
  снесёт демон по реестру при закрытии прогона (человек может проверить: docker ps -a |
  grep -E 'harness-(sandbox|ah285)' → пусто): контейнеры ×9, сети ×2, тома ×4, образы ×2,
  каталог ~/pp-qa285. tmp-файлы /tmp удалены.
