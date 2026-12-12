# Досье AH-303 — MissingGreenlet в стоп-механике демона (QA AH-286, свип №10)

Дата: 12.12.2026. Составил: Планировщик (прогон после обрыва предыдущей сессии —
репро-скрипты той сессии сохранены здесь и сделаны идемпотентными).

## Итог разработки (12.12.2026, фикс выполнен)

- Коммит 879f841 `fix(daemon)`: exclusive — `rowcount != 1` → `return None`
  без rollback; parallel — вставка `task_run` + heartbeat-UPDATE в savepoint
  `begin_nested`, IntegrityError → `return None` (откат только savepoint).
  Семантика резервации не тронута. Golden Reference соблюдён.
- Коммит 6bf9542 `test(daemon)`: `ai-harness/tests/daemon/test_reserve_race_shared_session.py`
  — три регресс-теста на ОБЩЕЙ сессии тика (exclusive, parallel, гонка двух
  полных `tick()` двух демонов по 8 задачам). RED-гейт: на пре-фикс коде все
  три падают ровно с `sqlalchemy.exc.MissingGreenlet` (проверено временным
  откатом `reservation.py` к 78349f4).
- Контроль репро: после фикса `repro.py` (скратч-БД ah303_repro) →
  `NO MISSINGGREENLET` (до фикса — `CRASH TYPE: sqlalchemy.exc.MissingGreenlet`).
- Прогон: `pytest tests/daemon` — 232 passed (baseline до правок: 16 passed
  по трём смежным файлам); ruff check + format — чисто.
- Неизвестность U-6351255f (какой атрибут триггернул refresh первым в живом
  прогоне QA) закрыта как не влияющая: rollback expirил ВСЕ объекты сессии —
  падал любой синхронный доступ; регресс-тесты фиксируют падение на
  атрибутах id/status_key/retry_count/code, фикс устраняет expiry целиком.

Отчёт этапа: `dev_report.md` в этом каталоге.

## Повторная верификация (12.12, второй прогон разработчика — после обрыва предпоследней сессии)

Независимый повтор всех проверок текущего HEAD (78078af), наблюдено в этом прогоне:

- Контроль репро обеими сторонами: `reservation.py` временно откачен к 78349f4 →
  `repro.py` даёт `CRASH TYPE: sqlalchemy.exc.MissingGreenlet` (текст совпадает с
  логом QA AH-286); фикс возвращён (`git checkout HEAD --`, дифф пуст) →
  `NO MISSINGGREENLET`. Скратч-БД ah303_repro существовала, репро идемпотентно.
- `pytest tests/daemon` (TEST_DATABASE_URL → ai_harness_test, conftest сам
  создаёт БД и накатывает миграции): 232 passed, 0 failed.
  Ключевые файлы (test_tick_stops, test_double_take, test_parallel_matrix,
  test_reserve_race_shared_session) — 19 passed; новый регресс-тест — 3 passed.
- ruff check + ruff format --check на изменённых файлах — чисто.
- Флейк вне скоупа: `test_handoff_document.py::test_ac_4_3_3_1_handoff_file_and_record_close_run`
  единожды упал в полном наборе (нагрузка соседних тестов), изолированно и в
  повторном полном прогоне — зелёный; файл не содержит reserve_task/rollback —
  к фиксу AH-303 отношения не имеет.
- Досье продублировано в главный checkout:
  `/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/plans/AH-303/`.

## Симптом и корневая причина

QA AH-286 (свип №10, oneshot_tick.py, попытка 3 от 07:20–07:23 12.12.2026):
`sqlalchemy.exc.MissingGreenlet: greenlet_spawn has not been called; can't call
await_() here` в тике демона при одновременных операциях (свип + гонка двух тиков).

**Дефект:** `reserve_task` использует `await session.rollback()` на ОБЩЕЙ сессии
тика как управляющий поток при проигрыше гонки резерва:

- exclusive-ветка: `ai-harness/daemon/runner/reservation.py:61` — условный UPDATE
  вернул rowcount=0 (занято другой копией демона) → rollback ОБЩЕЙ сессии тика;
- parallel-ветка: `ai-harness/daemon/runner/reservation.py:49` — IntegrityError от
  частичного индекса `uq_task_run_active` → rollback ОБЩЕЙ сессии тика.

**Механика падения (цепочка):**

1. Тик демона работает в ОДНОЙ сессии на весь тик: `ai-harness/daemon/scheduler/scheduler.py:65`
   (`async with self._maker() as session`), стоп-шаг — `scheduler.py:84` (`_tick_stops`),
   запуск агентов — `scheduler.py:186` (`_launch_ready`).
2. Стоп-шаг загружает ORM-объекты (TaskRun/Task/Project) в общую сессию:
   `ai-harness/daemon/scheduler/stops.py:81` (фаза A) и `stops.py:121–128` (фаза B);
   транзакции разметки коммитятся (`stops.py:54`, `stops.py:130`). При
   `expire_on_commit=False` (как в `database.init_engine` и `tests/conftest.py:97`)
   объекты после commit остаются живыми.
3. `_launch_ready` проигрывает гонку резерва → `reserve_task` делает rollback
   общей сессии → **все ORM-объекты сессии EXPIRE** (rollback инвалидирует
   identity map целиком).
4. Следующий синхронный доступ к атрибуту любого объекта, загруженного до
   rollback, — например в цикле кандидатов `ai-harness/daemon/scheduler/launch.py:373–376`
   (`task.id`, `task.status_key`, `task.retry_count`) или `launch.py:382–384`
   (`task.code`) на следующей итерации после `continue` (`launch.py:379–380`) —
   триггерит refresh-IO вне greenlet → `MissingGreenlet` → падает ВЕСЬ тик
   (главный цикл ловит исключение тика; стоп-шаг уже исполнен, `_launch_ready`
   и всё после — теряется; незакоммиченные изменения тика теряются).

Репро подтверждает: краш даёт именно чтение атрибута объекта, загруженного до
rollback (`task_obj.id`), а не сам проигрыш гонки.

## Воспроизведение (скрипты в этом досье)

Скратч-БД: `postgresql://harness:harness@host.docker.internal:5433/ah303_repro`
(создана предыдущей сессией AH-303; зарегистрирована в реестре ресурсов).

- `repro.py` — минимальное репро (идемпотентно): winner берёт exclusive-резерв,
  loser грузит объект в свою «тиковую» сессию, проигрывает гонку (rollback
  внутри `reserve_task`), читает `task_obj.id` → `CRASH TYPE:
  sqlalchemy.exc.MissingGreenlet`. Проверено 12.12.2026 на голове task/AH-303.
- `repro_fixed.py` — фикс-форма: exclusive-ветка без rollback (проигравший
  возвращает None, объекты сессии читаемы: `task.code`, `task.retry_count` — OK);
  parallel-ветка со savepoint (`begin_nested`) — двойное взятие того же агента
  ловится `uq_task_run_active`, сессия остаётся пригодной. Вывод: `FIX VALIDATED`.

Запуск: `python3 .harness/plans/AH-303/repro.py` (из корня воркtree; скрипт
сам добавляет пути `ai-harness/backend/src` и `ai-harness`).

Если скратч-БД отсутствует (убрана уборкой ресурсов):
`CREATE DATABASE ah303_repro` (admin-DSN на хосте стенда), затем схема —
`alembic upgrade head` с `DATABASE_URL=postgresql+asyncpg://…/ah303_repro`
(по образцу `tests/conftest.py:43–60`), затем seed: `python -m db.seeds.seed_dev`
(идемпотентен, `ai-harness/db/seeds/seed_dev.py:1–5`); `repro.py` сам создаст
задачу ZZR-1 и назначения.

## Фикс-форма (проверена репро_fixed)

- **exclusive** (`reservation.py:60–62`): при `rowcount != 1` — просто
  `return None` БЕЗ rollback. Условный UPDATE, не совпавший со строкой, не
  оставляет грязных данных; незакоммиченных изменений шагов тика к моменту
  резерва нет (все шаги до `_launch_ready` коммитят: `stops.py:54`, `stops.py:130`,
  `scheduler.py:94`; автоблок внутри `_launch_ready` коммитит сама — `launch.py:351`).
- **parallel** (`reservation.py:37–50`): обернуть вставку `task_run` +
  heartbeat-UPDATE в savepoint `async with session.begin_nested():` — при
  IntegrityError откатится только savepoint (на уровне PG аборт-транзакцию без
  savepoint лечит только rollback — поэтому «просто убрать rollback» в parallel
  нельзя), вернуть None. Golden Reference: `ai-harness/backend/src/usecase/task/create_task.py:138–147`
  (гонка тегов: `begin_nested` + flush + `except IntegrityError`).

## Доменный срез

| Файл | Роль | Что смотреть |
|---|---|---|
| `ai-harness/daemon/runner/reservation.py` | ДЕФЕКТ: rollback общей сессии | строки 37–50 (parallel), 53–66 (exclusive); `release_reservation` (69–131) НЕ трогать |
| `ai-harness/daemon/scheduler/scheduler.py` | одна сессия на тик, порядок шагов | :65 (maker), :76–86 (sweep+stops), :186 (launch) |
| `ai-harness/daemon/scheduler/launch.py` | краш-сайт: чтение кандидатов после проигранной гонки | :342–346, :358–380, :371–384 |
| `ai-harness/daemon/scheduler/stops.py` | стоп-шаг (пострадавшая сторона: грузит объекты в общую сессию) | :49–56 (тик-шаг), :81, :121–130 |
| `ai-harness/backend/src/usecase/task/create_task.py` | Golden Reference savepoint | :138–147 |
| `ai-harness/tests/daemon/test_double_take.py` | Golden Reference теста гонки | :54–90 (`test_two_daemons_zero_double_take` — свежая сессия на попытку, поэтому MissingGreenlet не ловит) |
| `ai-harness/tests/daemon/test_tick_stops.py` | юнит-тесты стоп-механики (AC-2) | весь файл; использует `reserve_task` на :98 |
| `ai-harness/tests/daemon/test_parallel_matrix.py` | тесты parallel-резерва | :117 (`test_parallel_duplicate_reserve_guards`), :150 |
| `ai-harness/tests/conftest.py` | тестовая БД: drop/create + alembic + seed | :17–27 (DSN), :43–60, :95–97 (`expire_on_commit=False`) |

## Конвенции

- Тесты: `pytest tests/daemon` (и `tests/backend`) из каталога `ai-harness`;
  `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`
  (stand.json → unit.daemon/backend).
- Сессии в тестах: `async_sessionmaker(..., expire_on_commit=False)` — как в проде.
- Стиль: ruff (в т.ч. E501 — переносить длинные строки; прецеденты в истории
  коммитов), комментарии в коде — по-русски, ссылка на задачу/СТ.
- Коммиты: осмысленные, тематические (прецедент: «test(FNR-18): …», «fix(…)»).

## Контракты

Не применимо: межсистемных интерфейсов нет (внутренний механизм демона).
Схема БД, эндпоинты и порты не меняются → `.harness/stand.json` актуализация не
требуется (манифест существует и полон: backend :8000, frontend :8088,
postgres :5433, тестовая БД ai_harness_test).

## Границы работ

- НЕ менять семантику резервации: гонка по-прежнему выигрывается ровно один
  раз (условный UPDATE / `uq_task_run_active` — без изменений).
- НЕ трогать `run.py:355` (rollback своей короткой сессии s2 — корректно).
- НЕ трогать `release_reservation` и стоп-шаг `stops.py` (он корректен —
  коммитит до ожиданий; изменения его не касаются).
- Без миграций и изменений схемы; без изменений публичного API.

## Связи

- QA AH-286 завершает тестирование после фикса (постановка AH-303): после
  перевода AH-303 в «На тестировании» QA повторяет сценарий свипа №10.

## Исправление доказательства (12.12, третий прогон — прицельный)

Гейт отклонил предыдущий переход единственной причиной: claim о закрытии
U-6351255f ссылался на `dossier.md:45` — позицию текста ДО вставки секции
«Повторная верификация» (вставка сместила его на строку 21). Код и тесты
не менялись; отчёт этого прогона ссылается на актуальную строку, все claims
прогнаны через verify_claims (битых нет). Зеркало досье в главном checkout
обновлено.
