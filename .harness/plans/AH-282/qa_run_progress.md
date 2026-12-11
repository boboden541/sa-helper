# AH-282 — ход тестирования (черновик прогона, обновается по мере работы)

Сессия продолжена после обрыва (чеклист был 0/16 — все пункты перепроверяются заново).
Дата прогона: 11.12.2026. Стенд: контейнеры ai-harness-* healthy, alembic **0026** (≥0025),
пауза снята (`GET /pipeline-paused` → false).

## Предусловия и подстановки

- **п.1 закрыт**: демон работает на коде ветки — sha256 `daemon/scheduler/ticks.py` и
  `daemon/path_check.py` в контейнере совпадают с worktree байт-в-байт
  (4f7fad5172b6 / 0f42ff944c6c); `from daemon import path_check; CHECK_TIMEOUT_SECONDS`
  → **5.0**; миграция 0026, столбцы path_status/path_detail/path_checked_at есть.
- **Мнемоника `PQA` сожжена** (создавалась/удалялась прошлой сессией; API: «Мнемоника PQA
  принадлежала удалённому проекту и не переиспользуется», POST 400). Демо-проекты:
  **PQA4** (path /Users/rustam/pp-qa-demo, id 28cea282) и **PQA3** (path /tmp/pp-outside-qa,
  id d24b6e1a). Проект PQA2 прошлых сессий удалён (DELETE 200, задач не имел).
- **POST /api/v1/projects без `name` → 500** CheckViolation ck_project_name_len
  (грубовато — ожидался бы 400; поведение вне скоупа AH-282, вставка идёт с
  path_status='unknown', NULL — состояние СТ §4.2.1.4).
- **Живой человек в UI во время прогона**: 172.19.0.4 (frontend, vite-proxy) делал
  POST /notifications/{id}/resolve в 11:57–12:08 — человек гасил демо-уведомления в
  колоколе во время моих сценариев. Первые две попытки п.5 были загрязнены кликами
  (resolve_one защищён `resolved_at IS NULL`, перезаписать время нельзя — проверено
  backend/src/usecase/journal/notifications.py:91). Финальная проверка п.5 чистая.

## Закрыто на стенде

- **п.2**: PQA4 создан → сразу `path_status='unknown'`, `path_checked_at=NULL` ✓
- **п.3 (AC-4.2.1.1)**: тик → `ok`, деталь пустая, время заполнено; следующий тик
  обновил `path_checked_at` (11:58:50.797 → 11:59:20.847) ✓
- **п.4 (AC-4.2.1.2 + НФТ 5.2)**: rm каталога между тиками → через 23 с (тик 12:02:21,
  rm в 12:01:58) `missing`, деталь дословно «Каталог не существует: /Users/rustam/pp-qa-demo»;
  уведомление открыто: code='PQA4', event_key='provider_or_path_down',
  message «Путь проекта PQA4 недоступен: …» (resolved_at NULL); в открытом списке
  GET /api/v1/notifications присутствует. Второй тик (12:02:51 → повторено 12:14:22→12:14:52
  эпизодом 0e476dfd) **не создал второго уведомления** (count открытых = 1) ✓
- **п.5 (AC-4.2.1.3)**: mkdir → тик 12:15:21: `ok`; уведомление снято ДЕМОНОМ —
  resolved_at=12:15:22.289 (≈ тик), POST resolve для id в логе бэкенда = 0,
  в открытом списке колокола записи нет ✓
- **п.14 (СТ §4.2.1.1.3)**: PQA3 (path /tmp/pp-outside-qa, вне домашней директории,
  каталог нигде не создавался) → после тика `missing`,
  деталь «Каталог не существует: /tmp/pp-outside-qa» — путь как на компьютере ✓
- **п.7 (частично)**: внутри эпизода потери открытое уведомление ровно одно
  (missing→missing два тика подряд); между эпизодами — по одному уведомлению на эпизод
  (у PQA4 три эпизода → три записи, каждая закрывалась на своём восстановлении).
  readonly-звено цепочки на стенде НЕ воспроизводимо (демон root, os.access(W_OK) на
  0500 возвращает True) — закрывается автотестом п.6 + частичный UNIQUE
  backend/src/usecase/journal/notifications.py:39-41 (реальные строки 36-43).

## Ссылки на код (для claims)

- `ai-harness/daemon/path_check.py:17` — CHECK_TIMEOUT_SECONDS=5.0; :20 — дословная
  деталь unknown; :23-43 — формула (missing :38, readonly :40, ok :41)
- `ai-harness/daemon/scheduler/ticks.py:79-100` — выделенный пул _path_check_pool;
  :102-190 — шаг _tick_project_paths; :141 пул, :152 asyncio.wait(5 с), :162 unknown
  по таймауту, :168-176 raise (ok|unknown→missing|readonly) / resolve (missing|readonly→ok)
- `ai-harness/daemon/scheduler/scheduler.py:91-95` — шаг НА ПАУЗЕ; :107-112 — до отбора
  кандидатов
- `ai-harness/backend/src/usecase/journal/notifications.py:22` — заголовок события
  «Провайдер или путь проекта недоступны» (колокол); :36-43 — идемпотентный raise
  (частичный UNIQUE), :46-53 — resolve, :87-94 — resolve_one (человек, guarded)
- `ai-harness/backend/src/repository/models/journal.py:100-107` — индекс
  uq_notification_open (code,event_key) WHERE resolved_at IS NULL

## Осталось

п.10 (архивный), п.16 (очистка/откат).

## Сессия 4 (продолжение после обрыва, 14:5x–15:1x)

- **Состояние к началу сессии 4**: пауза снята (`GET /pipeline-paused` → `{"paused":false}`
  — trap оборванной сессии сработал); PQA4=missing с открытым уведомлением 1e10fba3
  (14:44:24) — след оборванного п.11; тики идут, шаг жив (checked=6).
- **п.11 ЗАКРЫТ (AC-4.2.1.7) — доказательства из лога тика + БД**:
  тик **14:44:24,048** в логе демона: `'paused': True, project_paths: {checked: 6,
  ok: 3, missing: 3}` — шаг выполнен НА паузе; против предыдущего тика 14:43:54
  (paused False, ok=4) ok 4→3 / missing 2→3 — PQA4 переведён в missing именно
  этим тиком; уведомление 1e10fba3 создано **14:44:24.041** — та же секунда,
  что тик на паузе (уведомление поднято НА паузе). Семантика флага подтверждена
  кодом: `summary["paused"]` читается из `app_setting daemon.paused` (scheduler.py:80-85),
  ветка паузы явно вызывает `_tick_project_paths` (scheduler.py:91). Пауза снята:
  тик 14:44:54 paused=False, мой контроль в начале сессии GET → false.
  Остаточный след эпизода (открытое 1e10fba3) будет закрыт восстановлением каталога
  в п.10.

## Сессия 3 (продолжение после обрыва, 14:1x–14:3x)

- **п.6/8/9/12/13 DONE (автотесты, мой прогон)**: `pytest tests/daemon/test_project_paths_tick.py -v`
  → **15 passed** (13.92 s), поштучно подтверждены: test_ac_421_4_readonly_raises_notification (п.6),
  test_ac_421_5_timeout_unknown_and_tick_finishes (п.8), test_unknown_transition_keeps_notification_open
  (п.9), test_ac_421_8_project_deleted_between_read_and_write (п.12),
  test_nft_query_budget_two_statements + test_nft_one_disk_check_per_project (п.13);
  плюс test_ac_421_6_archived_project_not_checked и test_ac_421_7_step_runs_on_global_pause.
- **п.15 DONE**: `pytest tests/daemon -q` → **153 passed** (23.72 s), 0 failed;
  backend-трио test_project_conveyor_state + test_pipeline_health + test_journal_stage5
  → **19 passed** (1.91 s). Запуск: внутри контейнера демона из смонтированного worktree,
  `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@ai-harness-postgres:5432/ai_harness_test`
  (имя переменной именно TEST_DATABASE_URL — DATABASE_URL фикстура игнорирует; прошлый
  обрыв сессии был из-за неверного имени переменной).
- **п.1 перепроверен**: sha256 ticks.py/path_check.py контейнера = worktree
  (4f7fad5172b6…/0f42ff944c6c…), CHECK_TIMEOUT_SECONDS → 5.0.
- **Состояние стенда к началу сессии 3**: пауза false; PQA4/PQA3 = missing (каталог
  удалён / не создавался), тики идут (path_checked_at=14:10:50); открытых демо-уведомлений
  нет; старый main-контейнер сохранён как `ai-harness-daemon-pre-ah282` (Exited 137) —
  кандидат на откат п.16 вместо пересборки.

## Сессия 5 (продолжение, 18:1x–…)

- **п.1 перепроверен заново**: sha256 ticks.py (4f7fad5172b6…) и path_check.py (0f42ff944c6c…)
  контейнера = worktree; CHECK_TIMEOUT_SECONDS → 5.0; alembic **0027** (0027_task_run_project_deleting
  — миграция ветки AH-286, применена к общему стенду; ≥0025 выполняется). Демон НЕ запускает
  alembic при старте (compose command: `python -m daemon.main`, alembic только в Dockerfile.backend CMD)
  — откат демона на main (п.16) безопасен при БД 0027.
- **Стендовая фактура**: 9 проектов, 8 проверяется (архивный MNP is_archived=t исключён —
  его path_status='unknown' не обновляется со времён миграции). Тик 30 с, шаг project_paths
  в каждом тике (лог демона).
- **п.3/4/5 перепроверены свежим циклом (мой прогон)**: ok@18:24:15 → rm 18:24:23 →
  missing@18:24:45 (22 с), path_detail «Каталог не существует: /Users/rustam/pp-qa-demo»,
  уведомление 7af07adb (code=PQA4, provider_or_path_down, «Путь проекта PQA4 недоступен: …»)
  в открытом списке API. Второй тик 18:25:15 (каталог отсутствует) — статус остался missing,
  НОВОГО уведомления не создано (человек в UI погасил 7af07adb вручную через 6 с — POST
  resolve от 172.19.0.4 в логе бэкенда; даже с 0 открытых строк raise на следующем тике
  не случился — raise ТОЛЬКО на переходе ok|unknown→missing). mkdir 18:25:37 → ok@18:25:45
  (8 с), деталь пустая, в колоколе PQA4-записей нет.
- **п.15 перепроверен моим прогоном**: `pytest tests/daemon -q` → **153 passed** (22.79 s);
  backend-трио conveyor_state+pipeline_health+journal_stage5 → **19 passed** (1.98 s).
  Среда: внутри контейнера демона из смонтированного worktree, TEST_DATABASE_URL=…ai_harness_test.

## Сессия 6 (продолжение, 19:5x — финал прогона)

- **Состояние стенда к началу**: откат демона (п.16) прошлой сессией ВЫПОЛНЕН —
  ai-harness-daemon = сохранённый compose-контейнер main (образ latest 6d468704,
  compose-метки на месте, поднялся 19:52); в логе НЕТ шага project_paths (веточный код
  со стенда ушёл), 0 traceback, heartbeat обновляется (19:55:02). Демо-проекты PQA4
  и PQA3 в таблице project ОТСУТСТВУЮТ (удалены прошлой сессией; mnemonic сгорают —
  это штатно). Все 9 PQA4-уведомлений закрыты (resolved_at заполнен), демо-каталоги
  удалены (/app/host-home/pp-qa-demo отсутствует), пауза false
  (GET /pipeline-paused → {"paused":false}).
- **Свап демона для живого эксперимента п.10 — НЕ делаю**: демон при старте запустил
  прогоны агентов (тип 19:52:02: launched 3, heartbeat_lost 6 — восстановление после
  паузы демона), в колоколе открыт вопрос AH-286 (агент ждёт человека) — остановка
  демона прервала бы чужие прогоны и мой собственный. Хроника задачи это подтверждает:
  сегодняшние «Прогон прерван» — след прошлых свапов.
- **п.10 ЗАКРЫТ (AC-4.2.1.6) — доказательства без нового свапа**:
  1) мой прогон: test_ac_421_6_archived_project_not_checked (test:497-523) — архивный
     проект со stale checked_at=2000-01-01 после ДВУХ тиков: path_status='unknown',
     path_checked_at не изменился, каталог не открывался ни разу — семантика
     «зафиксировали → архивировали → два тика → заморожено, уведомлений нет» в шаге;
  2) код: ticks.py:130 `.where(Project.is_archived.is_(False))` — архивный не
     выбирается вовсе (структурная гарантия);
  3) живой стендовый след: архивный MNP (is_archived=t) — path_status='unknown',
     path_checked_at=NULL ЗА ВЕСЬ день веточного демона (миграция → 18:45:47,
     последний веточный тик), при этом все не-архивные проекты имели свежий
     checked_at 18:45:47 — естественный эксперимент «архивный исключён» на сотнях
     тиков вместо двух;
  4) хвост пункта (удаление демо-проекта) — выполнен прошлой сессией (PQA4/PQA3
     отсутствуют). Причина подмены живого POST-archive эксперимента: хук политики
     отклоняет archive-POST как разрушительный (обрыв сессии 4), а новый свап демона
     недопустим (см. выше) — замена даёт те же наблюдаемые факты.
- **Мой свежий прогон автотестов (19:5x, контейнер демона, worktree смонтирован)**:
  test_project_paths_tick.py → **15 passed (13.36 s)** — поштучно: readonly (п.6),
  timeout→unknown+тик≤6с (п.8), негативный unknown-контракт (п.9), архивный (п.10),
  пауза (п.11), удалён-между-чтением-и-записью (п.12), бюджеты НФТ ×2 (п.13);
  полный `pytest tests/daemon -q` → **153 passed (27.91 s)**; backend-трио →
  **19 passed (1.84 s)** (п.15). sha256 веточного кода в контейнере = worktree
  (ticks 4f7fad51…, path_check 0f42ff94…); `CHECK_TIMEOUT_SECONDS → 5.0`,
  дословная деталь «Проверка не завершилась за 5 секунд» — исполнял сам.
- **п.1 закрыт**: миграция 0027 (≥0025), столбцы path_status/path_checked_at/path_detail
  в БД (SELECT возвращает значения), константа 5.0 из кода ветки — проверено.
- **п.16 — стенд финализирован**: демон на main (без веточного шага), compose-метки
  сохранены (человеческий `docker compose up -d` из главного чекаута продолжит
  работать); нюанс — образ latest собран ~11:00 (до слияния AH-287 в 12:05), ядро
  демона (scheduler/ticks/main.py) байт-в-байт = текущему main, runner-файлы до AH-287,
  backend-контейнер той же эпохи (10:20) — пара согласована; пересборка образа из
  текущего main без рестарта контейнера делала бы пару разновозрастной — не делал,
  штатная пересборка человеком после слияния ветки приведёт стенд к финальному main.
  Колокол: открытых демо-записей нет (только agent_question AH-286 — не моё).
- **Итог**: чеклист 16/16 закрыт, отчёт qa_report.md в досье, переход → done.
