// ВРЕМЕННЫЙ debug-скрипт QA-пробы AH-376 (удаляется после прогона):
// почему drag pending → todo не применяется на dev-сервере :5199.
import { chromium } from '@playwright/test'

const BASE = 'http://localhost:5199'
const ABC = 'ABCDEFGHJKLMNPQRSTUVWXYZ'
const sfx = Array.from({ length: 8 }, () => ABC[Math.floor(Math.random() * 26)]).join('')
const mnemonic = ('QD' + sfx).slice(0, 10)

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1600, height: 900 } })

page.on('dialog', (d) => { console.log('DIALOG:', d.type(), '|', d.message()); void d.accept('QA debug AH-376: перенос мышью') })
page.on('response', async (r) => {
  if (r.request().method() === 'POST' && r.url().includes('/transitions')) {
    console.log('POST transitions body=', r.request().postData(), '→', r.status(), await r.text().catch(() => '?'))
  }
})
page.on('console', (m) => { if (m.type() === 'error') console.log('PAGE CONSOLE ERR:', m.text()) })
page.on('pageerror', (e) => console.log('PAGE EXCEPTION:', e.message))

const pr = await page.request.post(`${BASE}/api/v1/projects`, {
  headers: { 'Content-Type': 'application/json' },
  data: { name: `QA debug AH-376 ${sfx}`, mnemonic, path: `/tmp/e2e-${mnemonic.toLowerCase()}`, baseBranch: 'main' },
})
console.log('project create:', pr.status())
const project = await pr.json()
const tr = await page.request.post(`${BASE}/api/v1/tasks`, {
  headers: { 'Content-Type': 'application/json' },
  data: { projectId: project.mnemonic, type: 'common_task', title: 'QA debug drag', priority: 'medium', authorTag: 'by_human' },
})
const task = await tr.json()
console.log('task:', task.code, 'statusKey:', task.statusKey)

await page.goto(`${BASE}/#board`)
const card = page.locator(`.lane-cells .card[data-code="${task.code}"]`)
await card.waitFor({ state: 'visible', timeout: 15000 })
await card.scrollIntoViewIfNeeded()
await page.waitForTimeout(500)
const okZone = await page.waitForFunction((sel) => {
  const el = document.querySelector(sel)
  if (!el) return false
  const r = el.getBoundingClientRect()
  const side = document.querySelector('aside.side')
  const left = side ? side.getBoundingClientRect().right : 0
  return r.top >= 80 && r.bottom <= window.innerHeight - 24 && r.left >= left + 16 && r.right <= window.innerWidth - 24
}, `.lane-cells .card[data-code="${task.code}"]`, { timeout: 8000 }).then(() => true).catch(() => false)
console.log('card in safe zone:', okZone)

const laneCells = page.locator('.lane-cells', { has: page.locator(`.card[data-code="${task.code}"]`) })
const target = laneCells.locator('.cell[data-drop="К работе"]')
console.log('target cells found:', await target.count())
// все колонки, видимые на доске — верно ли выбран data-drop
const drops = await page.locator('.cell[data-drop]').evaluateAll((els) => els.slice(0, 12).map((e) => e.getAttribute('data-drop')))
console.log('first data-drop labels:', drops)

for (let attempt = 1; attempt <= 3; attempt++) {
  const sb = await card.boundingBox()
  const tb = await target.first().boundingBox()
  console.log(`attempt ${attempt}: src=`, sb, 'dst=', tb)
  if (!sb || !tb) continue
  await page.mouse.move(sb.x + sb.width / 2, sb.y + sb.height / 2)
  await page.mouse.down()
  await page.mouse.move(sb.x + sb.width / 2 + 10, sb.y + sb.height / 2, { steps: 3 })
  await page.mouse.move(tb.x + tb.width / 2, tb.y + tb.height / 2, { steps: 10 })
  await page.waitForTimeout(200)
  await page.mouse.up()
  // быстрый опрос: ловим todo → in_progress переход демона, если он есть
  for (let i = 0; i < 12; i++) {
    await page.waitForTimeout(150)
    const st = await page.request.get(`${BASE}/api/v1/tasks/${task.code}`)
    const body = await st.json()
    console.log(`  t+${(i + 1) * 150}ms:`, body.statusKey)
    if (i >= 2 && body.statusKey !== 'todo') break
    if (body.statusKey !== 'todo') break
  }
  const st2 = await page.request.get(`${BASE}/api/v1/tasks/${task.code}`)
  const body2 = await st2.json()
  if (body2.statusKey === 'todo') break
  console.log('toasts now:', await page.locator('.toast').allTextContents())
}

const fin = await (await page.request.get(`${BASE}/api/v1/tasks/${task.code}`)).json()
if (fin.statusKey === 'todo') {
  console.log('SUCCESS todo — гашу карточку немедленно (демон поднимает прогон по todo)')
  await page.request.post(`${BASE}/api/v1/tasks/${task.code}/transitions`, {
    headers: { 'Content-Type': 'application/json' },
    data: { to: 'canceled', comment: 'QA debug: успех, уборка за собой' },
  })
}
console.log('toasts final:', await page.locator('.toast').allTextContents())
console.log('cleanup: cancel + archive')
await page.request.post(`${BASE}/api/v1/tasks/${task.code}/transitions`, {
  headers: { 'Content-Type': 'application/json' },
  data: { to: 'canceled', comment: 'QA debug уборка' },
}).catch((e) => console.log('cancel fail:', e.message))
await page.request.post(`${BASE}/api/v1/projects/${project.id}/archive?archived=true`).catch(() => {})
await browser.close()
