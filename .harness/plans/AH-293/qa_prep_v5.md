# AH-293 — план контрольного QA-раунда 7 (актуализация qa_prep_v4, носители AC не менялись)

Дата: 14.12.2026 · Тестировщик-подготовщик (`qa-preparation`). Само тестирование на этом
этапе НЕ проводится. Объём — тот же контрольный контур qa_prep_v2/v3/v4 (подъём песка,
e2e-спека, моки, смоук семьями, гейты, real-smoke), переизданный пунктами №33–№38 с
базлайнами на текущий HEAD `d4d298b`.

База раунда: последний полный функциональный VERIFIED — qa_report v7 (раунд 6, HEAD
`086c872` + фикс скрипта `6d4bf4e`); дальше v8 (барьер слияния, без функционала) и
merge-догоны; ревью раунда 6 APPROVED 0/0 (`review_report_v6` №58: носители AC
байт-в-байт равны APPROVED-коммиту `47f36cc` — подтверждено подготовкой 14.12:
`git diff --stat 47f36cc..HEAD -- ai-harness/frontend/src/features/pipeline/
ai-harness/frontend/e2e/pipeline-button.spec.ts ai-harness/frontend/src/tests/pipelineButton.test.tsx`
— пусто).

## Дельта с последнего функционального прогона (`086c872..HEAD`) — что контролируем

- **frontend — только принесённый AH-301 (диалог удаления проекта)**: 7 файлов +647/−14 —
  `ProjectDeleteDialog.tsx` (+206), `projectDelete.test.tsx` (+294, 11 it), `ProjectsTab.tsx`
  (+52), `client.ts` (+76, DeletePreview-типы), `projectRowModel.ts` (+7), `styles.css` (+19),
  `e2e/sandbox.ts` (+7/−7). Носители AC задачи (PipelineButton.tsx, usePipeline.ts, model.ts,
  pipeline-button.spec.ts — 13 test, pipelineButton.test.tsx — 27 it) не тронуты.
- **backend/daemon — «печать верификации дельты» main** (`verify_stamp.py`, `stamp_queue.py`,
  `ticks.py`, миграция `0029_verify_stamp.py`, тесты): фронтенд и e2e не задевает.
- Смысл контрольного раунда: кнопка жива в оболочке с закоммиченным диалогом AH-301;
  миграция 0029 накатывается на засеянную БД песка автоматически при старте backend
  (Dockerfile.backend:33 — `alembic upgrade head && uvicorn`).

## 1. Состояние стенда на 14.12.2026 (пробы подготовки, ~08:2x)

1. **Песок снесён** (после раунда 6, qa_report v7): контейнеров `harness-ah293-*` нет,
   сети нет. **Тома `harness-ah293_pgdata` и `_bridge` на месте** (засеянная база + осадок
   смоуков раунда 6: 2× «E2E Проект» archived) — песок поднимется на ней, базлайн
   `paused=false`; схема БД до 0028 (0029 появится пересборкой).
2. **Образы**: `harness-ah293-backend/daemon:latest` — 19 ч (пересборка раунда 6 из
   worktree); `ai-harness-backend/daemon:latest` — 39–42 мин (чужая свежая пересборка,
   вероятно WIP loop_watchdog). **Пересобирать из worktree** (практика раунда 6, строже
   tag — проверяет код ветки и 0029 на реальной БД), НЕ тегировать чужие образы.
3. **Живой стек здоров**: `GET host.docker.internal:8000/api/v1/pipeline-status` → 200
   `{paused=false, daemonAlive=true, activeRuns=3, stopGraceSeconds=180}`; :8088 → 200.
   Вся работа с живым стеком — только GET.
4. **Помощники на месте**: форвардер `qa/port8000-forward.mjs` в корне репозитория
   (:8000/::1:8000 → host.docker.internal:24000); скрипт `qa/round3_setup.sh` в досье
   с фикс-фолбэком `.env` (`6d4bf4e` — предок HEAD; round3_setup.sh:26-34).
5. **Главный чекаут НЕ чист — новая чужая WIP «loop_watchdog»** (`task.py`,
   `transition.py`, `daemon/config.py` + untracked `loop_watchdog.py`,
   `0030_loop_watchdog.py`; main @ `aa4d47c`). Для перехода in_testing НЕ мешает;
   done-merge откажет по чистоте — автомат повторит после коммита автора (прецеденты
   v8/v9/dev_report v6). Чужую WIP не трогать; при проверке активности — mtime (v9:
   правки свежие = сессия автора жива).

## 2. №33 — подъём стенда (сценарий B: контейнеров и сети нет)

```
docker build -f ai-harness/Dockerfile.backend -t harness-ah293-backend:latest ai-harness
docker build -f ai-harness/Dockerfile.daemon  -t harness-ah293-daemon:latest  ai-harness   # ~13 мин каждый
bash .harness/plans/AH-293/qa/round3_setup.sh            # из корня worktree
node qa/port8000-forward.mjs &                           # :8000 → песок :24000
cd ai-harness/frontend && npm run build && USE_PREVIEW=1 npm run preview   # :4173
```

Ожидания по шагам:
- скрипт: postgres healthy (том pgdata) → backend healthz 200 → печатает состояние БД
  (projects=2) и pipeline-status; **WARN про пустой ключ = стоп** (ключ берётся из живого
  `.env`, фолбэк-путь round3_setup.sh:28);
- **признак авто-миграции**: в логе backend — строка апгрейда «0028 -> 0029» (пересборка
  из HEAD несёт 0029; Dockerfile.backend:33 применяет её на старте) — наблюдать, не чинить;
- оракул: `GET http://127.0.0.1:8000/api/v1/pipeline-status` (через форвардер) → **200,
  paused=false, daemonAlive=true, activeRuns=0** (базлайн снимать ПОСЛЕ первого тика
  демона песка ≤30 с);
- **422-контроль образа** (обязателен до №34): `curl -s -X POST -H 'Content-Type:
  application/json' -d 'broken' http://host.docker.internal:24000/api/v1/pipeline-pause`
  → **422 json_invalid** (напрямую :24000, НЕ через :8000). Ответ 404 = образ без
  pause-маршрутов → пересборка не удалась, стоп и разбор;
- preview-маршрут: `GET :4173/api/v1/pipeline-status` → 200 (preview → форвардер → песок).
- Созданное зарегистрировать `mcp__harness__resource_register`: stack `harness-ah293` +
  контейнеры postgres/backend/litellm/daemon + 2 образа (практика qa_report v7 №26).

## 3. №34–№37 — контрольный контур

| № | Пункт | Ожидаемый результат |
|---|---|---|
| 34 | Контрольный перепрогон `pipeline-button.spec.ts` на песке: `PLAYWRIGHT_BASE_URL=http://localhost:4173 USE_PREVIEW=1 npx playwright test pipeline-button.spec.ts` | **13 passed / 13**, включая оба диалоговых (спека «подтверждение называет N и M» и «снятие паузы предупреждает о паузах проектов»). Кнопка жива в оболочке с закоммиченным диалогом AH-301 |
| 35 | Стабильность моков: `--grep 'мок' --repeat-each=5` | **30 passed / 30** (6 мок-тестов ×5), 0 вхождений оракула флака `Expected "running", Received "paused"` |
| 36 | Смоук остальных 8 e2e-файлов на песке — классификация семьями, числа НЕ сверять дословно (дрейф U-aa7d9582) | Известные семьи v7: board-columns AC-T6-1 (UUID-порядок), full-sweep «08 Карточка» (callout.bad), column-dnd afterAll-флак (на повторе зелёный), story-dnd:23 fitBoardInView. **Ожидаемое изменение**: «14 Проекты: удаление» — диалог AH-301 закоммичен → симптом сменится (диалог перехватывает клик) или семья исчезнет; в обоих случаях сторона AH-301, НЕ регресс дельты AH-293 (носители AC diff-пусты к `47f36cc`). **Новая падающая семья с продуктовым ассертом в носителях AC = дефект поставки → находка QA** |
| 37 | Гейты и контроль мутаций: `npm test`, lint, build (ai-harness/frontend); GET pipeline-status песка после всех e2e; изоляция | vitest **177 passed / 22 файла** (= 166 базлайн v7 + 11 принесённых it AH-301; pipelineButton — прежние 27 it, projectDelete — 11 it); lint exit 0; build OK (известный чанк-warning); GET песка после e2e → **paused=false** (afterAll-restore спеки); живому стеку за весь прогон — только GET |

## 4. №38 — real-smoke живого стека и снос песка

1. До работ: `GET host.docker.internal:8000/api/v1/pipeline-status` → 200, `paused=false`
   (= пробе подготовки 14.12); :8088 → 200. **Только GET.** Базлайн сохранить в
   `qa/probes/round7_live_before.json` (практика round6_live_*).
2. После №33–№37: те же два GET → 200 и `paused=false` — живой стек не мутирован.
   `activeRuns` живого стека — любой (живой демон ведёт сторонние задачи): сверять
   200 и флаг паузы, не число прогонов. Сохранить `round7_live_after.json`.
3. Снос песка: preview и форвардер — процессы по PID; контейнеры `docker stop` + `docker rm`
   (практика qa_report v7). Сеть `harness-ah293_default` при отказе хука — оставить
   зарегистрированной (уборку сделает демон по реестру). **Тома `harness-ah293_*` руками
   НЕ удалять** — решение о томах не у QA; `sandbox.sh down` не использовать (`down -v`
   удалил бы тома с засеянной базой).

## 5. Дисциплина адресов (живой стек достижим — критично)

| Цель | Адрес из среды агента | Операции |
|---|---|---|
| Песок (API) | `127.0.0.1:8000` (форвардер) или `host.docker.internal:24000` | любые, включая мутации e2e и 422-контроль |
| Песок (postgres) | `127.0.0.1:24333` / `docker exec harness-ah293-postgres` | пробы/psql |
| **Живой стек** | **`host.docker.internal:8000` / `:8088`** | **только GET (№38)** |
| localhost:8000 в среде агента | форвардер песка | никогда не адресует живой стек |

## 6. Риски и оговорки

1. `ai-harness-*:latest` пересобраны чужой рукой 39–42 мин назад (вероятно, WIP
   loop_watchdog) — потому **пересборка из worktree**, не tag чужих образов (практика
   qa_report v7 №26.1; хук и так отклонял tag как разрушительную команду).
2. **Миграция 0029 на засеянной БД песка**: additive (таблица `task_stamp` + колонка
   `merge_pending_since`), применяется автоматически на старте backend; наблюдать строку
   апгрейда в логе. Отказ старта backend на 0029 = находка QA (пересборка несёт код,
   несовместимый с реальной БД).
3. **Новый барьер done-merge**: главный чекаут снова не чист (WIP loop_watchdog,
   правки свежие — сессия автора активна). На объём QA не влияет; автомат повторит
   слияние после коммита автора (прецеденты v8/v9; reports.py с «печатью» больше не
   сжигает попытку при отказе merge). Чужую WIP не трогать.
4. Редкий флак e2e-хуков beforeAll/afterAll (30 с, U-d17dd170): при таймауте хука
   повторить спеку один раз до вердикта.
5. preview до старта форвардера шумит `ECONNREFUSED :8000` — известное, перехватывается
   beforeAll/afterAll спеки.
6. Первый тик демона песка (≤30 с) может доиграть хвосты очереди — базлайн
   `activeRuns=0` снимать ПОСЛЕ тика.
7. node_modules главного чекаута протух относительно ветки (U-decf5072) — done-merge
   сборку не запускает, на этап не влияет.

## 7. Критерии вердикта

Успех: 13/13 (№34) + моки 30/30 (№35) + смоук без НОВЫХ падающих семей с продуктовыми
ассертами в носителях AC (№36) + гейты 177/22, lint, build и `paused=false` песка после
e2e (№37) + real-smoke без деградации живого стека (№38) = **VERIFIED → done**.
Падение №34–№36 с НОВЫМ симптомом в носителях AC (точный текст продуктового ассерта) =
дефект поставки: вписать текст в пункт и вернуть задачу «В работе» (практика qa_report v2).
