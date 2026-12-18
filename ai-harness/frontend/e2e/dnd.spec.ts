// DnD: перетаскивание карточки меняет статус (dnd-kit pointer-сенсор)
import { expect, test } from '@playwright/test'

import { cancelTask } from './sandbox'

// Адрес стека — как в playwright.config.ts (baseURL): docker :8088 или preview :4173
const BASE = process.env.PLAYWRIGHT_BASE_URL ?? 'http://localhost:8088'

// Гигиена (AH-328/337): карточки, созданные в живом AH, гасятся после теста —
// afterEach гасит и при падении теста; иначе успешный дроп ставит фантом в
// «К работе» и демон поднимает прогон планировщика по нему (сгорели прогоны
// AH-234, AH-317, AH-328)
const ahCards: string[] = []

test.afterEach(async ({ request }) => {
  for (const code of ahCards.splice(0)) {
    await cancelTask(request, code, 'карточка e2e-пробы dnd, уборка за собой')
  }
})

// колонка статуса по оракулу из API (AH-228): «тип → статус → aliasColumnId»,
// метка колонки читается из /alias-columns. Хардкод «К работе» протух, когда
// колонку todo переименовали в «Декомпозицию» (конвейер FNR, CHANGELOG 0.4.0).
async function labelOfTodoColumn(request: import('@playwright/test').APIRequestContext): Promise<string> {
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

test('DnD: карточка из «На рассмотрении» в «Бэклог» меняет статус', async ({ page }) => {
  // Широкий рабочий стол владельца (1600×900): на дефолтных 1280 доска с
  // многими колонками требует экстремального скролла и источник уезжает
  // под сайдбар (гонка AH-304 в острой форме)
  await page.setViewportSize({ width: 1600, height: 900 })
  // самодостаточно: создаём задачу в pending через API
  const res = await page.request.post(`${BASE}/api/v1/tasks`, {
    data: { projectId: 'AH', type: 'common_task', title: 'E2E DnD ' + Date.now(),
      priority: 'medium', authorTag: 'by_human' },
  })
  const { code } = await res.json()
  ahCards.push(code)
  await page.goto(`${BASE}/#board`)
  const card = page.locator(`.lane-cells .card[data-code="${code}"]`)
  await expect(card).toBeVisible()

  // Канонический пресет: статуса backlog в flow нет — перетаскиваем
  // «На рассмотрении» → колонку статуса todo (ребро pending→todo, runner human);
  // метка колонки — из API: колонку todo переименовали в «Декомпозицию» (FNR)
  const todoLabel = await labelOfTodoColumn(page.request)
  // Цель — ячейка ТОГО ЖЕ лейна, где лежит карточка: вертикаль совпадает по
  // построению, скроллы чужих лейнов в жест не попадают
  const laneCells = page.locator('.lane-cells', { has: page.locator(`.card[data-code="${code}"]`) })
  const target = laneCells.locator(`.cell[data-drop="${todoLabel}"]`)
  // dnd-kit PointerSensor требует промежуточные pointermove с дистанцией ≥ 4px;
  // карточка может быть ниже вьюпорта — page.mouse работает в координатах
  // окна, без скролла pointerdown уходит мимо страницы (драйф сида, 30.10.2026)
  await card.scrollIntoViewIfNeeded()
  // Ждём фактического попадания карточки в безопасную зону вьюпорта (не под
  // липким топбаром и сайдбаром): созданная карточка — в конце гигантской
  // колонки pending, и жест по непроверенным координатам падал в никуда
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
  // ручной переход требует комментария «что сделано и почему переводите»
  // (ФТ-FNR15-07): доска спрашивает его через prompt — принимаем с текстом
  page.on('dialog', (dialog) => void dialog.accept('E2E: перенос карточки мышью'))
  // Жест с повтором на свежих координатах: живая доска перерисовывается
  // между замером и жестом, разовый замер ловил момент перерисовки (гонка
  // AH-304) — успех сверяется по статусу в API, не по отсутствию ошибки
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
    await page.waitForTimeout(400)
    const r = await page.request.get(`${BASE}/api/v1/tasks/${code}`)
    if ((await r.json()).statusKey === 'todo') break
  }
  await expect.poll(async () => {
    const r = await page.request.get(`${BASE}/api/v1/tasks/${code}`)
    return (await r.json()).statusKey
  }, { timeout: 8000 }).toBe('todo')
})

test('DnD: запрещённая колонка не принимает карточку', async ({ page }) => {
  await page.setViewportSize({ width: 1600, height: 900 })
  const res = await page.request.post(`${BASE}/api/v1/tasks`, {
    data: { projectId: 'AH', type: 'common_task', title: 'E2E DnD deny ' + Date.now(),
      priority: 'medium', authorTag: 'by_human' },
  })
  const { code } = await res.json()
  ahCards.push(code)
  await page.goto(`${BASE}/#board`)
  const card = page.locator(`.lane-cells .card[data-code="${code}"]`)
  await expect(card).toBeVisible()
  // pending → Готово запрещено (нет ребра); скролл обязателен — см. выше
  await card.scrollIntoViewIfNeeded()
  const done = page.locator('.cell[data-drop="Готово"]').last()
  await done.scrollIntoViewIfNeeded()
  await card.dragTo(done)
  await expect.poll(async () => {
    const r = await page.request.get(`${BASE}/api/v1/tasks/${code}`)
    return (await r.json()).statusKey
  }, { timeout: 5000 }).toBe('pending')
})
