// AH-191 (T5 истории AH-185): свёрнутая колонка «Отменено» + side-page
// со списком отменённых. Сценарии только читают доску и API (мутаций нет):
// фильтры типов, «Правка доски» (включил/выключил), открытие/закрытие drawer.
// Ожидаемые числа берутся из того же запроса, что и источник колонки:
// GET /api/v1/tasks?…&status=canceled (AC-T5-2). Пока T4 не слита, бэкенд
// параметр молча игнорирует — тогда эталон фильтруется из того же ответа
// на клиенте; после слияния оба пути дают одно и то же число (на стенде
// ≤ 200). Стенд общий и живой (параллельные прогоны других задач мутатируют
// данные и рестартуют бэкенд), поэтому проверки счётчика сверяются с
// ПОВТОРНЫМ чтением API (expect.poll), а не с зафиксированным числом.
//
// AC-T5-7 (пустое состояние) — СВОЙ пустой проект, созданный в beforeAll
// (AH-304): сканирование живой БД «неархивный проект без отменённых» гонко
// с параллельными файлами и на свежем сиде песка может не найти кандидата.

import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { archiveProject, cancelTask, createSandboxProject, createTask, deleteProject, type Sandbox } from './sandbox'

const BASE = process.env.PLAYWRIGHT_BASE_URL ?? 'http://localhost:8088'

interface Card { code: string; statusKey: string }

async function apiJson(request: APIRequestContext, path: string): Promise<Record<string, unknown>> {
  const res = await request.get(BASE + path)
  expect(res.ok()).toBeTruthy()
  return (await res.json()) as Record<string, unknown>
}

// id колонки canceled из реестра статусов («тип → canceled → aliasColumnId»)
async function canceledColumnId(request: APIRequestContext): Promise<string> {
  const types = (await apiJson(request, '/api/v1/all-statuses')) as unknown as {
    type: string
    statuses: { key: string; aliasColumnId: string }[]
  }[]
  for (const t of types) {
    const hit = t.statuses.find((s) => s.key === 'canceled' && s.aliasColumnId)
    if (hit) return hit.aliasColumnId
  }
  return ''
}

// отменённые в скоупе доски; эталон — серверный фильтр status=canceled
// (AC-T5-2: «total из GET /api/v1/tasks?…&status=canceled»). Без project —
// скоуп «все проекты», как у доски на старте. Если бэкенд параметр ещё не
// умеет (T4/AH-190 не слита), он молча вернёт смешанный список — тогда тот же
// ответ фильтруется на клиенте (та же фолбэк-детекция, что canceledOnly в
// приложении); после слияния T4 ответ приходит уже отфильтрованным. Запрос
// один в обоих случаях.
async function canceledCards(request: APIRequestContext, project?: string): Promise<Card[]> {
  const path = `/api/v1/tasks?limit=200&status=canceled${project ? `&project=${project}` : ''}`
  const data = await apiJson(request, path)
  const items = (data.items ?? []) as Card[]
  return items.some((c) => c.statusKey !== 'canceled')
    ? items.filter((c) => c.statusKey === 'canceled')
    : items
}

function plural(n: number): string {
  const mod10 = n % 10
  const mod100 = n % 100
  if (mod10 === 1 && mod100 !== 11) return 'задача'
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return 'задачи'
  return 'задач'
}

const collapsed = (page: Page) => page.locator('.board-grid > .col-collapsed')
const canceledDrawer = (page: Page) =>
  page.locator('aside.drawer.show[aria-label="Отменённые задачи"]')

// свои песочницы (AH-304): свежий сид песка задач не создаёт — счётчик
// «Отменено» на доске обязан набираться СВОИМИ отменёнными задачами, а пустое
// состояние T5-7 — СВОИМ проектом без задач
let sandbox: Sandbox
let empty: Sandbox

test.beforeAll(async ({ request }) => {
  sandbox = await createSandboxProject(request, 'песочница T5')
  // три отменённых разных типов: счётчик колонки не зависит от фильтра типов,
  // набор покрывает «Задачи»/«Баги»/«QA» — как на живом стенде
  for (const [type, title] of [
    ['common_task', 'E2E отмена T5 задача'],
    ['bug', 'E2E отмена T5 баг'],
    ['qa_task', 'E2E отмена T5 квест'],
  ] as const) {
    const code = await createTask(request, sandbox.mnemonic, { type, title, priority: 'low' })
    await cancelTask(request, code, 'данные для свёрнутой колонки «Отменено»')
  }
  empty = await createSandboxProject(request, 'песочница T5 пустой проект')
})

test.afterAll(async ({ request }) => {
  // уборка (AH-304): пустой проект — насовсем (DELETE проходит только без
  // задач), с данными — в архив (проект с задачами удалить нельзя)
  await deleteProject(request, empty)
  await archiveProject(request, sandbox)
})

// На общем стенде бэкенд могут рестартовать параллельные прогоны: если реестр
// /all-statuses не догрузился в окно рестарта, колонка не рисуется до
// перезагрузки страницы — один раз перезагружаем и ждём дальше
async function ensureCollapsed(page: Page): Promise<void> {
  await page.waitForSelector('.board-grid .col-head', { timeout: 15000 })
  try {
    await collapsed(page).waitFor({ state: 'visible', timeout: 8000 })
  } catch {
    await page.reload()
    await collapsed(page).waitFor({ state: 'visible', timeout: 20000 })
  }
}

test.beforeEach(async ({ page }) => {
  await page.goto('/#board')
  await ensureCollapsed(page)
})

test('AC-T5-1: при любом фильтре типов последний заголовок строки — .col-collapsed «Отменено» с data-col из реестра', async ({ page, request }) => {
  const expectedCol = await canceledColumnId(request)
  expect(expectedCol, 'в реестре есть canceled, привязанный к колонке').not.toBe('')
  for (const filter of ['Все', 'Анализ', 'Баги']) {
    if (filter !== 'Все') await page.getByRole('button', { name: filter, exact: true }).click()
    await expect(collapsed(page)).toBeVisible()
    await expect(collapsed(page)).toContainText('Отменено')
    await expect(collapsed(page)).toHaveAttribute('data-col', expectedCol)
    // последний в строке заголовков: перед ним .col-head, после — заголовков нет
    const prev = await collapsed(page).evaluate((el) => el.previousElementSibling?.className ?? '')
    expect(prev).toContain('col-head')
    await expect(page.locator('.board-grid > .col-collapsed + .col-head')).toHaveCount(0)
    if (filter !== 'Все') await page.getByRole('button', { name: 'Все', exact: true }).click()
    await expect(collapsed(page)).toBeVisible()
  }
})

test('AC-T5-2: счётчик = числу отменённых в скоупе доски и не зависит от выбранного типа', async ({ page, request }) => {
  const counter = collapsed(page).locator('.n')
  // сверка с живым API: peers мутатируют данные, поэтому число перечитываем
  await expect.poll(async () => {
    const fresh = (await canceledCards(request)).length
    const shown = Number(await counter.innerText())
    return shown === fresh
  }, { timeout: 15000 }).toBe(true)
  expect(Number(await counter.innerText())).toBeGreaterThan(0)
  // смена фильтра типов счётчик не двигает (источник canceled не зависит от фильтра)
  const before = await counter.innerText()
  await page.getByRole('button', { name: 'Анализ', exact: true }).click()
  await expect(collapsed(page)).toBeVisible()
  await expect(counter).toHaveText(before)
  await page.getByRole('button', { name: 'Баги', exact: true }).click()
  await expect(collapsed(page)).toBeVisible()
  await expect(counter).toHaveText(before)
})

test('AC-T5-3: клик — side-page «Отменённые задачи» поверх доски, в списке только canceled', async ({ page, request }) => {
  const canceledSet = new Set((await canceledCards(request)).map((c) => c.code))
  await collapsed(page).click()
  const drawer = canceledDrawer(page)
  await expect(drawer).toBeVisible()
  // доска не исчезает — drawer поверх (образец scenarios.spec.ts:27-34)
  await expect(page.locator('.board-scroll')).toBeVisible()
  await expect(page.locator('.col-head').first()).toBeVisible()
  const codes = await drawer.locator('[data-code]').evaluateAll(
    (els) => els.map((e) => e.getAttribute('data-code')),
  )
  expect(codes.length, 'в списке есть отменённые').toBeGreaterThan(0)
  for (const code of codes) expect(canceledSet.has(code!), `только canceled, а ${code} — нет`).toBe(true)
  // crumb «Проект · Отменено · N задач» и согласованность счётчика колонки
  const n = codes.length
  await expect(drawer.locator('.crumb')).toContainText(`Отменено · ${n} ${plural(n)}`)
  await expect(collapsed(page).locator('.n')).toHaveText(String(n))
})

test('AC-T5-4: закрытие по scrim и по кнопке возвращает доску без перезагрузки', async ({ page }) => {
  // маркер переживёт закрытие, если страница не перезагружалась
  await page.evaluate(() => { (window as unknown as { ah191?: number }).ah191 = 1 })
  await collapsed(page).click()
  const drawer = canceledDrawer(page)
  await expect(drawer).toBeVisible()
  // scrim виден слева от drawer (drawer занимает правую часть экрана и сам
  // перехватывает клик в центре) — кликаем в левую часть подложки
  await page.locator('.scrim.show').click({ position: { x: 8, y: 240 } })
  await expect(drawer).toHaveCount(0)
  await expect(collapsed(page)).toBeVisible()
  expect(await page.evaluate(() => (window as unknown as { ah191?: number }).ah191)).toBe(1)
  // повторное открытие и закрытие по кнопке
  await collapsed(page).click()
  await expect(drawer).toBeVisible()
  await drawer.getByRole('button', { name: 'Закрыть' }).click()
  await expect(drawer).toHaveCount(0)
  await expect(collapsed(page)).toBeVisible()
})

test('AC-T5-5: клик по коду в side-page — hash #<code>, side-page закрыт до открытия карточки', async ({ page }) => {
  await collapsed(page).click()
  const drawer = canceledDrawer(page)
  await expect(drawer).toBeVisible()
  const firstCard = drawer.locator('[data-code]').first()
  const code = await firstCard.getAttribute('data-code')
  expect(code).toBeTruthy()
  await firstCard.locator('.code').click()
  expect(new URL(page.url()).hash).toBe(`#${code}`)
  // двух drawer.show не бывает: side-page убран, открыт TaskDrawer задачи
  await expect(canceledDrawer(page)).toHaveCount(0)
  await expect(page.locator('aside.drawer.show')).toBeVisible()
})

test('AC-T5-6: в «Правке доски» .col-collapsed нет, «Отменено» — обычная колонка', async ({ page }) => {
  await expect(collapsed(page)).toBeVisible()
  await page.getByRole('button', { name: '✎ Правка доски' }).click()
  await expect(page.locator('.col-collapsed')).toHaveCount(0)
  const names = await page.locator('.col-head.edit input.colh-name').evaluateAll(
    (els) => els.map((e) => (e as HTMLInputElement).value),
  )
  expect(names, '«Отменено» в правке — обычная колонка').toContain('Отменено')
  // сетка без хвостового трека 44px (последний трек — обычные 276px)
  const lastTrack = await page.locator('.board-grid').evaluate(
    (el) => getComputedStyle(el).gridTemplateColumns.split(' ').pop(),
  )
  expect(lastTrack).not.toBe('44px')
})

test('AC-T5-7: проект без отменённых — счётчик «0» и пустое состояние side-page', async ({ page }) => {
  // свой пустой проект (AH-304): раньше «проект без отменённых» искался
  // сканированием живого API — на свежем сиде кандидата нет, а на общем стенде
  // поиск гонок с параллельными файлами (пиры создают canceled в любой момент)
  await page.locator('.side .proj', { hasText: empty.mnemonic }).click()
  await expect(collapsed(page)).toBeVisible()
  await expect.poll(async () => Number(await collapsed(page).locator('.n').innerText()),
    { timeout: 15000 }).toBe(0)
  await collapsed(page).click()
  const drawer = canceledDrawer(page)
  await expect(drawer).toBeVisible()
  await expect(drawer).toContainText('Нет отменённых задач')
  await expect(drawer.locator('[data-code]')).toHaveCount(0)
})
