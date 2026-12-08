# AH-227 — отчёт подготовки к тестированию (qa_ready → in_testing)

Дата: 08.12.2026 · Этап: «Готово к повторному тестированию» (`qa-preparation`) · Роль: Тестировщик-подготовщик

## Вход

- Постановка: два падения базовой линии `tests/backend` вне истории AH-193 (ПСИ П.1 строгий).
- План: `.harness/plans/AH-227/plan.md` (диагностика, корни, AC-1–AC-4, границы).
- dev_report: `.harness/plans/AH-227/dev_report.md` (коммит `d17a46a`, только 2 тестовых файла).
- Developer-чеклист: закрыт 4/4. Чеклист тестировщика до этого этапа отсутствовал — создан ниже.

## Пригодность среды (проверка готовности, не тестирование)

- Тестовая БД доступна из контейнера: `host.docker.internal:5433` — TCP-коннект успешен.
- `python3 -m pytest --version` → pytest 9.2.0; `import alembic` → 1.20.1 —
  skipif-гард `test_migrations.py:44-46` (по `find_spec("alembic")`) не сработает,
  тест миграций реально исполняется, а не пропускается.
- Канон прогона из контейнера — `.harness/stand.json` `unit.backend` (строка 35):
  `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`,
  каталог `ai-harness` (alembic script_location относительный).

## Smart-чеклист тестировщика (checklist_kind=tester, 8 пунктов)

### TC-1 (AC-1) — точечный прогон починенного теста миграций
Действие (Терминал, из каталога ai-harness):
`TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test python3 -m pytest tests/backend/test_migrations.py::test_upgrade_downgrade_reupgrade -q`.
Ожидаемый результат: последняя строка «1 passed»; статус именно **passed, не skipped** —
миграции реально исполняются (upgrade head → идемпотентный повтор → downgrade base →
повторный upgrade в своей базе `ai_harness_mig_test_*`). Фактический результат: ______

### TC-2 (AC-2/AC-4) — точечный прогон починенного теста проектов (позитив + негатив)
Действие (Терминал, из каталога ai-harness):
`TEST_DATABASE_URL=…host.docker.internal:5433/ai_harness_test python3 -m pytest tests/backend/test_settings_rest.py::test_project_path_created_and_inited -q`.
Ожидаемый результат: «1 passed» — в одном тесте проверены позитивные ветки (несуществующая
директория создаётся, получает git-репозиторий с начальным коммитом; существующий репозиторий
не трогается) и негативная: создание по пути `<файл>/sub` внутри tmp_path даёт
DomainError «Не удалось создать» детерминированно под root (uid=0), без обращения к
`/nonexistent`. Фактический результат: ______

### TC-3 (AC-3 = П.1 ПСИ AH-193) — полный регресс tests/backend
Действие (Терминал, из каталога ai-harness):
`TEST_DATABASE_URL=…host.docker.internal:5433/ai_harness_test python3 -m pytest tests/backend -q`.
Ожидаемый результат: последняя строка «… passed» и ни одного «failed»/«error»
(эталон разработчика: 323 passed); `FAILED tests/backend/test_migrations.py::test_upgrade_downgrade_reupgrade`
и `FAILED tests/backend/test_settings_rest.py::test_project_path_created_and_inited` в выводе
отсутствуют. Ожидание дословно совпадает с пунктом П.1 документа ПСИ AH-193 — по этому
прогону П.1 закрывается вердиктом «✓ пройден», известные падения из «Замечаний» п.1 ПСИ
не воспроизводятся. Команда ПСИ приведена для host-прогона; из контейнера агента добавляется
TEST_DATABASE_URL (канон `unit.backend` stand.json). Фактический результат: ______

### TC-4 — краевой случай: стабильность повторного прогона
Действие: сразу повторить команду TC-3 второй раз подряд.
Ожидаемый результат: тот же зелёный итог без failed — leftover-состояние первого прогона
не ломает повтор (база `ai_harness_test` пересоздаётся конфестом на старте, база миграций
`ai_harness_mig_test_{pid}_{time}` уникальна на прогон). Фактический результат: ______

### TC-5 — краевой случай: DSN берётся из окружения, а не захардкожен (суть починки падения 1)
Действие (Терминал, из каталога ai-harness):
`TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test_qa227 python3 -m pytest tests/backend/test_migrations.py::test_upgrade_downgrade_reupgrade tests/backend/test_settings_rest.py::test_project_path_created_and_inited -q`.
Ожидаемый результат: «2 passed» — конфест и тест миграций выводят хост/имя базы из
TEST_DATABASE_URL (тестовая база `ai_harness_test_qa227` создаётся и удаляется фикстурой,
миграции гоняются в своей базе на том же хосте); ни один компонент не подключается к
захардкоженному `localhost:5433`. Фактический результат: ______

### TC-6 — краевой случай: чистота за прогоном (утечки тестовых баз)
Действие: после прогонов предыдущих пунктов подключиться админом к postgres
(например, `python3` + asyncpg к `postgresql://harness:harness@host.docker.internal:5433/ai_harness`)
и выполнить `SELECT datname FROM pg_database WHERE datname LIKE 'ai_harness_mig_test_%' OR datname LIKE 'ai_harness_test_qa227%'`.
Ожидаемый результат: список пуст — база миграций дропается в конце теста миграций,
тестовая база конфеста дропается в teardown фикстуры (базы параллельных чужих прогонов,
если встретятся, дефектом не считаются). Фактический результат: ______

### TC-7 — регресс смежного набора tests/daemon (П.2 ПСИ AH-193, общий conftest)
Действие (Терминал, из каталога ai-harness):
`TEST_DATABASE_URL=…host.docker.internal:5433/ai_harness_test python3 -m pytest tests/daemon -q`.
Ожидаемый результат: «… passed», ни одного «failed» (эталон: 115 passed) — правка касалась
только двух файлов `tests/backend`, но `tests/conftest.py` общий для обоих наборов:
побочных эффектов для daemon-прогонов нет. Фактический результат: ______

### TC-8 — границы решения (guard от скрытого ослабления проверок)
Действие (Терминал, в корне проекта): `git show --stat d17a46a`;
`grep -nE "pytest\.skip|xfail" ai-harness/tests/backend/test_migrations.py ai-harness/tests/backend/test_settings_rest.py`.
Ожидаемый результат: коммит меняет ровно два тестовых файла; продуктовый код
`backend/src/usecase/settings/projects.py` и миграции в диффе отсутствуют;
`pytest.skip`/`xfail` в этих файлах не находятся — негатив обязан работать на любом
пользователе, прятать ветку от прогона запрещено решением в плане. Фактический результат: ______

## Покрытие постановки

| Пункт постановки / плана | Пункты чеклиста |
|---|---|
| Падение 1: DSN из TEST_DATABASE_URL + переносимый alembic (AC-1) | TC-1, TC-5, TC-6 |
| Падение 2: честный некреабельный путь под root (AC-2, AC-4) | TC-2 |
| Ожидаемый результат: полный прогон без failed + П.1 ПСИ зелёный (AC-3) | TC-3, TC-4 |
| Регресс смежного (общий conftest, П.2 ПСИ) | TC-7 |
| Границы: без skip/xfail, продуктовый код не тронут | TC-8 |

Позитивные проверки: TC-1, TC-2 (позитивные ветки), TC-3, TC-7. Негативные: TC-2
(отказ создания), TC-8 (отсутствие ослабления). Краевые: TC-4 (повтор), TC-5
(произвольный DSN), TC-6 (утечки баз).

## Риски, отмеченные для тестировщика

1. **Среда прогона.** Все команды выполняются из каталога `ai-harness` (alembic
   script_location относительный — прогон из корня репо роняет миграционные тесты).
2. **TEST_DATABASE_URL обязателен из контейнера.** Дефолт `localhost:5433` из контейнера
   агента не резолвится; команда П.1 ПСИ AH-193 без переменной рассчитана на host-прогон
   человека — расхождение формы команды с буквой ПСИ не дефект.
3. **Конкурентные прогоны пиров.** Конфест дропает общую тестовую базу `ai_harness_test`
   на старте — разовые средовые падения при параллельном pytest-прогоне пира возможны
   (прецедент AH-194): при расхождении повторить прогон один раз, прежде чем ставить ✗.
4. **TC-6 может увидеть чужие базы** параллельных прогонов — дефектом не считаются.
5. **Мусор `/nonexistent` в ФС контейнера** от прошлых прогонов остаётся (вне скоупа,
   решение человека) — его наличие не влияет на вердикты пунктов.

## Предлагаемый переход

`qa_ready → in_testing`: план проверки создан (8 пунктов, полное покрытие AC-1–AC-4 и
постановки), среда прогона проверена на пригодность, developer-чеклист закрыт 4/4.
Само тестирование — на следующем статусе.
