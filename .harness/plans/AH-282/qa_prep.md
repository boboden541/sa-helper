# AH-282 — план тестирования (этап «Готово к тестированию», qa-prep, 2026-12-11)

Вход: постановка СТ FNR_17 §4.2.1 (канон в plan.md §3), dev_report v3, review_report v4
(VERDICT APPROVED, blocking 0, advisory 0). Реализация: шаг тика
`_tick_project_paths` (`ai-harness/daemon/scheduler/ticks.py:104-190`), выделенный пул
`_path_check_pool` (ticks.py:79-100), формула проверки `daemon/path_check.py:35-46`,
вставка в тик — до отбора кандидатов и на паузе (scheduler.py:107, scheduler.py:91).
Тестирование на этом статусе НЕ проводится — ниже план для чеклиста тестировщика
(`checklist_kind=tester`, 16 пунктов), каждый — воспроизводимый шаг с наблюдаемым
результатом.

## 1. Каналы наблюдения (стенд)

| Что смотрим | Как |
|---|---|
| Состояние пути проекта | `docker exec ai-harness-postgres psql -U harness -d ai_harness -c "SELECT mnemonic, path_status, path_detail, path_checked_at FROM project WHERE mnemonic LIKE 'PQA%'"` — столбцы миграции 0025 (`db/migrations/versions/0025_project_conveyor_state.py:53-59`) |
| Уведомления | та же БД: `SELECT code, event_key, message, created_at, resolved_at FROM notification WHERE event_key='provider_or_path_down' ORDER BY created_at` (таблица `notification`, `backend/src/repository/models/journal.py:99`); человекочитаемо — колокол UI :8088 «Система ждёт человека», API `GET /api/v1/notifications` (`backend/src/api/controllers/journal/chronicle.py:36-41`), закрытие — POST /api/v1/notifications/{id}/resolve |
| Шаг в логе тика | `docker logs ai-harness-daemon --since 2m | grep project_paths` — summary шага пишется в лог тика (`daemon/main.py:58-60`) |
| Пауза конвейера | POST /api/v1/pipeline-pause {"paused":true|false} (`backend/src/api/controllers/settings/pipeline.py:77`), проверка GET /api/v1/pipeline-paused |
| Автотесты | `pytest tests/daemon/test_project_paths_tick.py` из `ai-harness`, TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test (конвенция AH-278 §6) |

Путь проекта указывается «как на компьютере»; демон переводит его в контейнер правилом
`host_to_container` (HARNESS_HOST_HOME=/Users/rustam ↔ HARNESS_CONTAINER_HOME=/app/host-home,
`backend/src/infrastructure/paths.py:35-47`). Каталоги для демо-проектов создавать по
`/app/host-home/<имя>` — демон видит их как содержимое домашней директории компьютера.

## 2. Предусловия (что видно в среде 11.12.2026)

1. **Схема стенда без миграции 0025**: `select version_num from alembic_version` в БД
   `ai_harness` → `0024`, столбцов `path_%` на `project` нет. Нужно: из worktree
   `DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness python -m alembic upgrade head`
   (миграция 0025 merged в main, AH-280 — добавление столбцов, риск низкий).
2. **Образ демона стенда без кода ветки**: в контейнере ai-harness-daemon
   `from daemon import path_check` — ImportError, `_path_check_pool` в ticks.py
   отсутствует (проверено 11.12.2026). Нужно: из worktree
   `docker compose build daemon && docker compose up -d daemon` (штатный путь compose).
3. Тестовый проект-демо: mnemonic `PQA`, каталог `/app/host-home/pp-qa-demo`.
4. После тестирования — откат: демо-проекты/уведомления/каталоги удалить, демон
   пересобрать из main (пункт 16 чеклиста).

## 3. Чеклист тестировщика (16 пунктов)

| № | Пункт | Метод |
|---|---|---|
| 1 | Предусловие: миграция ≥0025 на БД стенда, демон работает на коде ветки (`path_check` импортируется, лимит 5.0) | стенд |
| 2 | Предусловие: демо-проект PQA создан; до первого тика `path_status='unknown'`, `path_checked_at` NULL (СТ §4.2.1.4 «Не проверен») | стенд |
| 3 | AC-4.2.1.1: каталог есть и доступен на запись → `ok`, деталь пустая, `path_checked_at` обновляется каждым тиком | стенд |
| 4 | AC-4.2.1.2 + НФТ 5.2: каталог удалён → `missing` с деталью «Каталог не существует: /Users/rustam/pp-qa-demo» ≤35 с; уведомление code=PQA, событие `provider_or_path_down`, текст «Путь проекта PQA недоступен: …»; второй тик уведомлений не плодит | стенд |
| 5 | AC-4.2.1.3: каталог восстановлен → `ok`, уведомление закрыто (resolved_at заполнен, в открытом списке отсутствует) | стенд |
| 6 | AC-4.2.1.4: `readonly` + деталь «Нет права записи: …» + уведомление. chmod НЕ воспроизводит (демон root — досье plan.md §7): автотест `test_ac_421_4_readonly_raises_notification`; опционально стенд — ro-маунт | автотест (+опц. стенд) |
| 7 | Краевой: цепочка ok→readonly→missing→readonly — открытое уведомление ровно одно (не дублируется и не снимается переходами вниз); при недоступности ro-маунта — зафиксировать root-нюанс, идемпотентность закреплена частичным UNIQUE (notifications.py:39-41) | стенд (опц.) |
| 8 | AC-4.2.1.5 + НФТ 5.1: проверка 60 с → unknown с дословной деталью «Проверка не завершилась за 5 секунд», поздний результат не перезаписывает, тик ≤6 с, остальные шаги живы | автотест `test_ac_421_5_timeout_unknown_and_tick_finishes` |
| 9 | Негативный контракт СТ п.7: missing→unknown→ok — уведомление открыто на всех трёх шагах, снимает только missing/readonly→ok | автотест `test_unknown_transition_keeps_notification_open` |
| 10 | AC-4.2.1.6: архивный проект — два тика, path_status/path_checked_at заморожены | стенд (POST /projects/{id}/archive) |
| 11 | AC-4.2.1.7: глобальная пауза true → шаг выполняется: missing пишется, уведомление поднимается; паузу снять | стенд (POST /pipeline-pause) |
| 12 | AC-4.2.1.8: проект удалён между чтением и записью → тик без ошибки, остальные записаны; heartbeat не роняется | автотест `test_ac_421_8_project_deleted_between_read_and_write` |
| 13 | НФТ 5.3/5.4: ≤2 обращения к БД на шаг (20 проектов), ровно 1 проверка каталога на проект за тик (60 за три тика) | автотесты `test_nft_query_budget_two_statements`, `test_nft_one_disk_check_per_project` |
| 14 | Путь вне домашней директории (СТ §4.2.1.1.3): PQA3 с path=/tmp/pp-outside-qa → честный `missing` с деталью, содержащей путь как на компьютере | стенд |
| 15 | Регресс: полный `pytest tests/daemon` → 153 passed (138 baseline + 15); backend-соседи `test_project_conveyor_state` + `test_pipeline_health` + `test_journal_stage5` → 19 passed | автотесты |
| 16 | Очистка/откат: демо-проекты, уведомления, каталоги удалены; демон пересобран из main; лог демона без traceback | стенд |

## 4. Покрытие постановки

AC-4.2.1.1→п.3, 4.2.1.2→п.4, 4.2.1.3→п.5, 4.2.1.4→п.6-7, 4.2.1.5→п.8, 4.2.1.6→п.10,
4.2.1.7→п.11, 4.2.1.8→п.12, 4.2.1.9 (НФТ)→п.4 (5.2), п.8 (5.1), п.13 (5.3/5.4).
Формула и перевод пути — п.2-5/14 (плюс автотесты `test_check_directory_*`).
Переходы вниз с одним уведомлением — п.7; негативный контракт unknown — п.9.
Границы (4.2.2, 4.5.2, UI 5.1.2/5.2.1) в план НЕ входят — проверяются в своих задачах.

## 5. Риски и особенности

1. **Root-нюанс** (plan.md §7, проверено 10.12.2026): тесты и демон-контейнер работают
   от root — `os.access(dir_0500, W_OK)` возвращает True, поэтому readonly на стенде
   воспроизводится только ro-маунтом; в автотестах — подменой. Это свойство формулы
   СТ, поведение не ухудшается.
2. Пункт 11 трогает весь трекер (глобальная пауза замораживает автоматику статусов) —
   выполнять между тиками и ОБЯЗАТЕЛЬНО снять паузу после.
3. Стендовые пункты требуют пересборки демона из ветки и миграции 0025 (предусловия
   п.1-2) — до слияния ветки стенд временно живёт кодом задачи; откат — п.16.
4. AC-4.2.1.5/4.2.1.8 и НФТ-счётчики на стенде руками не воспроизводятся (нужны
   зависший сетевой маунт / точная гонка) — СТ предписывает модульные тесты, они и есть
   метод проверки.
