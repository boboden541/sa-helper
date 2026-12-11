# QA-отчёт AH-291 — вид handoff в API отчётов задачи (СТ FNR_17 §4.5.3)

Дата: 2026-12-11 · Тестировщик · Объект: ветка `task/AH-291`, голова `b918a45`
(dev-коммит `ef0fd2f` внутри; работа в worktree задачи — изменения ещё не слиты).

## Вердикт: VERIFIED

Все 5 AC-4.5.3.1…5 подтверждены на двух независимых слоях (юнит-тесты разработчика +
HTTP-сниппет через реальное ASGI-приложение), полный регресс 507 passed, гейты зелёные.
Чеклист тестировщика закрыт полностью (14/14). Багов не найдено.

## 1. Позитивное покрытие AC — юнит-тесты (пункты №1–2)

`TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test
python -m pytest tests/backend/test_artifacts_kinds.py -v` из каталога `ai-harness/`:

```
tests/backend/test_artifacts_kinds.py::test_handoff_versions_ascending PASSED
tests/backend/test_artifacts_kinds.py::test_handoff_empty_versions PASSED
tests/backend/test_artifacts_kinds.py::test_unknown_kind_rejected PASSED
tests/backend/test_artifacts_kinds.py::test_task_not_found_404 PASSED
tests/backend/test_artifacts_kinds.py::test_manual_handoff_rejected_previous_kinds_intact PASSED
============================== 5 passed in 1.20s ===============================
```

Сверка покрытия по выводу `-v`: 5 тестов ↔ 5 AC —
`test_handoff_versions_ascending` (AC-4.5.3.1, tests/backend/test_artifacts_kinds.py:51),
`test_handoff_empty_versions` (AC-4.5.3.2, :71),
`test_unknown_kind_rejected` (AC-4.5.3.3, :83 — вид `handoff_note` :89),
`test_task_not_found_404` (AC-4.5.3.4, :97 — ZZ9999 :102, код в тексте :104),
`test_manual_handoff_rejected_previous_kinds_intact` (AC-4.5.3.5, :110 — ZZ9999 :139,
`dev_report_v2` :186). Нет AC без теста, все PASSED — пункт №2 закрыт.

## 2. Независимая HTTP-проверка (пункты №3–№10)

Сниппет `.harness/plans/AH-291/qa_http_check.py` скопирован в `/tmp/qa_http_check.py`
(копия в worktree идентична досье — diff пуст), прогон из `ai-harness/`:
`PYTHONPATH=backend/src python /tmp/qa_http_check.py`. Сниппет сам поднял БД
(drop/create + alembic 0001→0025 + seed) и прогнал сценарии через реальное
ASGI-приложение (httpx ASGITransport). Вывод совпал с эталоном qa_prep_report.md
построчно, без Traceback, завершение «AC-2 GET empty: …»:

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

Вердикты по AC:

- **AC-4.5.3.1 (№4) — PASS.** Handoff-версии вставлялись в обратном порядке (ORM-ом,
  сначала v2 затем v1 — способ демона при повторной остановке, qa_http_check.py:62-73),
  отдались по возрастанию `[1, 2]` с телами в порядке версий; состав ответа прежний —
  ключи `['at', 'bodyMd', 'version']` (сортированный вывод ключей в строке AC-1).
  Контроль кода: order_by(TaskArtifact.version) — artifacts.py:44, состав :50-55.
- **AC-4.5.3.2 (№5) — PASS.** Задача без handoff-документов (вторая задача AH-1 без
  записей) → 200 и `{'versions': []}`, не ошибка (qa_http_check.py:119-131).
- **AC-4.5.3.3 (№6) — PASS.** Вид вне четырёх значений: GET `handoff_note` и POST
  `dev_report_v2` → 400 именно с текстом «Неизвестный вид артефакта», не с текстом
  про демона (контроль: GET-allowlist artifacts.py:32-33, POST :78-79).
- **AC-4.5.3.4 (№7) — PASS.** GET handoff несуществующей задачи → 404, код задачи
  ZZ9999 в тексте «Задача ZZ9999 не найдена» (artifacts.py:37-38).
- **AC-4.5.3.5 (№8) — PASS.** POST handoff → 400 «Вид handoff записывает только демон»
  (artifacts.py:76-77); после отказа перечень handoff остался `[1, 2]` — отклонённая
  запись не создала строку в БД; прежние три вида добавляются как раньше — каждый
  `200 {'version': 1}`, повторный dev_report `200 {'version': 2}` (max+1),
  GET dev_report `[1, 2] ['dev_report v1', 'dev_report v2']`.

Краевые (помечено ревью и досье):

- **№9, порядок «вид → задача» — PASS.** POST handoff на несуществующей задаче ZZ9999
  → 400 «Вид handoff записывает только демон» (вид проверяется раньше задачи,
  artifacts.py:76-77 до :80-84), а не 404 — решение досье §5.2 воспроизведено.
- **№10, изоляция видов на одной задаче — PASS.** Сниппет держит на одной задаче AH-1
  и handoff (v1, v2), и все три отчёта этапов (qa_http_check.py:102-106): GET dev_report
  вернул только dev_report `[1, 2]`, GET qa_report только `[1]` — handoff не протекает
  в перечни прежних видов и наоборот (фильтр `TaskArtifact.kind == kind`,
  artifacts.py:43). Advisory ревьюера (нет автотеста на два вида) закрыт проверкой на
  HTTP-уровне.

## 3. Демон и коллизия нумерации (пункты №11, №13)

- `pytest tests/daemon/test_handoff_document.py -v` → **8 passed** (2.73s): AC-4.3.3.1…8
  демона — файл документа и запись вида handoff ORM-ом работают, запрет POST записи
  демона не сломал (демон пишет мимо API, daemon/scheduler/handoff.py).
- `pytest tests/backend/test_journal_stage5.py -v` → **10 passed** (2.10s): Eve-тесты
  базового СТ §4.5.3 не задеты — коллизии нумерации §4.5.3 нет (в диффе task/AH-291
  этот файл — 0 строк изменений, подтверждено ревью и не опровергнуто прогоном).

## 4. Регресс и гейты (пункты №12, №14)

- Полный пакет: `pytest tests` → **507 passed, 0 failed** за 36 c — совпадает с
  baseline разработки и ревью (507).
- Гейты стенда из корня репозитория: `ruff check ai-harness` → «All checks passed!»;
  `ruff format --check ai-harness` → «266 files already formatted»;
  `python3 ai-harness/scripts/check_file_length.py` → «OK: все файлы <= 800 строк»;
  `python3 ai-harness/scripts/check_status_literals.py` → «OK: литеральных нарушений
  сверх baseline (1) нет».
- `mcp harness_check`: «Проверки не настроены (.harness/checks.json)» — гейты прогнаны
  вручную теми же командами pre-push хука (как на этапах разработки и ревью).

## 5. Границы верификации (вне скоупа — по qa_prep_report.md)

- UI блока handoff в карточке — СТ §5.3.1, другая задача; фронт не менялся.
- Живая запись handoff демоном при остановке прогона — скоуп AH-288 (§4.3.3); здесь
  демон-тесты и ORM-способ вставки сниппета.
- Контекст-бандл не менялся и не проверялся.

## Итог

Прогоны: 5 + 8 + 10 точечных PASSED, полный регресс 507 passed / 0 failed; HTTP-сценарии
15/15 строк совпали с эталоном; контракты GET/POST artifacts согласованы с кодом
контроллера (проверено и HTTP-уровнем, и чтением artifacts.py:21-86). Data-only:
в диффе задачи нет обращений к чужим системам (границы UI/демон не тронуты).
Вердикт VERIFIED — предлагаю переход «На тестировании» → «Готово» (done).
