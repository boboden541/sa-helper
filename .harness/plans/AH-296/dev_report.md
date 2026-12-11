# AH-296 — отчёт этапа «В работе» · Блок «Передача работы» в карточке

Дата: 2026-12-11 · Разработчик · Ветка `task/AH-296`, коммит `0a6922a`.
Базлайн: 116 тестов фронта зелёные (совпал с замером планировщика); lint и build чистые.

## Реализованные изменения

- **Новые файлы:**
  - `ai-harness/frontend/src/features/task-card/parts/HandoffBlock.tsx` — блок «Передача работы»;
  - `ai-harness/frontend/src/tests/handoff.test.tsx` — тесты AC-5.3.1.1…6 (5 тестов).
- **Изменённые файлы:**
  - `ai-harness/frontend/src/features/task-card/TaskView.tsx` — импорт + вызов `<HandoffBlock code={code} liveRun={liveRun} />` в `flow` после блоков отчётов (`qa_report`) и перед `CommentsBlock`; `TaskBody` общий для drawer и полной страницы — оба места покрываются одним вызовом;
  - `ai-harness/CHANGELOG.md` — раздел «Блок „Передача работы" в карточке задачи (11.12.2026)».
- **Эндпоинты / таблицы / схемы:** не добавлялись — блок читает готовый
  `GET /api/v1/tasks/{code}/artifacts/handoff` (AH-291); `stand.json` не трогался.
- **Клиент `client.ts`:** не менялся — `api.artifact(code, kind)` дженерик.

## Как выполнены AC

| AC | Реализация/проверка |
|---|---|
| AC-5.3.1.1 | Chrome по образцу ArtifactBlock (`.blk`/`.blk-h`, h3 «Передача работы», бейдж `v{последняя}` в `.progr`); версии — `<details className="tech">` с summary `Версия v{N} · {at.slice(0,16).replace('T',' ')}`; последней — атрибут `open`, прежние свёрнуты. Тест `two_versions_latest_open_previous_collapsed`. |
| AC-5.3.1.2 | `versions.length === 0` → компонент возвращает `null`. Тест `no_documents_no_block` (пусто и после ответа GET, не только до него). |
| AC-5.3.1.3 | Тело версии — `<pre>{bodyMd}</pre>` без обработки: пометка «Составлен демоном» приходит в тексте от демона (handoff.py:136) и видна литерально. Тест `daemon_header_shown_as_text` (проверяет литеральную markdown-разметку в `<pre>`). |
| AC-5.3.1.4 | Проп `liveRun` (тип `LiveRun` из common.tsx) — тот же сигнал, что у ChronicleBlock/TaskHead, своей SSE-подписки нет; `useRef` хранит предыдущее значение, переход «прогон был → прогона нет» → перечитывание версий. Суммарно: тик SSE 1.5 с (streams.py:95) + один GET ≤ 2 с. Тест `live_run_finish_triggers_reload` (второй вызов api.artifact + появление блока). |
| AC-5.3.1.5 | Тем же правилом пустоты: ручной перехват handoff не пишет (AH-288, POST handoff → 400) — версий нет, блока нет. Покрыт `no_documents_no_block` (комментарий в тесте). |
| AC-5.3.1.6 | НФТ: bodyMd 20000 знаков (лимит handoff.py:31, пометка обрезки в тексте) рендерится обычным `<pre>` целиком. Тест `max_length_20000_renders` (длина textContent ровно 20000). |

## Гейты

- `npm test` — 18 файлов, **121 passed** (116 базлайн + 5 новых); taskcard/collapse/questions/runlog не задеты.
- `npm run build` (tsc -b && vite build) — зелёный (предупреждение о размере чанка — прежнее).
- `npm run lint` — 0 ошибок, 0 предупреждений (новое предупреждение exhaustive-deps на live-эффекте устранено инлайн-вызовом api.artifact; базлайн был чистый).
- TDD: RED зафиксирован (import-ошибка несуществующего HandoffBlock), затем GREEN 5/5.

## Решения прогона

1. `open={i === versions.length - 1 || undefined}` — React-атрибут: `undefined` не рендерит атрибут, «свёрнутость» прежних версий не полагается на CSS.
2. Live-эффект: зависимости `[liveRun, code]`, вызов API инлайн — lint без предупреждений; запись предыдущего значения в `useRef` ДО сравнения (один проход эффекта).
3. Ключ версий — `v.version` (как в ArtifactBlock); перезапись/удаление версий СТ не предусматривает.
4. Блок в `flow` без условий по типу задачи — handoff артефакт прогона, а не этапа (решение досье §5.2).

## Не делалось (границы)

- Запись handoff (§4.3.3), вид в API (§4.5.3), handoff в контексте агента (§4.3.4) — готовые/чужие задачи, не тронуты.
- Бэкенд, демон, `stand.json` — без изменений.
