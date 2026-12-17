# AH-326 — план тестирования (qa_prep, статус «Готово к тестированию»)

Дата: 16.12.2026 · Тестировщик-подготовщик (агент) · Вход: постановка AH-326
(воспроизведение в песке FNR_18 16.12.2026: пауза проекта PSIA закрыла прогон
Разработчика PSIA-1 — документа ни файлом, ни записью), dev_report v1 (коммиты
7032805 RED / 2eca58f fix / 6cf94fa docs), review_report v2 (APPROVED, 2
advisory + 2 nit), developer-чеклист 9/9, ревью-чеклист 14/14, досье + план +
репро в этом каталоге. Само тестирование на этом статусе НЕ проводится.

## Что проверяем одной фразой

Принудительная остановка прогона по стоп-запросу (свип тика СТ FNR_17 §4.3.1:
пауза проекта/конвейера, раннер без доставки) составляет запасной документ
передачи ДЕМОНСТОЯЩИМ из фактов (СТ §4.3.3.2 п.8: время работы, открытые
пункты чеклиста, состояние рабочей копии, последние действия, шапка «Составлен
демоном») и сохраняет его в оба места — файл `.harness/handoffs/<код>.md` +
запись `task_artifact` kind=handoff (версия max+1, лимит 20000), с ветвлениями
п.9/п.10 (каталог недоступен / у проекта нет пути — запись есть, пометка в
хронике), повторная остановка — версия v2 с перезаписью файла; ручной перехват
(ФТ-ah-32) документа по-прежнему не оставляет (п.12).

## Стенд: изолированный песок на КОДЕ ФИКСА (обязательно)

Живой демон `ai-harness-daemon:latest` (:8000-контура) собран из main и фикса
НЕ содержит — проверено 16.12.2026: `git show main:ai-harness/daemon/scheduler/stops.py | grep -c _force_stop_handoff`
→ 0 (MARKER_NOT_FOUND; фикс-коммит 2eca58f есть только в ветке task/AH-326).
Фикс живёт в коде ДЕМОНА (daemon/scheduler/stops.py, handoff.py) — без песка
на живом контуре проверять нельзя (пауза/остановка прогонов — конвейерные
пробы, СТ FNR_18 §2.1: рестарт/пробы на живом демоне роняют чужие сессии).
Оба причины за песок (прецеденты AH-306/AH-307):

1. Из корня worktree: `cp ai-harness/.env.sandbox.example ai-harness/.env.sandbox`;
   в env поправить: `COMPOSE_PROJECT_NAME=harness-ah326`, свободные порты
   (занятые на 16.12.2026: 21000, 21010, 21088, 21090, 21133, 21333, 21343,
   22000/22033/22088, 23000/23033/23088 — сверить `docker ps`): претенденты
   `AH_BACKEND_PORT=21200`, `AH_FRONTEND_PORT=21288`, `AH_POSTGRES_PORT=21233`,
   `AH_ADMINER_PORT=21281`; `AH_DAEMON_IMAGE=ai-harness-daemon:ah-326`;
   `DAEMON_FAKE_RUNNER=1` (уже в примере — профиль песка, СТ FNR_18 4.3.2);
   добавить `DAEMON_TICK_SECONDS=5` (тик 5с — как в репро постановки; compose
   пробрасывает в daemon, docker-compose.yml: `DAEMON_TICK_SECONDS`).
2. **Образ демона собрать из дерева worktree `task/AH-326`** (фикс есть только
   в ветке): `cd ai-harness && docker compose --env-file .env.sandbox -p
   harness-ah326 build daemon` (compose-тег берётся из `AH_DAEMON_IMAGE`,
   docker-compose.yml). **НЕ собирать в `:latest`** — его использует живой
   стек. Backend/frontend правок ветки не содержат — образы `:latest`
   переиспользуются.
3. `scripts/sandbox.sh up` (env из ai-harness/.env.sandbox; compose-плагин без
   `--env-file` — учтено скриптом). Стек зарегистрировать
   `mcp__harness__resource_register` {kind: stack, ref: harness-ah326}.
4. Пробы здоровья: `curl http://host.docker.internal:21200/api/v1/healthz`
   → ok; маркер фикса в контейнере демона песка: `docker exec
   harness-ah326-daemon grep -c "_force_stop_handoff" /app/daemon/scheduler/stops.py`
   → ≥1. Лог демона песка: `docker logs harness-ah326-daemon` — строка
   «DAEMON_FAKE_RUNNER=1 — демон песка» и «демон запущен (тик 5 с)».
5. Миграции применяет старт backend-контейнера (Dockerfile.backend CMD:
   alembic upgrade head); вход открыт (dev-режим, actor = первый human).

## Демо-данные песка

- Сид: `docker exec harness-ah326-backend python -m db.seeds.seed_dev` —
  alias-колонки, пользователи (Алексей + агенты), типы+flow, матрица
  назначений (common_task: in_progress → Разработчик — seed_dev.py
  DEFAULT_MATRIX), проект AH. Идемпотентен.
- **Путь проекта — общий с тестировщиком монтированный home.** В песке оба
  контейнера (backend и daemon) монтируют один и тот же ${HOME} в
  /app/host-home, и тестировщик видит тот же каталог по /app/host-home/…
  (проверено 16.12.2026: HOME=/root, /app/host-home — то же дерево). Поэтому
  проект создаём с путём `~/ah326-proj`: backend сам создаст каталог и
  git-репозиторий (prepare_path, usecase/settings/projects.py:43), демон
  запишет документ в /app/host-home/ah326-proj/.harness/handoffs/ — файл
  читается тестировщиком напрямую по /app/host-home/ah326-proj/… (урок AH-306
  про индивидуальные /tmp обойдён: /tmp у контейнеров РАЗНЫЙ, home — общий).
  `POST /api/v1/projects {"name":"Песок AH-326","mnemonic":"AHR","path":"~/ah326-proj"}`
  → 200; ресурс зарегистрировать `resource_register` {kind: demo_data}.
- Задача: `POST /api/v1/tasks {"projectId":"AHR","type":"common_task","title":
  "Проверка force-stop handoff","priority":"high","authorTag":"by_human"}`
  → код AHR-1. Чеклист (для факта «открытые пункты» в документе): `PUT
  /api/v1/tasks/AHR-1/checklists/developer {"lines":"- Пункт альфа\n- Пункт
  бета"}` → 2 открытых пункта (format `-`, ФТ-ah-9).
- Прогон возбуждается статусом: `POST /api/v1/tasks/AHR-1/force {"to":
  "in_progress","reason":"QA AH-326"}` → на следующем тике (≤5 с) демон
  запускает прогон Разработчика (fake-агент, лента событий ~15–20 с — окно
  для паузы). Наблюдение запуска: `GET /api/v1/pipeline-status` → activeRuns
  ≥1, или `GET /api/v1/tasks/AHR-1/runs` → running=true.
- Чтение результатов: `GET /api/v1/tasks/AHR-1/artifacts/handoff` →
  {versions:[{version, bodyMd, at}]}; хроника `GET /api/v1/tasks/AHR-1/chronicle`;
  лог прогона `GET /api/v1/runs/{run_id}/log`; поле reason_code/stopped_at/
  retry_count в API прогонов не выходит — через БД песка: `docker exec
  harness-ah326-postgres psql -U harness -d ai_harness_sandbox -c "SELECT
  outcome, reason_code, stopped_at, finished_at FROM task_run ORDER BY
  started_at DESC LIMIT 3"` (и `SELECT reserved_by, retry_count, status_key
  FROM task WHERE code='AHR-1'`).

## Покрытие AC и рисков → пункты плана

| Источник | Пункты чеклиста тестировщика |
|---|---|
| AC-1 главный (фиксатор): force-stop → запись «Составлен демоном» + файл | №3 |
| AC-2 повтор = v2 max+1, файл перезаписан (+ветка причины «пауза конвейера») | №4 |
| AC-4/п.12 ручной перехват документа не оставляет (ФТ-ah-32, риск ревью nit №4) | №5 |
| AC-3 п.9 каталог недоступен (OSError) — запись без файла + пометка | №6 |
| AC-3 п.10 у проекта нет пути — запись без файла + пометка | №7 |
| СТ п.8 состав из фактов (4 блока) + «открытых пунктов нет» | №8 |
| СТ п.4 лимит 20000: запись обрезана с пометкой, файл полный | №9 |
| Каскад ПСИ AH-278: П.37 — документ в контексте следующего прогона (§4.3.4) | №10 |
| Каскад ПСИ AH-278: П.36 — список версий непуст, чтение API; запрет ручного POST | №11 |
| СТ п.2 обычный прогон поле/документ не создаёт (негатив) | №12 |
| AC-5 регресс автотестами вторым лицом | №13 |
| real-smoke живого контура + уборка | №14 |
| Advisory ревью №1 (ветка в состоянии копии) — известный pre-existing, НЕ дефект этой задачи | вне плана (отд. задача) |
| Advisory ревью №2 (файл переживёт откат коммита) — принято без мер | вне плана |

## Чеклист тестировщика (14 пунктов — источник истины в checklist_updates задачи)

1. **Песок на коде фикса поднят и здоров** — по «Стенд» выше: env
   (harness-ah326, порты 21200/21288/21233/21281), сборка образа демона
   `ai-harness-daemon:ah-326` из дерева ветки, `scripts/sandbox.sh up`,
   resource_register stack, GET :21200/api/v1/healthz → ok, маркер
   `_force_stop_handoff` в контейнере демона песка ≥1, в логе демона —
   «DAEMON_FAKE_RUNNER=1» и тик 5 с. Живой контур :8000/:8088 планом не
   мутируется (real-smoke только чтением — п.14).
2. **Демо-данные песка** — seed_dev в контейнере backend песка; проект AHR
   (path `~/ah326-proj`, каталог+git созданы backend'ом, видны тестировщику
   по /app/host-home/ah326-proj), resource_register demo_data; задача AHR-1;
   developer-чеклист с 2 пунктами; GET /tasks/AHR-1 → 200.
3. **AC-1, главный сценарий постановки (пауза проекта).** Force AHR-1 в
   in_progress → дождаться активного прогона (pipeline-status activeRuns ≥1,
   окно ~15 с) → `POST /api/v1/projects/{id}/pause {"paused":true,"reason":
   "QA AH-326 force-stop"}` → ждать ≤10 с (1–2 тика). Ожидание: GET runs —
   attempt=1 outcome=interrupted, running=false; GET /tasks/AHR-1 —
   statusKey=in_progress (статус не менялся); БД песка — reason_code='paused',
   stopped_at и finished_at NOT NULL, task.retry_count=0 (попытка не
   списана), task.reserved_by IS NULL (резерв снят). Артефакт: GET
   artifacts/handoff → versions ровно 1, bodyMd содержит «Составлен демоном»,
   «## Время работы» (запущен/остановлен/«заняла около N мин»), «## Открытые
   пункты чеклиста» с обоими пунктами developer, «## Состояние рабочей
   копии», «## Последние действия» (события fake-ленты: thinking/tool).
   Файл: /app/host-home/ah326-proj/.harness/handoffs/AHR-1.md существует,
   текст ПОБАЙТНО равен bodyMd. Хроника: «Работа остановлена человеком: пауза
   проекта AHR» И «Документ передачи составлен демоном (принудительная
   остановка: пауза проекта AHR) — запись handoff v1, файл …».
4. **AC-2 повтор = v2 + ветка причины «пауза конвейера».** Разпауза проекта
   (`{"paused":false}`) → следующий тик перезапускает прогон (interrupted
   бюджет не жжёт, launch.py: reason_code paused вне счётчика) → во время
   активного прогона `POST /api/v1/pipeline-pause {"paused":true}` →
   ожидание: outcome=interrupted, reason_code='paused', в хронике причина
   «пауза конвейера»; GET artifacts/handoff → versions=2 (v2), файл
   AHR-1.md перезаписан (mtime свежее, текст = v2). Примечание: если прогон
   успел завершиться сам (outcome=success) — handoff НЕ создаётся (п.2 СТ,
   см. п.12): перезапустить force'ом и паузить раньше. После проверок —
   разпауза конвейера.
5. **Ручной перехват (ФТ-ah-32) — документа нет (п.12, граница фикса).**
   Дождаться активного прогона AHR-1 → `POST /api/v1/tasks/AHR-1/interrupt
   {"reason":"QA AH-326 перехват"}` → прогон закрыт; ожидание: versions
   остаются 2, файл не перезаписан, НЕТ новой хроники «составлен демоном»;
   в хронике — «Отчёт не применён: прогон закрыт до применения (перехват
   человека…)» (гейт 1 приёма).
6. **п.9 каталог недоступен (OSError).** Проект AHRB (path `~/ah326-ro`),
   задача AHRB-1 → in_progress → активный прогон → пока прогон жив,
   `docker exec harness-ah326-daemon sh -c 'rm -rf /app/host-home/ah326-ro &&
   touch /app/host-home/ah326-ro'` (путь стал ФАЙЛОМ — тот же приём, что в
   тесте AC-3) → пауза проекта → ожидание: запись handoff v1 ЕСТЬ («Составлен
   демоном»), файла НЕТ, в хронике пометка «Файл документа передачи не
   записан (…)»; прогон закрыт interrupted/paused — сбой файла не помешал
   закрытию (savepoint, урок AH-303).
7. **п.10 у проекта нет пути.** Проект AHRN (path `~/ah326-empty`), задача
   AHRN-1 → in_progress → активный прогон → пока прогон жив, БД песка:
   `UPDATE project SET path='' WHERE mnemonic='AHRN'` (пустая строка = «нет
   пути», колонка NOT NULL) → пауза проекта → ожидание: запись v1 есть,
   файла нет по построению, в хронике пометка «…нет пути…»; closed
   interrupted/paused. (Фолбэк, если пустой путь ломает запуск: project
   создать с путём, путь обнулять только ПОСЛЕ старта прогона — как выше.)
8. **Состав демо-документа — 4 факта СТ п.8 + пустой чеклист.** Сверить
   документ из п.3: «работа заняла около N мин» согласована с started/stopped;
   открытые пункты с номерами и текстом чеклиста; «Состояние рабочей копии» —
   строка git-состояния (свежий репо — «изменений нет»); «Последние
   действия» ≥1 строка. Негатив-ветка: вторая задача AHR-2 БЕЗ чеклиста →
   in_progress → пауза проекта → в её документе «открытых пунктов нет».
9. **Лимит 20000 (п.4).** Задаче AHR-3 (новая) PUT чеклист developer с
   ~30 пунктами по ~900 знаков → in_progress → пауза проекта → ожидание:
   запись v1 ≤20000 знаков и заканчивается пометкой «…обрезано до 20000
   знаков при сохранении записи; полный текст — в файле документа»; ФАЙЛ на
   диске — полный текст (>20000 знаков).
10. **Контекст следующего прогона (§4.3.4; каскад П.37 ПСИ AH-278).** После
    п.3 разпаузить проект и дождаться нового прогона AHR-1 → GET
    /runs/{run_id}/log → строка kind=prompt содержит секцию handoff-контекста
    («Handoff — документ предыдущего агента») с текстом демо-документа
    («Составлен демоном») — reason_code paused входит в HANDOFF_CONTEXT_CODES,
    правок потребителя не было.
11. **API-контракт чтения (каскад П.36 ПСИ AH-278).** GET artifacts/handoff —
    версии по возрастанию номера, поля {version, bodyMd, at}; POST
    /tasks/AHR-1/artifacts/handoff → 400 «Вид handoff записывает только
    демон» (запись handoff — только демон; force-ветка не сломала запрет);
    GET artifacts/dev_report → 200 с пустым перечнем.
12. **Негатив: обычный прогон документа не создаёт (п.2 СТ).** Дождаться
    САМОзавершения прогона AHR-1 (fake-лента ~20 с, outcome=success) →
    versions не растут (после п.5 — остаются 2), файла не тронули, хроники
    «составлен демоном» нет. Фикс добавляет документ только на стоп-запросе.
13. **Автотесты вторым лицом на дереве ветки.** `cd ai-harness &&
    TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test
    python3 -m pytest tests/daemon/test_force_stop_handoff.py
    tests/daemon/test_handoff_document.py tests/daemon/test_tick_stops.py -q`
    → 24 passed (ориентир отчётов dev/review). Опционально полный регресс
    `pytest tests/daemon tests/backend -q` → падения только baseline main
    (test_analysis_1111, test_flow_settings×3, test_project_conveyor_state,
    test_tools_registry), новых нет.
14. **real-smoke живого контура (только чтение) и уборка.** GET
    :8000/api/v1/healthz → ok; GET :8000/api/v1/tasks/AH-326 → 200,
    statusKey=in_testing (после перевода); живые образы `ai-harness-*:latest`
    не перезаписаны (docker images — штампы 14:05 не изменились). Итог:
    `scripts/sandbox.sh down` — все созданные ресурсы зарегистрированы
    (stack harness-ah326, demo_data), уборку подтверждает демон.

## Что нужно от человека — НИЧЕГО

Препятствий для перевода в «На тестирование» нет: чеклист тестировщика
создан (14 пунктов), рецепт песка воспроизводим по прецедентам AH-306/AH-307,
свободные порты подобраны (21200/21288/21233/21281 — проверено `docker ps`
16.12.2026), живой контур планом не затрагивается.

## Риски, отмеченные планом (из ревью)

- Advisory 1 ревью (ветка рабочей копии не называется в документе) —
  pre-existing общий составитель, вне объёма AH-326: тестировщик НЕ считает
  отсутствием ветки дефектом этого тестирования (фиксировать как наблюдение).
- Advisory 2 ревью (файл переживёт откат финального коммита) — принято без
  мер; в песке не воспроизводится, не проверяем.
- Окно паузы: fake-лента живёт ~15–20 с, тик 5 с — паузу ставить сразу после
  наблюдения активного прогона; при промахе просто перезапустить прогон.
- Гонка «отчёт ↔ cancel» (nit ревью №4) — гвард finished is None; если прогон
  успел закрыться отчётом до паузы, force-ветка не задваивает запись —
  ожидание «versions растёт ровно на 1 за одну принудительную остановку».
