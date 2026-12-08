// AH-189 (T3 истории AH-185): перетаскивание колонок в «Правке доски».
// Протокол мыши — из dnd.spec.ts:21-36 (dnd-kit PointerSensor требует
// промежуточные pointermove с дистанцией ≥ 4px). Песочница (AC-T3-6):
// в beforeAll снимается слепок исходного порядка колонок, в afterAll каждой
// колонке PATCH-ом возвращается её position — мутации не оставляем в живой
// доске владельца (правило full-sweep.spec.ts:285-296).
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

const BASE = process.env.PLAYWRIGHT_BASE_URL ?? 'http://localhost:8088'

interface Col { id: string; label: string; color: string; position: number }

// слепок исходного порядка — заполняется в beforeAll, используется в afterAll
let snapshot: Col[] = []

async function columns(request: APIRequestContext): Promise<Col[]> {
  const res = await request.get(`${BASE}/api/v1/alias-columns`)
  expect(res.ok()).toBeTruthy()
  return (await res.json()) as Col[]
}

async function orderById(request: APIRequestContext): Promise<Record<string, number>> {
  const cols = await columns(request)
  return Object.fromEntries(cols.map((c) => [c.id, c.position]))
}

// порядок заголовков на доске: в правке имена в input.colh-name, в просмотре — <b>
async function headLabels(page: Page): Promise<string[]> {
  return page.locator('.board-grid .col-head').evaluateAll((els) =>
    els
      .filter((el) => !el.classList.contains('ghost'))
      .map((el) => {
        const input = el.querySelector('input.colh-name') as HTMLInputElement | null
        return input ? input.value : el.querySelector('b')?.textContent ?? ''
      })
      .filter(Boolean),
  )
}

// порядок заголовков в правке по id колонок (data-col проставлен заголовкам)
async function headCols(page: Page): Promise<string[]> {
  return page.locator('.board-grid .col-head.edit').evaluateAll((els) =>
    els.map((el) => el.getAttribute('data-col') ?? ''),
  )
}

test.beforeAll(async ({ request }) => {
  snapshot = await columns(request)
  expect(snapshot.length).toBeGreaterThan(3)
  const labels = snapshot.map((c) => c.label)
  expect(new Set(labels).size, 'метки колонок на стенде уникальны').toBe(labels.length)
})

test.afterAll(async ({ request }) => {
  // вернуть исходный порядок PATCH-ами и свериться со слепком
  if (!snapshot.length) return
  for (const c of snapshot) {
    // label обязателен в теле PATCH (схема AliasColumnIn: label: str, flow.py)
    const res = await request.patch(`${BASE}/api/v1/alias-columns/${c.id}`,
      { data: { label: c.label, position: c.position } })
    if (!res.ok()) throw new Error(`не вернуть позицию колонки ${c.label}: ${res.status()}`)
  }
  const restored = await orderById(request)
  expect(restored).toEqual(Object.fromEntries(snapshot.map((c) => [c.id, c.position])))
})

async function openEdit(page: Page): Promise<void> {
  // фильтр «Все» + «✎ Правка доски»
  await page.locator('.filters .chip-f', { hasText: 'Все' }).click()
  await page.locator('.filters button', { hasText: '✎ Правка доски' }).click()
  await expect(page.locator('.col-head.edit')).toHaveCount(snapshot.length)
}

test('AC-T3-1/2/3: drag 1-й колонки на место 3-й меняет позиции и переживает reload и выход из правки', async ({ page }) => {
  await page.goto(`${BASE}/#board`)
  // «Правка доски» при фильтре «Все» показывает все колонки: 1-я и 3-я —
  // первые две пары (label, id) слепка. Перенесённая получает position=3,
  // бывшие 2-я и 3-я — 1 и 2 (AC-T3-1)
  await openEdit(page)
  const [l0, l1, l2] = snapshot.slice(0, 3).map((c) => c.label)
  const idOf = Object.fromEntries(snapshot.map((c) => [c.label, c.id]))
  const [i0, i1, i2] = [idOf[l0], idOf[l1], idOf[l2]]
  const first = page.locator(`.col-head.edit[data-col="${i0}"]`)
  const third = page.locator(`.col-head.edit[data-col="${i2}"]`)

  // протокол мыши из dnd.spec.ts:21-36: scroll → center → down → мелкий сдвиг
  // (активация PointerSensor ≥ 4px) → к цели с шагами → пауза → up.
  // Берёмся за .colh-key (номер позиции): центр заголовка — это input.colh-name,
  // а интерактивные дети заголовка drag не начинают (stopPropagation, AC-T3-4)
  const grab = first.locator('.colh-key')
  await first.scrollIntoViewIfNeeded()
  await third.scrollIntoViewIfNeeded()
  const sb = await grab.boundingBox()
  const tb = await third.boundingBox()
  await page.mouse.move(sb.x + sb.width / 2, sb.y + sb.height / 2)
  await page.mouse.down()
  await page.mouse.move(sb.x + sb.width / 2 + 10, sb.y + sb.height / 2, { steps: 3 })
  await page.mouse.move(tb.x + tb.width / 2, tb.y + tb.height / 2, { steps: 10 })
  await page.waitForTimeout(200)
  await page.mouse.up()

  // AC-T3-1: сервер получил новые позиции — перенесённая = 3, бывшие 2-я и 3-я = 1 и 2
  await expect.poll(async () => (await orderById(page.request))[i0], { timeout: 8000 }).toBe(3)
  const afterDrag = await orderById(page.request)
  expect(afterDrag[i1]).toBe(1)
  expect(afterDrag[i2]).toBe(2)
  // оптимистичный UI: заголовки на доске уже в новом порядке
  const colsOrder = await headCols(page)
  const k = colsOrder.indexOf(i1)
  expect(colsOrder.slice(k, k + 3)).toEqual([i1, i2, i0])

  // в просмотре колонки без нетерминальных привязок скрыты (например, «Бэклог»)
  // — проверяем относительный порядок тройки среди видимых
  const trioOrder = async (): Promise<string[]> => {
    const heads = await headLabels(page)
    return heads.filter((l) => [l0, l1, l2].includes(l))
  }

  // AC-T3-2: перезагрузка — порядок сохранён (источник — сервер)
  await page.reload()
  await expect(page.locator('.board-grid .col-head').first()).toBeVisible()
  const fresh = await trioOrder()
  expect(fresh).toEqual([l1, l2, l0].filter((l) => fresh.includes(l)))

  // AC-T3-3: выход из правки — колонки на доске в новом порядке
  await openEdit(page)
  await page.locator('.filters button', { hasText: '✎ Правка доски' }).click()
  await expect(page.locator('.col-head.edit')).toHaveCount(0)
  const afterExit = await trioOrder()
  expect(afterExit).toEqual([l1, l2, l0].filter((l) => afterExit.includes(l)))
})

test('AC-T3-4: «статусы» открывает панель без drag; «✕» спрашивает confirm и не удаляет', async ({ page }) => {
  await page.goto(`${BASE}/#board`)
  await openEdit(page)
  const first = page.locator('.col-head.edit').nth(0)
  const before = await orderById(page.request)

  // клик по «статусы» открывает ColmapPanel и не двигает колонки
  await first.locator('button.colh-map').click()
  await expect(page.locator('aside.colmap-panel')).toBeVisible()
  expect(await orderById(page.request)).toEqual(before)
  await page.locator('aside.colmap-panel .icon-btn').click()
  await expect(page.locator('aside.colmap-panel')).toHaveCount(0)

  // клик по «✕» вызывает window.confirm как сегодня; отменяем — колонка жива
  const dialogs: string[] = []
  page.on('dialog', (dialog) => {
    dialogs.push(dialog.message())
    void dialog.dismiss()
  })
  await first.locator('button.colh-x').click()
  await expect.poll(async () => dialogs.length, { timeout: 5000 }).toBeGreaterThan(0)
  expect(dialogs[0]).toContain('Удалить колонку')
  const after = await columns(page.request)
  expect(after.some((c) => c.id === snapshot[0].id)).toBeTruthy()
  expect(await orderById(page.request)).toEqual(before)
})
