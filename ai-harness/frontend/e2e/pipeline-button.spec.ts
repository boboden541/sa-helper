// Кнопка конвейера: достоверные состояния и обновление (AH-293, СТ FNR_17 §5.1.1).
// Канон — dnd.spec.ts: BASE из PLAYWRIGHT_BASE_URL, оракул по API, data-селекторы,
// диалоги window.confirm через page.on('dialog').
// «Работает» и «пауза» — реальный API стенда; мутация глобального флага ОБЯЗАТЕЛЬНО
// восстанавливается в afterAll, иначе автоматика демона остаётся замороженной
// (риск №3 досье AH-293). Недоступные через API состояния («останавливаем»,
// «демон не отвечает», метка пауз проектов) и «нет связи» — page.route-мок
// GET /pipeline-status. Прогон — этап QA: стенд :8088 или preview :4173
// (USE_PREVIEW=1 — preview проксирует /api на :8000, vite.config.ts).
import { expect, test } from '@playwright/test'

const BASE = process.env.PLAYWRIGHT_BASE_URL ?? 'http://localhost:8088'
const BTN = '.pipeline-btn'

interface Status {
  paused: boolean
  daemonAlive: boolean
  activeRuns: number
  stoppingRuns: number
  pausedProjects: number
  stopGraceSeconds: number
  warnings: unknown[]
  projects: unknown[]
}

const status = (over: Partial<Status> = {}): Status => ({
  paused: false, daemonAlive: true, activeRuns: 0, stoppingRuns: 0,
  pausedProjects: 0, stopGraceSeconds: 180, warnings: [], projects: [], ...over,
})

async function readStatus(request: import('@playwright/test').APIRequestContext): Promise<Status> {
  return await (await request.get(`${BASE}/api/v1/pipeline-status`)).json() as Status
}

function setPaused(request: import('@playwright/test').APIRequestContext, paused: boolean) {
  return request.post(`${BASE}/api/v1/pipeline-pause`, {
    data: { paused, reason: 'AH-293 e2e: проверка кнопки конвейера' },
  })
}

// доля состояний стенда недоступна через API — подменяем ответ целиком
function mockStatus(page: import('@playwright/test').Page, over: Partial<Status>) {
  return page.route('**/api/v1/pipeline-status', (route) => route.fulfill({
    contentType: 'application/json',
    body: JSON.stringify(status(over)),
  }))
}

let originalPaused: boolean | null = null

test.beforeAll(async ({ request }) => {
  // preview без бэкенда (мок-режим) — API недоступен: мутаций не будет, restore не нужен
  originalPaused = await readStatus(request).then((s) => s.paused).catch(() => null)
})

test.afterAll(async ({ request }) => {
  // восстановление исходного флага — обязательное условие мутации в e2e;
  // API мог отвалиться между beforeAll и afterAll — тогда и мутировать некем
  if (originalPaused === null) return
  const current = await readStatus(request).then((s) => s.paused).catch(() => null)
  if (current !== null && current !== originalPaused) await setPaused(request, originalPaused)
})

test('работает: состояние совпадает с оракулом API, число прогонов и «весь конвейер»', async ({ page, request }) => {
  if (await readStatus(request).then((s) => s.paused)) await setPaused(request, false)
  await page.goto(`${BASE}/#board`)
  const s = await readStatus(request)
  // оракул — приоритет СТ §8.1, как его считает бэкенд (AH-285)
  const expected = s.paused ? 'paused'
    : !s.daemonAlive ? 'daemon-down'
      : s.stoppingRuns > 0 ? 'stopping' : 'running'
  await expect(page.locator(BTN)).toHaveAttribute('data-state', expected)
  if (expected === 'running') {
    await expect(page.locator('.pl-runs')).toHaveText(String(s.activeRuns))
    await expect(page.locator(BTN)).toContainText('весь конвейер')
    await expect(page.locator(`${BTN} .dot`)).toHaveClass(/pulse|calm/)
  }
})

test('пауза: мутация через API — красный статичный «пауза»', async ({ page, request }) => {
  await setPaused(request, true)
  await page.goto(`${BASE}/#board`)
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'paused')
  await expect(page.locator(BTN)).toContainText('пауза')
  await expect(page.locator(`${BTN} .dot`)).not.toHaveClass(/pulse|calm/)
  // снимаем здесь же — послеAll подстрахует, но мутацию держим короткой
  await setPaused(request, false)
})

test('останавливаем: янтарный с числом активных прогонов (мок)', async ({ page }) => {
  await mockStatus(page, { activeRuns: 2, stoppingRuns: 1 })
  await page.goto(`${BASE}/#board`)
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'stopping')
  await expect(page.locator(BTN)).toContainText('останавливаем')
  await expect(page.locator('.pl-runs')).toHaveText('2')
  await expect(page.locator(`${BTN} .dot`)).not.toHaveClass(/pulse|calm/)
})

test('демон не отвечает: серый, без числа; метка «пауза в 2 проектах» видна (мок)', async ({ page }) => {
  await mockStatus(page, { daemonAlive: false, pausedProjects: 2 })
  await page.goto(`${BASE}/#board`)
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'daemon-down')
  await expect(page.locator(BTN)).toContainText('демон не отвечает')
  await expect(page.locator('.pl-runs')).toHaveCount(0)
  const pp = page.locator('.pipeline-pp')
  await expect(pp).toHaveAttribute('data-paused-projects', '2')
  await expect(pp).toContainText('пауза в 2 проектах')
})

test('метка «пауза в 1 проекте» видна в состоянии «работает» (мок, AC-5.1.1.5)', async ({ page }) => {
  await mockStatus(page, { activeRuns: 1, pausedProjects: 1 })
  await page.goto(`${BASE}/#board`)
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'running')
  await expect(page.locator('.pipeline-pp')).toContainText('пауза в 1 проекте')
  await expect(page.locator('.pipeline-pp')).toHaveAttribute('data-paused-projects', '1')
})

test('приоритет: пауза + молчащий демон — кнопка показывает «пауза» (мок, AC-5.1.1.6)', async ({ page }) => {
  await mockStatus(page, { paused: true, daemonAlive: false })
  await page.goto(`${BASE}/#board`)
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'paused')
  await expect(page.locator(BTN)).toContainText('пауза')
})

test('нет связи: серый «нет связи», кнопка неактивна, число и метка скрыты', async ({ page }) => {
  await page.route('**/api/v1/pipeline-status', (route) => route.abort())
  await page.goto(`${BASE}/#board`)
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'offline')
  await expect(page.locator(BTN)).toContainText('нет связи')
  await expect(page.locator(BTN)).toBeDisabled()
  await expect(page.locator('.pipeline-pp')).toHaveCount(0)
})

test('нет связи после успешного ответа: число и метка скрываются (правило 10, BF-1)', async ({ page }) => {
  let failing = false
  await page.route('**/api/v1/pipeline-status', (route) => {
    if (failing) return route.abort()
    return route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify(status({ activeRuns: 1, pausedProjects: 2 })),
    })
  })
  await page.goto(`${BASE}/#board`)
  // успешный ответ: «работает» с числом и меткой «пауза в 2 проектах»
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'running')
  await expect(page.locator('.pipeline-pp')).toHaveAttribute('data-paused-projects', '2')
  await expect(page.locator('.pl-runs')).toHaveText('1')
  // смена экрана перечитывает статус (СТ §5.1.1.2.7) — теперь запрос падает:
  // stale-число и stale-метка при «нет связи» не показываются
  failing = true
  await page.evaluate(() => { window.location.hash = '#list' })
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'offline')
  await expect(page.locator(BTN)).toContainText('нет связи')
  await expect(page.locator(BTN)).toBeDisabled()
  await expect(page.locator('.pl-runs')).toHaveCount(0)
  await expect(page.locator('.pipeline-pp')).toHaveCount(0)
})

test('подтверждение называет N и M; после ответа кнопка сразу «пауза» (мок)', async ({ page }) => {
  // мок — согласованный мини-сервер: GET переключается после POST (QA-находка 1,
  // AH-293). Прибитый GET отвечал stale-paused:false и перечитанным refresh
  // гасил мгновенный «пауза» из ответа POST — тест флаковал в полном прогоне
  let paused = false
  await page.route('**/api/v1/pipeline-status', (route) => route.fulfill({
    contentType: 'application/json',
    body: JSON.stringify(status({ paused, activeRuns: 2, stopGraceSeconds: 180 })),
  }))
  await page.route('**/api/v1/pipeline-pause', (route) => {
    paused = true // сервер теперь в паузе — перечитанный GET отвечает тем же
    return route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, paused: true, stopRequested: 2 }),
    })
  })
  let dialogText = ''
  page.on('dialog', (dialog) => { dialogText = dialog.message(); void dialog.accept() })
  await page.goto(`${BASE}/#board`)
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'running')
  await page.locator(BTN).click()
  await expect.poll(() => dialogText, { timeout: 5000 }).toContain('работающие агенты (2)')
  expect(dialogText).toContain('до 3 минут')
  expect(dialogText).toContain('Паузы проектов не меняются')
  // мгновенно из ответа pipeline-pause, не дожидаясь опроса
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'paused')
})

test('снятие паузы предупреждает, что паузы проектов останутся (мок)', async ({ page }) => {
  // мок — согласованный мини-сервер: GET переключается после POST (QA-находка 1)
  let paused = true
  await page.route('**/api/v1/pipeline-status', (route) => route.fulfill({
    contentType: 'application/json',
    body: JSON.stringify(status({ paused, activeRuns: 0 })),
  }))
  await page.route('**/api/v1/pipeline-pause', (route) => {
    paused = false // пауза снята — перечитанный GET отвечает тем же
    return route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, paused: false, stopRequested: 0 }),
    })
  })
  let dialogText = ''
  page.on('dialog', (dialog) => { dialogText = dialog.message(); void dialog.accept() })
  await page.goto(`${BASE}/#board`)
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'paused')
  await page.locator(BTN).click()
  await expect.poll(() => dialogText, { timeout: 5000 }).toContain('Возобновить весь конвейер?')
  expect(dialogText).toContain('Паузы проектов останутся')
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'running')
})

test('обновление по событию потока активности: живой слой → перечитывание статуса', async ({ page }) => {
  let current = status({ activeRuns: 1 })
  await page.route('**/api/v1/pipeline-status', (route) => route.fulfill({
    contentType: 'application/json', body: JSON.stringify(current),
  }))
  // SSE моками не эмулируется — live-слой уходит в фолбэк-поллинг /queue (5 c);
  // очередь отвечает событием «список задач в работе изменился»
  await page.route('**/api/v1/activity/stream', (route) => route.abort())
  await page.route('**/api/v1/queue', (route) => route.fulfill({
    contentType: 'application/json',
    body: JSON.stringify({ working: [{ code: 'AH-293', status: 'running', agent: 'claude' }], waiting: [], blocked: [] }),
  }))
  await page.goto(`${BASE}/#board`)
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'running')
  current = status({ paused: true })
  // по SSE событию вид меняется за ≤2 c (дебаунс 800 мс + запрос); через
  // фолбэк-поллинг — до ~6 c, таймаут с запасом (НФТ 1, AC-5.1.1.7)
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'paused', { timeout: 8000 })
})

test('уменьшить движение: анимации нет, состояние различимо по подписи и числу', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await mockStatus(page, { activeRuns: 2 })
  await page.goto(`${BASE}/#board`)
  await expect(page.locator(BTN)).toHaveAttribute('data-state', 'running')
  await expect(page.locator(BTN)).toContainText('работает')
  await expect(page.locator('.pl-runs')).toHaveText('2')
  const duration = await page.locator(`${BTN} .dot`)
    .evaluate((el) => getComputedStyle(el).animationDuration)
  expect(parseFloat(duration)).toBeLessThan(0.05)
})

test('без reduced-motion: пульс «работает» анимируется (2.4s)', async ({ page }) => {
  await mockStatus(page, { activeRuns: 2 })
  await page.goto(`${BASE}/#board`)
  await expect(page.locator(`${BTN} .dot`)).toHaveClass(/pulse/)
  const duration = await page.locator(`${BTN} .dot`)
    .evaluate((el) => getComputedStyle(el).animationDuration)
  expect(duration).toBe('2.4s')
})
