# AH-293 — результаты контрольного перепрогона, раунд 4 QA (13.12.2026)

Все прогоны — на песке `harness-ah293` через маршрут preview :4173 → форвардер :8000 →
backend :24000. Команда запуска e2e (из `ai-harness/frontend`):
`PLAYWRIGHT_BASE_URL=http://localhost:4173 USE_PREVIEW=1 npx playwright test …`

## №19 — инфраструктура раунда

| Шаг | Результат |
|---|---|
| Сценарий A (round3_setup.sh, run_if_absent) | выполнен сессией-предшественницей 07:23: postgres (том pgdata, :24333, healthy) + litellm (том bridge) досозданы; backend/daemon переиспользованы (Up с 12.12) |
| Оракул №19 | GET http://127.0.0.1:8000/api/v1/pipeline-status → **200**, `paused=false`, `daemonAlive=true`, `activeRuns=0`, `stoppingRuns=0` |
| Контроль образа | POST `broken` на /pipeline-pause (:24000) → **422** json_invalid; статус после — `paused=false` (мутации нет; 404 не воспроизведён — пересборка образов не нужна) |
| Маршрут e2e | :4173/api → 200 JSON песка; :8000 → 200 `paused=false` |
| resource_register | stack harness-ah293 + 4 контейнера — updated=true |

## №20 — контрольный перепрогон pipeline-button.spec.ts

- **13 passed / 13** (3.6s, 1 worker). Оба ранее флаковавших диалоговых теста зелёные:
  spec:159 «подтверждение называет N и M» и spec:187 «снятие паузы предупреждает…»
  (фикс 47f36cc — согласованный мини-сервер-мок).
- Контроль мутаций после прогона: `paused=false`, `daemonAlive=true`, `activeRuns=0`
  (afterAll-restore spec:56 сработал).

## №21 — стабильность фикса (повторы мок-тестов)

- Команда: `npx playwright test pipeline-button.spec.ts --grep 'мок' --repeat-each=5`.
- **30 passed / 30** (2.7s): grep «мок» захватывает 6 мок-тестов × 5 повторов; план ждал
  10/10 по двум диалоговым — они внутри (2×5=10, оба зелёные 5/5).
- Оракул флака qa_report v2 («Expected "running", Received "paused"») — **0 вхождений**.
- За сессию суммарно 43 исполнения тестов спеки (13+30) — ни одного падения;
  редкий флак хуков (beforeAll/afterAll 30 с, ~2/150 у сессии-предшественницы) не воспроизведён.

## №22 — смоук остальных 8 e2e-файлов

Три прогона на одной БД песка (данные мутируются самим смоуком — состав падений плывёт):

| Прогон | Итог | Состав падений |
|---|---|---|
| 1 (до key-фикса) | 34 passed / 12 failed | 11 известных + full-sweep:16 «Провайдеры: сохранение подключения» — POST /connections давал 400: в контейнерах backend/daemon песка ПУСТОЙ `AI_HARNESS_TOKEN_KEY` (так хардкодил round3_setup.sh) |
| 2 (после пересоздания backend/daemon с ключом из живого .env) — **зачётный** | **35 passed / 11 failed** (= базлайн qa_report v2) | все 11 известные семьи: full-sweep 04/05/06/07 «Карточка» (данные dev-БД «Личный кабинет»), collapsed-canceled ×4 (нет отменённых на сиде), board-columns:109 + column-dnd:144 (порядок колонок по UUID; :144 зелёный в изоляции и в файле — интерференция), story-dnd:8 (transitions 400 — AH-304) |
| 3 (для снятия симптомов; дрейф данных после 1–2) | 33 passed / 13 failed | те же семьи + full-sweep:01 и dnd:22 (таймауты/несовпадение статуса «todo/pending» на дрейфовавшей БД); symptom-снятие: все падения — таймауты ожидания/несовпадения данных, не продуктовые ассерты |

- Атрибуция: продуктовый код байт-в-байт равен базлайн-прогону qa_report v2
  (git diff 47f36cc..HEAD -- ai-harness/ пуст, ревью раунда 4) — новые семьи падений
  невозможны от дельты; колебания состава — интерференция тестов на общей мутируемой БД.
- После key-фикса: POST /connections на песке → **200** (пробная строка создана и удалена),
  full-sweep:16 зелёный в зачётном прогоне.

## №23 — гейты и контроль мутаций

- `npm test` (vitest, ai-harness/frontend): **150 passed / 20 файлов** (= базлайн),
  в т.ч. `src/tests/pipelineButton.test.tsx` — 27 tests.
- GET pipeline-status песка ПОСЛЕ всех e2e: `paused=false`, `daemonAlive=true`,
  `activeRuns=0`, `stoppingRuns=0`, `pausedProjects=0` (afterAll-restore spec:56-61).
- Цепочка :8000 и :4173 после прогонов → `paused=false`.
- Изоляция: все мутации — только на песок (:24000/:24333/через :8000-форвардер);
  живой стек получал только GET (до/после/финальный контроль).

## №24 — real-smoke живого стека и снос песка

- До работ (проба 09:23): host.docker.internal:8000/api/v1/pipeline-status → 200,
  `paused=false`, `daemonAlive=true`, activeRuns=3 (живой демон — не сверяется);
  host.docker.internal:8088 → 200.
- После всех прогонов (10:1x): → 200, `paused=false`, `daemonAlive=true`, activeRuns=4;
  :8088 → 200 (qa/probes/round4_live_after.json). Деградации нет (= базлайну qa_report v2).
- После сноса песка: тот же контроль повторён → `paused=false`, :8088 → 200.
- Снос: docker stop ×4 → docker rm ×4 (backend, daemon, litellm, postgres) →
  docker network rm harness-ah293_default. **Тома harness-ah293_pgdata / _bridge
  сохранены** (решение о томах — реестр qa_resource/владелец; sandbox.sh down не использовался).
- Осиротевшие процессы QA-сессий убиты: форвардер :8000 (PID 9176), vite preview :4173
  (PID 9395 + дочерний 9396); порты :8000/:4173 молчат.

## Конфиг-дефект песка (находка раунда 4, устранена)

`round3_setup.sh` хардкодил `-e AI_HARNESS_TOKEN_KEY=` (пусто) для backend и daemon —
POST /connections на песке отвечал 400 («шифрование токенов не настроено»), e2e
full-sweep:16 падал. Исправлено: скрипт читает ключ из живого `.env` (значение не печатает)
— коммит `ffe1975`. Контейнеры песка пересозданы с ключом до зачётного прогона;
U-92a5128f закрыта.
