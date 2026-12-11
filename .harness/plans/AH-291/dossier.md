# AH-291 — досье этапа «К работе» · СТ FNR_17 §4.5.3 «Вид handoff в API отчётов задачи»

Дата: 2026-12-11 · Планировщик · Канон: СТ FNR_17 §4.5.3 (лежит вне git, канон — в карточке задачи).
Задача атомарна: подзадачи не создаются, работа переносится developer-чеклистом из 7 пунктов.

**Внимание, коллизия нумерации:** базовый СТ тоже имеет §4.5.3 — это Eve
(`backend/src/usecase/assistant/eve.py:1` «СТ §4.5.3, ФТ-ah-50…53»), а в
`tests/backend/test_journal_stage5.py:194` и `docs/acceptance.md:36` AC-4.5.3.x —
про Eve. Наш канон — **СТ FNR_17 §4.5.3** (API отчётов задачи); тесты на Eve не трогать.

## 1. Канон постановки (перенос из карточки, дословно по смыслу)

- Метод выдачи отчётов задачи понимает 3 вида (developer/reviewer/tester) — документу
  передачи в карточке неоткуда взяться.
- `GET /api/v1/tasks/{code}/artifacts/{kind}` принимает 4-й вид `handoff`: все версии
  по возрастанию номера, состав ответа без изменений.
- РУЧНОЕ добавление вида `handoff` через метод ручного добавления — 400 (документ
  пишет только демон); прежние три вида добавляются как раньше.
- Критерии приёмки (СТ FNR_17 §4.5.3.6, полные): AC-4.5.3.1…5 — карта на чеклист в §8.
- Границы: запись handoff делает демон (СТ FNR_17 §4.3.3, AH-288 — сделано); UI блока —
  СТ FNR_17 §5.3.1 (другая задача).

Предусловия: блокеры сняты — AH-288 смержен (`4d74e00 Merge task/AH-288`),
AH-280 смержен (`232a4c3 Merge task/AH-280`), `cf6dcce` «предусловия сняты
(AH-279/AH-280 done)». Схема готова: миграция 0025 (AH-280) уже перевела CHECK
`task_artifact.kind` на 4 значения и добавила лимит 20000 для handoff — НОВОЙ
МИГРАЦИИ НЕ НУЖНО.

## 2. Доменный срез (что смотреть)

| Файл | Роль | Что смотреть |
|---|---|---|
| `ai-harness/backend/src/api/controllers/journal/artifacts.py` | ВЕСЬ объект правки | GET-allowlist 3 видов (:31-32) с текстом «Неизвестный вид артефакта»; 404 «Задача {code} не найдена» (:33-37); ответ `{"versions": [{version, bodyMd, at}]}` по возрастанию `version` (:38-54); POST-allowlist 3 видов (:73-74); `artifacts_uc.add_artifact` (:80) |
| `ai-harness/backend/src/usecase/task/artifacts.py` | запись версии артефакта | `add_artifact` (:14-42): версия `max(version)+1` по (task, kind), хроника «Артефакт {kind} v{N} добавлен»; валидации kind НЕТ — не трогать |
| `ai-harness/daemon/scheduler/handoff.py` | кто пишет handoff | демон пишет запись ORM-ом напрямую, МИМО API: `max(version)+1` по kind='handoff' (:250-256), `TaskArtifact(kind="handoff", body_md=_record_body(text))` (:258-266) — поэтому POST handoff можно запрещать без риска сломать демона |
| `ai-harness/db/migrations/versions/0025_project_conveyor_state.py` | схема (готово) | CHECK `kind IN ('dev_report','review_report','qa_report','handoff')` (:84-88); CHECK `ck_task_artifact_handoff_len` ≤ 20000 (:91-93); база уже принимает handoff |
| `ai-harness/backend/src/repository/models/task.py` | ORM | `TaskArtifact.kind` String(16) с комментарием `dev_report|review_report|qa_report|handoff` (:186) |
| `ai-harness/backend/src/api/middleware/errors.py` | ошибка API | `ApiError(status_code, message, tech="")` (:10-17) — поднимается контроллером, в тестах `pytest.raises(ApiError)` |
| `ai-harness/backend/src/usecase/task/gates.py` | гейты конвейера | `artifacts={k: True for k in artifact_kinds}` (:47-50, :102) — cond_artifact матчится по КОНКРЕТНОМУ kind: handoff-запись не может случайно удовлетворить гейт отчёта этапа |
| `ai-harness/backend/src/usecase/task/context_bundle.py` | сборка контекста | читает все виды артефактов задачи (:382-394) и dev_report детей (:235-240) — handoff уже попадает в досье контекста с AH-288; СОСТАВ КОНТЕКСТА НЕ МЕНЯЕМ (вне постановки) |
| `ai-harness/frontend/src/api/client.ts` | фронт-клиент | `artifact(code, kind)` / `addArtifact(...)` — дженерики со string kind (:194-197); `ArtifactBlock.tsx` получает kind пропсом — UI handoff-блока это §5.3.1, здесь не трогаем |
| `ai-harness/backend/src/api/controllers/journal/__init__.py` | монтаж роутера | `router.include_router(artifacts.router)` (:30) — префикс `/api/v1` даёт корневое приложение; новых роутов не добавляем |

## 3. Golden Reference

- **Контроллер-эндпоинт с allowlist kind** — сами `artifacts.py:21-54` (GET) и
  `:62-81` (POST): существующая структура «проверка kind → поиск задачи → 404 →
  выборка/запись». Правка — только расширение/ветвление allowlist, стиль ответов
  и порядок проверок не менять.
- **Тест контроллера напрямую, без HTTP-слоя** — `tests/backend/test_journal_stage5.py`:
  фикстуры `session` (`tests/conftest.py:95`) и `actor_id` (`:134`), создание задачи
  хелпером `_task` через `create_task` (:14-22), ошибки — `pytest.raises` (:38-39).
  Для API-ошибок импорт `from api.middleware.errors import ApiError`.
  Контроллер вызывается прямой функцией: `await artifact_get(session, code, kind, actor)`.
- **Запись двух версий handoff в тесте** — как делает демон: прямой INSERT
  `TaskArtifact(task_id, kind="handoff", version=1|2, body_md=...)` (образец —
  `daemon/scheduler/handoff.py:250-266`; created_by = actor).
- **Запись обычного отчёта** — `usecase/task/artifacts.py:14-42` (`add_artifact`) —
  для проверки «прежние виды как раньше» в AC-4.5.3.5.
- **404-паттерн** — `artifacts.py:36-37`: `scalar_one_or_none()` + `ApiError(404, ...)`.
  Аналог в тесте — несуществующий код вида `ZZ9999`.

## 4. Контракт стыка (кто что пишет)

- **Демон (СТ FNR_17 §4.3.3, AH-288)** — единственный писатель handoff: ORM-ом
  напрямую, файлом `.harness/handoffs/<код>.md`, версия max+1, обрезка до 20000
  с пометкой (`daemon/scheduler/handoff.py:250-266`). API записи handoff ему
  не нужен — потому POST handoff запрещается полностью (и человеку, и агенту).
- **API (эта задача)** — только ЧТЕНИЕ handoff (GET) и охрана от ручной записи (POST).
- **UI (СТ FNR_17 §5.3.1)** — покажет документ в карточке; клиент уже дженерик
  (`client.ts:194-197`), правки фронта в задачу не входят.

## 5. Решения дизайна (для исполнителя; где СТ молчит — решение зафиксировано здесь)

1. **Текст 400 для ручного handoff.** СТ требует лишь «400». Фиксирую:
   «Вид handoff записывает только демон» — зеркалит мотивировку из постановки
   («документ пишет только демон») и не путается с «Неизвестный вид артефакта»,
   который остаётся для видов ВНЕ четырёх значений (AC-4.5.3.3 различает эти случаи).
2. **Порядок проверок не менять:** вид → задача (400 раньше 404) — как в текущем
   коде (`artifacts.py:31-37`); POST handoff на несуществующей задаче даёт 400.
3. **GET-allowlist расширяется до 4 значений** в одном кортеже (:31); сортировка
   по возрастанию и состав ответа уже верные — НЕ трогать (:38-54).
4. **POST-allowlist ветвится:** `kind == "handoff"` → 400 демона; иначе вне кортежа
   4 значений → 400 «Неизвестный вид артефакта»; прежние 3 — дальше по коду без
   изменений.
5. **usecase `add_artifact` не валидирует kind и продолжит** — защита только на
   контроллере (единая точка входа ручных записей); демон идёт мимо API.
6. **Миграций нет, фронт не трогается, контекст-бандл не трогается.**

## 6. Конвенции и проверки

- Гейт прогона/пуша (`.githooks/pre-push`): `ruff check ai-harness`, `ruff format
  --check ai-harness`, `scripts/check_file_length.py` (≤800), `scripts/check_status_literals.py`,
  `pytest tests` (TEST_DATABASE_URL; канон среды — `ai-harness/.harness/stand.json`
  `unit.backend`: прогон из каталога `ai-harness`, alembic script_location относительный).
- Среда тестов из контейнера агента (прецедент AH-281 qa_report):
  `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`
  (дефолт conftest localhost в этой среде не работает).
- Новые тесты — `tests/backend/test_artifacts_kinds.py` (AC-4.5.3.1…5), без правок
  чужих тестов.
- Коммиты: `feat(api): ... (AH-291, СТ FNR_17 §4.5.3)`; CHANGELOG.md — раздел по
  образцу соседних.
- **stand.json:** манифест существует — `ai-harness/.harness/stand.json`
  (git-ignored, живёт в ОСНОВНОМ чекауте; backend :8000, frontend :8088, postgres
  :5433 — self-hosted исключение из диапазона 21000–29999, см. note манифеста).
  Эндпоинт меняет принимаемые kind → пункт чеклиста «Актуализировать .harness/stand.json
  при изменении портов/эндпоинтов/схем» ОБЯЗАТЕЛЕН: дополнить `backend.description`
  примечанием об отчётах задачи (GET 4 вида, handoff только чтение; POST 3 вида,
  handoff вручную 400). Порты/схемы/сервисы не меняются — описательная правка.

## 7. Риски

- **Ложное ожидание «404 важнее 400»:** существующий код проверяет вид раньше
  задачи — сохраняем (тест unknown-kind пишем на существующей задаче, 404-тест —
  на валидном виде), чтобы не изобретать новый порядок.
- **regress на Eve-тесты:** не трогать `test_journal_stage5.py` — там другая §4.5.3.
- **Дубли текста allowlist в двух местах** (GET и POST): допустимо, правка точечная;
  вынос в константу — по желанию исполнителя, но без рефакторинга ответов.

## 8. Карта AC → чеклист

| AC | Что проверяем | Пункт чеклиста |
|---|---|---|
| AC-4.5.3.1 | две версии handoff → обе по возрастанию номера | 1, 2 |
| AC-4.5.3.2 | handoff-документов нет → 200 и пустой перечень | 1, 2 |
| AC-4.5.3.3 | вид вне четырёх значений → 400 «Неизвестный вид артефакта» | 1, 2, 4 |
| AC-4.5.3.4 | задача не найдена → 404 | 1, 4 |
| AC-4.5.3.5 | ручное добавление handoff → 400; прежние виды — как раньше | 1, 3, 4 |
