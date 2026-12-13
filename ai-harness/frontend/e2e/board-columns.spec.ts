// AH-192 (T6 истории AH-185): сквозной смоук доски ОДНОЙ цепочкой —
// фильтр колонок в «Правке доски» (T2/AH-188) → DnD заголовка (T3/AH-189) →
// сохранение (перезагрузка, порядок с сервера) → свёрнутая «Отменено»
// (T5/AH-191) → side-page → закрыть. Перезапусков контекста нет: одна
// страница проживает весь сценарий.
//
// Песочница (правило 10.11.2026, full-sweep.spec.ts:285): колонки только
// перетаскивать и ВОЗВРАЩАТЬ — beforeAll снимает слепок GET /alias-columns,
// afterAll PATCH-ом возвращает каждой колонке её position ПО id (не по
// индексу: на стенде дубль позиции 10 — «Завершено» и «Постановка задачи»)
// и сверяет итог со слепком. Своих колонок не создаём, чужие не удаляем.
//
// Оракулы — из API, не хардкод: /all-statuses (состав колонок типа,
// терминальность, canceled-колонка) и /alias-columns (позиции). Селекторы —
// по data-col/id, НЕ по тексту метки: на стенде дубль метки «Завершено»
// (см. риски плана AH-185 §7). Протокол мыши — из column-dnd.spec.ts:86-100
// (dnd-kit PointerSensor требует промежуточные pointermove ≥ 4px).
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { archiveProject, cancelTask, createSandboxProject, createTask, type Sandbox } from './sandbox'

const BASE = process.env.PLAYWRIGHT_BASE_URL ?? 'http://localhost:8088'

interface Col { id: string; label: string; color: string; position: number }
interface StatusMeta { key: string; label: string; terminal: boolean; aliasColumnId: string }
interface TypeStatuses { type: string; typeLabel: string; statuses: StatusMeta[] }
interface Card { code: string; statusKey: string }

// слепок исходного порядка — заполняется в beforeAll, используется в afterAll
let snapshot: Col[] = []
// колонки, сдвинутые ЭТИМ файлом (AH-304): параллельный column-dnd.spec двигает
// свой хвост доски — восстановление/проверка только СВОИХ сдвинутых колонок,
// иначе два файла PATCH-ами слепка конфликтуют друг с другом
let movedIds: string[] = []
// своя песочница с отменёнными задачами (шаг 5): свежий сид песка задач не
// создаёт — список отменённых обязан набираться своими карточками
let sandbox: Sandbox | undefined

async function aliasColumns(request: APIRequestContext): Promise<Col[]> {
  const res = await request.get(`${BASE}/api/v1/alias-columns`)
  expect(res.ok()).toBeTruthy()
  return (await res.json()) as Col[]
}

async function allStatuses(request: APIRequestContext): Promise<TypeStatuses[]> {
  const res = await request.get(`${BASE}/api/v1/all-statuses`)
  expect(res.ok()).toBeTruthy()
  return (await res.json()) as TypeStatuses[]
}

// колонки типа: уникальные aliasColumnId его статусов, терминальные тоже
// (в правке «Готово»/«Отменено» двигать можно — boardModel.columnsForEdit)
function typeColumns(statuses: TypeStatuses[], type: string): string[] {
  const t = statuses.find((x) => x.type === type)
  return [...new Set((t?.statuses ?? []).map((s) => s.aliasColumnId).filter(Boolean))]
}

// колонка canceled из реестра («тип → canceled → aliasColumnId»)
function canceledColumnId(statuses: TypeStatuses[]): string {
  for (const t of statuses) {
    const hit = t.statuses.find((s) => s.key === 'canceled' && s.aliasColumnId)
    if (hit) return hit.aliasColumnId
  }
  return ''
}

// отменённые в скоупе доски; эталон — серверный фильтр status=canceled.
// Если бэкенд стенда ещё не умеет параметр (T4/AH-190 в ревью), он молча
// вернёт смешанный список — тогда тот же ответ фильтруется на клиенте
// (та же фолбэк-детекция, что collapsed-canceled.spec.ts:48-55)
async function canceledCards(request: APIRequestContext): Promise<Card[]> {
  const res = await request.get(`${BASE}/api/v1/tasks?limit=200&status=canceled`)
  expect(res.ok()).toBeTruthy()
  const data = (await res.json()) as { items?: Card[] }
  const items = data.items ?? []
  return items.some((c) => c.statusKey !== 'canceled')
    ? items.filter((c) => c.statusKey === 'canceled')
    : items
}

// позиции конкретных колонок (id → position) — проекция ответа API
async function positionsOf(request: APIRequestContext, ids: string[]): Promise<Record<string, number>> {
  const cols = await aliasColumns(request)
  return Object.fromEntries(cols.filter((c) => ids.includes(c.id)).map((c) => [c.id, c.position]))
}

// порядок заголовков в правке по id колонок (data-col проставлен заголовкам;
// паттерн column-dnd.spec.ts:41-45)
async function headCols(page: Page): Promise<string[]> {
  return page.locator('.board-grid .col-head.edit').evaluateAll((els) =>
    els.map((el) => el.getAttribute('data-col') ?? ''),
  )
}

async function toggleEdit(page: Page): Promise<void> {
  await page.locator('.filters button', { hasText: '✎ Правка доски' }).click()
}

test.beforeAll(async ({ request }) => {
  snapshot = await aliasColumns(request)
  expect(snapshot.length).toBeGreaterThan(3)
  // своя отмена для шага 5 (AH-304): seed_dev задач не создаёт, отмена —
  // ребро pending→canceled (runner: human) с комментарием (ФТ-FNR15-07)
  sandbox = await createSandboxProject(request, 'песочница T6')
  const code = await createTask(request, sandbox.mnemonic, {
    type: 'common_task', title: 'E2E отмена T6 смоук', priority: 'low',
  })
  await cancelTask(request, code, 'данные для side-page отменённых (шаг 5 AC-T6-1)')
})

test.afterAll(async ({ request }) => {
  // вернуть исходные позиции СВОИХ сдвинутых колонок PATCH-ами по id и
  // сверить со слепком (AC-T6-4, в скоупе своих мутаций — AH-304)
  await archiveProject(request, sandbox)
  if (!movedIds.length) return
  const byId = new Map(snapshot.map((c) => [c.id, c]))
  for (const id of movedIds) {
    const c = byId.get(id)
    if (!c) continue
    // label обязателен в теле PATCH (схема AliasColumnIn: label: str, flow.py)
    const res = await request.patch(`${BASE}/api/v1/alias-columns/${id}`,
      { data: { label: c.label, position: c.position } })
    if (!res.ok()) throw new Error(`не вернуть позицию колонки ${c.label}: ${res.status()}`)
  }
  const restored = await positionsOf(request, movedIds)
  expect(restored, 'после прогона порядок своих колонок исходный (AC-T6-4)')
    .toEqual(Object.fromEntries(movedIds.map((id) => [id, byId.get(id)!.position])))
})

test('AC-T6-1: фильтр колонок в правке → DnD → сохранение (reload) → свёрнутая «Отменено» → side-page → закрыть', async ({ page, request }) => {
  test.setTimeout(90_000)
  const cols = await aliasColumns(request)
  const st = await allStatuses(request)
  const bugIds = typeColumns(st, 'bug')
  const canceledId = canceledColumnId(st)
  expect(canceledId, 'в реестре есть canceled, привязанный к колонке').not.toBe('')
  // исходный порядок баг-колонок — сортировка модели доски (position, label);
  // в наборе бага нет колонки с дублем позиции 10, но смоук опирается только
  // на относительный порядок своей семёрки
  const byId = new Map(cols.map((c) => [c.id, c]))
  const bugOrder = bugIds
    .map((id) => byId.get(id))
    .filter((c): c is Col => Boolean(c))
    .sort((a, b) => a.position - b.position || a.label.localeCompare(b.label, 'ru'))
    .map((c) => c.id)
  expect(bugOrder.length, 'у бага достаточно колонок для перестановки').toBeGreaterThanOrEqual(3)

  await page.goto(`${BASE}/#board`)
  await expect(page.locator('.board-grid .col-head').first()).toBeVisible()

  // --- 1. фильтр колонок в «Правке доски» (T2): только колонки бага ---
  const bugChip = page.locator('.filters .chip-f', { hasText: 'Баги' })
  await bugChip.click()
  await toggleEdit(page)
  await expect(page.locator('.col-head.edit')).toHaveCount(bugOrder.length)
  expect(await headCols(page), 'в правке колонки бага и только они, в порядке доски')
    .toEqual(bugOrder)

  // --- 2. DnD заголовка (T3): 1-ю колонку на место 3-ей ---
  const fromId = bugOrder[0]
  const toId = bugOrder[2]
  // сдвинутая тройка известна до drag-а (перестановка 1→3 двигает позиции 1..3):
  // послеALL вернёт только их — параллельный column-dnd двигает свой хвост
  movedIds = [fromId, bugOrder[1], toId]
  const from = page.locator(`.col-head.edit[data-col="${fromId}"]`)
  const to = page.locator(`.col-head.edit[data-col="${toId}"]`)
  // беречься за .colh-key (номер позиции): центр заголовка — input.colh-name,
  // интерактивные дети drag не начинают (stopPropagation, AH-189)
  const grab = from.locator('.colh-key')
  await from.scrollIntoViewIfNeeded()
  await to.scrollIntoViewIfNeeded()
  const sb = await grab.boundingBox()
  const tb = await to.boundingBox()
  await page.mouse.move(sb.x + sb.width / 2, sb.y + sb.height / 2)
  await page.mouse.down()
  await page.mouse.move(sb.x + sb.width / 2 + 10, sb.y + sb.height / 2, { steps: 3 })
  await page.mouse.move(tb.x + tb.width / 2, tb.y + tb.height / 2, { steps: 10 })
  await page.waitForTimeout(200)
  await page.mouse.up()
  // сервер: видимые баг-колонки перенумерованы 1..N в новом порядке
  const newOrder = [bugOrder[1], bugOrder[2], bugOrder[0], ...bugOrder.slice(3)]
  const expected = Object.fromEntries(newOrder.map((id, i) => [id, i + 1]))
  await expect.poll(async () => positionsOf(request, newOrder), { timeout: 8000 })
    .toEqual(expected)

  // --- 3. сохранение: перезагрузка — порядок с сервера (T3) ---
  await page.reload()
  await expect(page.locator('.board-grid .col-head').first()).toBeVisible()
  // boardEdit сбрасывается, фильтр типов живёт в localStorage: «Баги» мог
  // остаться активным — клик по активному чипу снял бы его
  if (await bugChip.getAttribute('aria-pressed') !== 'true') await bugChip.click()
  await toggleEdit(page)
  await expect(page.locator('.col-head.edit')).toHaveCount(bugOrder.length)
  expect(await headCols(page), 'после перезагрузки порядок — с сервера')
    .toEqual(newOrder)

  // --- 4. выход из правки → свёрнутая колонка «Отменено» (T5) ---
  await toggleEdit(page)
  await expect(page.locator('.col-head.edit')).toHaveCount(0)
  const collapsed = page.locator('.board-grid > .col-collapsed')
  await expect(collapsed).toBeVisible()
  await expect(collapsed).toHaveAttribute('data-col', canceledId)

  // --- 5. side-page «Отменённые задачи» со списком отменённых ---
  const canceledSet = new Set((await canceledCards(request)).map((c) => c.code))
  await collapsed.click()
  const drawer = page.locator('aside.drawer.show[aria-label="Отменённые задачи"]')
  await expect(drawer).toBeVisible()
  await expect(page.locator('.board-scroll')).toBeVisible() // доска не исчезла — drawer поверх
  const codes = await drawer.locator('[data-code]').evaluateAll(
    (els) => els.map((e) => e.getAttribute('data-code')),
  )
  expect(codes.length, 'в списке есть отменённые').toBeGreaterThan(0)
  for (const code of codes) {
    expect(canceledSet.has(code!), `в side-page только canceled, а ${code} — нет`).toBe(true)
  }

  // --- 6. закрытие по подложке — доска возвращается без перезагрузки ---
  // маркер пережил бы перезагрузку страницы
  await page.evaluate(() => { (window as unknown as { ah192?: number }).ah192 = 1 })
  await page.locator('.scrim.show').click({ position: { x: 8, y: 240 } })
  await expect(drawer).toHaveCount(0)
  await expect(collapsed).toBeVisible()
  expect(await page.evaluate(() => (window as unknown as { ah192?: number }).ah192)).toBe(1)
})
