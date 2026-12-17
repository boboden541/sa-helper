# Досье AH-326 — Принудительная остановка прогона не составляет запасной документ передачи

Дата: 2026-12-16 · Планировщик (`decomposer-methodology`) · Тип: bug (high, by_ai).
Источник: постановка AH-326 — воспроизведение 16.12.2026 в песке FNR_18
(fake-раннер `DAEMON_FAKE_RUNNER=1`, тик 5с): пауза проекта PSIA закрыла прогон
Разработчика задачи PSIA-1 (outcome=interrupted, reason_code=paused), документ
передачи не создан ни файлом, ни записью (`GET /api/v1/tasks/PSIA-1/artifacts/handoff`
→ `{"versions":[]}`).

## 0. Предусловия — сняты (проверено по коду и тестам, 16.12.2026)

- Ветка `task/AH-326` создана; HEAD = cc1186d (Merge task/AH-307). **Догон
  нужен**: origin/main ушёл вперёд (2f4f971 Merge pull request #9 — стековые
  операции, отчёт ПСИ по вердикту) — менялись `daemon/scheduler/reports.py`,
  `helpers.py`, `scheduler.py`, `report_contract.py`, `usecase/story/psi.py`.
  Файлы носителя бага (`handoff.py`, `stops.py`, `run.py`) на main не менялись.
  AH-307 в main НЕ влит — merge-base 85025db. Догон — пункт 1 чеклиста
  разработчика, конфликт объединять ОБЕ стороны (правило «Синхронизация ветки»).
- Базовая линия тестов: `pytest tests/daemon/test_tick_stops.py
  tests/daemon/test_handoff_document.py` — **20 passed** (16.12.2026, тест-БД
  стенда `ai_harness_test`). Тестовый стенд жив: `GET /api/v1/healthz` → ok.
- Гейт задачи на момент прогона: `in_progress` denied «чек-лист разработчика
  не создан — этап не начат» (`checklist_not_created`, проверено API
  16.12.2026) — снимается этим прогоном: developer-чеклист из 9 пунктов
  создан (§12).
- Схема БД, эндпоинты и порты НЕ меняются → миграция и правка stand.json
  не требуются (прецедент AH-306/AH-302); снапшот манифеста —
  `stand.json.snapshot` в этом каталоге.

## 1. Входной шлюз — пройден

1. Работа распознаваема: баг зафиксирован с воспроизведением (постановка —
   песок FNR_18 16.12.2026; повторён на коде ветки репро §3).
2. Критерии проверяемы: AC-1…AC-5 (§6) — каждый автотестом с ожидаемым
   именем; Фиксатор постановки называет главный (force-stop создаёт артефакт
   handoff с «Составлен демоном» + файл; повтор — v2).
3. Системы: одна (daemon, шаг остановки прогонов). Контракты (формат
   handoff-артефакта, файл `.harness/handoffs/<код>.md`, API
   `GET /artifacts/handoff`, лимит 20000) НЕ меняются — «не применимо».

## 2. Симптом и корневая причина

**Симптом (постановка + репро §3):** принудительная остановка прогона по
стоп-запросу (свип тика §4.3.1: пауза проекта/конвейера, удаление проекта,
истёк `daemon.stop_grace_seconds`, раннер без доставки) закрывает прогон
«прерван»/`paused`, но документ передачи не создаётся ни в одном из двух мест
(СТ FNR_17 §4.3.3.2 п.3): файла `.harness/handoffs/<код>.md` нет (каталог даже
не создаётся), записи `task_artifact` kind=handoff нет.

**Корневая причина** — составление документа живёт только в ветке приёма
отчёта, до которой принудительная остановка не доходит:

- путь «агент успел отчитаться»: `run.py:437` вызывает
  `_accept_stopped_run` (`handoff.py:256`) — та при пустом `handoff_md`
  составляет запасной (`handoff.py:323–325`, `_fallback_document`
  `handoff.py:120`) и сохраняет в оба места (`handoff.py:349–413`);
- путь «принудительная остановка»: `_force_stops` (`stops.py:106–193`)
  делает `t.cancel()` (`stops.py:153`), CancelledError — BaseException —
  минует `except Exception` в `run.py:481`, finally делает только
  `_mark_stopped_at` (`run.py:534–542`); сопрограмма вышла, `finished is
  None` → `stops.py:179–191` закрывает прогон через
  `release_reservation(..., "interrupted", reason_code="paused")` БЕЗ вызова
  `_fallback_document` и без записи/файла;
- тот же разрыв бьёт по истечению срока ожидания у реального агента
  (can_deliver_stop=True, grace истёк — `stops.py:145–150`) и по веткам
  project_deleting/grace=0/раннер без доставки.

**Шире кейса (граница, §10):** та же дыра в очистке по потере пульса —
`_sweep_dead_runs` закрывает прогоны со стоп-запросом без документа
(`ticks.py:726–748`). В постановку не входит (§10), но по СТ п.928 («демон
останавливает его принудительно и составляет документ сам») — тот же класс;
решение о расширении — за человеком (вопрос в отчёте).

## 3. Наблюдение (репро на коде ветки task/AH-326, 16.12.2026)

Репро — `repro_test_template.py` в этом каталоге (копия временного теста
`tests/daemon/test_ah326_repro_tmp.py`, прогнан и удалён из tests/; сценарий
зеркальный `test_runner_without_delivery_stops_same_tick` —
`tests/daemon/test_tick_stops.py:290`): FakeRunner (can_deliver_stop=False,
`fake_runner.py:23`), сопрограмма прогона посажена в `daemon._active`
(`_plant`, `test_tick_stops.py:103`), глобальная пауза, прямой вызов
`daemon._tick_stops` (`_run_step`, `test_tick_stops.py:49`).

Результат ДО фикса (RED, наблюдение):
- `tick_stops: requested=1 stopped=1`;
- `run outcome=interrupted reason_code=paused stopped=2026-12-16 13:36:38+00`;
- `handoff records=0 file=False` — упало на `assert len(art) == 1`
  (`repro_test_template.py:138`), файла тоже нет (`:140`);
- путь, куда файл должен был лечь: `<демо-репо проекта AH>/.harness/handoffs/AH-1.md`
  (корень целевого репозитория = `task_repo_root(project.path, task.repo_path)`,
  `paths.py:50`; в тестах AH-сид даёт path = демо-репо в worktree).

## 4. Решение

**В `_force_stops` в ветке `finished is None` (`stops.py:179`) — закрытие
незакрытого отчётом прогона — составить запасной документ демоном и сохранить
в оба места, переиспользуя machinery приёма:**

1. **Общий сохранитель:** блок «файл + запись + ветвления п.9/п.10» из
   `_accept_stopped_run` (`handoff.py:349–413`) вынести в метод HandoffMixin
   (например `_persist_handoff(session, task, agent_id, text) -> (версия,
   пометка_о_файле|None)`): запись файла по `_document_path` с OSError →
   пометка (п.9), «у проекта нет пути» → пометка (п.10), запись
   `task_artifact` kind=handoff версия max+1 через `_record_body` (лимит
   20000, `handoff.py:42–47`). Приём-путь переводится на общий сохранитель
   БЕЗ смены поведения — его хроники остаются на месте вызова.
2. **Ветка force-stop:** `cwd = task_repo_root(project.path, task.repo_path)`
   (нужен `_worktree_state`, `handoff.py:59`), текст =
   `await _fallback_document(session, task, run, cwd, None)` (report=None —
   ветки `report is not None` в `handoff.py:157–160` честно пропускаются),
   пометка «Составлен демоном» уже в шапке (`handoff.py:136`), сохранить
   общим сохранителем (создаваемый агент = `run.agent_id`), хроника
   «Документ передачи составлен демоном (принудительная остановка: <причина>)
   — запись handoff vN[, файл …]» + пометка о файле при сбое (п.9/п.10).
3. **Порядок в ветке:** compose+save ДО `release_reservation`, всё в одной
   транзакции шага (коммит в `stops.py:192–193` не меняется); сбой
   составления/записи не должен мешать закрытию прогона — savepoint
   (`begin_nested`, образец `reservation.py:36–47` с уроком AH-303: после
   отката savepoint загруженные ORM-объекты не трогать — id снять строками
   заранее), ошибка в журнал демона (`log`), закрытие выполняется всегда.
4. **Поведение приёма не трогается:** гейт 1 `_accept_stopped_run` (закрытый
   до приёма прогон — ручной перехват ФТ-ah-32) по-прежнему не оставляет
   документа (СТ п.12, AC-4.3.3.8, `handoff.py:294–313`); ручной перехват
   стоп-запрос не ставит (`stops.py:137–138`), в force-ветку не попадает.
5. **Потребитель работает сам:** `reason_code="paused"` уже ставится
   (`stops.py:189`) и входит в `HANDOFF_CONTEXT_CODES`
   (`helpers.py:92`) — после фикса следующий прогон задачи получит документ
   в контексте (§4.3.4, `handoff_document_block` `handoff.py:201`) без правок.

Альтернатива «дублировать сохранение прямо в stops.py» отклонена: два
экземпляра формул файла/версии/лимита разъезжаются (класс ошибки, от которого
`task_repo_root` избавили — `paths.py:50–57`).

## 5. Golden Reference

| Что | Где | Смотреть |
|---|---|---|
| Приём остановленного прогона с запасным документом | `ai-harness/daemon/scheduler/handoff.py::HandoffMixin._accept_stopped_run` (:256–455) | compose :322–330, файл+запись+хроника :349–413, закрытие :431–447 |
| Запасной документ из фактов | `ai-harness/daemon/scheduler/handoff.py::_fallback_document` (:120–161) | пометка :136, время :138–141, открытые пункты :145–149, копия :150, действия :151–156, report=None-ветки :157–160 |
| Принудительная остановка (носитель бага) | `ai-harness/daemon/scheduler/stops.py::_force_stops` (:106–194) | cancel :153, ожидание :154–162, ветка finished is None :179–191, коммит :192–193 |
| Тесты приёма (AC-4.3.3.1–.8) | `ai-harness/tests/daemon/test_handoff_document.py` | fallback :242–302, v2 :181–209, каталог недоступен :305–336, перехват :447+ |
| Тесты шага остановки (образец герметичности) | `ai-harness/tests/daemon/test_tick_stops.py` | force без доставки :290–329, grace :335–368, _plant :103–117, _run_step :49–54, гигиена _finish :176–200 |
| Файл+запись handoff (формулы) | `handoff.py::_document_path` (:50–56), `_record_body` (:42–47), HANDOFF_BODY_LIMIT :33 | лимит 20000 + пометка обрезки |
| Корень целевого репозитория | `ai-harness/backend/src/infrastructure/paths.py::task_repo_root` (:50–57) | одна формула project_path[/repo_path] |
| Savepoint от сбоя | `ai-harness/daemon/runner/reservation.py` (:36–47) | урок AH-303: ORM-объекты после отката savepoint не трогать |
| Прецедент баг-декомпозиции | `.harness/plans/AH-306/`, `.harness/plans/AH-307/` | досье: репро RED → AC → чеклист |

## 6. Критерии приёмки (AC)

- **AC-1 (главный, Фиксатор):** принудительная остановка прогона со
  стоп-запросом (раннер без доставки, тот же тик) создаёт запись
  `task_artifact` kind=handoff v1 с пометкой «Составлен демоном» (в тексте —
  время работы, открытый пункт чеклиста, состояние копии, последние действия
  из лога) И файл `.harness/handoffs/<код>.md`; прогон «прерван»/paused,
  stopped_at есть, резерв снят, вопрос закрыт, попытка не списана.
  Тест: `tests/daemon/test_force_stop_handoff.py::test_force_stop_composes_fallback_handoff`.
- **AC-2 (повтор, п.11/Фиксатор):** вторая принудительная остановка той же
  задачи — запись v2 (max+1), файл перезаписан актуальным.
  Тест: `…::test_force_stop_second_stop_makes_v2_and_overwrites_file`.
- **AC-3 (ветвления п.9/п.10):** каталог недоступен (OSError) → запись есть,
  файла нет, в хронике пометка о файле; у проекта нет пути → то же (п.10).
  Тест: `…::test_force_stop_unavailable_dir_record_without_file` и
  `…::test_force_stop_no_project_path_record_only`.
- **AC-4 (приём-путь не изменился, п.12):** все существующие тесты
  `test_handoff_document.py` (AC-4.3.3.1–.8) зелёные на общем сохранителе;
  ручной перехват документа не оставляет (AC-4.3.3.8, `:447`).
- **AC-5 (регресс):** `pytest tests/daemon tests/backend` полностью зелёный
  (в т.ч. `test_tick_stops.py` — существенные утверждения force-веток не
  меняются, новые документы им не противоречат); `harness_check` зелёный.

## 7. Доменный срез

| Файл | Роль | Что смотреть |
|---|---|---|
| `ai-harness/daemon/scheduler/stops.py` | носитель бага — правка здесь | :106–194 _force_stops; ветка :179–191 |
| `ai-harness/daemon/scheduler/handoff.py` | переиспользуемая machinery; вынос общего сохранителя | :42–47 лимит; :120–161 fallback; :256–455 приём |
| `ai-harness/daemon/scheduler/run.py` | почему CancelledError минует приём (контекст, не правка) | :437 точка приёма; :481 except Exception; :534–542 finally |
| `ai-harness/daemon/scheduler/ticks.py` | соседняя дыра того же класса (НЕ входит, §10) | :707–773 _sweep_dead_runs; :726–748 закрытие с запросом без документа |
| `ai-harness/tests/daemon/test_force_stop_handoff.py` | НОВЫЙ файл AC-1…AC-3 | хелперы из test_tick_stops (импорт-прецедент test_stale_slots.py:20) |
| `ai-harness/CHANGELOG.md` | журнал | «Незаголовочное» — запись фикса по образцу соседних (AH-307) |
| `sa_documentation/FNR/FNR_17/system_requirements.md` (вне git, главный чекаут) | СТ — НЕ меняется (уже предписывает п.8–12) | :1149–1153, AC :1186–1195; сверка, не правка |

## 8. Конвенции

- TDD: RED до фикса (AC-1…AC-3 обязаны упасть — подтверждено репро §3),
  GREEN минимальной правкой, регресс после. Имена тестов — по AC (§6).
- Коммиты осмысленные: `fix(daemon)`, `test(daemon)`, `docs(changelog)`;
  хвост `Co-Authored-By: Claude Code <noreply@anthropic.com>`.
- `.harness` в .gitignore — досье добавлять `git add -f` (прецедент
  AH-302/AH-307).
- Барьер длины файла 800 строк (`scripts/check_file_length.py:14`):
  `handoff.py` 455, `stops.py` 216, новые тесты — отдельным файлом.
- Правки СТ не требуются — §4.3.3.2 п.8–12 уже предписывают фиксируемое
  поведение; naming_conventions «Документ передачи»
  (sa-helper-docs/naming_conventions.md:145) — сверка, не правка.
- Порты 8000/8088/5433 — трекера (self-hosted, stand.json), не трогаются.

## 9. Тестовый стенд

- Манифест — `.harness/stand.json` главного чекаута (gitignored; снапшот в
  этом каталоге): backend api :8000, frontend web :8088, postgres db :5433
  (`ai_harness`), тест-БД `ai_harness_test`. Исключение из правила портов
  21000–29999: проект ai-harness и ЕСТЬ трекер — записано в манифесте.
- Тесты: из `ai-harness/` с
  `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`;
  conftest сам создаёт БД, накатывает миграции и сеет сид
  (`tests/conftest.py:44–64`); pytest кладёт `backend/src` и `.` в pythonpath
  (`pyproject.toml:54`) — локальный код worktree.
- `stand.json` НЕ меняется: порты/эндпоинты/схемы прежние — пункт чеклиста 8
  закрывается сверкой (п.3 досье §0).

## 10. Границы (НЕ входит)

1. `_sweep_dead_runs` (`ticks.py:726–748`) — закрытие прогонов с
   остановочным запросом по потере пульса тоже без документа; в постановку
   не входит, вынесено вопросом человеку (тот же класс по СТ п.928).
2. Ручной перехват ФТ-ah-32 — документа нет и останется (СТ п.12,
   AC-4.3.3.8); его стоп-запроса нет, force-ветка его не касается.
3. Контракт отчёта, API артефактов, фронтенд, контекст следующего прогона
   (§4.3.4) — без правок: потребитель (`handoff_document_block`) уже читает
   записи kind=handoff с reason paused.
4. Миграции и схема БД — без правок (kind=handoff и лимит 20000 существуют,
   миграция 0025/0030).

## 11. Риски

1. **Гонка «отчёт ↔ cancel»**: ветка `finished is None` — гвард существующий
   (`stops.py:176–179`); если сопрограмма успела закрыть прогон отчётом,
   приём уже сохранил документ — force-ветка не должна задваивать запись
   (версия max+1 не создает дубль факта, но состав demоn-документа при живом
   документе агента избыточен: гвард сохраняет как есть).
2. **Savepoint и ORM (урок AH-303, `reservation.py:36–47`)**: откат
   savepoint инвалидирует загруженные ORM-объекты сессии — id прогона/задачи/
   агента снять строками ДО составления; после отката обращаться только к
   строкам, не к `run`/`task`/`project`.
3. **Существенные утверждения тестов test_tick_stops.py** не меняются, но
   после фикса force-ветки создают документы в путь проекта AH-сида
   (демо-репо) — тесты AC-4.3.1.x не проверяют отсутствие файла, конфликтов
   нет; при падении — точечно изолировать (tmp_path + `_set_project_path`,
   образец `test_handoff_document.py:71–74`).
4. **`_worktree_state` на каталоге без git**: сбой git не роняет документ
   (`handoff.py:75–78` возвращает пометку) — поведение сохранить.
5. **Хроника без дублей**: при остановке после разметки в хронике уже есть
   «Работа остановлена человеком: …» (`stops.py:98–100`) — запись о документе
   отдельным событием, текст по образцу приёма (`handoff.py:394–402`).

## 12. Developer-чеклист (создан в карточке, 9 пунктов — порядок = порядок исполнения)

1. Догон origin/main в ветку задачи (main ушёл вперёд: reports.py/helpers.py/
   psi.py менялись; файлы носителя бага не менялись — конфликтов по носителю
   нет, при конфликте объединять ОБЕ стороны, маркеры удалить); baseline:
   `pytest tests/daemon tests/backend` на ветке, снимок passed/failed в
   комментарий (точка отсчёта AC-5).
2. TDD RED-1: новый файл `tests/daemon/test_force_stop_handoff.py` —
   `test_force_stop_composes_fallback_handoff`: force-stop со стоп-запросом
   (FakeRunner, `_plant`+`_run_step` по образцу `test_tick_stops.py:290`)
   создаёт запись handoff v1 с «Составлен демоном», временем работы,
   открытым пунктом чеклиста, состоянием копии и последними действиями из
   лога + файл `.harness/handoffs/<код>.md` (tmp_path + `_set_project_path`);
   прогон «прерван»/paused, stopped_at, резерв снят, вопрос закрыт (AC-1).
   Обязан упасть (репро §3) — RED в комментарий.
3. TDD RED-2: `test_force_stop_second_stop_makes_v2_and_overwrites_file` —
   повторная принудительная остановка: запись v2, файл перезаписан (AC-2,
   образец `test_handoff_document.py:181–209`). Обязан упасть — RED в
   комментарий.
4. TDD RED-3: `test_force_stop_unavailable_dir_record_without_file` +
   `test_force_stop_no_project_path_record_only` — запись есть, файла нет,
   пометка в хронике (п.9/п.10; образцы `test_handoff_document.py:305–336`,
   `_set_project_path(eng, None)` :71–74). Обязаны упасть — RED в комментарий.
5. TDD GREEN: вынести общий сохранитель (файл `_document_path` + ветвления
   п.9/п.10, запись `TaskArtifact` версия max+1 через `_record_body`) в
   HandoffMixin; приём-путь `_accept_stopped_run` переведён на него без смены
   поведения; в `_force_stops` ветка `finished is None` (`stops.py:179`)
   составляет `_fallback_document(session, task, run,
   task_repo_root(project.path, task.repo_path), None)` и сохраняет общим
   сохранителем (создаваемый = `run.agent_id`), хроника «Составлен демоном
   (принудительная остановка: <причина>)» + пометка о файле; сбой — savepoint
   (`reservation.py:36–47`, риск §11.2), закрытие `release_reservation` не
   блокировать; порядок в транзакции шага сохранить (коммит :192–193).
6. Регресс: `pytest tests/daemon tests/backend` полный — зелёный (особенно
   `test_handoff_document.py` AC-4.3.3.1–.8 и `test_tick_stops.py`) +
   `harness_check` (AC-4, AC-5).
7. Документация: запись в CHANGELOG («Незаголовочное», по образцу AH-307);
   СТ FNR_17 и naming_conventions не меняются — сверка формулировок п.8–12
   (§7/§8 досье, AC документации).
8. Актуализировать .harness/stand.json при изменении портов/эндпоинтов/схем —
   изменений нет, пункт закрывается сверкой (снапшот в досье).
9. Финал: самопроверка диффа (маркеров конфликтов нет, `.harness` добавлен
   `git add -f`), осмысленные коммиты в ветке задачи, отчёт разработки
   (dev_report) по контракту.
