# AH-285 — план тестирования (этап «Готово к тестированию», qa-prep, 2026-12-12)

Вход: постановка СТ FNR_17 §4.5.2 (канон перенесён в plan.md §2–5), dev_report v1
(коммит `25ee40b`), review_report v1 (APPROVED, blocking 0, advisory 4). Реализация:
`usecase/settings/pipeline.py::status` — сборка ТОЛЬКО из базы ровно 5 запросами
(:35–72), предупреждение пути `project_path_unavailable` (:87–98), `daemon_alive`/
`stop_grace_seconds` — чистые функции `domain/pipeline_state.py` (порог 150 :39,
дефолт грейса 180 :46), новые поля `GET /projects` (`api/controllers/settings/
projects.py:81-87`), сброс состояния пути при правке (`usecase/settings/
projects.py:135-147`). Тестирование на этом статусе НЕ проводится — ниже план для
чеклиста тестировщика (`checklist_kind=tester`, 15 пунктов).

**Задача про конвейер (демон/пауза) — все пробы только в изолированном песке
(СТ FNR_18 §4.3.1), первый пункт — подъём песка, последний — real-smoke.**

## 1. Стенд: песок с кодом ветки AH-285

Инфраструктура песка (FNR-18, merge `de2ea29`) живёт в main; ветка AH-285 от неё
отстаёт (база `726ce73`), поэтому образы ветки собираются из worktree отдельно,
а запуск — штатным песочным каналом главного чекаута:

```bash
# 1) образы ветки AH-285 (из worktree, каталог ai-harness/)
docker build -f Dockerfile.backend -t ai-harness-backend:ah285 .
docker build -f Dockerfile.daemon  -t ai-harness-daemon:ah285  .

# 2) песок на образах ветки (из ГЛАВНОГО чекаута; env-переменные сильнее .env.sandbox)
AH_BACKEND_IMAGE=ai-harness-backend:ah285 AH_DAEMON_IMAGE=ai-harness-daemon:ah285 \
  scripts/sandbox.sh up        # при отсутствии .env.sandbox — скопировать из .env.sandbox.example

# 3) сид: справочники, человек «Алексей», чат-бот Eve, daemon.tick_seconds=30
docker exec harness-sandbox-backend python -m db.seeds.seed_dev
```

| Параметр песка | Значение |
|---|---|
| Backend API | `http://localhost:21000` (с машины стека) / `http://host.docker.internal:21000` (из среды агента) |
| Frontend | `http://localhost:21088` |
| PostgreSQL | контейнер `harness-sandbox-postgres`, порт 21333, база `ai_harness_sandbox` |
| SQL-доступ | `docker exec harness-sandbox-postgres psql -U harness -d ai_harness_sandbox -c "…"` |
| Миграции | применяются сами при старте backend (`Dockerfile.backend` CMD: `alembic upgrade head && uvicorn`) |
| Тик демона | 30 с (`daemon.tick_seconds` из сида); пульс `daemon:heartbeat` пишется каждым тиком |
| Auth | dev-режим по умолчанию (`auth.required=false`): аноним = первый human (Алексей), `api/deps.py:24-46` — логин не нужен |
| Реестр ресурсов | стек `harness-sandbox` зарегистрировать `mcp__harness__resource_register` — уборку сделает демон |

Каналы наблюдения: `GET /api/v1/pipeline-status`, `GET /api/v1/projects`,
`GET /api/v1/pipeline-paused`; SQL по `app_setting` / `project` / `task_run`;
`docker logs harness-sandbox-backend|daemon`. Пути проектов — «как на компьютере»,
`~/…` ≡ `/app/host-home/…` в контейнерах (общий маунт `${HOME}:/app/host-home`).

## 2. Чеклист тестировщика (15 пунктов)

| № | Пункт | Метод |
|---|---|---|
| 1 | Предусловие: песок поднят на образах ветки AH-285 (`ai-harness-backend:ah285`, `ai-harness-daemon:ah285`), контейнеры `harness-sandbox-*` healthy, `GET :21000/api/v1/healthz` → 200, миграции применились; стек зарегистрирован в реестре ресурсов. Все пробы — только в песке | песок |
| 2 | Базовый контракт: после сида `GET /pipeline-status` → 200 и ровно 8 ключей: `paused=false`, `daemonAlive` (boolean), `activeRuns=0`, `stoppingRuns=0`, `pausedProjects=0`, `stopGraceSeconds=180` (ключа `daemon.stop_grace_seconds` ещё нет — дефолт), `warnings` = [no_active_connection], `projects=[]` | песок |
| 3 | AC-4.5.2.1: PQA1 (`path ~/pp-qa285/pqa1`): сразу после создания `unknown`+null; после тика `ok`; удалить каталог `/app/host-home/pp-qa285/pqa1` → после тика `missing`, `pathDetail` «Каталог не существует: …», и в warnings РОВНО ОДНО `project_path_unavailable`: danger, message «Путь проекта PQA1 недоступен» (без слова «приостановлен»), goto `#settings/projects`, project=PQA1, techDetail=деталь | песок |
| 4 | AC-4.5.2.2: на песке без подключений в одном ответе сидят ОБА предупреждения (no_active_connection + project_path_unavailable по PQA1). Создать+активировать подключение (POST /connections → POST /connections/{id}/activate) → no_active_connection исчез, путь остался; убрать подключение → вернулся | песок |
| 5 | AC-4.5.2.3: демон песка работает → `daemonAlive=true`, `daemon:heartbeat` обновляется каждым тиком (~30 с). `docker stop harness-sandbox-daemon`, ждать >150 с → `false`; при остановленном: `value='not-a-date'` → false (200, без 500); DELETE строки пульса → false. Запустить обратно → true в течение тика | песок |
| 6 | AC-4.5.2.4: фикстуры в БД песка (SQL в §3): не-чат агент, задача проекта PQA2, три незавершённых прогона (2 не-чат, у одного `stop_requested_at=now()`; 1 чат-бот Eve) → `activeRuns=2`, `stoppingRuns=1`, `projects[PQA2].stopping=true`; закрыть прогоны → 0/0/false | песок |
| 7 | AC-4.5.2.5: PQA1 (missing) архивировать (POST /projects/{id}/archive) → в `projects` и warnings pipeline-status его больше нет; `GET /projects` ПО-ПРЕЖНЕМУ содержит PQA1 (isArchived=true, поля состояния при нём) — перечень всех сохранён | песок |
| 8 | AC-4.5.2.7: POST /projects/{PQA2 id}/pause {"paused":true,"reason":"qa-пауза AH-285"} → `pausedProjects=1`, projects[PQA2].paused=true; в /projects: isPaused=true, pausedAt (ISO с «T»), pausedBy=«Алексей» (dev-аноним — первый human), pauseReason. Снять паузу → поля снова false/null-набор, pausedProjects=0 (снятие чистит все 4 поля — ck_project_pause_state) | песок |
| 9 | AC-4.5.2.7: состав `GET /projects`: у КАЖДОГО элемента прежние id/name/mnemonic/path/baseBranch/isArchived/description/openCount + 6 новых isPaused/pausedAt/pausedBy/pauseReason/pathStatus/pathDetail; у не-на-паузе — null-набор; порядок по мнемонике; свежесозданный до тика — pathStatus="unknown", pathDetail=null | песок |
| 10 | AC-4.5.2.6: PQA2 с ok+заполненным pathCheckedAt: PATCH {"path":"~/pp-qa285/pqa2-new"} → сразу `unknown`, pathCheckedAt=null, pathDetail=null (до тика), после тика — ok нового пути. Негатив: `touch /app/host-home/pp-qa285/blocked` (файл), PATCH на него → 400 «Путь указывает на файл…», состояние пути НЕ изменилось. PATCH только {"name":…} → ok и время не тронуты | песок |
| 11 | AC-4.5.2.8: `GET /pipeline-paused` → {"paused":false} (ровно один ключ); POST /pipeline-pause {"paused":true,"reason":"qa"} → pipeline-paused=true И в pipeline-status paused=true (одно и то же чтение базы); снять. Состав ответа /pipeline-paused не разросся | песок |
| 12 | AC-4.5.2.9: `daemon.stop_grace_seconds` по шагам (UPDATE + GET после каждого): отсутствует→180; "180"→180; "0"→0; "abc"→180; "-5"→180; "1e999"→180 (OverflowError пойман). Значения стабильны между тиками (демон песка ветки ключ не пишет) | песок |
| 13 | Краевой + «только база»: на проекте с ЖИВЫМ каталогом UPDATE path_status='readonly', path_detail='Директория не для записи: …' → API отдаёт readonly + warning с techDetail, хотя диск говорит иное — ответ собирается из базы, ФС не читается. chmod-readonly демоном не воспроизводится (root, прецедент AH-282 §4.1) — запись состояния здесь фиксатура, писал его шаг 4.2.1 (проверен в AH-282) | песок |
| 14 | AC-4.5.2.10 НФТ+регресс: `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:21333/ai_harness_test_sandbox python -m pytest tests/backend/test_pipeline_status.py -q` (из worktree; conftest сам делает drop/create+миграции+сид) → 20 passed, внутри: ≤6 SQL на 20 проектах под запретом ФС, ≤200 мс на 5 проектах/100 прогонах. Полный регресс `pytest tests -q` → ~589 passed; ruff check/format --check чисто; вручную `curl -w '%{time_total}'` по pipeline-status — на порядки меньше 200 мс | автотесты |
| 15 | Real-smoke и уборка: `scripts/sandbox.sh down` (сносит песок с томами; созданное зарегистрировано в реестре). Живой стек невредим: `GET :8000/api/v1/pipeline-status` → 200 валидный JSON (живой backend ещё на main — новых полей может не быть, это не дефект), `GET :8000/api/v1/pipeline-paused` → {"paused":false} (паузу живого стека пробами не меняли), `docker ps` — ai-harness-* healthy; `docker ps -a | grep harness-sandbox` пусто; каталоги `~/pp-qa285*` удалены; образы `:ah285` сняты (`docker rmi`) | песок+стек |

## 3. SQL фикстур п.6 (БД песка; id — gen_random_uuid())

```sql
-- не-чат агент
INSERT INTO "user" (id, name, user_type, is_chat_bot)
VALUES (gen_random_uuid(), 'PQAgent', 'agent', false);
-- задача проекта PQA2 (тип/статусы — из сида; project_id по mnemonic)
INSERT INTO task (id, project_id, task_type_id, title, mnemonic, status_key, priority, author_tag, description_md)
SELECT gen_random_uuid(), p.id, tt.id, 'QA фикстура AH-285', 'PQA2FIX', s.status_key, 'medium', 'by_human', ''
FROM project p, task_type tt, (SELECT status_key FROM flow_status WHERE is_terminal=false LIMIT 1) s
WHERE p.mnemonic='PQA2' AND tt.name='common_task' LIMIT 1;  -- при расхождении сидов — скорректировать по схеме
-- три незавершённых прогона: 2 не-чат (1 с запросом остановки), 1 чат-бот
INSERT INTO task_run (id, task_id, agent_id, started_at, detail)
SELECT gen_random_uuid(), t.id, u.id, now(), 'AH-285 qa fixture'
FROM task t, "user" u WHERE t.mnemonic='PQA2FIX' AND u.name IN ('PQAgent','PQAgent','Eve');
UPDATE task_run SET stop_requested_at=now()
WHERE detail='AH-285 qa fixture' AND agent_id=(SELECT id FROM "user" WHERE name='PQAgent') 
  AND id=(SELECT min(id) FROM task_run WHERE detail='AH-285 qa fixture');  -- ровно одному не-чат
```

Точный состав колонок сверять с `repository/models/task.py` (task_run) и `core.py`
(user) своей миграции; seat-песка минимальный — допускается INSERT задачи напрямую
без flow-полей, если сид их не даёт. Цель фикстуры: activeRuns=2, stoppingRuns=1.

## 4. Покрытие постановки

AC-4.5.2.1→п.3 (missing+techDetail, текст без «приостановлен»), 4.5.2.2→п.4 (оба
сразу), 4.5.2.3→п.5 (свежий/старый/нет/повреждён), 4.5.2.4→п.6 (чат-бот изолирован
отдельной строкой фикстуры — закрывает и advisory №3 ревью), 4.5.2.5→п.7 (+п.9),
4.5.2.6→п.10 (сброс, отказ правки, правка названия), 4.5.2.7→п.8+п.9 (все 6 полей,
null-набор), 4.5.2.8→п.11, 4.5.2.9→п.12 (0→0 и дефолты), 4.5.2.10→п.14.
«Без диска» — п.3 (состояние меняет демон, не ответ API) + п.13 (база противоречит
диску — API показывает базу) + автотест `_fs_denied` п.14.
Границы (4.2.1 — запись состояний, 5.1.1/5.1.2/5.2.1 — UI) в план НЕ входят.

## 5. Риски и особенности

1. **Root-нюанс** (AH-282 §4.1): readonly живым chmod не воспроизводится — в п.13
   состояние пишется UPDATE; проверяется сторона API (чтение сохранённого), запись —
   зона 4.2.1 (VERIFIED там).
2. **Пульс перезаписывается живым демоном песка** каждые 30 с — подмены п.5 делать
   при остановленном `harness-sandbox-daemon` (или сверять ответ сразу после UPDATE).
3. **AH-286 в main, но НЕ в ветке AH-285**: демон песка не выполняет шаг остановки —
   `stop_requested_at` для п.6 пишется фиксатурой (прецедент AH-286 probe.sh);
   `stop_grace_seconds` веточный демон не пишет и не меняет — значения п.12 стабильны.
4. **Ветка без FNR-18** (база `726ce73`): compose worktree не знает `AH_*`-переменные
   и захардкоженные имена контейнеров конфликтовали бы с живым стеком — образы ветки
   собирать `docker build -t …:ah285` из worktree, песок поднимать только каналом
   главного чекаута (`scripts/sandbox.sh`) с переменными `AH_*_IMAGE`.
5. **Анонимный актор** — первый human в базе (Алексей после сида): pausedBy в п.8
   предсказуем; при логине под другим человеком — автор соответствующий.
6. **Имена демон-мнемоник**: PQA1/PQA2 свободны в чистом песке; не пересекаются с
   живым стеком (своя база), удалять перед сносом не обязательно — том песка
   уничтожается `sandbox.sh down`.
