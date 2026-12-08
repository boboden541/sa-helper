# AH-227 — dev_report: починка двух падений базовой линии tests/backend

Дата: 08.12.2026 · Этап: «В работе» (developer) · Коммит: `d17a46a` (main, worktree задачи)

## Реализованные изменения

- Эндпоинты: не менялись (в границах задачи).
- Таблицы / Коллекции: не менялись.
- Продуктовый код: не менялся (`backend/src/usecase/settings/projects.py` — поведение
  `prepare_path` соответствует решению владельца 26.10.2026).
- Изменённые файлы (2, только тесты):
  - `ai-harness/tests/backend/test_migrations.py` — чеклист №1 и №2;
  - `ai-harness/tests/backend/test_settings_rest.py` — чеклист №3.

## Что сделано по пунктам чеклиста

### №1 — DSN из TEST_DATABASE_URL (test_migrations.py:25-31, :37, :50)

По образцу `tests/conftest.py:22-30` (прецедент AH-194: `tests/daemon/test_pause_freeze.py:17-25`):

- `TEST_URL` — из `os.environ["TEST_DATABASE_URL"]`, дефолт localhost сохранён;
- `ADMIN_URL` для `_pg_exec` (drop/create/drop MIG_DB) = TEST_URL без `+asyncpg`,
  имя базы → `ai_harness` (как `conftest.py:30`);
- `MIG_URL` для subprocess'а alembic = база TEST_URL + `/{MIG_DB}`; alembic читает
  `TEST_DATABASE_URL` в `db/migrations/env.py:26-29` — дизайн теста сохранён.

### №2 — alembic переносимо (test_migrations.py:44-46, :56-62)

- `subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, ...)` вместо
  venv-скрипта `.venv/bin/alembic` (в контейнере его шебанг указывает на
  macOS-интерпретатор host-машины — зонд Планировщика: FileNotFoundError);
- guard `skipif` — по `importlib.util.find_spec("alembic")`, а не по существованию
  файла `.venv/bin/alembic` (старый guard пропускал неисполнимый скрипт в прогон);
- константа `VENV` удалена.

### №3 — честный некреабельный путь (test_settings_rest.py:261-269)

- Негатив строится в песочнице `tmp_path`: создаётся обычный ФАЙЛ `not_a_dir`,
  путь проекта — `<файл>/sub`. `mkdir(parents=True)` с файлом на пути падает
  `NotADirectoryError` (подкласс `OSError`) при любом пользователе, включая root,
  → `DomainError «Не удалось создать директорию …»` (`projects.py:44-50`).
- Ровно `<файл>/sub`, не сам файл: путь-файл даёт ДРУГУЮ ветку с другим текстом
  («Путь указывает на файл…», `projects.py:40-43`).
- `/nonexistent` больше не используется (под root успешно создаётся —
  дефект предположения теста о среде, побочный эффект — мусор в ФС контейнера).

## TDD

RED = сама базовая линия, зафиксирована до правок: полный прогон
`TEST_DATABASE_URL=…host.docker.internal:5433/ai_harness_test python3 -m pytest tests/backend -q`
→ `2 failed, 321 passed` (оба падения — целевые тесты). GREEN: правки тестов
(продуктовый код не менялся) → 4/4 зелёных (см. ниже).

## Верификация (все команды из каталога ai-harness)

| AC | Команда | Результат |
|---|---|---|
| AC-1 | `TEST_DATABASE_URL=…host.docker.internal:5433/ai_harness_test python3 -m pytest tests/backend/test_migrations.py::test_upgrade_downgrade_reupgrade -q` | `1 passed` |
| AC-2 | то же для `tests/backend/test_settings_rest.py::test_project_path_created_and_inited -q` | `1 passed` |
| AC-3 | `… python3 -m pytest tests/backend -q` | **`323 passed`**, ни одного failed (базовая линия: `2 failed, 321 passed`) |
| AC-4 | негатив ветки создания — внутри AC-2 (`pytest.raises(match="Не удалось создать")` на пути `<файл>/sub`) под root (uid=0) | зелёный |

Гейты:

- Линт: `ruff check` + `ruff format --check` на обоих файлах — чисто.
- Impact-лестница: изменены только тесты, импортёров нет; полный прогон набора — зелёный.
- Coverage: инструмента нет — skipped.
- `harness_check`: проверок не настроено (`.harness/checks.json` отсутствует) — passed;
  проверено перечисленными командами.
- `.harness/stand.json`: порты/эндпоинты/схемы не менялись — актуализация не требуется.

## Границы соблюдены

Продуктовый код и миграции не тронуты; skip/xfail под root не применялись (негатив
детерминированный); ПСИ-документ AH-193 не правился (зелёный П.1 — следствие AC-3);
мусор `/nonexistent` в ФС контейнера от прошлых прогонов не удалялся (вне скоупа,
решение человека).

## Следствия для конвейера

П.1 ПСИ AH-193 (общий регресс `tests/backend`) — теперь зелёный; гейт M6 истории
AH-193 разблокирован (ребро на стороне AH-193, в AH-227 исходящих рёбер нет).
