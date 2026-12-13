# AH-292 — досье этапа «К работе» · СТ FNR_17 §4.6.1 «Eve: сценарий паузы и снимок проектов»

Дата: 2026-12-12 · Планировщик · Канон: СТ FNR_17 §4.6.1 (лежит вне git, канон — в карточке задачи).
Задача атомарна: подзадачи не создаются (прецедент AH-296), работа переносится developer-чеклистом из 10 пунктов.

## 1. Канон постановки (перенос из карточки, дословно по смыслу)

- Сейчас Eve пишет флаг паузы НАПРЯМУЮ (`eve.py:615-627`, запись AppSetting — :618-625):
  прогоны не закрываются, журнал молчит — последствия отличаются от рубильников интерфейса
  (4.5.1). Намерение не знает «проект»; снимок состояния знает только глобальную паузу.
- Подтверждённое намерение `pipeline_pause` вызывает ТЕ ЖЕ сценарии, что рубильники
  интерфейса (4.5.1): глобальная и проектная пауза/снятие; прямой записи флага больше нет;
  автор записи журнала — человек, подтвердивший намерение.
- Намерение получает необязательные проект и причину («поставь проект TEST на паузу»);
  несуществующая мнемоника — намерение не записывается, ответ «Проект <мнемоника> не найден».
- Снимок состояния проектов дополняется: паузы проектов, состояния пути, прогоны с запросом
  на остановку, признак живости демона (значения из базы, источник — 4.5.2).
- Ответ после подтверждения сообщает число останавливаемых прогонов и срок ожидания в минутах.
- Критерии (СТ §4.6.1.6): AC-4.6.1.1…6 — карта на чеклист в §10 досье.
- Границы: удаление проекта через Eve НЕ вводится (СТ §7.2.9) — необратимое действие
  остаётся в интерфейсе.

Предусловия: блокеры сняты — AH-279 «Гейт Р1» — done (СТ утверждена, `.harness/plans/AH-281/dossier.md:113-114`),
AH-284 «4.5.1 Сценарии паузы» — смержен (`c3d0348 Merge task/AH-284`, сценарии в main),
AH-285 «4.5.2 Состояние конвейера в API» — смержен (`a822b68 Merge task/AH-285`, HEAD main).
Ветка `task/AH-292` создана от main, содержащего оба слияния.

## 2. Доменный срез (что смотреть)

| Файл | Роль | Что смотреть |
|---|---|---|
| `ai-harness/backend/src/usecase/assistant/eve.py:615-627` | ЗАМЕНЯЕМАЯ ВЕТКА | `pipeline_pause`: прямой upsert `AppSetting daemon.paused` (:618-625), журнал не пишется, проекта не знает. Сюда — вызов сценариев 4.5.1; `user` в `_confirm_intent` — автор журнала |
| `ai-harness/backend/src/usecase/settings/pipeline.py:124-169` | СЦЕНАРИЙ глобальной паузы (AH-284) | `pause(session, actor, paused=, reason=)`: флаг + журнал `record_and_commit` (:161-168), прогоны НЕ закрывает, ответ `{ok, paused, stopRequested}` (:169); причина >500 знаков — DomainError (:136-137) |
| `ai-harness/backend/src/usecase/settings/projects.py:167-231` | СЦЕНАРИЙ паузы проекта (AH-284) | `set_paused(...)`: 4 поля паузы согласованно (CHECK ck_project_pause_state, :199-206), журнал сущность «project» (:224-230), ответ `{ok, paused, stopRequested}` (:231); несуществующий id — DomainError «Проект не найден» (:187-188) |
| `ai-harness/backend/src/usecase/settings/pipeline.py:23-121` | ИСТОЧНИК СНИМКА (4.5.2, AH-285) | `status(session)`: paused, daemonAlive, activeRuns, stoppingRuns, pausedProjects, stopGraceSeconds, projects[{mnemonic, name, paused, pathStatus, pathDetail, pathCheckedAt, stopping}] — ровно 5 запросов, только база |
| `ai-harness/backend/src/usecase/assistant/eve_agent.py:229-290` | РЕГИСТРАЦИЯ НАМЕРЕНИЯ | `propose_action`: ключи `project`/`reason` уже в схеме и копируются в intent (:255); для pipeline_pause нормализован только `paused` (:271-272). Сюда — описание project/reason и проверка мнемоники ДО `register_intent` (:281) |
| `ai-harness/backend/src/usecase/assistant/eve_agent.py:194-227` | СНИМОК Eve (агент-режим) | инструмент `projects_status`: знает только `daemon.paused`, активные прогоны и открытые задачи по проектам (:196-219) — дополнить данными `pipeline.status` |
| `ai-harness/backend/src/usecase/assistant/eve.py:224-255` | СНИМОК Eve (фолбэк-режим) | `_system_context`: проекты только mnemonic/name/архив (:232-235), пауз/путей/живости нет — дополнить тем же источником |
| `ai-harness/backend/src/domain/pipeline_state.py:39-80` | ЧИСТАЯ АРИФМЕТИКА | `stop_grace_seconds(raw)` (:68-80) → срок ожидания; `daemon_alive` (:49-65); `DEFAULT_STOP_GRACE_SECONDS=180` (:46) — минуты для ответа = ceil(секунды/60) |

## 3. Golden Reference

- **Вызов сценария из контроллера** — `api/controllers/settings/pipeline.py:79-88`:
  эндпоинт только парсит вход и зовёт `pipeline_uc.pause(session, actor, paused=, reason=)`;
  ветка Eve делает то же с `actor=user` (подтвердивший). Для проекта —
  `api/controllers/settings/projects.py:163` → `projects_uc.set_paused(...)`.
- **Сценарии с тестами** — `tests/backend/test_pause_scenarios.py`: глобальная пауза
  ставит флаг и НЕ закрывает прогоны (:107+), журнал «Конвейер приостановлен: <причина>»
  (:150-160), пауза проекта пишет все 4 поля (:191+), снятие чистит поля (:226+),
  возврат stopRequested (:309+). Помощники `_sandbox_project`/`_task_with_run` (:34-60) —
  каркас для наших тестов.
- **Намерение → «да»** — `tests/backend/test_journal_stage5.py:206-211`:
  `save_intent(...)` + `handle_message(session, actor, "да")` — подтверждение проверяется
  без SDK-агента; наш путь: `save_intent(session, user.id, {"kind": "pipeline_pause", ...})`.
- **Поиск проекта по мнемонике** — `usecase/task/create_task.py:57-59`:
  `mnemonic=data.project_mnemonic.upper()`, не найден → DomainError — та же нормализация
  в ветке Eve и в propose_action.
- **Изменяющее действие Eve** — `eve.py:566-614` (ветка interrupt): образец ветки
  подтверждения — журнал с `author_id=user.id, author_kind="human"` (:599-607).

## 4. Контракт стыка (кто что пишет)

- **Сценарии 4.5.1 (готовы, не менять)** — единственные писатели флага и полей паузы;
  журнал с автором и причиной пишут сами (`record_and_commit`). Eve — ТОЛЬКО вызовчик:
  глобальная → `pipeline_uc.pause`, проектная → `projects_uc.set_paused`. Прямой upsert
  AppSetting из ветки Eve удаляется.
- **4.5.2 `pipeline.status` (готов, не менять)** — единственный источник снимка:
  паузы проектов, path_status (хранимый, диск не ходит), stoppingRuns, daemonAlive,
  stopGraceSeconds. Eve не читает daemon.paused/пульс своими запросами — вызывается
  `status(session)`.
- **Демон (4.3.1–4.3.3)** — сам останавливает агентов по флагу/паузе проекта; сценарии
  и Eve прогоны не закрывают.
- **Авторство** — журнал пишет сценарий с `who_id = user.id` из `_confirm_intent`:
  человек, подтвердивший «да» (аудит chat_message неотключаем — уже так).

## 5. Решения планирования

1. **Ветка подтверждения остаётся в `_confirm_intent`** (GR карточки: eve.py:615-627 —
   «заменяемая ветка») — тело ветки заменяется на вызовы сценариев + сборку ответа;
   новая функция не вводится, ответ строится из `{stopRequested}` сценария и
   `stop_grace_seconds` (минуты — ceil(секунды/60)).
2. **Проверка мнемоники — в двух местах**: на регистрации (`propose_action`, до
   `register_intent` — «намерение не записывается») и в ветке подтверждения (проект мог
   исчезнуть между регистрацией и «да»; ответ тот же). Помощник поиска проекта —
   модуль-уровень (`eve_agent.py`), чтобы тестировать без SDK (замыкание `_build_tools`
   требует claude_agent_sdk).
3. **Снимок — оба поверхности Eve**: инструмент `projects_status` (агент-режим) и
   `_system_context` (фолбэк). Источник один — `usecase.settings.pipeline.status`
   (4.5.2); никаких своих SQL к daemon.paused/пульсу. Состав ответа инструмента
   расширяется аддитивно (paused/pathStatus/stopping/daemonAlive/stopGraceSeconds).
4. **Снятие паузы (paused=false)** — те же сценарии с paused=False: флаг снимается,
   поля проекта чистятся (сценарий соблюдает ck_project_pause_state), stopRequested=0.
5. **Миграций нет** (0025 дал paused/paused_at/paused_by/pause_reason — core.py:34-38);
   API и фронт не трогаются; stand.json правки не требует (порты/эндпоинты/схемы
   не меняются — прецедент AH-281 dossier §7).

## 6. Тестовый стенд

- Манифест — `ai-harness/.harness/stand.json` в ОСНОВНОМ чекауте (git-ignored; в worktree
  отсутствует; note: проект — сам трекер, порты 8000/8088/5433 — его собственные).
  Параметры из карточки: backend `http://host.docker.internal:8000`, frontend
  `http://host.docker.internal:8088`, postgres `postgresql://harness:harness@host.docker.internal:5433/ai_harness`.
- Задача НЕ меняет порты/эндпоинты/схемы → пункт «Актуализировать .harness/stand.json…»
  в чеклист НЕ включается (прецедент AH-281 dossier §7).
- Гейт (`.githooks/pre-push`): `ruff check ai-harness`, `ruff format --check ai-harness`,
  `scripts/check_file_length.py` (≤800), `pytest tests` (TEST_DATABASE_URL, прогон из
  каталога `ai-harness`). Среда из контейнера агента (прецедент AH-281 qa_report):
  `TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@host.docker.internal:5433/ai_harness_test`.

## 7. Риски

- `record_and_commit` сценариев коммитит посреди `_confirm_intent` — намерение уже
  удалено `pop_intent` (коммит внутри), ChatMessage ответа добавляется после: разрыва
  аудита нет (проверить тестом AC-4.6.1.1 на chat_message).
- `app_setting` не входит в TRUNCATE фикстуры — тесты, ставившие `daemon.paused`,
  снимают его сами (предупреждение в шапке test_pause_scenarios.py).
- Ответ Eve с числом прогонов: словоформы («1 прогон/2 прогона») — не канонизировать,
  проверяется наличие числа и «мин».
- propose_action валидирует мнемонику своим запросом — НЕ дублировать логику сценариев,
  только существование проекта (сценарий сам ответит DomainError, если проект удалён
  между регистрацией и подтверждением).

## 8. Границы

- Удаление проекта через Eve НЕ вводится (СТ §7.2.9) — `delete_project` остаётся
  только в интерфейсе.
- Контроллеры API и фронт не меняются (рубильники уже на сценариях, AH-284).
- Прерывание живых прогонов, стоп-кнопка — другие разделы СТ (4.3.x), не трогаются.

## 9. Конвенции

- Новые тесты — `ai-harness/tests/backend/test_eve_pause.py`; чужие тесты не трогать.
- Коммиты: `feat(eve): пауза конвейера через сценарии 4.5.1 + снимок состояния (AH-292, СТ FNR_17 §4.6.1)`;
  осмысленные, без merge/смены веток (worktree задачи).
- Домен: русские тексты ответов Eve в стиле соседних веток («Конвейер приостановлен…»).
- CHANGELOG.md — запись по образцу соседних разделов FNR_17.

## 10. Карта AC → чеклист

| AC | Проверка (тест `test_eve_pause.py`, имя) | Пункты чеклиста |
|---|---|---|
| AC-4.6.1.1 | `ac_4_6_1_1_global_pause_via_scenario_journal_author` | 2, 3, 6 |
| AC-4.6.1.2 | `ac_4_6_1_2_project_pause_only_target` | 3, 6 |
| AC-4.6.1.3 | `ac_4_6_1_3_unknown_mnemonic_no_intent` | 4, 5 |
| AC-4.6.1.4 | `ac_4_6_1_4_snapshot_pauses_paths_stopping_alive` | 7, 8 |
| AC-4.6.1.5 | `ac_4_6_1_5_reply_runs_count_wait_minutes` | 3, 6 |
| AC-4.6.1.6 | `ac_4_6_1_6_resume_both_kinds_clear_fields` | 3, 6 |
