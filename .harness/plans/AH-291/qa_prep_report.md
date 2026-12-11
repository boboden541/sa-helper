# AH-291 — отчёт подготовки к тестированию (этап «Готово к тестированию»)

Дата: 2026-12-11 · Агент: Тестировщик-подготовщик (`qa-preparation`) · Статус: qa_ready → smart-чеклист тестировщика составлен, предлагаю переход «На тестирование».

## Вход

- Постановка (AH-291, канон СТ FNR_17 §4.5.3 + 5 AC §4.5.3.6), developer-чеклист 7/7 (закрыт).
- dev_report v1 (baseline 502 → 507 passed, TDD RED 4/5, GREEN 5/5).
- review_report v1/v2 (вердикт APPROVED, чеклист ревьюера 14/14, advisory — 1 nit),
  план ревью review_prep.md v1.
- Досье: dossier.md (§5 — решения дизайна: тексты 400, порядок «вид → задача»; §8 — карта AC),
  план plan.md (§6 — карта AC → тесты), progress.md.
- Код: `ai-harness/backend/src/api/controllers/journal/artifacts.py` (голова ef0fd2f),
  тест `ai-harness/tests/backend/test_artifacts_kinds.py` (5 тестов).

## Особенность объекта проверки

Результат задачи — уровень API: метод чтения отчётов задачи `GET
/api/v1/tasks/{code}/artifacts/{kind}` получил 4-й вид `handoff` (только чтение),
метод ручного добавления `POST` того же пути отклоняет handoff с 400. Протекание
в UI и запись демоном — границы (СТ §5.3.1 и §4.3.3, другие задачи). Наблюдаемые
слои для тестировщика:

1. **Юнит-тесты AC** (`tests/backend/test_artifacts_kinds.py`, 5 кейсов) — артефакт
   разработки; вызывают контроллер напрямую с фикстурами `session`/`actor_id`.
2. **Независимая проверка на HTTP-уровне** — сниппет `qa_http_check.py` (в этом
   каталоге; копия проверена в подготовке) поднимает тестовую БД как conftest
   (drop/create + alembic head + seed) и прогоняет все сценарии через реальное
   ASGI-приложение (httpx ASGITransport, как фикстура `client` тестов) — маршрут,
   статус-коды и JSON-состав проверяются БЕЗ доверия коду юнит-тестов.
3. **Запись handoff в сниппете — как делает демон**: ORM-ом мимо API (POST handoff
   запрещён постановкой), вставка версий намеренно в обратном порядке (2, затем 1).
4. **Регресс** — полный пакет `tests` (507 baseline разработки и ревью), файл демона
   handoff (запись не сломана запретом POST), Eve-файл базового СТ §4.5.3 (коллизия
   нумерации), гейты ruff/длины/статус-литералов.

## Среда (проверено прогонами подготовки 11.12.2026)

- Из контейнера агента постгрес доступен через `host.docker.internal:5433`:
  `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`
  (дефолт conftest — localhost, в среде агента не работает, tests/conftest.py:19-24).
- Прогон подготовки AC-тестов: `pytest tests/backend/test_artifacts_kinds.py -v`
  → **5 passed** за ~1.2 c.
- Прогон подготовки HTTP-сниппета (полный ожидаемый вывод ниже — сверять с ним):

```
task: AH-1
AC-1: 200 [1, 2] ['Первая передача', 'Вторая передача'] keys: ['at', 'bodyMd', 'version']
AC-5 POST handoff: 400 Вид handoff записывает только демон
AC-5 handoff after rejected POST: [1, 2]
ORDER POST ZZ9999: 400 Вид handoff записывает только демон
AC-3 GET unknown kind: 400 Неизвестный вид артефакта
AC-4 GET ZZ9999: 404 Задача ZZ9999 не найдена
AC-5 POST dev_report -> 200 {'version': 1}
AC-5 POST review_report -> 200 {'version': 1}
AC-5 POST qa_report -> 200 {'version': 1}
AC-5 POST dev_report again -> 200 {'version': 2}
AC-5 GET dev_report: [1, 2] ['dev_report v1', 'dev_report v2']
AC-3 POST unknown kind: 400 Неизвестный вид артефакта
ISOLATION GET qa_report: [1]
AC-2 GET empty: 200 {'versions': []}
```

- Регресс подготовки: `pytest tests` → **507 passed** за 71 c; точечные:
  `tests/daemon/test_handoff_document.py` → 8 passed, `tests/backend/test_journal_stage5.py`
  → 10 passed (Eve §4.5.3 базового СТ не задета).
- Гейты подготовки: `ruff check ai-harness` — чисто; `ruff format --check` — 266 файлов
  отформатированы; `scripts/check_file_length.py` — OK (≤800); `scripts/check_status_literals.py`
  — OK (сверх baseline нарушений нет). Скрипты запускаются из корня репозитория:
  `python3 ai-harness/scripts/check_file_length.py`, `python3 ai-harness/scripts/check_status_literals.py`.

## HTTP-сниппет независимой проверки

Файл: `.harness/plans/AH-291/qa_http_check.py` (этот каталог). Запуск: скопировать в /tmp,
из каталога `ai-harness/` выполнить `PYTHONPATH=backend/src python /tmp/qa_http_check.py`.
Сниппет сам поднимает БД (drop/create + alembic head + seed), создаёт задачи через
`POST /api/v1/tasks`, вставляет handoff-версии ORM-ом (способ демона, мимо API) и
прогоняет все AC по HTTP: GET handoff (состав и порядок), пустой перечень, неизвестный
вид GET/POST, 404, POST handoff 400 + отсутствие записи, прежние три вида (версии max+1),
изоляция видов на одной задаче, порядок «вид → задача». Ожидаемый вывод — блок выше.

## Smart-чеклист тестировщика (checklist_kind=tester, 14 пунктов)

# Позитивное покрытие AC (артефакт разработки)

1. Прогнать тест-файл AC: из каталога `ai-harness/` выполнить
   `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test python -m pytest tests/backend/test_artifacts_kinds.py -v`
   → все 5 тестов PASSED, 0 failed (подготовка 11.12.2026: 5 passed за ~1.2 c).
2. По выводу `-v` сверить покрытие постановки: `test_handoff_versions_ascending`
   (AC-4.5.3.1), `test_handoff_empty_versions` (AC-4.5.3.2), `test_unknown_kind_rejected`
   (AC-4.5.3.3), `test_task_not_found_404` (AC-4.5.3.4),
   `test_manual_handoff_rejected_previous_kinds_intact` (AC-4.5.3.5) → нет AC без теста, все PASSED.

# Независимая проверка на HTTP-уровне (без доверия коду тестов)

3. Поднять тестовую БД и прогнать HTTP-сниппет: скопировать
   `.harness/plans/AH-291/qa_http_check.py` в `/tmp/qa_http_check.py`, из каталога
   `ai-harness/` выполнить `PYTHONPATH=backend/src python /tmp/qa_http_check.py` —
   сниппет сам поднимает БД (drop/create + alembic head + seed) и прогоняет сценарии
   через реальное приложение; завершается строкой «AC-2 GET empty: …» без Traceback
   (подготовка 11.12.2026: сниппет проверен, вывод совпал с эталоном).
4. AC-4.5.3.1: в выводе строка `AC-1: 200 [1, 2] ['Первая передача', 'Вторая передача'] keys: ['at', 'bodyMd', 'version']` —
   handoff-версии вставлялись в обратном порядке (2, затем 1 — как демон при повторной
   остановке прогона), отдались по возрастанию номера; состав ответа прежний
   (version, bodyMd, at) — постановка «состав ответа без изменений».
5. AC-4.5.3.2: строка `AC-2 GET empty: 200 {'versions': []}` — задача без
   handoff-документов отдаёт 200 и пустой перечень, а не ошибку.
6. AC-4.5.3.3: строки `AC-3 GET unknown kind: 400 Неизвестный вид артефакта` и
   `AC-3 POST unknown kind: 400 Неизвестный вид артефакта` — вид вне четырёх значений
   (handoff_note на GET, dev_report_v2 на POST) даёт 400 именно с текстом
   «Неизвестный вид артефакта», не с текстом про демона.
7. AC-4.5.3.4: строка `AC-4 GET ZZ9999: 404 Задача ZZ9999 не найдена` — код
   несуществующей задачи в тексте ошибки.
8. AC-4.5.3.5: строки `AC-5 POST handoff: 400 Вид handoff записывает только демон`,
   `AC-5 handoff after rejected POST: [1, 2]` (отклонённая запись не создала строку в БД),
   POST трёх прежних видов → `200 {'version': 1}`, повторный dev_report →
   `200 {'version': 2}` (версия max+1), `AC-5 GET dev_report: [1, 2] ['dev_report v1', 'dev_report v2']`.

# Краевые и негативные (помечено ревью и досье)

9. Порядок проверок «вид → задача» (400 раньше 404 — решение досье §5.2, риск §7):
   строка `ORDER POST ZZ9999: 400 Вид handoff записывает только демон` — POST handoff
   на несуществующей задаче даёт 400 (вид проверяется раньше задачи), а не 404.
10. Изоляция видов на одной задаче (advisory ревью: автоматического теста на сценарий
    «handoff и dev_report на одной задаче» нет): сниппет держит на одной задаче и
    handoff (v1, v2), и все три отчёта этапов; строки `AC-5 GET dev_report: [1, 2] …`
    (только dev_report) и `ISOLATION GET qa_report: [1]` (только qa_report) — handoff
    не протекает в перечни прежних видов и наоборот.
11. Запрет POST handoff не сломал демона (демон пишет ORM-ом мимо API, СТ §4.3.3):
    из каталога `ai-harness/` выполнить
    `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test python -m pytest tests/daemon/test_handoff_document.py -v`
    → все 8 тестов PASSED (подготовка: 8 passed за ~1.6 c) — файл документа и запись
    вида handoff от демона работают, лимит 20000 с обрезкой действует.

# Регресс затронутой функциональности

12. Полный пакет: из каталога `ai-harness/` выполнить
    `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test python -m pytest tests`
    → **507 passed**, 0 failed (baseline разработки и ревью; подготовка: 507 passed за 71 c).
13. Коллизия нумерации §4.5.3: Eve-тесты базового СТ не задеты — из каталога
    `ai-harness/` выполнить
    `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test python -m pytest tests/backend/test_journal_stage5.py -v`
    → все 10 тестов PASSED (подготовка: 10 passed за ~1.9 c).
14. Гейты стенда (из корня репозитория): `ruff check ai-harness` → «All checks passed»;
    `ruff format --check ai-harness` → «266 files already formatted»;
    `python3 ai-harness/scripts/check_file_length.py` → OK; `python3 ai-harness/scripts/check_status_literals.py`
    → OK (все четыре проверены в подготовке 11.12.2026).

## Риски и что НЕ проверяется (вне скоупа задачи)

- **UI блока handoff в карточке** — СТ FNR_17 §5.3.1, другая задача: фронт не трогался,
  клиент уже дженерик; проверять интерфейс в этой задаче НЕ нужно.
- **Запись handoff демоном «вживую»** (реальная остановка прогона) — СТ §4.3.3, AH-288:
  здесь проверяется только чтение API и то, что запрет POST не ломает daemon-тесты;
  сценарий остановки прогона — скоуп AH-288.
- **Остальные виды отчётов** (dev_report/review_report/qa_report) проверяются только
  как «прежнее поведение не сломано» (AC-4.5.3.5), их глубокая семантика — скоуп
  прежних задач.
- **handoff-версии в сниппете вставляются ORM-ом** — это единственный способ создать
  их без демона (POST handoff запрещён постановкой; проверка этого запрета — сама
  часть плана). Способ повторяет демон (`daemon/scheduler/handoff.py`).
- **Контекст-бандл** (handoff попадает в досье контекста с AH-288) не менялся —
  состав контекста вне постановки; не проверяем.

## Вывод

Все 5 AC покрыты проверяемыми сценариями (позитив, негатив, краевые, регресс); каждый
шаг воспроизводим руками и проверен на воспроизводимость в подготовке 11.12.2026
(юнит-прогон 5 passed, HTTP-сниппет с эталонным выводом, полный регресс 507 passed,
гейты зелёные). Препятствий для перевода задачи в «На тестирование» нет — предлагаю
`qa_ready → in_testing`.
