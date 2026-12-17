# AH-326 — Подготовка к ревью (review_prep)

Дата: 2026-12-16 · Ревьюер-подготовщик (`review-preparation`) · Статус: review_ready.
План проверки для ревьюера (статус «На ревью»). Само ревью на этом статусе не
проводится — вердикты выносит следующий прогон по этому плану.

## 1. Объём ревью

Собственные коммиты задачи (ревьюить только их):

| Коммит | Что |
|---|---|
| 7032805 | `test(daemon)` RED — новый `ai-harness/tests/daemon/test_force_stop_handoff.py` (290 строк), `dev_notes.md` |
| 2eca58f | `fix(daemon)` — `ai-harness/daemon/scheduler/handoff.py` (+62/−47), `ai-harness/daemon/scheduler/stops.py` (+57) |
| 6cf94fa | `docs(changelog)` — `ai-harness/CHANGELOG.md` (запись AH-326), `dev_report.md`, снапшот стенда |
| c42d289 | досье планировщика (`.harness/plans/AH-326/`) |

**Не входит в ревью** (наследованы из main sync-мержами ede7fc3 / b301b81 /
cc1186d): `backend/src/usecase/story/psi.py`, `tests/backend/test_fnr15.py`,
досье AH-307 — работа других задач, идущих в main своим порядком.

Носитель бага и точка фикса:
- `ai-harness/daemon/scheduler/stops.py:180–198` — ветка `finished is None` в
  `_force_stops`: вызов `_force_stop_handoff` ДО `release_reservation` (:186);
- `ai-harness/daemon/scheduler/stops.py:200–245` — новый `_force_stop_handoff`:
  savepoint `begin_nested` (:219), `_fallback_document(..., None)` (:222–224),
  `_save_handoff_document` (:225), две хроники (:229–238), `except Exception`
  только журнал (:239–245);
- `ai-harness/daemon/scheduler/handoff.py:260–310` — общий сохранитель
  `_save_handoff_document` (файл `_document_path` + ветвления п.9 OSError и
  п.10 «нет пути», запись `task_artifact` kind=handoff версия max+1 через
  `_record_body`, лимит 20000 — handoff.py:37);
- `ai-harness/daemon/scheduler/handoff.py:410–413` — приём-путь
  `_accept_stopped_run` переведён на сохранитель без смены поведения.

## 2. Smart-чеклист ревьюера (создан в карточке, 14 пунктов)

# Объём и соответствие постановке

1. Объём ревью ограничен собственными коммитами задачи (7032805, 2eca58f,
   6cf94fa): daemon/scheduler/handoff.py, stops.py, новый
   tests/daemon/test_force_stop_handoff.py, CHANGELOG.md, досье; изменения
   psi.py, test_fnr15.py и досье AH-307 в диффе против merge-base наследованы
   из main (sync-мержи) и в этом ревью не оцениваются.
2. Реализация покрывает СТ FNR_17 §4.3.3.2 п.8: принудительная остановка
   прогона со стоп-запросом составляет документ демоном из фактов — время
   работы, открытые пункты чеклиста, состояние рабочей копии, последние
   действия лога — с пометкой «Составлен демоном» в шапке
   (stops.py `_force_stop_handoff` → `_fallback_document(..., None)`: ветки
   `report is not None` в handoff.py:161–164 честно пропускаются).
3. Сохранение в оба места одним сохранителем `_save_handoff_document`: файл
   `.harness/handoffs/<код>.md` (полный текст, перезапись при повторной
   остановке) + запись `task_artifact` kind=handoff версии max+1 через
   `_record_body` (лимит 20000 с пометкой обрезки); создающий записи —
   `run.agent_id`.

# Корректность и краевые случаи

4. Force-ветка не задваивает приём: документ составляется только в ветке
   `finished is None` (гвард stops.py:176–180) при наличии стоп-запроса;
   ручной перехват (ФТ-ah-32 — стоп-запроса нет, stops.py:138–139 `continue`)
   документа не оставляет; гонка «отчёт ↔ cancel» (прогон закрыт отчётом
   до проверки) не создаёт второй записи поверх документа агента.
5. Ветвления СТ §4.3.3.2 п.9/п.10 обработаны в сохранителе: OSError при
   записи файла и «у проекта нет пути» (project.path — пустая строка,
   NOT NULL) дают запись handoff без файла + пометку для хроники вызывающего
   (handoff.py:270–291), хроника-пометка добавляется в force-ветке
   (stops.py:237–238).
6. Сбой составления документа не блокирует закрытие прогона: savepoint
   `begin_nested` (stops.py:219), `except Exception` только пишет в журнал
   демона (:239–245); урок AH-303 соблюдён — task_id/task_code/agent_id
   сняты строками ДО savepoint (:214–217), после отката атрибуты
   task/project/run не читаются (release_reservation получает снятые значения).
7. Порядок и транзакция шага сохранены: документ составляется ДО
   `release_reservation` в одной транзакции шага, коммит конца цикла
   (stops.py:196–197) не менялся; обращение к атрибутам task/project/run
   после коммита :131 безопасно — expire_on_commit=False
   (backend/src/database.py:26).
8. Приём-путь без смены поведения: `_accept_stopped_run` вызывает
   `_save_handoff_document` (handoff.py:410), формулы пути/версии/лимита и
   хроники приёма идентичны прежним (сверка по диффу 2eca58f — вынос, а не
   переписывание).

# Тесты

9. AC-1 `test_force_stop_composes_fallback_handoff` проверяет содержимое
   документа (пометка «Составлен демоном», открытый пункт чеклиста, действия
   лога, секции «Время работы»/«Состояние рабочей копии»), равенство файла
   тексту записи, исход interrupted/paused, stopped_at, снятие резерва,
   попытку не списали, закрытие вопроса, хронику о документе демона
   (test_force_stop_handoff.py:97–160).
10. AC-2 `test_force_stop_second_stop_makes_v2_and_overwrites_file`: повторная
    остановка даёт v2 (max+1), файл перезаписан текстом v2 (:163–215);
    AC-3 негативы п.9/п.10 (`test_force_stop_unavailable_dir_record_without_file`,
    `test_force_stop_no_project_path_record_only`): запись есть, файла нет,
    пометка в хронике.
11. Регресс приём-пути: test_handoff_document (AC-4.3.3.1–.8) и
    test_tick_stops зелёные на общем сохранителе (24 passed — целевой
    стоп-стек); полный `pytest tests/daemon tests/backend` не даёт новых
    падений сверх 6 наследованных от main baseline (список — dev_notes.md П.1).

# Конвенции и лишнее

12. Граница постановки не нарушена: свип потерянного пульса `_sweep_dead_runs`
    (ticks.py:726–748) остался без документа — осознанная граница AH-326
    (U-4507ab42, вне объёма), не считать дефектом ревью; подтверждённая
    рекомендация — отдельная задача.
13. Конвенции репозитория: барьер длины файла <800 строк
    (handoff.py ~520, stops.py 267), имена тестов по AC, осмысленные коммиты
    с Co-Authored-By, запись CHANGELOG «Незаголовочное» (CHANGELOG.md:5);
    СТ FNR_17 §4.3.3.2 п.8–12 и naming_conventions «Документ передачи» не
    менялись (сверка формулировок — в dev_notes.md П.7).
14. Ничего лишнего: в диффе нет мёртвого кода, отладочного мусора, маркеров
    конфликтов; импорт `_fallback_document` на уровне модуля stops.py (:39)
    не создаёт циклического импорта (handoff.py не импортирует stops).

## 3. Риски — пристальное внимание ревьюера

- **Гонка «отчёт ↔ cancel»** (досье §11.1): гвард `finished is None`
  существовал до фикса; ревьюер проверяет, что вставка handoff-сохранения
  внутрь guarded-ветки не расширяет окно гонки (составление документа при
  живом документе агента исключено гвардом; версия max+1 дубля факта не даёт).
- **Savepoint и ORM (урок AH-303)**: значения сняты строками до savepoint;
  проверить, что и в accept-пути (тот же сохранитель) откат не оставляет
  полу-записей (запись артефакта + хроники атомарны в savepoint; файл на
  диске при откате savepoint может остаться — файл перезаписывается при
  следующей остановке, расхождение «файл без записи» возможно только при
  сбое записи в БД: оценить, приемлемо ли).
- **Условный UPDATE stopped_at** (stops.py:171–175) выполняется до
  составления документа, но `run` ORM-объект несёт старое значение
  (expire_on_commit=False, raw UPDATE не синхронизирует объект) —
  `_fallback_document` читает `run.stopped_at` (handoff.py:130): при None
  берёт now() — расхождение ≤1 тик, оценить значимость.
- **Два прогона одной задачи в одном тике**: два force-stop'а дают v1 и v2
  (коммит per-run) — хроника задублирована per-run, приемлемо.

## 4. Команды проверки (для ревьюера)

Из `ai-harness/` (TEST_DATABASE_URL обязателен — из контейнера агента
localhost:5433 не открыт; тот же сервер, тест-БД):

```
TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test \
  pytest tests/daemon/test_force_stop_handoff.py tests/daemon/test_handoff_document.py tests/daemon/test_tick_stops.py
# ожидание: 24 passed

TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test \
  pytest tests/daemon tests/backend
# ожидание: без новых падений сверх 6 наследованных baseline
```

`harness_check` — программная проверка сборки/тестов/линта перед переходом.

## 5. Итог подготовки

Постановка AH-326 (СТ FNR_17 §4.3.3.2 п.8, ветвления п.9–11, Фиксатор
«force-stop создаёт артефакт handoff с пометкой «Составлен демоном» и файл на
диске; повторная остановка — версия v2») покрыта пунктами чеклиста 2–3, 5, 9–10.
Каждый пункт постановки имеет хотя бы один проверяемый пункт чеклиста; порядок
от общего к частному. Материалов для плана достаточно — переход
`review_ready → in_review` предлагается.
