# AH-284 — чекпоинт тестирования (qa-run, 10.12.2026)

Среда: стенд недоступен для ветки задачи в образе (backend-образ :8000 собран 10:22,
ДО коммита 78e1828 — отвечает старым контрактом `interrupted`; живая БД ai_harness на
миграции 0024 — пауза-колонок проекта нет). Проверки выполняются на изолированном
контуре: scratch-БД `ah284_qa` (постгрес стенда :5433, миграции до головы 0025,
seed_dev), backend из worktree ветки task/AH-284 @ 78e1828 (uvicorn :28401).
Живая БД и контейнеры ai-harness-* не тронуты (прецедент AH-280: живая база — только чтение).

Данные: проект QA284A (задача QA284A-1 — незавершённый не-чат прогон Разработчика,
резерв выставлен; задача QA284A-2 — незавершённый прогон чат-бота Eve), проект QA284B
(задача QA284B-1 — незавершённый не-чат прогон Ревьюера). Итого не-чат незавершённых
прогонов в БД: 2 (A+B) — согласует ожидания пунктов 1 (stopRequested=2) и 4 (по проекту A = 1).

## Пройдено

- **№1 (AC-4.5.1.1) PASS** — POST /pipeline-pause {paused:true, reason:'Тест AH-284'} → 200
  {ok:true, paused:true, stopRequested:2} (прогон Eve не считается); GET /pipeline-paused →
  {paused:true}; в БД все 3 прогона finished_at=NULL, outcome=NULL, stop_requested_at=NULL,
  резерв QA284A-1 не снят; журнал: верхняя запись entity=«flow», who=«Алексей»,
  «Конвейер приостановлен: Тест AH-284».
- **№2 PASS** — POST /pipeline-pause {paused:true} без reason → 200; журнал
  «Конвейер приостановлен: причина не указана».
- **№3 (AC-4.5.1.2) PASS** — POST {paused:false} → 200 {ok, paused:false, stopRequested:0};
  GET /pipeline-paused → {paused:false}; журнал «Конвейер возобновлён: причина не указана»
  («возобновлён» с «ё»); прогоны остались незавершёнными (3 строки, finished_at NULL),
  новых прогонов не появилось.
- **№4 (AC-4.5.1.3) PASS** — POST /projects/idA/pause {paused:true, reason:'Приёмка AH-284'} →
  200 {ok, paused:true, stopRequested:1}; в БД у QA284A все 4 поля (paused=true,
  paused_at=текущее, paused_by=Алексей, pause_reason='Приёмка AH-284'); QA284B не тронут
  (false/NULL/NULL/NULL); журнал entity=«project» «Проект QA284A приостановлен: Приёмка AH-284».
- **№5 (AC-4.5.1.4) PASS** — снятие → 200, stopRequested:0; в БД paused=false и
  paused_at/paused_by/pause_reason=NULL; журнал «Проект QA284A возобновлён» (без суффикса
  причины); CHECK ck_project_pause_state цел (200 без ошибок).
- **№6 (AC-4.5.1.5) PASS** — null-uuid → 400 «Проект не найден»; ne-uuid → 400 «неверный
  идентификатор»; после обоих вызовов записей журнала нет (5/5), проекты не изменены.
- **№7 (AC-4.5.1.6) PASS** — reason 501 → 400 field=reason «Причина длиннее 500 знаков»,
  проект не на паузе, записи журнала нет; reason ровно 500 → 200, pause_reason в БД — 500
  знаков целиком, текст журнала 529 знаков с полной причиной (обрезки нет).
- **№8 (AC-4.5.1.6 глобальная) PASS** — reason 501 → 400 field=reason; GET /pipeline-paused
  → {paused:false}, app_setting daemon.paused='false' — отказ до записи флага.
- **№9 (AC-4.5.1.7) PASS** — архив B (archive?archived=true) → 200; пауза архивного → 200,
  поля записались; снятие → 200, поля очистились; обе записи в журнале (entity=project);
  GET /projects — QA284B остался isArchived:true.
- **№10 (AC-4.5.1.8) PASS** — оба успешных POST возвращают ровно {ok, paused, stopRequested};
  ключа interrupted нет.
- **№11 PASS** — лишнее поле extra:1 → 422 (extra_forbidden); paused:'да' → 422
  (bool_parsing); состояние после отказов не изменилось (согласованное отступление
  досье §3.1 подтверждено на фактическом коде).
- **№12 PASS** — 8/8 повторных вызовов (пауза×2, снятие×2 — глобальная и проектная,
  включая снятие НЕустановленной) → все 200; журнал: 8 записей на 8 вызовов; при снятии
  неустановленной поля пусты, ошибок целостности нет.
- **№13 PASS** — глобальная+проектная одновременно; снятие глобальной оставила паузу A
  (paused=true, reason цел); снятие проектной при повторно включённой глобальной — флаг
  остался true; архивирование проекта с активной паузой НЕ сняло паузу (paused=true,
  is_archived=true); журнал дозаписывается, история не тронута задним числом.

## Прогон 2 (11.12.2026, продолжение после обрыва)

- **№14 (наблюдение, не дефект) PASS** — контур поднят заново (:28401, scratch ah284_qa).
  При 3 незавершённых прогонах POST /pipeline-pause {paused:true} → 200 stopRequested=2;
  после паузы все прогоны UNFINISHED (finished_at/outcome/stop_requested_at/stopped_at
  NULL), резерв QA284A-1 цел. Код-факт: writer'ов stop_requested_at в backend/src и
  daemon нет — единственное вхождение в прод-коде: models/task.py:254 (колонка) +
  миграция 0025; демон стенда работает с живой БД ai_harness, scratch не видит. До
  AH-286/287 остановки агентов нет — прогоны дорабатывают до естественного конца.
  Пауза после наблюдения снята (200, stopRequested=0).
- **№15 PASS* (с поправкой посылки плана)** — 15a: GET /pipeline-status → 200, ключи ровно
  {warnings, paused}. 15c: GET /projects — состав ключей прежний {id, name, mnemonic, path,
  baseBranch, isArchived, description, openCount}, pause-полей нет. 15b: ПОСЫЛКА ПУНКТА
  НЕВЕРНА — архивирование НЕ пишет журнал настроек, «по-прежнему» ошибочно: так было и ДО
  задачи (в базовом 232a4c3 в usecase/settings/projects.py нет record_and_commit вовсе),
  задача добавила журнал только в set_paused; СТ §(стр.170, стр.202) прямо фиксирует
  «сценарии проекта не пишут журнал настроек» и «действия с проектами не попадают в журнал
  настроек». Эмпирика: архив QA284B false→true (оба 200) — журнал 31→31 записей. НЕ дефект
  продукта — дефект формулировки плана (qa_prep); поведение не изменилось задачей.
- **№16 PASS** — рубильник конвейера проверен на НОВОЙ паре фронт+backend из worktree:
  vite dev :5173 (конфиг QA с кэшем в /tmp, прокси /api → :8000) + uvicorn worktree :8000
  (scratch ah284_qa); playwright headless chromium. Начало: label «конвейер», class paused
  нет; клик (confirm «Поставить конвейер на паузу?») → label «пауза», class paused=true;
  клик (confirm «Возобновить конвейер?») → «конвейер», class снят; ошибок консоли и
  pageerror — НЕТ. Серверно: журнал получил «Конвейер приостановлен: причина не указана» +
  «Конвейер возобновлён: причина не указана» (author Алексей), флаг daemon.paused=false
  после снятия. client.ts:214-216 — контракт {ok, paused, stopRequested} без interrupted;
  App.tsx значение не потребляет (169-175, кнопка 315-331). Примечание: живой образ :8088
  собран до ветки задачи (старый бандл+старый backend) — проверка на нём не показала бы
  код задачи, поэтому стенд собран из worktree.
- **№17 PASS** — pytest tests/backend tests/daemon → **492 passed** (37.16s, тестовая БД
  ai_harness_test постгреса стенда :5433, TEST_DATABASE_URL из conftest.py:23); ruff check
  ai-harness → «All checks passed!»; фронт tsc -b → exit 0; vitest run → **116 passed**
  (17 файлов). Неизвестности U-117008a2/U-9d71ac83/U-fcce6337 (фронтовый tsc/vitest) —
  ЗАКРЫТЫ этим прогоном. node_modules взяты symlink'ом из главного чекаута (lock-файлы
  идентичны — diff -q пуст).
- **Смоук 1–13 (прогон 2)** — ядро перечитано на подняттом контуре: проект-пауза
  200 {ok,paused,stopRequested=1}, снятие 200/0, null-uuid→400 «не найден», ne-uuid→400,
  501 знаков→400 field=reason (проект и глобальная; флаг не записан), extra→422,
  paused:'да'→422, interrupted отсутствует в обоих контрактах; после снятий поля проектов
  NULL (CHECK цел), прогоны не тронуты (0 строк с finished/outcome/stop).
  Состояние после прогона: пауз нет, QA284B is_archived=true, QA284A is_archived=true
  (п.13), прогоны незавершённые.

## Прогон 3 (11.12.2026, верификация после обрыва — закрытие сомнения о коде контура)

- **Сомнение прошлой сессии закрыто** — контур поднят заново: uvicorn из worktree task/AH-284
  (--app-dir src, :28401, DATABASE_URL → postgres:5432/ah284_qa) внутри контейнера ai-harness-backend
  (лог /tmp/ah284_uvicorn4.log). Scratch-БД целы: миграция 0025, 3 незавершённых прогона
  (QA284A-1 Разработчик / QA284A-2 Eve / QA284B-1 Ревьюер), 38 записей журнала, состояние конца прогона 2.
- **Решающие пробы (свежие наблюдения)**: POST /projects/null-uuid/pause → 400 «Проект не найден»
  (старый код дал бы 404 — маршрута нет); POST /pipeline-pause {paused:true, reason:«Смоук AH-284
  прогон 3»} → 200 {ok, paused, stopRequested:2}, ключа interrupted НЕТ; состав прогонов подтверждён
  SQL (task_run⋈user): не-чат Разработчик+Ревьюер считаются (2), Eve is_chat_bot=true — нет; после
  паузы 3/0/0 unfinished/finished/stop_requested, резерв QA284A-1 цел; журнал +2 (entity=flow, автор
  «Алексей»: «Конвейер приостановлен: Смоук AH-284 прогон 3» → «Конвейер возобновлён: причина не
  указана», «возобновлён» с «ё»); снятие 200 {ok, paused:false, stopRequested:0}. Код-факты:
  usecase/settings/pipeline.py:92 (фильтр не-чат), :103 (контракт {ok,paused,stopRequested}),
  controllers/settings/projects.py:138 (маршрут), :135 (extra=forbid).
  Примечание: settings_journal.id — UUID, «верхняя запись» только по created_at (ORDER BY id бессмыслен).
- **№17 перепрогон свежим заходом (11.12.2026, из контейнера агента)**: pytest tests/backend
  tests/daemon → **492 passed** (28.03s, TEST_DATABASE_URL=postgresql+asyncpg://…@172.19.0.4:5432/
  ai_harness_test — conftest сам создал/залил БД, conftest.py:23-26); ruff check ai-harness →
  «All checks passed!»; фронт (node v20, node_modules symlink из главного чекаута): npx tsc -b →
  exit 0; npx vitest run → **116 passed (17 файлов)**. U-117008a2/U-9d71ac83/U-fcce6337 закрыты.
- Стендовый образ :8000 по-прежнему старый (собран до 78e1828), живая БД ai_harness на миграции
  0024 — проверки задачи корректно выполнялись на изолированном контуре (scratch ah284_qa +
  worktree-код); свежий смоук воспроизвёл контрактные следствия прогона 1/2 на том же коде ветки.
- Ветка task/AH-284 НЕ синхронизирована с main (main ушёл на 60 коммитов вперёд, срез задачи
  232a4c3); слияние — работа демона на переходе, тестировщик merge не выполняет (контракт прогона).
