# AH-227 «ПСИ П.1 AH-193: два падения tests/backend вне истории» — план починки

Дата: 2026-12-08 · Этап: «К работе» (декомпозиция, `decomposer-methodology`) · Статус плана: готов к исполнению

## Вывод

Шлюз готовности входа пройден: работы распознаваемы, критерии приёмки проверяемы,
затронута одна система (тестовый набор `tests/backend` проекта ai-harness). Декомпозиция —
**одна атомарная задача AH-227, подзадачи не создаются**: решение владельца 08.12.2026
фиксирует ровно одну задачу-баг «на два падения», а П.1 ПСИ AH-193 остаётся строгим
(«… passed», ни одного «failed»). Ниже — диагностика с воспроизведением, корни обоих
падений, Golden Reference, AC и границы.

## Диагностика (воспроизведено Планировщиком 08.12.2026)

Среда прогона — контейнер агента, `uid=0` (root), системный `python3` (pytest 9.2.0,
alembic 1.20.1), тестовая БД доступна по `host.docker.internal:5433` (admin-коннект к
`ai_harness` проверен). Команда прогона — из `.harness/stand.json:35` (`unit.backend`):
`TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`,
каталог `ai-harness`.

Базовая линия — полный прогон `python3 -m pytest tests/backend -q`:

```
FAILED tests/backend/test_migrations.py::test_upgrade_downgrade_reupgrade - O...
FAILED tests/backend/test_settings_rest.py::test_project_path_created_and_inited
2 failed, 321 passed in 15.93s
```

Совпадает с ревизией ПСИ v2 («2 failed, 321 passed», `.harness/psi/AH-193/psi.md:184`)
и с отчётами разработки AH-195/AH-196: оба падения — базовая линия, не история AH-193.

### Падение 1: `test_migrations.py::test_upgrade_downgrade_reupgrade`

```
tests/backend/test_migrations.py:26: in _pg_exec
E   OSError: Multiple exceptions: [Errno 111] Connect call failed ('::1', 5433, 0, 0),
    [Errno 111] Connect call failed ('127.0.0.1', 5433)
```

Корень A — захардкоженный `localhost:5433` в двух местах теста: admin-DSN в `_pg_exec`
(`ai-harness/tests/backend/test_migrations.py:26`) и URL для subprocess'а alembic
(`ai-harness/tests/backend/test_migrations.py:39`). Из контейнера агента postgres
доступен только как `host.docker.internal:5433` (`.harness/stand.json:18-19`).

Корень B (латентный, проявится после починки A) — тест вызывает venv-скрипт
`ROOT/.venv/bin/alembic` через subprocess (`ai-harness/tests/backend/test_migrations.py:16,44`).
В контейнере `.venv` — артефакт host-машины (macOS): шебанг скрипта указывает на
`/Users/rustam/.../python`, которого в контейнере нет. Проверено зондом Планировщика:
`subprocess.run([".venv/bin/alembic", ...])` в контейнере даёт
`FileNotFoundError: [Errno 2] No such file or directory`. Guard `skipif` на
`ai-harness/tests/backend/test_migrations.py:33` проверяет только существование файла,
не исполнимость — тест не пропустится. Проверено зондом: `[sys.executable, "-m", "alembic",
"upgrade", "head"]` против чистой БД в контейнере — rc=0; `downgrade base` — rc=0
(пробная БД `ai_harness_mig_probe_227` создана и удалена).

### Падение 2: `test_settings_rest.py::test_project_path_created_and_inited`

```
E   Failed: DID NOT RAISE Exception
tests/backend/test_settings_rest.py:262: Failed
```

Корень — тест считает `/nonexistent/path/xyz` «некреабельным путём», но прогон идёт от
root (`uid=0`), а `prepare_path` создаёт недостающие директории по решению владельца
26.10.2026 (`ai-harness/backend/src/usecase/settings/projects.py:46`,
`DomainError` только при `OSError` — `projects.py:49`). Под root mkdir в корне ФС
успешен → исключение не возникает. Побочный эффект подтверждён: прогоны наградили
контейнер мусором `/nonexistent/path/...`. Продуктовый код ведёт себя как задумано —
это дефект предположения теста о среде, не баг продукта.

## Что сделать (по образцу, не по вкусу)

1. **`tests/backend/test_migrations.py` — хост из окружения.** Вывести admin-DSN
   `_pg_exec` и URL subprocess'а из `TEST_DATABASE_URL` (дефолт — текущий localhost):
   admin = URL без `+asyncpg` с заменой имени БД на `ai_harness`; subprocess-URL = база
   URL + `/{MIG_DB}`. Golden Reference: `ai-harness/tests/conftest.py:23` (дефолт),
   `ai-harness/tests/conftest.py:30` (вывод admin-DSN), `ai-harness/tests/daemon/test_pause_freeze.py:22-25`
   и `ai-harness/tests/daemon/test_pause_freeze.py:106` (прецедент AH-194, починка той же болезни).
2. **`tests/backend/test_migrations.py` — alembic переносимо.** Заменить
   `subprocess.run([str(VENV / "alembic"), ...])` на `[sys.executable, "-m", "alembic", ...]`;
   guard `skipif` — по наличию модуля `alembic` (`importlib.util.find_spec`), а не файла
   `.venv/bin/alembic`. На host-машине поведение эквивалентно (pytest из `.venv` →
   `sys.executable` — тот же интерпретатор), в контейнере — единственный рабочий вариант.
3. **`tests/backend/test_settings_rest.py` — честный некреабельный путь.** Негатив
   строить в песочнице `tmp_path`: создать обычный ФАЙЛ и указать путь
   `<файл>/sub` — несуществующий путь, у которого родитель — файл. `mkdir` падает
   `NotADirectoryError` при любом пользователе, включая root, и оборачивается в
   `DomainError «Не удалось создать директорию …»` (`projects.py:46-49`) — ветка
   покрыта детерминированно. Важно: сам файл-родитель даёт ДРУГУЮ ветку с другим
   текстом («Путь указывает на файл…», `projects.py:42`), поэтому путь именно
   `<файл>/sub`, а не сам файл. `/nonexistent` больше не затрагивается.

## Критерии приёмки

- **AC-1** `python3 -m pytest tests/backend/test_migrations.py::test_upgrade_downgrade_reupgrade -q`
  (с `TEST_DATABASE_URL` на `host.docker.internal:5433`) — `1 passed`;
- **AC-2** `python3 -m pytest tests/backend/test_settings_rest.py::test_project_path_created_and_inited -q` — `1 passed`;
- **AC-3** `python3 -m pytest tests/backend -q` из каталога `ai-harness` — «… passed»,
  ни одного «failed» (базовая линия 08.12.2026: `2 failed, 321 passed`; после починки —
  `323 passed` и зелёный пункт П.1 ПСИ AH-193);
- **AC-4** негатив ветки создания директории сохранён под root: при пути
  `<файл в tmp_path>/sub` тест получает `DomainError` с «Не удалось создать»
  (проверяется самим AC-2 — ветка внутри теста).

## Границы (что НЕ входит)

- Продуктовый код `backend/src/usecase/settings/projects.py` и миграции не меняются:
  поведение `prepare_path` соответствует решению владельца 26.10.2026.
- `pytest.skip`/`xfail` под root — НЕ решение: П.1 строг к «failed», но прятать ветку
  от прогона — потеря покрытия; негатив обязан работать на любом пользователе.
- Уборка мусора `/nonexistent` в ФС контейнера вне скоупа (создана прошлыми прогонами
  от root; удаление вне проекта — решение человека).
- `.harness/stand.json` актуализация не требуется: порты, эндпоинты и схемы не меняются
  (правка только тестов). Порты трекера 8000/8088/5433 — из `stand.json`, новых не выделять.
- История AH-193 и её ПСИ-документ не правятся в этой задаче: зелёный П.1 —
  следствие, проверяется перечиткой пункта после AC-3.

## DAG и связи

Одна атомарная задача — AH-227 (одна система: тестовый набор `tests/backend`).
Предшественников нет; потребителей — история AH-193: её гейт M6 (закрытие по ПСИ)
заблокирован, пока П.1 красный, т.е. AH-193 waits-for AH-227 (ребро на стороне AH-193,
в карточку AH-227 исходящих рёбер не добавляется — направление зависимости чужое).
С AH-185/AH-192 пересечений по файлам нет.

## Верификация исполнителя

Финальная проверка — `harness_check` и полный прогон AC-3 из каталога `ai-harness`
с `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`
(значение из `.harness/stand.json:35`). Коммит — осмысленный, один: тесты базовой линии.
