# AH-284 (FNR_17 §4.5.1) — досье планировщика: сценарии паузы — глобальная и по проекту

Этап «К работе» (декомпозиция, `decomposer-methodology`, 10.12.2026, ветка `task/AH-284` @ 232a4c3).
Источник истины по содержанию работы — СТ истории FNR_17 §4.5.1
(`sa_documentation/FNR/FNR_17/system_requirements.md:1343-1569` в главном checkout —
в worktree путь отсутствует: каталог gitignored). Этот файл — срез кода, Golden Reference
и рецепт для исполнителя; ПОЛНАЯ постановка — карточка AH-284 и СТ §4.5.1.

## 0. Состояние прогона и точка продолжения

- Прогон 1 (10.12.2026): исследование ВЫПОЛНЕНО, факты §2 зафиксированы; досье записано.
  Первый прогон оборвался мягким лимитом ходов ПОСЛЕ исследования и ДО записи досье —
  наблюдения повторно не собирать, всё ниже подтверждено на @ 232a4c3.
- Прогон 2 (10.12.2026, разработчик): пункты №2–№8 ВЫПОЛНЕНЫ — реализация, тесты,
  stand.json (главный checkout); отчёт этапа — `dev_report.md` рядом. Коммит `78e1828`;
  полный прогон tests/backend + tests/daemon — 492 passed, ruff чисто.
- Предусловия: `blocked_by AH-279` — ЗАКРЫТА (СТ утверждена владельцем, см. досье AH-280 §0);
  `blocked_by AH-280` — ВЫПОЛНЕНА И СЛИТА (миграция 0025 в ветке: коммит fae7b59, слияние 232a4c3).
  Столбцы паузы проекта, на которые опирается задача, существуют — рецепт §7 не создаёт схему.
- Точка продолжения: работа разработчика завершена — следующий этап конвейера
  (ревью/тестирование по рёбрам задачи).
- Схема данных задачи НЕ меняется (0025 уже даёт paused/paused_at/paused_by/pause_reason
  и stop_requested_at/stopped_at) — миграций в задаче нет.

## 1. Входной шлюз — пройден

1. Работа распознаваема как одна атомарная задача: одна система (backend API + сценарии),
   проверяемый результат — два эндпоинта паузы с журналом и тестами. Подзадачи не создаются.
2. Критерии проверяемы: AC-4.5.1.1…AC-4.5.1.8 — каждый сводится к наблюдаемому факту
   (код ответа, содержимое строки БД, запись журнала, состав ключей ответа). Пробелов нет.
3. Затронутые системы и контракты: только контракт API трекера (§4.5.1.4 — глобальная,
   §4.5.1.5 — проектная); внешний интеграции не меняются.

## 2. Что есть сейчас (наблюдено 10.12.2026 на ветке @ 232a4c3)

| № | Факт | Где |
|---|---|---|
| 1 | `pause()` закрывает прогоны сама: finished_at=outcome=interrupted, снимает резерв, пишет Chronicle за каждый прогон, возвращает `interrupted` | `ai-harness/backend/src/usecase/settings/pipeline.py:58-112` |
| 2 | Контроллер глобальной паузы: `POST /pipeline-pause`, `PipelinePauseIn` c `extra="forbid"`, reason без ограничения длины | `ai-harness/backend/src/api/controllers/settings/pipeline.py:58-61`, `:77-88` |
| 3 | Флаг паузы — строка `daemon.paused` в `app_setting`; ни автора, ни времени, ни причины | `ai-harness/backend/src/usecase/settings/pipeline.py:67-73` |
| 4 | Журнал настроек пишется через `record_and_commit(session, who_id, entity, summary, diff)`; глобальная пауза пишет entity `"flow"` | `ai-harness/backend/src/usecase/journal/settings_journal.py:16-20`, `pipeline.py:105-110` |
| 5 | Сущности журнала: `flow|connection|agent|matrix|project|board` — «project» предусмотрено | `ai-harness/backend/src/repository/models/journal.py:129` |
| 6 | `Project` УЖЕ хранит паузу: `paused` (bool, server_default false), `paused_at`, `paused_by` (FK user, ondelete SET NULL), `pause_reason`; CHECK `ck_project_pause_state`: paused=false ↔ paused_at IS NULL | `ai-harness/backend/src/repository/models/core.py:33-40`, миграция `ai-harness/db/migrations/versions/0025_project_conveyor_state.py:39-63` |
| 7 | `TaskRun.finished_at` (NULL = незавершён), `Task.project_id` — есть; текущий запрос закрытия отбирает незавершённые не-чат прогоны join'ом TaskRun→Task→User | `ai-harness/backend/src/repository/models/task.py:212-248`, `:26-40`, `pipeline.py:78-86` |
| 8 | Маршрут-образец по-проектного действия: `POST /projects/{project_id}/archive` — `project_id: str` + `uuid_or_400(project_id)`, `DomainError` → `ApiError(400, err.message)` | `ai-harness/backend/src/api/controllers/settings/projects.py:117-129` |
| 9 | Сценарий-образец: `set_archived` — `session.get(Project)`, `raise DomainError("Проект не найден")`, commit | `ai-harness/backend/src/usecase/settings/projects.py:138-144` |
| 10 | `DomainError` глобально превращается в 400 с `{message, techDetail, field}` (обработчик зарегистрирован); `uuid_or_400` — мусор в пути → ApiError 400 | `ai-harness/backend/src/main.py:45-46`, `api/middleware/errors.py:27-36`, `api/_params.py:15-23` |
| 11 | Актор запроса: без сессии и при auth.required=false — первый человек (seed «Алексей»); при auth.required=true без сессии — 401 | `ai-harness/backend/src/api/deps.py:24-49` |
| 12 | Фронт типизирует ответ глобальной паузы как `{ok, interrupted: number}`; значение НЕ потребляет (App.tsx только ставит флаг состояния) | `ai-harness/frontend/src/api/client.ts:214-217`, `app/App.tsx:169-175` |
| 13 | Eve ставит глобальный флаг напрямую (без журнала), прогоны не закрывает — расхождение последствий кнопки и помощника; Eve — задача 4.6.1 | `ai-harness/backend/src/usecase/assistant/eve.py:615-627` |
| 14 | Конвенция тестов: «мусор типа отсекается pydantic'ом (422 — как во всём API)» — тест закрепляет 422 для тела с мусорным типом | `ai-harness/tests/backend/test_settings_rest.py:508-511` |
| 15 | РЕСТ-тестов на pipeline-pause сейчас НЕТ; тестов на паузу проекта НЕТ | `ai-harness/tests/backend/` (grep pipeline_pause, set_paused — пусто) |
| 16 | Тесты AC-4.1.1 (0025) закрепляют: столбцы паузы project, стоп-отметки task_run — на живой схеме тестовой БД | `ai-harness/tests/backend/test_project_conveyor_state.py:15-33` |
| 17 | Слово «pause» в тестах демона — только retry_pauses (нерелевантно); единственный тест с `daemon.paused` — test_pause_freeze.py (демон, freeze-автоматика) | `ai-harness/tests/daemon/test_pause_freeze.py:1` |
| 18 | Seed: «Алексей» — человек; «Eve» — is_chat_bot=True | `ai-harness/db/seeds/seed_dev.py:243-255` |
| 19 | Фикстуры тестов: `session` (тестовая БД), `client` (httpx ASGI), `actor_id`, `_test_db` | `ai-harness/tests/conftest.py:95-119` |
| 20 | Клиент-тест создаёт задачу через `create_task(...)` + `TaskRun(...)` руками (без finished_at = незавершённый) | `ai-harness/tests/backend/test_pipeline_health.py:9-46` |

## 3. Отступления/уточнения СТ (решено планом, исполнителю не переобсуждать)

1. **422 vs 400 для мусора в теле запроса.** Таблицы контрактов СТ §4.5.1.4/§4.5.1.5
   называют 400 для «лишнее поле в теле» и «не проходит проверку типа». Но конвенция API
   — 422 (факт 14, тест закреплён, обработчика RequestValidationError нет), и НИ один AC
   §4.5.1.7 этот код не пинит (AC-4.5.1.5 пинит 400 только для «не найден/не UUID»,
   AC-4.5.1.6 — для причины 501 знак). Решение: pydantic-уровень (extra="forbid", типы)
   остаётся 422 как во всём API; 400 отдаём только семантическим отказам
   (не UUID — `uuid_or_400`, не найден / причина > 500 — `DomainError`). Запись в досье
   нужна, чтобы исполнитель не «чинил» 422→400 и не ломал тест факта 14.
2. **Причина ≤ 500 знаков проверяется СЦЕНАРИЕМ, а не pydantic.** AC-4.5.1.6 требует
   400 «с указанием поля» — `DomainError("Причина длиннее 500 знаков", field="reason")`
   в usecase (обработчик вернёт 400 + `field`). Валидация `max_length` в модели запроса
   дала бы 422 и критерий бы не выполнила.
3. **В маршрутах паузы НЕ перехватывать DomainError в ApiError.** Соседний архивный
   маршрут делает `raise ApiError(400, err.message)` (факт 8) — это теряет `field`.
   Обработчик `DomainError` зарегистрирован глобально (факт 10) — сценарий паузы
   отдаёт `DomainError` напрямую, тест закрепляет `r.json()["field"] == "reason"`.
4. **Журнал: «возобновлён» — с «ё»**, как в СТ (§4.5.1.2.1/4). Текущий код пишет
   «возобновлен» (pipeline.py:107); тестов на формулировку нет (факт 15) — переход
   на формулировку СТ ничего не ломает.
5. **«Причина не указана».** СТ §4.5.1.2.6: «в записи журнала вместо причины пишется
   „причина не указана"» → глобальная пауза всегда с суффиксом: «Конвейер
   приостановлен: причина не указана». У проектной при СНЯТИИ причина не используется
   (контракт §4.5.1.5) — «Проект <мнемоника> возобновлён» без суффикса.
6. **Сущность журнала проектной паузы — `"project"`** (СТ §4.5.1.6: «project» уже
   предусмотрено, факт 5); глобальная остаётся `"flow"` (СТ сущность не меняет).
7. **stopRequested: при установке — счёт, при снятии — 0.** AC-4.5.1.2: снятие →
   `stopRequested = 0` (независимо от фактических незавершённых прогонов). Считаем
   только при paused=true.
8. **Номер и схема.** Миграций в задаче НЕТ — 0025 уже в ветке (факт 6). СТ §4.5.1.8:
   «после задачи 4.1.1» — выполнено (AH-280 слита, §0).

## 4. Доменный срез

| Система | Файлы | Роль / что смотреть |
|---|---|---|
| Сценарии паузы | `ai-harness/backend/src/usecase/settings/pipeline.py:58-112` (MODIFY), `ai-harness/backend/src/usecase/settings/projects.py:138-144` (ADD рядом) | убрать закрытие прогонов, добавить счёт; проектная пауза — новая функция |
| Контроллеры | `ai-harness/backend/src/api/controllers/settings/pipeline.py:58-88` (MODIFY), `ai-harness/backend/src/api/controllers/settings/projects.py:117-129` (ADD рядом) | модели запроса, маршруты, uuid_or_400 |
| Журнал | `ai-harness/backend/src/usecase/journal/settings_journal.py:16-20`, `repository/models/journal.py:125-133` | record_and_commit, entity=project |
| Модель ответа/ошибок | `api/middleware/errors.py:9-36`, `api/_params.py`, `main.py:45-46` | 400 с field, 400 на мусорный UUID |
| Клиент фронтенда | `frontend/src/api/client.ts:214-217` | тип ответа: interrupted → stopRequested (App.tsx значение не потребляет — UI не трогаем) |
| Тесты | `tests/backend/test_project_conveyor_state.py` (схема уже проверена), `tests/backend/test_pipeline_health.py:9-46` (образец TaskRun), `tests/backend/test_settings_rest.py:150-176` (образец client-теста), `tests/conftest.py:95-119` | новые тесты AC по §8 |

## 5. Golden Reference (писать «по образцу»)

- **Сценарий проектного действия + отказ «не найден»** —
  `ai-harness/backend/src/usecase/settings/projects.py:138-144` (`set_archived`).
- **Маршрут по-проектного действия с uuid_or_400** —
  `ai-harness/backend/src/api/controllers/settings/projects.py:117-129` (archive).
- **Модель запроса с extra="forbid"** —
  `ai-harness/backend/src/api/controllers/settings/pipeline.py:58-61` (PipelinePauseIn).
- **Журнал настроек одной строкой** —
  `ai-harness/backend/src/usecase/settings/pipeline.py:104-110` (record_and_commit).
- **Отбор незавершённых не-чат прогонов** —
  `ai-harness/backend/src/usecase/settings/pipeline.py:79-90` (join TaskRun→Task→User,
  `finished_at IS NULL`, `is_chat_bot IS FALSE`) — переиспользовать как счётчик.
- **REST-тест на эндпоинт с телом** — `tests/backend/test_settings_rest.py:150-176`
  (client без логина при auth.required=false).
- **Фикстура «задача + незавершённый прогон»** — `tests/backend/test_pipeline_health.py:9-46`.

## 6. Рецепт: глобальная пауза — `usecase/settings/pipeline.py` (MODIFY pause())

1. УДАЛИТЬ блок закрытия прогонов (строки 76-104): никаких `finished_at`, `outcome`,
   `reserved_by=None`, Chronicle за прогон — остановку делает демон (AH-286, СТ 4.3.1).
2. ВАЛИДАЦИЯ причины (до записи флага): `reason` не None и `len(reason) > 500` →
   `raise DomainError("Причина длиннее 500 знаков", field="reason")` (отступление §3.2).
   Импорт: `from domain.model.validators import DomainError`.
3. Флаг — как сейчас: `app_setting` ключ `daemon.paused`, `"true"/"false"`.
4. СЧЁТ при paused=true (отступление §3.7): `select(func.count())` из `TaskRun`
   join `User on User.id == TaskRun.agent_id`, где `TaskRun.finished_at IS NULL` и
   `User.is_chat_bot IS FALSE`; при paused=false — 0.
5. ЖУРНАЛ: entity `"flow"` (как сейчас), формулировка СТ:
   `f"Конвейер {'приостановлен' if paused else 'возобновлён'}: {reason or 'причина не указана'}"`
   (отступления §3.4/§3.5); diff — [{"field": "paused", "new": val}] как сейчас.
6. ВОЗВРАТ: `{"ok": True, "paused": paused, "stopRequested": count}` — поле `interrupted`
   больше не возвращается (AC-4.5.1.8).
7. Контроллер (`api/controllers/settings/pipeline.py`): тело не меняется, кроме
   docstring-формулировки (прогоны больше не прерываются); `PipelinePauseIn` остаётся
   с `extra="forbid"` (422 — отступление §3.1).

## 7. Рецепт: пауза проекта — новая функция и маршрут

**usecase** — `ai-harness/backend/src/usecase/settings/projects.py`, рядом с
`set_archived` (:138-144), имя `set_paused`:

```python
async def set_paused(
    session: AsyncSession, project_id: uuid.UUID, actor_id: uuid.UUID,
    *, paused: bool, reason: str | None,
) -> dict:
    project = await session.get(Project, project_id)
    if project is None:
        raise DomainError("Проект не найден")            # → 400, AC-4.5.1.5
    if reason is not None and len(reason) > 500:
        raise DomainError("Причина длиннее 500 знаков", field="reason")  # AC-4.5.1.6
    if paused:
        project.paused = True
        project.paused_at = dt.datetime.now(dt.timezone.utc)
        project.paused_by = actor_id
        project.pause_reason = reason
        summary = f"Проект {project.mnemonic} приостановлен: {reason or 'причина не указана'}"
    else:
        project.paused = False                            # CHECK ck_project_pause_state
        project.paused_at = None                          # требует согласованности —
        project.paused_by = None                          # менять все 4 поля ДО commit
        project.pause_reason = None
        summary = f"Проект {project.mnemonic} возобновлён"
    stop_requested = 0
    if paused:
        stop_requested = (await session.execute(
            sa.select(sa.func.count())
            .select_from(TaskRun)
            .join(Task, Task.id == TaskRun.task_id)
            .join(User, User.id == TaskRun.agent_id)
            .where(TaskRun.finished_at.is_(None), Task.project_id == project_id,
                   User.is_chat_bot.is_(False))
        )).scalar_one()
    await record_and_commit(session, actor_id, "project", summary,
                            [{"field": "paused", "old": ..., "new": ...}])
    return {"ok": True, "paused": paused, "stopRequested": stop_requested}
```

- Автор — актор запроса (`actor_id`, СТ: «автор — человек, от имени которого выполнен
  запрос»); на практике это всегда человек (`deps.py:40-44` — без сессии первый человек).
- Архив НЕ проверяем: пауза на общих основаниях (СТ §4.5.1.2.8, AC-4.5.1.7).
- Прогонов не закрываем: флаг + журнал + счёт (СТ §4.5.1.2.5).

**контроллер** — `ai-harness/backend/src/api/controllers/settings/projects.py`, рядом
с `projects_archive` (:117-129):

```python
class ProjectPauseIn(BaseModel):
    paused: bool
    reason: str | None = None
    model_config = ConfigDict(extra="forbid")

@router.post("/projects/{project_id}/pause")
async def projects_pause(project_id: str, payload: ProjectPauseIn,
                         session=Depends(get_session), actor: User = Depends(get_actor)):
    return await projects_uc.set_paused(
        session, uuid_or_400(project_id), actor.id,
        paused=payload.paused, reason=payload.reason,
    )
```

- DomainError НЕ перехватывать (отступление §3.3) — глобальный обработчик вернёт
  400 + `field`; uuid_or_400 даёт 400 на мусорный UUID (AC-4.5.1.5).

## 8. Тесты (AC → что писать; образцы §5)

Новый файл `ai-harness/tests/backend/test_pause_scenarios.py` (REST + сценарии; в
`test_settings_rest.py` паузы нет — факт 15). Среда: `client`/`session`/`actor_id`;
проект-песочница через `create_project(..., mnemonic="ZZ", path=tmp_path)`; незавершённый
прогон — `TaskRun(task_id=..., agent_id=..., status_key="in_progress")` БЕЗ finished_at;
чат-бот — seed-пользователь «Eve» (факт 18) либо `User(is_chat_bot=True)`.

| AC | Тест | Суть |
|---|---|---|
| 4.5.1.1 | `test_global_pause_sets_flag_without_closing_runs` | POST `/api/v1/pipeline-pause` `{paused:true, reason:"..."}` → 200; `daemon.paused`="true"; у незавершённого прогона `finished_at IS NULL` и резерв задачи не снят; в `/api/v1/settings-journal` запись «Конвейер приостановлен: <причина>» с именем автора; ответ `stopRequested` == числу незавершённых не-чат прогонов (прогон не-чат-бота считается, прогон «Eve» — нет) |
| 4.5.1.2 | `test_global_resume_clears_flag_zero_requested` | повторный POST `{paused:false}` → флаг "false", `stopRequested == 0`, журнал «Конвейер возобновлён» |
| 4.5.1.3 | `test_project_pause_records_all_fields` | POST `/api/v1/projects/{id}/pause` `{paused:true, reason}` → project.paused=true, paused_at/paused_by/pause_reason записаны; второй проект не тронут; журнал entity="project" «Проект <мнемоника> приостановлен: <причина>»; `stopRequested` == незавершённым прогонам задач ЭТОГО проекта |
| 4.5.1.4 | `test_project_resume_clears_fields` | POST `{paused:false}` → все 4 поля пусты/false, IntegrityError не поднят (CHECK не нарушен) |
| 4.5.1.5 | `test_project_pause_unknown_id_400`, `test_project_pause_bad_uuid_400` | несуществующий UUID → 400 «Проект не найден»; мусор в пути → 400 (`uuid_or_400`) |
| 4.5.1.6 | `test_project_pause_reason_501_rejected_500_ok` | reason из 501 знака → 400 и `r.json()["field"] == "reason"`; из 500 → 200 |
| 4.5.1.7 | `test_project_pause_on_archived_project` | `set_archived(..., True)`, затем пауза и снятие → 200, поля записаны/очищены |
| 4.5.1.8 | `test_global_pause_response_contract` + полный прогон | ключ `interrupted` в ответе отсутствует, есть `stopRequested`; `pytest tests/backend tests/daemon` зелёный; global reason 501 → 400 тоже покрыть (та же валидация в pause()) |

Примечание: у глобальной паузы причина > 500 знаков — та же DomainError-валидация
(СТ §4.5.1.4, алгоритм): добавить к `test_pause_scenarios.py` (например
`test_global_pause_reason_501_rejected`).

## 9. Стенд

`ai-harness/.harness/stand.json` существует (в главном checkout; в worktree нет —
`.harness` gitignored). История портов/сервисов не меняет, меняются ЭНДПОИНТЫ — по GR
задачи в чеклист включён блокирующий пункт «Актуализировать .harness/stand.json при
изменении портов/эндпоинтов/схем»: в description сервиса `backend` дополнить перечень
маршрутов новыми `POST /api/v1/projects/{project_id}/pause` и изменённым контрактом
`POST /api/v1/pipeline-pause` (правка в главном checkout, как в AH-280 §9).

## 10. Границы и риски

- **Не входит** (СТ §4.5.1.2.11): остановка прогонов демоном (AH-286/287, 4.3.1–4.3.3);
  заморозка автоматики (AH-283, 4.2.2); UI рубильников (5.1.1/5.2.1); Eve (4.6.1,
  сегодня Eve ставит флаг мимо журнала — факт 13, останется до 4.6.1).
- **Риск 1 (после слияния):** кнопка конвейера перестанет закрывать прогоны ДО того,
  как демон начнёт ставить stop_requested (AH-286) — это СОГЛАСОВАННОЕ окно СТ §4.5.1.1.2:
  «остановку выполняет демон — запрос на остановку ставится на следующем тике».
  Задачи 4.3.x — todo в DAG истории AH-278; в отчёте этапа упомянуть окно человеку.
- **Риск 2:** `stopRequested` у кнопки теперь фактический счётчик (не число закрытых) —
  App.tsx значение не потребляет (факт 12), визуальных расхождений не будет; UI-подписи —
  задача 5.1.1.
- **Файлы СТ/плана истории** (`sa_documentation/...`) в worktree отсутствуют (gitignored) —
  цитаты СТ взяты из главного checkout (см. шапку).

## 11. Чеклист разработчика (создан прогоном 1, закрыт прогоном 2)

1. Досье планировщика AH-284 (этот файл) — done (прогон 1).
2. Глобальная пауза: без закрытия прогонов, stopRequested, причина ≤ 500, журнал СТ — §6 — closed (78e1828).
3. Сценарий паузы проекта set_paused: 4 поля + журнал entity=project — §7 — closed (78e1828).
4. Маршрут POST /projects/{project_id}/pause + ProjectPauseIn — §7 — closed (78e1828).
5. interrupted удалён; клиент фронтенда переведён на stopRequested — §6.7 — closed (78e1828).
6. Тесты AC-4.5.1.1…8 — §8 — closed (test_pause_scenarios.py, 11 тестов).
7. Актуализировать .harness/stand.json при изменении портов/эндпоинтов/схем — §9 — closed (главный checkout).
8. Полный прогон pytest tests/backend + tests/daemon зелёный — §8 — closed (492 passed).
