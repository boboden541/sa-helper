# AH-282 — контрольные точки прогона разработчика (2026-12-10)

Baseline (до правок): `pytest tests/daemon` — **138 passed** за 14 с
(TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test;
localhost:5433 из контейнера недоступен, host.docker.internal работает).

## TDD RED (зафиксирован)
Создан `ai-harness/tests/daemon/test_project_paths_tick.py` (13 тестов):
`pytest tests/daemon/test_project_paths_tick.py` → **13 failed** —
`ModuleNotFoundError: daemon.path_check` / нет `Daemon._tick_project_paths`.
Тесты опираются только на публичный контракт СТ §4.2.1.

## Состав работ (чеклист)
1. path_check.py — формула СТ §4.2.1.2.2-3, константа 5 с, подменяемая в тестах.
2. `_tick_project_paths` в TicksMixin + вставка в tick() (обычный путь до _launch_ready
   и ветка паузы), try/except по образцу flap-watch.
3. Изоляция: asyncio.to_thread на каждый проект под общим asyncio.wait(timeout=5);
   по таймауту — unknown «Проверка не завершилась за 5 секунд», поздние результаты
   отбрасываются (задача отменяется — сопрограмма не пишет результат).
4. Уведомления: raise_event на ok|unknown → missing|readonly, resolve на
   missing|readonly → ok; unknown уведомление не трогает.
5. Запись — одним executemany-UPDATE (AC-4.2.1.8: 0 строк — не ошибка) + 1 commit.

## Чекпоинт 2 (10.12.2026, продолжение оборванного прогона) — ЗЕЛЁНО

Причина падений прошлого прогона (22 failed в полном наборе) найдена и устранена:
фикстура делала `TRUNCATE project … CASCADE` — стирала сид-проект 'AH' и
flow-справочники, на которые опираются соседние daemon-тесты (conftest-стиль:
«справочники живут», project не усекается). Плюс фикстура не убирала за собой
свои PP-проекты после теста. Фикс: project из TRUNCATE исключён, свои строки
убираются адресно (`DELETE FROM project WHERE mnemonic LIKE 'PP%'`) до и после
теста; утверждения сделаны нечувствительными к чужим не-архивным проектам
(шаг проверяет ВСЕ не-архивные — сид AH теперь тоже в проверке, его вызовы
не в счёт: `[c for c in calls if c == tmp]`).

- `pytest tests/daemon/test_project_paths_tick.py` → **13 passed** за 8.6 с.
- Пара с бывшим конкурентом: my файл + test_stand_verify → **17 passed**.
- Полный набор: `pytest tests/daemon` → **151 passed** (138 baseline + 13), 0 failed.
- Затронутые backend: test_project_conveyor_state + test_pipeline_health → 9 passed;
  test_journal_stage5 (raise_event/resolve) → 10 passed.
- Дополнено в тест AC-4.2.1.5: «поздний результат не перезаписывает»
  (release.set() → sleep 0.3 → строка по-прежнему unknown с деталью таймаута).
- Коммиты: 7d6b4bf (шаг), 08b120c (тесты).
