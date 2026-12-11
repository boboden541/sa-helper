# AH-281 — отчёт тестирования (этап «На тестировании»)

Дата: 2026-12-11 · Агент: Тестировщик (qa-methodology) · Объект: единый расчёт состояния конвейера проекта (СТ FNR_17 §4.1.2) · Вердикт: **VERIFIED**

## Вход и метод

- Постановка (4 AC, канон СТ §4.1.2.2), dossier.md §3/§5/§8, dev_report v1/v1b, review_report v2 (APPROVED, 5 мутаций пойманы), qa_prep_report v1 (14 пунктов чеклиста, сниппеты проверены).
- Код в ветке `task/AH-281`, коммит 1419a37: `domain/pipeline_state.py`, `repository/project_queries.py`, `tests/backend/test_pipeline_state.py` — прогон в worktree задачи (изменения не слиты в main).
- Среда: постгрес из контейнера агента через `host.docker.internal:5433` (`TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`, дефолт conftest localhost не работает в этой среде). Блока «Параметры тестового стенда» в задаче нет, live-стенд не требуется (объект библиотечный, stand.json не актуализируется — dossier §7).
- Принцип: ничего не дотягиваем до зелёного; независимые REPL-проверки правила/порядка — без доверия коду тестов разработчика.

## Результаты по чеклисту (14/14 закрыто)

### №1–№2 Позитив по всем 4 AC (тест-файл)

`TEST_DATABASE_URL=…@host.docker.internal:5433/ai_harness_test pytest tests/backend/test_pipeline_state.py -v` → **10 passed, 0 failed** (1.24 c).

Покрытие по выводу `-v` (все PASSED):

- AC-4.1.2.1 → `test_ac_4_1_2_1_pause_blocks_and_pause_reason_first`;
- AC-4.1.2.2 → `test_ac_4_1_2_2_path_status_blocks_by_value[missing-True]` / `[readonly-True]` / `[ok-False]` / `[unknown-False]` — 4 кейса по значению;
- AC-4.1.2.3 → `test_ac_4_1_2_3_pause_and_bad_path_two_reasons_in_order`;
- AC-4.1.2.4 → `test_ac_4_1_2_4_all_projects_one_query_and_no_fs`;
- дополнительно: `test_archived_project_blocks_with_reason`, `test_reason_order_is_pause_archive_path`, `test_clean_project_is_not_blocked`.

Нет AC без теста; избыточных фиктивных тестов нет (ревью подтвердил мутациями).

### №3–№8 Независимые REPL-проверки (PYTHONPATH=backend/src, без кода тестов)

- №3 AC-4.1.2.1: `f(True,False,'ok')` → `True ('paused',)`; `f(True,True,'readonly')` → `reasons[0]=='paused'` (полный кортеж `('paused','archived','path')`) — «пауза» первая и при нескольких причинах. ✓
- №4 AC-4.1.2.2 по значению: `missing`/`readonly` → `blocked=True, path_blocked=True, reasons=('path',)`; `ok`/`unknown` → `blocked=False, path_blocked=False, reasons=()`. ✓
- №5 AC-4.1.2.3: `f(True,False,'missing')` и `f(True,False,'readonly')` → ровно `('paused','path')`. ✓
- №6 Полный порядок канона §4.1.2.2 п.5: `f(True,True,'missing')` → `blocked=True, reasons=('paused','archived','path')`. ✓
- №7 unknown не даёт причины пути: `f(True,False,'unknown')` → ровно `('paused',)` (одна причина, «path» не добавляется). ✓
- №8 Краевой (advisory ревью №2): `f(False,False,'garbage')` → функция не падает, `blocked=False`, `path_status` возвращается как есть (`'garbage'`), `path_blocked=False`, `reasons=()`. Задокументированное поведение чистой функции, валидность значения гарантирует CHECK миграции 0025 — НЕ дефект. ✓

### №9–№10 Живая тестовая БД (сниппет qa_prep + расклад AC-4.1.2.4)

Скрипт `/tmp/qa_snap_ah281_tester.py` (drop/create + alembic head — прошла и миграция 0025 + seed; запуск из `ai-harness/`):

- **№9 негатив «неизвестный путь не блокирует»**: после seed в `project` 1 строка — `('AH', 'unknown')` (сырой запрос); снапшот: `проектов в снапшоте: 1`, `AH | paused=False | path=unknown | blocked=False | reasons=() | path_blocked=False` — поведение «как до доработки». ✓
- **№10 контракт потребителей 4.2.2/4.5.2 (все проекты, без фильтра архива)**: `проектов в снапшоте: 3`; архивный ZP **ВКЛЮЧЁН**: `ZP | archived=True | path=missing | blocked=True | reasons=('archived','path') | path_blocked=True`; `AH | paused=True | path=ok | blocked=True | reasons=('paused',)`; `ZC | path=unknown | blocked=False | reasons=()` — вывод совпал с ожидаемым в qa_prep_report посимвольно. ✓

Уборка выполнена (AH возвращён, ZP/ZC удалены) — тестовая БД оставлена в сид-состоянии.

### №11 Глобальная пауза демона вне расчёта

`grep -n "daemon.paused\|app_setting" backend/src/domain/pipeline_state.py backend/src/repository/project_queries.py` → **2 совпадения, оба в докстрингах** (pipeline_state.py:11, project_queries.py:6 — проектные пояснения «демон проверяет её отдельно»); **в коде обращений к `app_setting`/глобальной паузе нет** (обе функции читают только переданные признаки / колонки `project`). Нюанс: пункт чеклиста ожидал «0 совпадений» — фактически 0 в КОДЕ, 2 в тексте докстрингов; содержательный критерий («источник данных — только признаки/один SELECT по project») выполняется. Глобальную паузу демон действительно проверяет отдельно: `daemon/scheduler/launch.py:25-30` (`SELECT value FROM app_setting WHERE key = 'daemon.paused'`). ✓ (с оговоркой, зафиксированной в отчёте)

### №12 AC-4.1.2.4 герметичность «только база»

`test_ac_4_1_2_4_all_projects_one_query_and_no_fs` PASSED (в прогоне №1): счётчик `before_cursor_execute` на sync_engine = ровно 1 SELECT; подменённые дисковые проверки (os.path.isdir/exists, os.access, os.stat, Path.is_dir/exists/stat) не сработали — `fs_calls == []`. Чувствительность теста доказана мутациями ревью M3/M4 («обратился к ФС: os.path.isdir», «один SELECT, выполнено 2»). ✓

### №13 Регресс

- `pytest tests/backend` → **353 passed**, exit 0 — baseline разработчика и ревью воспроизведён (прогон дважды: 19.21 c и 29.02 c).
- `pytest tests/daemon/test_pause_freeze.py` (GR-образец) → **1 passed** — в итоговой характеризующей последовательности (и в составе одной сессии `tests/backend + test_pause_freeze` → 354 passed).
- **Наблюдение (честно зафиксировано):** самый первый прогон `test_pause_freeze.py` сразу после полного `tests/backend` упал однократно (`test_pause_freezes_status_automata FAILED, 1 failed in 5.23s`); немедленный повтор и все последующие прогоны зелёные (4 подряд, включая точное повторение исходной последовательности `tests/backend → test_pause_freeze.py`: 353 passed → 1 passed). Код AH-281 daemon-тестами не импортируется (см. №14), мерцание относится к известной хрупкости изоляции daemon-тестов в среде агента (U-4eb08af4). Полный пакет `tests/daemon` одним прогоном НЕ запускался (предсуществующая инфраструктурная проблема вне задачи). ✓

### №14 Границы не нарушены

- `ruff check ai-harness` (из корня репозитория) → **All checks passed**.
- `grep -rn "pipeline_state\|project_queries" ai-harness --include=*.py` → совпадения **только** в `backend/src/repository/project_queries.py` (импорт домена) и `tests/backend/test_pipeline_state.py` — потребители (демон 4.2.2, API 4.5.2, фронт `usecase/settings/pipeline.py`, отбор `daemon/scheduler/launch.py`) новый код не импортируют, существующее поведение не изменено.
- `git diff --stat main...HEAD` → 3 кодовых файла + 6 документов, только вставки (907+), существующие модули не изменены. ✓

## Контрактные и data-only проверки

- Контракт СТ §4.1.2.2 (blocked ⟺ пауза ∨ архив ∨ path ∈ {missing, readonly}; порядок «пауза, архив, путь») — подтверждён по значению REPL-проверками №3–№7 и тестами AC.
- Машино-коды причин (paused/archived/path) СТ не закрепляет — проверены состав и ПОРЯДОК причин, литералы тестов намеренные (advisory ревью №1).
- Data-only: обращений к ФС в расчёте нет (№12), обращений к app_setting в коде нет (№11), потребители не подключены (№14) — паттерны поиска перечислены выше.

## Границы верификации (не проверялось и почему)

- Поведение потребителей (GET /pipeline-status 4.5.2, отбор тика 4.2.2) — их ещё нет, следующие задачи DAG (границы постановки).
- Запись состояний (пауза/путь — 4.2.1/4.5.1) — вне задачи, расчёт только читает.
- Полный пакет `tests/daemon` одним прогоном — предсуществующая инфраструктурная проблема U-4eb08af4, заменён одиночными прогонами (GR-образец зелёный).
- Причина однократного мерцания `test_pause_freeze.py` не диагностирована вглубь (разовое наблюдение, 4 последующих зелёных прогона, включая точный повтор исходной последовательности) — зафиксировано в unknowns как low.

## Итог

**VERIFIED.** Все 4 AC подтверждены тремя независимыми слоями (юнит-тесты, REPL, живая БД), регресс 353 passed, герметичность «только база» доказана, границы не нарушены. Дефектов не найдено. Предлагаю переход `in_testing → done`.
