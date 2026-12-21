// Undo после DnD (история AH-374, обёртка AH-377): перенос карточки мышью →
// тост «Вернуть» (ttl 5 c) → клик → revert-эндпоинт вернул карточку в прежнюю
// колонку. Правило песочницы (stand.json e2e.rule, sandbox.ts): проект и
// карточка — СВОИ, afterEach гасит карточку, afterAll снимает паузу и
// архивирует проект. Одна цепочка — смоук, не матрица сценариев.
import { expect, test, type APIRequestContext } from '@playwright/test'

import {
  archiveProject,
  cancelTask,
  createSandboxProject,
  createTask,
  fitBoardInView,
  type Sandbox,
} from './sandbox'

// Адрес стека — как в playwright.config.ts (baseURL): docker :8088 или preview
const BASE = process.env.PLAYWRIGHT_BASE_URL ?? 'http://localhost:8088'

const JSON_HEADERS = { 'Content-Type': 'application/json' }

// метка колонки по оракулу из API (dnd.spec.ts:24): «тип → статус →
// aliasColumnId», метка читается из /alias-columns — хардкод протухает
// (колонку todo переименовали в «Декомпозицию», CHANGELOG 0.4.0)
async function columnLabelOf(request: APIRequestContext, statusKey: string): Promise<string> {
  const statuses = await (await request.get(`${BASE}/api/v1/all-statuses`)).json() as
    { type: string; statuses: { key: string; aliasColumnId: string }[] }[]
  const colId = statuses
    .find((t) => t.type === 'common_task')?.statuses.find((s) => s.key === statusKey)?.aliasColumnId
  const columns = await (await request.get(`${BASE}/api/v1/alias-columns`)).json() as
    { id: string; label: string }[]
  const label = columns.find((c) => c.id === colId)?.label
  if (!label) throw new Error(`в реестре нет статуса ${statusKey}, привязанного к колонке`)
  return label
}

let sandbox: Sandbox | undefined
const cards: string[] = []

test.beforeAll(async ({ request }) => {
  sandbox = await createSandboxProject(request, 'песочница undo-смока')
  // Пауза СВОЕЙ песочницы: демон в тике забирает задачи из очереди по
  // auto-ребру (AUTO_START, daemon/scheduler/launch.py:44) и запускает агентов
  // (launch.py:274), но проекты на паузе пропускает. Без паузы прогон, начавший
  //ся в 5-секундном окне тоста, дал бы revert-отказ «после перехода был
  // прогон» (правило REVERT, AH-375) — тест мигал бы
  const res = await request.post(`${BASE}/api/v1/projects/${sandbox.id}/pause`, {
    headers: JSON_HEADERS,
    data: { paused: true, reason: 'e2e undo-смок: демон не берёт карточку в окне тоста «Вернуть»' },
  })
  expect(res.ok(), `пауза своей песочницы: HTTP ${res.status()}`).toBeTruthy()
  cards.push(await createTask(request, sandbox.mnemonic, {
    type: 'common_task', title: `E2E undo ${Date.now()}`, priority: 'medium',
  }))
})

test.afterEach(async ({ request }) => {
  // уборка за собой (AH-328/337): гасим свою карточку даже при падении теста
  for (const code of cards.splice(0)) {
    await cancelTask(request, code, 'карточка e2e-смока undo-dnd, уборка за собой')
  }
})

test.afterAll(async ({ request }) => {
  if (!sandbox) return
  // снять паузу и убрать песочницу (AH-304): карточка погашена, но проект
  // с задачами DELETE не берёт — уводим в архив (sandbox.ts)
  await request.post(`${BASE}/api/v1/projects/${sandbox.id}/pause`, {
    headers: JSON_HEADERS, data: { paused: false },
  })
  await archiveProject(request, sandbox)
})

test('Undo после DnD: тост «Вернуть» возвращает карточку в прежнюю колонку', async ({ page }) => {
  await page.setViewportSize({ width: 1600, height: 900 })
  const code = cards[0]
  expect(code, 'карточка песочницы создана в beforeAll').toBeTruthy()
  const pendingLabel = await columnLabelOf(page.request, 'pending')
  const todoLabel = await columnLabelOf(page.request, 'todo')

  await page.goto(`${BASE}/#board`)
  const card = page.locator(`.lane-cells .card[data-code="${code}"]`)
  await expect(card, 'своя карточка видна на доске в «На рассмотрении»').toBeVisible()

  // ручной перенос требует комментария «что сделано и почему переводите»
  // (ФТ-FNR15-07): доска спрашивает его через prompt — отвечаем сами
  page.on('dialog', (d) => void d.accept('e2e: перенос карточки для undo-смока'))

  // DnD в соседнюю колонку (pending → todo): подгонка доски под жест
  // (sandbox.ts fitBoardInView — источник доступен указателю, центр цели в
  // комфортной зоне), повтор жеста на свежих координатах — как dnd.spec.ts:86
  const cardSel = `.lane-cells .card[data-code="${code}"]`
  const targetSel = `.lane-cells:has(.card[data-code="${code}"]) .cell[data-drop="${todoLabel}"]`
  const { source: sb, target: tb } = await fitBoardInView(page, cardSel, targetSel)
  for (let attempt = 0; attempt < 3; attempt++) {
    const s = attempt === 0 ? sb : await card.boundingBox()
    const t = attempt === 0 ? tb : await page.locator(targetSel).first().boundingBox()
    if (!s || !t) continue
    // dnd-kit: промежуточные pointermove ≥ 4px (драйф сида, 30.10.2026)
    await page.mouse.move(s.x + s.width / 2, s.y + s.height / 2)
    await page.mouse.down()
    await page.mouse.move(s.x + s.width / 2 + 10, s.y + s.height / 2, { steps: 3 })
    await page.mouse.move(t.x + t.width / 2, t.y + t.height / 2, { steps: 10 })
    await page.waitForTimeout(200)
    await page.mouse.up()
    await page.waitForTimeout(400)
    const r = await page.request.get(`${BASE}/api/v1/tasks/${code}`)
    if ((await r.json()).statusKey === 'todo') break
  }
  await expect.poll(async () => {
    const r = await page.request.get(`${BASE}/api/v1/tasks/${code}`)
    return (await r.json()).statusKey
  }, { timeout: 8000, message: 'DnD применил перевод в колонку todo' }).toBe('todo')

  // тост «Вернуть» (ttl 5 c — кликаем сразу): код и колонка назначения в тексте
  const act = page.locator('.toast', { hasText: code }).locator('.toast-act', { hasText: 'Вернуть' })
  await expect(act, 'после DnD появился тост с кнопкой «Вернуть»').toBeVisible()

  await act.click()
  // откат идёт через revert-эндпоинт (REVERT, AH-375): ok-тост называет прежнюю
  // колонку; отказ («после перехода был прогон» и др.) пришёл бы bad-тостом
  // «Откат не применён…» — этот ассерт его не пропустит
  await expect(
    page.locator('.toast', { hasText: `Возвращено в «${pendingLabel}»` }),
    'ok-тост «Возвращено в „прежняя колонка“»',
  ).toBeVisible({ timeout: 5000 })
  await expect.poll(async () => {
    const r = await page.request.get(`${BASE}/api/v1/tasks/${code}`)
    return (await r.json()).statusKey
  }, { timeout: 8000, message: 'revert вернул карточку в pending' }).toBe('pending')
})
