# STP2-B — протокол прогона (qa_run_notes)

Задача: «Песочница AH-286: прогон чат-бота Eve» (common_task, in_testing).
Проверяемый контракт: AC-4.3.1.2 — глобальная пауза, негатив для чат-ботов
(`.harness/plans/AH-286/qa_prep.md:60`).
Прогоны: попытка 1 (16:16, разведка, закрыта по потере пульса), попытка 2 (17:22,
разведка + проба, оборвана мягким лимитом ходов), попытка 3 (17:51, текущая —
сверка финалов, юнит-контракт, отчёт).

## 1. Живая проба на стенде (попытка 2, 17:35, dossier/probe-1.log)

Скрипт `dossier/probe.sh` (setsid, отказобезопасный: откат в trap EXIT, маркер
/tmp/stp2b-probe.done). Шаги по AC-4.3.1.2:

1. Предусловие: `daemon.paused=false`, `stop_grace_seconds='5'`; незавершённых
   прогонов 4, чат-ботов 0 (probe-1.log:2-3).
2. Фикстура: припаркованный Eve-прогон на STP2-B — прямая INSERT в task_run
   (`is_chat_bot=true` через агента Eve `eafb3ff7-…`, свежий heartbeat);
   `task_run.id` без SQL-дефолта — id задаётся явно (gen_random_uuid())
   (probe-1.log:6-7).
3. Страховка: `stop_grace_seconds='3600'` — никто не будет принудительно
   остановлен во время наблюдения (probe-1.log:5).
4. Флип `daemon.paused -> true` в 17:35:11.183404 (probe-1.log:8).
5. Тик веточного демона AH-286 в 17:35:32.815913 (~24 с после флипа): размечено
   4 прогонов; summary тика `'stop_requested': 4, 'stopped': 0, 'paused': True`,
   traceback нет (probe-1.log:9, probe-1.log:31).
6. НАБЛЮДЕНИЯ (probe-1.log:12-17): все 4 не-чат прогона (STP2-B/Тестировщик,
   STP2-C, STP2-D, STP2-E) получили stop_requested_at=17:35:32.815913+00,
   stopped_at=NULL; Eve-прогон (`STP2-B | Eve | true`): stop_requested_at=NULL,
   stopped_at=NULL — запроса НЕТ, остановки НЕТ.
7. Хроника: всем 4 не-чат задачам — «Работа остановлена человеком: пауза
   конвейера» (причина глобальной зоны); Eve-задаче записи нет (probe-1.log:20-24).
8. Откат (probe-1.log:34-37): `paused=false`, stop_requested_at снят со всех
   незавершённых, `grace='5'` возвращён. Хвост: Eve-прогон скриптом не закрылся
   (мусорный `INSERT 0 1` в переменной) — закрыт вручную той же сессией:
   `UPDATE task_run SET finished_at=now(), outcome='success', detail=…` по
   finished_at IS NULL (17:36:08.517279, без списания попытки).

Вердикт живой части: ожиданиям AC-4.3.1.2 соответствует полностью.

## 2. Юнит-контракт (попытка 3, свежий прогон)

Носитель: `tests/daemon/test_tick_stops.py:261-282`
`test_global_pause_marks_all_non_chat_runs` — «Глобальная пауза: запрос у всех
не-чат прогонов; чат-боту (Eve) — нет»: run_1 (не-чат) + run_eve (Eve),
`daemon.paused=true`, один шаг `_tick_stops`; assertions: `requested == 1`
(строка 278, «чат-бот не входит в зону»), `r1.stop_requested_at is not None`,
`re_.stop_requested_at is None` (строка 282).

Команда и вывод (контейнер демона, TEST_DATABASE_URL на ai-harness-postgres:5432,
фикстура сама создаёт ai_harness_test: drop/create + alembic head + seed):

```
$ TEST_DATABASE_URL=postgresql+asyncpg://harness:harness@ai-harness-postgres:5432/ai_harness_test \
  python -m pytest "tests/daemon/test_tick_stops.py::test_global_pause_marks_all_non_chat_runs" -q -p no:cacheprovider
.                                                                        [100%]
1 passed in 0.48s
```

Код негатива: `daemon/scheduler/stops.py:74` —
`.where(TaskRun.finished_at.is_(None), User.is_chat_bot.is_(False))`; при
`daemon.paused=false` зона сужается (строки 77-78), при true — ВСЕ не-чат
незавершённые прогоны трёх зон; чат-бот исключён в любой зоне.

## 3. Финальное состояние стенда (попытка 3, 17:52)

SQL-сверка (docker exec ai-harness-postgres psql -U harness -d ai_harness):

```
paused=false
grace=5
eve_run: finished_at=2026-12-11 17:36:08.517279+00 outcome=success stop_requested=NULL
unfinished_marked=0
stp2b: retry_count=1
```

- Пауза и срок возвращены к исходным; размеченных незавершённых прогонов нет.
- Eve-фикстура закрыта с outcome=success — попытка STP2-B не списана
  (retry_count=1, как до пробы; max_attempts=3).
- Журнал демона /tmp/ah286-daemon.log: тики здоровые, Traceback — 0.
- 17:50-17:51 в журнале видна штатная смена сессии STP2-B
  (stop_requested 1 → stopped 1 → launched 1) — плановый перезапуск после мягкого
  лимита ходов, к негативу отношения не имеет.
- Процессов probe.sh не осталось; маркер /tmp/stp2b-probe.done создан.

## 4. Границы прогона

- Принудительная остановка Eve-прогона (фаза B) на стенде не наблюдалась —
  по контракту её у чат-бота быть не должно; покрытие фазы B — юниты
  test_tick_stops.py (AC-4.3.1.3/4/5, задачи STP2-C/D/E).
- Фикстура Eve — припаркованный прогон без реального процесса (assignment у
  фабричного чат-бота нет, матрица назначений его не запускает); живой heartbeat
  имитирован значением при вставке. Поведение РЕАЛЬНОГО chat-агента при паузе
  за пределами зоны разметки — вне скоупа AC-4.3.1.2 (разметку делает демон,
  не агент).
