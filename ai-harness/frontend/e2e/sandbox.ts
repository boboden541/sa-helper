// Песочница e2e (AH-304): спеки создают СВОИ проект/задачи через API и не
// зависят от данных dev-БД — свежий сид песка (seed_dev) задач не создаёт,
// а демо-набор seed_demo на песок не попадает (находка QA AH-293). Правило
// песочницы прежнее (full-sweep.spec.ts:285, инцидент 10.11.2026): мутации
// только в СВОИХ сущностях, чужие не трогаем.
//
// Уборка (п.7 чеклиста AH-304): DELETE /projects/{id} отказывает проекту с
// задачами («используйте архивирование», usecase/settings/projects.py:234),
// а GET /tasks не фильтрует задачи архивных проектов — поэтому пустой
// песочный проект удаляем насовсем, проект с данными уводим в архив
// (минимум: он исчезает из панели проектов и из обзора демона).
import { expect, type APIRequestContext, type Page } from '@playwright/test'

const BASE = process.env.PLAYWRIGHT_BASE_URL ?? 'http://localhost:8088'

// POST-тела обязаны идти с Content-Type: application/json — fetch строку
// без него отдаёт как text/plain и FastAPI отвечает 422 (дефект теста 06
// full-sweep, найден репро AH-304)
const JSON_HEADERS = { 'Content-Type': 'application/json' }

export interface Sandbox {
  id: string
  mnemonic: string
}

// суффикс песочницы: уникальный на прогон — файлы e2e гоняются параллельно
// и создают песочницы одновременно; мнемоника 2–10 ЗАГЛАВНЫХ латиница/цифры
// (usecase/settings/projects.py:97), повторное занятие мнемоники невозможно
// (архивные проекты остаются в БД).
// ТОЛЬКО БУКВЫ (AH-304, фикс-прогон 1): hash-маршрутизатор фронтенда
// распознаёт код задачи regex [A-Za-z]{2,10}-\d+ (app/store.ts:35,
// task-card/TaskView.tsx:20) — мнемоника с цифрами («E2…» + Date.now) даёт
// «код» #E222353091-1, который маршрутизатор кодом задачи не считает: клик по
// карточке и прямой hash-переход молча не открывают drawer (прогон упал
// «drawer.show не появился» в 6 тестах). Уникальность — 8 случайных букв
// (26^8 ≈ 2·10^11) + Date.now в имени проекта.
function suffix(): string {
  const abc = 'ABCDEFGHJKLMNPQRSTUVWXYZ'
  let s = ''
  for (let i = 0; i < 8; i++) s += abc[Math.floor(Math.random() * abc.length)]
  return s
}

export async function createSandboxProject(request: APIRequestContext, tag: string): Promise<Sandbox> {
  const sfx = suffix()
  // префикс тоже без цифр: мнемоника целиком попадает в код задачи (#<MNEMONIC>-N)
  const mnemonic = ('EE' + sfx).slice(0, 10)
  const res = await request.post(`${BASE}/api/v1/projects`, {
    headers: JSON_HEADERS,
    data: {
      name: `E2E ${tag} ${sfx}`,
      mnemonic,
      // свежий подпуть создаёт приложение (prepare_path, как в тесте 14
      // full-sweep: «свежий подпуть создаёт приложение»)
      path: `/tmp/e2e-${mnemonic.toLowerCase()}`,
      baseBranch: 'main',
    },
  })
  expect(res.ok(), `создать свою песочницу (${tag})`).toBeTruthy()
  const created = (await res.json()) as { id: string; mnemonic: string }
  return { id: created.id, mnemonic: created.mnemonic }
}

export async function createTask(
  request: APIRequestContext,
  projectMnemonic: string,
  payload: { type: string; title: string; priority?: string; tags?: string[]; descriptionMd?: string },
): Promise<string> {
  const res = await request.post(`${BASE}/api/v1/tasks`, {
    headers: JSON_HEADERS,
    data: {
      projectId: projectMnemonic,
      priority: 'low',
      ...payload,
      authorTag: 'by_human',
    },
  })
  expect(res.ok(), `создать свою задачу «${payload.title}»`).toBeTruthy()
  const created = (await res.json()) as { code: string }
  return created.code
}

// ФТ-FNR15-07: переход без комментария → 400 «Укажите комментарий…»
// (api/controllers/transitions.py:61) — это и сломало story-dnd на AH-293
export async function transitionTo(request: APIRequestContext, code: string, to: string, comment: string): Promise<void> {
  const res = await request.post(`${BASE}/api/v1/tasks/${code}/transitions`, {
    headers: JSON_HEADERS,
    data: { to, comment: `e2e: ${comment}` },
  })
  expect(res.ok(), `переход ${code} → ${to}: HTTP ${res.status()}`).toBeTruthy()
  const result = (await res.json()) as { applied: boolean; reason?: string }
  expect(result.applied, `переход ${code} → ${to} применён (${result.reason ?? ''})`).toBeTruthy()
}

// отмена своей задачи: ребро X→canceled во всех типах — runner: human
// (flow_presets/*.yaml), человек вправе проводить любые валидные рёбра
// (domain/transition/engine.py)
export async function cancelTask(request: APIRequestContext, code: string, why: string): Promise<void> {
  await transitionTo(request, code, 'canceled', why)
}

export interface BoardRect { x: number; y: number; width: number; height: number }

export interface BoardGeo {
  source: BoardRect
  target: BoardRect
  // выставленный scrollLeft — спек может вернуть доску на него после
  // экскурсий указателя к краям окна (см. applyBoardScrollLeft)
  scrollLeft: number
}

// Разместить доску под drag-жест мыши. Два «грабля» AH-304 (probe5-7):
// 1) источник должен быть доступен указателю: после scrollIntoViewIfNeeded()
//    дальней цели доска прокручивается влево и источник уходит ПОД сайдбар
//    проектов — pointerdown уходит в панель, drag не стартует вовсе;
// 2) цель НЕ должна стоять у правого края окна: dnd-kit включает auto-scroll
//    контейнера, когда прямоугольник перетаскиваемого близок к краю, — доска
//    уезжает из-под неподвижного указателя во время жеста и drop падает в
//    соседнюю ячейку/колонку (probe7: scrollLeft 116→296 за время жеста,
//    под указателем оказалась «В работе» вместо «На тестировании»).
// Поэтому: центр источника — в безопасной зоне по вертикали (не под липким
// топбаром), центр цели — в «комфортной» зоне ~60% ширины окна, источник —
// правее сайдбара. Возвращает свежие bbox обеих точек и scrollLeft.
//
// Третья «грабля» (фикс-прогон 2 AH-304, грязный прогон 45/1): доска ЖИВАЯ —
// параллельные файлы e2e дергают refetch, React пересоздаёт узлы и двигает
// раскладку прямо между нашей подгонкой и замером, и разовый замер ловил
// момент перерисовки. Поэтому подгонка делается ДО 3 ПОПЫТОК: каждая заново
// читает DOM (querySelector — пересозданный узел источника находится), между
// попытками пауза 300 мс на завершение перерисовки; финальная проверка —
// на координатах БУДУЩЕГО жеста (центр прочитанного bbox), а не на геометрии
// момента подгонки.
const FIT_ATTEMPTS = 3
const RETRY_PAUSE_MS = 300

// Одна попытка подгонки: применяется к свежему DOM, результат — не падение,
// а сигнал «повторить с новой геометрией» (см. fitBoardInView).
function fitBoardGeo([srcSel, dstSel]: [string, string]): { scrollLeft: number; hittable: boolean } | null {
  const sc = document.querySelector('.board-scroll')
  const src = srcSel ? document.querySelector(srcSel) : null
  const dst = dstSel ? document.querySelector(dstSel) : null
  if (!sc || !(sc instanceof HTMLElement) || !src || !dst) return null
  const side = document.querySelector('aside.side')
  const sidebarR = side ? side.getBoundingClientRect().right : 0
  const vp = window.innerWidth
  const vh = window.innerHeight
  const sb = src.getBoundingClientRect()
  const tb = dst.getBoundingClientRect()
  // вертикаль: центр источника в безопасной зоне (топбар ~64px липкий).
  // Цели в спеках AH-304 на одной высоте с источником (ячейка лейна,
  // строка шапки колонок) — вертикали цели достаточно
  const TOP_SAFE = 80
  const srcCY = sb.top + sb.height / 2
  if (srcCY < TOP_SAFE || srcCY > vh - 24) {
    const absCY = srcCY + sc.scrollTop
    sc.scrollTop = Math.max(0, absCY - (TOP_SAFE + vh - 24) / 2)
  }
  // горизонталь: хотим центр цели на 60% ширины окна; доска не может
  // уйти дальше maxScroll; источник обязан остаться правее сайдбара (+16px)
  const srcAbs = sb.left + sc.scrollLeft
  const dstAbs = tb.left + sc.scrollLeft
  const COMFORT = Math.round(vp * 0.6)
  const want = dstAbs + tb.width / 2 - COMFORT
  const maxScroll = sc.scrollWidth - sc.clientWidth
  const srcMin = srcAbs - sidebarR - 16
  const fit = Math.max(0, Math.min(want, maxScroll, Math.max(srcMin, 0)))
  sc.scrollLeft = fit
  // страховка в браузере: центр источника доступен указателю
  const r = src.getBoundingClientRect()
  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)
  return { scrollLeft: sc.scrollLeft, hittable: !!hit && (src === hit || src.contains(hit) || hit.contains(src)) }
}

// Доступна ли точка (x, y) жеста указателю: elementFromPoint должен отдать
// сам источник или его DOM-окружение (текстовые узлы внутри карточки/заголовка)
function hitAtPoint([sel, x, y]: [string, number, number]): boolean {
  const src = document.querySelector(sel)
  const hit = src ? document.elementFromPoint(x, y) : null
  return !!src && !!hit && (src === hit || src.contains(hit) || hit.contains(src))
}

export async function fitBoardInView(
  page: Page,
  sourceSel: string,
  targetSel: string,
): Promise<BoardGeo> {
  let lastFail = 'подгонка не выполнена'
  for (let attempt = 1; attempt <= FIT_ATTEMPTS; attempt++) {
    const geo = await page.evaluate(fitBoardGeo, [sourceSel, targetSel])
    // нет board-scroll/источника/цели — это не гонка перерисовки, а дефект
    // селекторов или данных: повтор не поможет, падаем сразу
    expect(geo, `доска и точки жеста найдены в DOM (board-scroll, «${sourceSel}», «${targetSel}»)`)
      .not.toBeNull()
    if (!geo!.hittable) {
      lastFail = 'после подгонки скролла центр источника не доступен указателю '
        + '(под сайдбаром aside.side или под липким топбаром — pointerdown уйдёт мимо draggable)'
    } else {
      await page.waitForTimeout(150)
      const sb = await page.locator(sourceSel).first().boundingBox()
      const tb = await page.locator(targetSel).first().boundingBox()
      if (!sb || !tb) {
        // узел пересоздан перерисовкой между подгонкой и чтением bbox — повтор
        lastFail = 'bbox источника/цели не прочитан после подгонки (узел пересоздан перерисовкой)'
      } else {
        // финальный гвард — на координатах БУДУЩЕГО жеста
        const hit = await page.evaluate(hitAtPoint, [sourceSel, sb.x + sb.width / 2, sb.y + sb.height / 2])
        if (hit) return { source: sb, target: tb, scrollLeft: geo!.scrollLeft }
        lastFail = 'центр источника не доступен указателю на координатах жеста '
          + '(доска перерисовалась после подгонки или точка перекрыта)'
      }
    }
    if (attempt < FIT_ATTEMPTS) await page.waitForTimeout(RETRY_PAUSE_MS)
  }
  throw new Error(`подгонка доски под жест не удалась за ${FIT_ATTEMPTS} попытки: ${lastFail} `
    + `— «${sourceSel}» → «${targetSel}»`)
}

// Вернуть доску на сохранённый scrollLeft ПОСЛЕ ухода указателя из краевой
// зоны. Во время drag-жеста dnd-kit продолжает крутить auto-scroll, пока
// перетаскиваемое близко к краю контейнера (экскурсия к левому полю в
// AC-4/5 column-dnd успевает промотать доску влево) — перед чтением координат
// следующей цели доску надо вернуть на место детерминированно.
export async function applyBoardScrollLeft(page: Page, scrollLeft: number): Promise<void> {
  await page.evaluate((x) => {
    const sc = document.querySelector('.board-scroll')
    if (sc instanceof HTMLElement) sc.scrollLeft = x
  }, scrollLeft)
  await page.waitForTimeout(150)
}

// уборка: пустой проект — насовсем (жёсткое удаление проходит только без задач)
export async function deleteProject(request: APIRequestContext, sandbox: Sandbox | undefined): Promise<void> {
  if (!sandbox) return
  // AH-300 (СТ FNR_17 §4.7.3.4): удаление требует подтверждения мнемоникой
  // (регистр не учитывается); Content-Type обязателен — иначе 422 (см. выше)
  const res = await request.delete(`${BASE}/api/v1/projects/${sandbox.id}`, {
    headers: JSON_HEADERS,
    data: { confirm: sandbox.mnemonic },
  })
  // 200 — удалён; 400 «Проект не найден» — уже убран предыдущим прогоном
  expect([200, 400], `убрать пустую песочницу ${sandbox.mnemonic}: HTTP ${res.status()}`).toContain(res.status())
}

// уборка: проект с данными — в архив (DELETE отказывает проекту с задачами)
export async function archiveProject(request: APIRequestContext, sandbox: Sandbox | undefined): Promise<void> {
  if (!sandbox) return
  const res = await request.post(`${BASE}/api/v1/projects/${sandbox.id}/archive?archived=true`)
  expect(res.ok(), `в архив свою песочницу ${sandbox.mnemonic}: HTTP ${res.status()}`).toBeTruthy()
}
