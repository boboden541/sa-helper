# AH-281 — отчёт подготовки к тестированию (этап «Готово к тестированию»)

Дата: 2026-12-10 · Агент: Тестировщик-подготовщик (`qa-preparation`) · Статус: qa_ready → smart-чеклист тестировщика составлен, предлагаю переход «На тестирование»

## Вход

- Постановка (AH-281, канон СТ §4.1.2 + 4 AC), developer-чеклист 6/6 (закрыт), dev_report v1/v1b.
- review_report v2 (вердикт APPROVED, 15/15, 5 мутаций пойманы), review_prep_report v1.
- Досье: dossier.md (§3 — контракт СТ §4.1.2.2, §5 — потребители 4.2.2/4.5.2, §8 — границы).
- Код: `ai-harness/backend/src/domain/pipeline_state.py`, `ai-harness/backend/src/repository/project_queries.py`, `ai-harness/tests/backend/test_pipeline_state.py` (коммит 1419a37).

## Особенность объекта проверки

Результат задачи — библиотечный уровень: чистая доменная функция + единая точка запроса.
API-эндпоинтов и интеграции с демоном НЕТ и быть не должно (4.5.2 и 4.2.2 — следующие
задачи DAG, границы). Наблюдаемые слои для тестировщика:

1. **Юнит-тесты AC** (`tests/backend/test_pipeline_state.py`, 10 кейсов) — артефакт разработки;
2. **Независимые вызовы доменной функции** через REPL (`PYTHONPATH=backend/src python -c …`) — правило/порядок проверяются БЕЗ доверия коду тестов;
3. **Живая тестовая БД** — снапшот всех проектов единой точкой (сниппет ниже, проверен в подготовке);
4. **Регресс** — полный пакет `tests/backend` (353 baseline), ruff, неизменность существующего поведения (потребители не подключены).

## Среда (проверено прогонами подготовки 10.12.2026)

- Из контейнера агента постгрес доступен через `host.docker.internal:5433`:
  `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`
  (дефолт conftest — localhost:5433, в среде агента не работает, tests/conftest.py:22-24).
- Прогон подготовки: `pytest tests/backend/test_pipeline_state.py -v` → **10 passed** за ~0.7 c.
- Прогон подготовки GR-образца: `pytest tests/daemon/test_pause_freeze.py` → **1 passed**.

## Сниппеты независимой проверки (проверены в подготовке — копировать из отчёта)

AC-4.1.2.1–3 из REPL (запуск из каталога `ai-harness/`):

```bash
PYTHONPATH=backend/src python -c "
from domain.pipeline_state import project_conveyor_state as f
print(f(True, False, 'ok').blocked, f(True, False, 'ok').reasons)        # True ('paused',)
print(f(True, True, 'missing').reasons)                                  # ('paused', 'archived', 'path')
print(f(True, False, 'missing').reasons, f(True, False, 'readonly').reasons)  # ('paused', 'path') x2
print(f(False, False, 'missing').blocked, f(False, False, 'unknown').blocked) # True False
"
```

Живая БД — снапшот всех проектов единой точкой (поднимает БД как conftest: drop/create +
alembic head + seed; сохранить в /tmp/qa_snap_check.py, запуск из `ai-harness/`):

```python
# /tmp/qa_snap_check.py — PYTHONPATH=backend/src python /tmp/qa_snap_check.py
import asyncio, os
TEST_URL = "postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test"
ADMIN_URL = "postgresql://harness:harness@host.docker.internal:5433/ai_harness"

async def setup_db():
    import asyncpg
    admin = await asyncpg.connect(ADMIN_URL)
    await admin.execute('DROP DATABASE IF EXISTS "ai_harness_test"')
    await admin.execute('CREATE DATABASE "ai_harness_test"')
    await admin.close()
    os.environ["TEST_DATABASE_URL"] = TEST_URL
    os.environ["DATABASE_URL"] = TEST_URL
    from alembic import command
    from alembic.config import Config
    await asyncio.to_thread(command.upgrade, Config("alembic.ini"), "head")
    from db.seeds.seed_dev import seed
    await seed()

async def main():
    await setup_db()
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from repository.project_queries import project_conveyor_states
    engine = create_async_engine(TEST_URL)
    async with async_sessionmaker(engine)() as s:
        # расклад как в AC-4.1.2.4: AH — пауза, ZP — архив+missing, ZC — unknown
        await s.execute(text("UPDATE project SET paused = true, paused_at = now(), path_status = 'ok' WHERE mnemonic = 'AH'"))
        import uuid
        await s.execute(text("INSERT INTO project (id, name, mnemonic, path, is_archived, path_status) VALUES (:id, 'Архивный', 'ZP', '/tmp/zp', true, 'missing')"), {"id": uuid.uuid4()})
        await s.execute(text("INSERT INTO project (id, name, mnemonic, path, path_status) VALUES (:id, 'Чистый', 'ZC', '/tmp/zc', 'unknown')"), {"id": uuid.uuid4()})
        await s.commit()
        snap = await project_conveyor_states(s)
        print(f"проектов в снапшоте: {len(snap)}")
        for pid, p in sorted(snap.items(), key=lambda kv: kv[1].mnemonic):
            st = p.state
            print(f"{p.mnemonic:8} | archived={st.archived!s:5} | paused={st.paused!s:5} | path={st.path_status:7} | blocked={st.blocked!s:5} | reasons={st.reasons} | path_blocked={st.path_blocked}")
        # уборка: project не входит в TRUNCATE фикстуры — вернуть как было
        await s.execute(text("UPDATE project SET paused = false, paused_at = NULL, pause_reason = NULL, path_status = 'unknown', path_detail = NULL WHERE mnemonic = 'AH'"))
        await s.execute(text("DELETE FROM project WHERE mnemonic IN ('ZP', 'ZC')"))
        await s.commit()
    await engine.dispose()

asyncio.run(main())
```

Ожидаемый вывод (получен в подготовке 10.12.2026):

```
проектов в снапшоте: 3
AH       | archived=False | paused=True  | path=ok      | blocked=True  | reasons=('paused',) | path_blocked=False
ZC       | archived=False | paused=False | path=unknown | blocked=False | reasons=() | path_blocked=False
ZP       | archived=True  | paused=False | path=missing | blocked=True  | reasons=('archived', 'path') | path_blocked=True
```

## Smart-чеклист тестировщика (checklist_kind=tester, 14 пунктов)

# Позитивное покрытие AC (артефакт разработки)
1. Прогнать тест-файл AC: из каталога `ai-harness/` выполнить `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test python -m pytest tests/backend/test_pipeline_state.py -v` → все 10 тестов PASSED, 0 failed (подготовка 10.12.2026: 10 passed за ~0.7 c).
2. По выводу `-v` сверить покрытие постановки: `test_ac_4_1_2_1_…` (AC-4.1.2.1), 4 кейса `test_ac_4_1_2_2_…[missing/readonly/ok/unknown]` (AC-4.1.2.2 по значению), `test_ac_4_1_2_3_…` (AC-4.1.2.3), `test_ac_4_1_2_4_…` (AC-4.1.2.4) → нет AC без теста, все PASSED.

# Независимая проверка правила и порядка (REPL, без доверия коду тестов)
3. AC-4.1.2.1: `PYTHONPATH=backend/src python -c "from domain.pipeline_state import project_conveyor_state as f; s=f(True,False,'ok'); print(s.blocked, s.reasons)"` → `True ('paused',)`; при трёх признаках `f(True,True,'readonly')` → `reasons[0]=='paused'` — «пауза» первая и при нескольких причинах.
4. AC-4.1.2.2 по значению: `f(False,False,'missing')` и `f(False,False,'readonly')` → `blocked=True`, `path_blocked=True`, `reasons=('path',)`; `f(False,False,'ok')` и `f(False,False,'unknown')` → `blocked=False`, `path_blocked=False`, `reasons=()`.
5. AC-4.1.2.3: `f(True,False,'missing')` и `f(True,False,'readonly')` → ровно `('paused', 'path')` — две причины в порядке «пауза, путь» (карточка сокращает канон; полный порядок — п.6).
6. Полный порядок канона СТ §4.1.2.2 п.5: `f(True,True,'missing')` → `blocked=True`, `reasons=('paused','archived','path')`.

# Краевые и негативные (в т.ч. пометки ревью)
7. unknown не даёт причины пути: `f(True,False,'unknown')` → ровно `('paused',)` — одна причина; «path» для unknown не добавляется (unknown не блокирует — поведение «как до доработки»).
8. Мусорный path_status (advisory ревью №2 — значение проходит без валидации): `f(False,False,'garbage')` → функция не падает, `blocked=False`, `path_status` возвращается как есть (`'garbage'`); валидность значения гарантирует CHECK миграции 0025 — задокументированное поведение чистой функции, НЕ дефект.
9. Живая БД, негатив «неизвестный путь — запуск разрешён»: в свежей тестовой БД (после seed) сид-проект AH имеет `path_status='unknown'` → в снапшоте `blocked=False`, `reasons=()` (сниппет части 1 до UPDATE: «проектов в снапшоте: 1 / AH … blocked=False»).

# Живая БД: единая точка запроса (контракт потребителей 4.2.2/4.5.2)
10. Снапшот по ВСЕМ проектам без фильтра архива: сниппет /tmp/qa_snap_check.py (расклад AH/ZP/ZC) → в снапшоте 3 проекта, архивал ZP ВКЛЮЧЁН с `blocked=True`, `reasons=('archived','path')`, `path_blocked=True`; AH → `('paused',)`; ZC → `blocked=False` (сверить с ожидаемым выводом в отчёте).
11. Глобальная пауза демона не входит в расчёт: `grep -n "daemon.paused\|app_setting" ai-harness/backend/src/domain/pipeline_state.py ai-harness/backend/src/repository/project_queries.py` → 0 совпадений; источник данных функции — только переданные признаки/один SELECT по `project` (глобальную паузу демон проверяет отдельно — существующее поведение daemon/scheduler/launch.py).

# AC-4.1.2.4: герметичность «только база»
12. Тест `test_ac_4_1_2_4_all_projects_one_query_and_no_fs` PASSED: счётчик запросов на движке = ровно 1; подменённые дисковые проверки (os.path.isdir/exists, os.access, os.stat, Path.is_dir/exists/stat) не сработали (обращение к ФС уронило бы тест — чувствительность подтверждена мутациями M3/M4 ревью: «один SELECT, выполнено 2» и «обратился к ФС: os.path.isdir»).

# Регресс затронутой функциональности
13. Полный пакет backend и GR-образец: `python -m pytest tests/backend` → **353 passed**, exit 0 (baseline разработчика и ревью); `python -m pytest tests/daemon/test_pause_freeze.py` → 1 passed (подготовка: подтверждено). Полный пакет `tests/daemon` одним прогоном в среде агента НЕ запускать — падает по предсуществующей инфраструктурной причине (unknown U-4eb08af4, вне задачи), одиночные daemon-файлы зелёные.
14. Границы не нарушены: `ruff check ai-harness` (из корня репозитория) → чисто; `grep -rn "pipeline_state\|project_queries" ai-harness --include=*.py` → совпадения ТОЛЬКО в трёх файлах диффа (domain/pipeline_state.py, repository/project_queries.py, tests/backend/test_pipeline_state.py) — потребители (демон 4.2.2, API 4.5.2, фронт usecase/settings/pipeline.py, отбор daemon/scheduler/launch.py) не подключены, существующее поведение не изменено.

## Риски и что НЕ проверяется (вне скоупа задачи)

- **Потребители не подключены осознанно**: `GET /pipeline-status` (4.5.2) и отбор тика демона (4.2.2) ещё читают по-старому — проверять их поведение в этой задаче НЕ нужно; наблюдаемый результат — только новые модуль, точка запроса и их тесты.
- **Запись состояний** (пауза/путь — 4.2.1, 4.5.1) вне задачи: расчёт читает значения, кто их пишет — не проверяем.
- **stand.json** не актуализируется (нет эндпоинтов/схем/сервисов — dossier §7); live-стенд БД остаётся на alembic 0024 — на задачу не влияет (тестовая БД поднимается миграциями кода).
- Коды причин (`paused`/`archived`/`path`) СТ не закрепляет — проверять СООТВЕТСТВИЕ ПОРЯДКА и состава причин, а не «канонические» строки; литералы в тестах намеренные (advisory ревью №1).

## Вывод

Все 4 AC покрыты проверяемыми сценариями (позитив, негатив, краевые, регресс), каждый шаг
воспроизводим руками и проверен на воспроизводимость в подготовке. Препятствий для перевода
задачи в «На тестирование» нет — предлагаю `qa_ready → in_testing`.
