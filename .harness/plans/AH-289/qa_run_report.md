# AH-289 — отчёт этапа «На тестировании» (Тестировщик, 2026-12-11)

Среда: worktree `task/AH-289` @ `a3b5a5c` (изменения не слиты в main — прогон в
worktree), тестовая БД `ai_harness_ah289_qa` (фикстура создаёт/удаляет сама), живая
база стенда только читалась (API-проверка журнала артефактов — GET-запросы).
Вердикт: **VERIFIED** — чеклист тестировщика 15/15 закрыт, регресса не найдено.

## Сводка прогонов

| Проверка | Результат |
|---|---|
| Полный автонабор (`tests -q --ignore=tests/backend/test_providers.py`) | **512 passed**, 0 failures/errors (27.6s) |
| Daemon-подмножество (`tests/daemon`) | **159 passed** = 149 база + 10 новых `test_handoff_context.py` |
| Новые тесты по-именно (`test_handoff_context.py -v`) | 10/10 passed (все `test_ac_4_3_4_N` + параметризация 5 кодов) |
| Golden-соседи + контекст (`test_context_bundle`, `test_handoff_comment`, `test_handoff_document`, `test_report_parsing`) | 25 passed |
| Ручные пробы P1–P6 (`qa_probe_handoff_context.py`) | 6/6 passed (109.8s); файл после прогона удалён, в git не попал |
| Линт-гейты: `ruff check`, `ruff format --check`, `check_file_length.py`, `check_status_literals.py` | все зелёные (266 files already formatted) |
| `harness_check` | passed (проверки не настроены; гейты прогнаны вручную) |

## Функциональные блоки

### A. Регресс и границы (№1–3) — ПРОВАЛЕНО/ПРОЙДЕНО: пройдено
- №1: полный набор 512 passed — ожидание сошлось; daemon 159; `test_context_bundle.py` зелёный.
- №2: все четыре линт-гейта зелёные (E501-правка `ba22afc` в ветке).
- №3: `git diff --stat ee4d3e5..HEAD` — 10 файлов: 8 из отчёта ревью + 2 доки
  QA-подготовки (`qa_prep.md`, `qa_probe_handoff_context.py`, коммит `a3b5a5c`).
  Продукт — только `daemon/scheduler/handoff.py`, `daemon/scheduler/run.py`,
  `backend/src/usecase/task/context_bundle.py` (+ тест, CHANGELOG). Запрещённые
  зоны — 0 строк: `runner/report_contract.py`, миграции, `repository/`,
  `api/controllers/journal/` (журнал 5.3.1 не задет).

### B. Секция документа вместо блока действий (№4–6) — пройдено
- №4 (AC-4.3.4.1): `test_ac_4_3_4_1_handoff_document_replaces_actions_block` PASSED —
  секция «## Handoff — документ предыдущего агента» с полным текстом записи встык
  за заголовком; блока действий нет; файл-приманка `.harness/handoffs/<код>.md`
  («ТЕКСТ ИЗ ФАЙЛА») в контекст не попал — источник база; «### Отчёт handoff» нет.
- №5 (AC-4.3.4.2): `test_ac_4_3_4_2_paused_document_in_context` PASSED — документ
  демона (пометка «Составлен демоном») в секции, блока действий нет.
- №6 (поверхность человека): проба P3 PASSED — секция с документом присутствует в
  строке kind='prompt' лога прогона (`task_run_log`), блока действий в промте нет;
  человек видит её через GET /runs/{run_id}/log и «вкладку Агент».

### C. Иная причина и порядок выбора (№7–9) — пройдено
- №7 (AC-4.3.4.3): `test_ac_4_3_4_3_other_reason_keeps_actions_block` PASSED во всех
  5 кейсах (turns_limit, timeout_start, timeout_work, soft_turns, no_report) —
  прежний блок «Handoff — последние действия…» с хвостом именно этого прогона.
- №8 (AC-4.3.4.6): `test_ac_4_3_4_6_later_other_run_hides_stop_document` PASSED —
  после остановки свежий failed turns_limit: документа остановки в контексте нет
  нигде (ни секции, ни «### Отчёт handoff»), блок действий из хвоста последнего.
- №9 (advisory A4, пробы P4/P5): PASSED обе — P4: чужой handoff с документом
  используется, когда своих обрывов нет (фолбэк «любой обрыв»); P5: свой более
  старый failed на том же статусе побеждает чужой свежий handoff — секции нет,
  действия из своего прогона.

### D. Полнота текста и версии (№10–12) — пройдено
- №10 (AC-4.3.4.4): `test_ac_4_3_4_4_document_of_20000_chars_whole` PASSED — ровно
  20000 знаков встык за заголовком, «…[сокращено]…» нет.
- №11 (AC-4.3.4.5): `test_ac_4_3_4_5_latest_document_version_in_context` PASSED —
  в секции текст версии 2, текст версии 1 в контексте отсутствует.
- №12 (база-не-файл на артефакте §4.3.3, проба P6): PASSED — в контексте ровно
  запись с пометкой «…обрезано до 20000 знаков при сохранении записи…», расширения
  до «полного файла» нет.

### E. Краевые ветки и смежное (№13–15) — пройдено
- №13 (advisory A2, пробы P1/P2): PASSED — код handoff/paused без записи документа:
  запасной блок последних действий, секции нет, падения нет.
- №14 (отклонение §5.6 + журнал 5.3.1): asserts «### Отчёт handoff» в тестах п.4 и
  п.8 зелёные (обои режимы); живой API стенда: `GET /tasks/AH-289/artifacts/dev_report`
  → 200 с версиями (v1 на месте), `GET /tasks/AH-289/artifacts/handoff` → 400
  «Неизвестный вид артефакта» — allowlist прежний.
- №15 (resume): `git diff ee4d3e5..HEAD -- run.py` не содержит строк resume-запроса
  (outcome/turns_limit/timeout_work/15 минут — grep по диффу пуст); golden-соседи
  зелёные (25 passed, вкл. `test_handoff_comment.py`, `test_handoff_document.py`,
  `test_report_parsing.py`).

## Контракты
- REPORT_CONTRACT не менялся (0 строк в диффе `runner/report_contract.py`) — тесты
  `test_report_parsing.py` зелёные.
- Журнал артефактов 5.3.1: allowlist (`dev_report`, `review_report`, `qa_report`)
  прежний — подтверждено и кодом, и живым API (200/400).

## Границы верификации
- Stop-запросы handoff/paused во всех проверках — прямой SQL (`stop_requested_at`),
  как в автотестах: механизм §4.3.1 — AH-286 (todo), вне объёма.
- UI-сценариев задачи нет; наблюдаемая поверхность человека проверена через строку
  kind='prompt' лога (проба P3) — тот же текст, что отдаёт GET /runs/{run_id}/log.
- Флейки изоляции БД прошлых прогонов не воспроизвелись (полный набор и daemon —
  зелёные с первого раза; повторов не потребовалось).
- Landmine изоляции §5.7 (пара test_handoff_comment → test_context_bundle в одном
  процессе) не воспроизвёлся: в каноническом порядке полного набора backend идёт
  раньше daemon — 512 passed без UniqueViolation.

## Итог
VERIFIED. Все AC-4.3.4.1–4.3.4.6 подтверждены наблюдаемым поведением (контекст,
с которым раннер получил задачу, и строка prompt лога прогона), advisory A2/A4
ревью закрыты пробами, границы задачи (REPORT_CONTRACT, миграции, repository,
журнал 5.3.1, resume) не задеты. Предлагаю переход in_testing → done.
