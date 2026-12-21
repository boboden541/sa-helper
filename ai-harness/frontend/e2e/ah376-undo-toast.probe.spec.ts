// ВРЕМЕННАЯ E2E-проба QA AH-376 (не коммитится, удаляется после прогона).
// Тост «Вернуть» после DnD на живом фронтенде ветки task/AH-376
// (dev-сервер :5199 против бэкенда стенда :8000). Паттерн — e2e/dnd.spec.ts
// + e2e/sandbox.ts: мутации только в СВОИХ сущностях, afterEach гасит
// свои карточки, afterAll архивирует песочницу.
//
// Известное ограничение стенда: POST /tasks/{code}/revert-transition — T1
// (AH-374), в этой ветке его нет; клик «Вернуть» на живом бэкенде даёт
// HTTP 404 → проверяется ветка отказа (bad-тост «Откат не применён»).
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

import { archiveProject, cancelTask, createSandboxProject, createTask } from './sandbox'

const BASE = process.env.PLAYWRIGHT_BASE_URL ?? 'http://localhost:8088'

// колонка статуса todo по оракулу API (dnd.spec.ts:24): хардкод «Декомпозиция»
// протухает при переименовании колонки
async function labelOfTodoColumn(request: APIRequestContext): Promise<string> {
  const statuses = await (await request.get(`${BASE}/api/v1/all-statuses`)).json() as
    { type: string; statuses: { key: string; aliasColumnId: string }[] }[]
  const colId = statuses
    .find((t) => t.type === 'common_task')?.statuses.find((s) => s.key === 'todo')?.aliasColumnId
  const columns = await (await request.get(`${BASE}/api/v1/alias-columns`)).json() as
    { id: string; label: string }[]
  const label = columns.find((c) => c.id === colId)?.label
  if (!label) throw new Error('в реестре нет статуса todo, привязанного к колонке')
  return label
}

let sandbox: Awaited<ReturnType<typeof createSandboxProject>> | undefined
const myCards: string[] = []

test.beforeAll(async ({ request }) => {
  sandbox = await createSandboxProject(request, 'QA AH-376 undo-toast')
})

test.afterEach(async ({ request }) => {
  // гигиена AH-328/337: карточку гасим сразу после теста — до этого она
  // мигнула в «Декомпозиции», демон по песочным задачам планировщик не гоняет
  for (const code of myCards.splice(0)) {
    await cancelTask(request, code, 'QA-проба AH-376: уборка за собой').catch(() => {})
  }
})

test.afterAll(async ({ request }) => {
  await archiveProject(request, sandbox)
})

// drag карточки pending → колонка статуса todo (канонический пресет AH).
// Оракул успеха — САМ ТОсТ «Задача переведена…» (это и есть AC), fallback —
// statusKey==='todo' в API. statusKey НЕ годится как единственный оракул:
// демон поднимает прогон планировщика по карточке в «К работе» и уводит её
// в in_progress (инциденты AH-234/317/328) — в debug-прогоне 21.12.2026
// FE отправил ровно {"to":"todo"} → applied, статус стал in_progress из-за
// демона, не FE. Мутации только в СВОИХ сущностях (e2e/sandbox.ts)
async function dragToTodo(page: Page, code: string, todoLabel: string): Promise<void> {
  await page.setViewportSize({ width: 1600, height: 900 })
  await page.goto(`${BASE}/#board`)
  const card = page.locator(`.lane-cells .card[data-code="${code}"]`)
  await expect(card).toBeVisible()
  await card.scrollIntoViewIfNeeded()
  await page.waitForFunction(
    (sel) => {
      const el = document.querySelector(sel) as HTMLElement | null
      if (!el) return false
      const r = el.getBoundingClientRect()
      const side = document.querySelector('aside.side')
      const left = side ? side.getBoundingClientRect().right : 0
      return r.top >= 80 && r.bottom <= window.innerHeight - 24
        && r.left >= left + 16 && r.right <= window.innerWidth - 24
    },
    `.lane-cells .card[data-code="${code}"]`,
    { timeout: 10000 },
  )
  page.on('dialog', (dialog) => void dialog.accept('QA AH-376: перенос мышью для пробы тоста «Вернуть»'))
  const laneCells = page.locator('.lane-cells', { has: page.locator(`.card[data-code="${code}"]`) })
  const target = laneCells.locator(`.cell[data-drop="${todoLabel}"]`)
  for (let attempt = 0; attempt < 3; attempt++) {
    const sb = await card.boundingBox()
    const tb = await target.boundingBox()
    if (!sb || !tb) continue
    await page.mouse.move(sb.x + sb.width / 2, sb.y + sb.height / 2)
    await page.mouse.down()
    await page.mouse.move(sb.x + sb.width / 2 + 10, sb.y + sb.height / 2, { steps: 3 })
    await page.mouse.move(tb.x + tb.width / 2, tb.y + tb.height / 2, { steps: 10 })
    await page.waitForTimeout(200)
    await page.mouse.up()
    await page.waitForTimeout(600)
    const toasts = await page.locator('.toast').allTextContents()
    if (toasts.some((t) => t.includes('Задача переведена в'))) return
    const r = await page.request.get(`${BASE}/api/v1/tasks/${code}`)
    if ((await r.json()).statusKey === 'todo') return
  }
  throw new Error(`drag ${code} → «${todoLabel}» не применён за 3 попытки (тост и statusKey)`)
}

test('AC1: после DnD тост «Задача переведена…» с кнопкой «Вернуть», закрывается по таймеру ~5 c', async ({ page }) => {
  const todoLabel = await labelOfTodoColumn(page.request)
  const code = await createTask(page.request, sandbox!.mnemonic, {
    type: 'common_task', title: 'QA AH-376 таймер тоста', priority: 'medium',
  })
  myCards.push(code)
  await dragToTodo(page, code, todoLabel)
  // тост: код задачи в тексте + колонка назначения + кнопка «Вернуть»
  const toast = page.locator('.toast', { hasText: `Задача переведена в «${todoLabel}»` })
  await expect(toast).toContainText(code)
  const revert = toast.getByRole('button', { name: 'Вернуть' })
  await expect(revert).toBeVisible()
  // реальный таймер: жив на ~4.4 c (дефолт 4200 уже бы убил), закрыт к ~5.6 c
  await page.waitForTimeout(4400)
  await expect(revert).toBeVisible()
  await page.waitForTimeout(1300)
  await expect(page.locator('.toast', { hasText: 'Задача переведена' })).toHaveCount(0)
  // гасим карточку немедленно — демон поднимает прогон по todo (AH-234/317/328)
  await cancelTask(page.request, code, 'QA AH-376: ассерты таймера пройдены, гашу')
})

test('AC2: клик «Вернуть» зовёт revert-эндпоинт; на стенде его нет → bad-тост «Откат не применён», тост закрыт кликом', async ({ page }) => {
  const todoLabel = await labelOfTodoColumn(page.request)
  const code = await createTask(page.request, sandbox!.mnemonic, {
    type: 'common_task', title: 'QA AH-376 клик Вернуть', priority: 'medium',
  })
  myCards.push(code)
  await dragToTodo(page, code, todoLabel)
  const toast = page.locator('.toast', { hasText: `Задача переведена в «${todoLabel}»` })
  const revert = toast.getByRole('button', { name: 'Вернуть' })
  await expect(revert).toBeVisible()
  // известное ограничение: revert-эндпоинт — T1 (AH-374), в этой ветке 404
  await revert.click()
  const bad = page.locator('.toast.bad', { hasText: 'Откат не применён' })
  await expect(bad).toBeVisible({ timeout: 10000 })
  // одноразовость: тост перевода закрыт кликом по кнопке
  await expect(page.locator('.toast', { hasText: 'Задача переведена' })).toHaveCount(0)
  // гасим карточку немедленно — демон поднимает прогон по todo (AH-234/317/328)
  await cancelTask(page.request, code, 'QA AH-376: ассерты клика пройдены, гашу')
})

test('AC3: внешнее API-обновление статуса (агентский переход) тост «Вернуть» не создаёт', async ({ page }) => {
  const todoLabel = await labelOfTodoColumn(page.request)
  const code = await createTask(page.request, sandbox!.mnemonic, {
    type: 'common_task', title: 'QA AH-376 live-обновление без тоста', priority: 'medium',
  })
  myCards.push(code)
  await page.setViewportSize({ width: 1600, height: 900 })
  await page.goto(`${BASE}/#board`)
  const card = page.locator(`.lane-cells .card[data-code="${code}"]`)
  await expect(card).toBeVisible()
  // «агентский» переход: НЕ через доску — API с комментарием (как делает агент)
  const res = await page.request.post(`${BASE}/api/v1/tasks/${code}/transitions`, {
    headers: { 'Content-Type': 'application/json' },
    data: { to: 'todo', comment: 'QA AH-376: внешний переход, имитация агентского' },
  })
  expect((await res.json()).applied, 'внешний переход применён').toBeTruthy()
  // доска не перечитывает список на live-тиках (App.tsx:177 live питает
  // статусы проектов) — перезагружаем страницу: карточка рендерится в
  // «К работе» из данных, БЕЗ локального applyDrop
  await page.reload()
  const laneCells = page.locator('.lane-cells', { has: page.locator(`.card[data-code="${code}"]`) })
  await expect(laneCells.locator(`.cell[data-drop="${todoLabel}"]`).locator(`.card[data-code="${code}"]`))
    .toBeVisible({ timeout: 10000 })
  // тоста нет ни сразу, ни после истечения гипотетического ttl
  await page.waitForTimeout(1500)
  await expect(page.locator('.toast', { hasText: 'Задача переведена' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Вернуть' })).toHaveCount(0)
  // гасим карточку немедленно — демон поднимает прогон по todo (AH-234/317/328)
  await cancelTask(page.request, code, 'QA AH-376: live-сценарий пройден, гашу')
})
