// Визуальная сверка живого сервиса с эталоном (СТ FNR-22 4.3.2). Исполняет демон, вне сессий
// агентов: node visual_check.mjs <job.json>. Задание собирает daemon/visual/runner.py.
//
// Эталон и сервис открываются с одинаковыми шириной, темой и временем; ответы API сервиса
// подменяются данными эталона; обе страницы приводятся к состоянию сценария. Метрики сценария:
// доля отличающихся пикселей и карта разницы, вычисленные стили ключевых элементов,
// отсутствующие элементы, доля классов эталона в разметке сервиса (справочно).
// Коды выхода: 0 — всё совпало; 1 — расхождения; 3 — неизвестность (нет эталона, сервис
// недоступен, браузер не запускается) — это не успех и не провал.
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from 'node:fs'
import { basename, dirname, join, resolve } from 'node:path'
import {
  collectKeys, compareElement, DEFAULT_PROPS, launchOptions, loadChromium, loadDataHandler,
  pageClasses, pixelDiff, serveDir, styleOf,
} from './lib.mjs'

const MODIFIERS = ['on', 'active', 'sel', 'selected', 'open', 'min', 'small', 'ghost', 'primary', 'wide', 'narrow', 'disabled', 'hover', 'focus']
const servers = []
function finish(code, lines) {
  servers.forEach((s) => s.close())
  console.log(Array.isArray(lines) ? lines.join('\n') : lines)
  process.exit(code)
}
const unknown = (msg) => finish(3, `НЕИЗВЕСТНО: ${msg}`)

let job
try { job = JSON.parse(readFileSync(process.argv[2], 'utf8')) } catch (e) { unknown(`задание сверки не читается: ${e.message}`) }
const OUT = resolve(job.out || '.')
const PIXEL_LIMIT = Number(job.pixel_threshold ?? 0.01)
const SIZE_TOL = Number(job.size_tolerance_px ?? 1)
const PROPS = Array.isArray(job.properties) && job.properties.length ? job.properties : DEFAULT_PROPS
const WIDTHS = (job.viewports && job.viewports.length ? job.viewports : [1440, 980]).map(Number)
const THEMES = job.themes && job.themes.length ? job.themes : ['light']
const HEIGHT = Number(job.height || 900)
const NOW = job.now || null
const scenarios = Array.isArray(job.scenarios) ? job.scenarios : []
if (!scenarios.length) unknown('в описании сверки нет сценариев')

// эталон: файл страницы или каталог с index.html
let refFile = job.reference
if (!refFile || !existsSync(refFile)) unknown(`эталон недоступен: ${refFile || 'не указан'}`)
if (statSync(refFile).isDirectory()) refFile = join(refFile, 'index.html')
if (!existsSync(refFile)) unknown(`эталон недоступен: нет ${refFile}`)
const ref = await serveDir(dirname(refFile), basename(refFile)); servers.push(ref)
const refUrl = (suffix) => {
  const s = suffix || ''
  if (!s || s.startsWith('#') || s.startsWith('?')) return `${ref.url}/${basename(refFile)}${s}`
  return `${ref.url}/${s.replace(/^\//, '')}`
}

let serviceUrl = null
if (job.self_check) serviceUrl = null
else if (job.service_dist) {
  if (!existsSync(join(job.service_dist, 'index.html'))) unknown(`нет сборки сервиса: ${job.service_dist}`)
  const s = await serveDir(job.service_dist); servers.push(s); serviceUrl = s.url
} else serviceUrl = (job.service_url || '').replace(/\/$/, '')
if (!job.self_check) {
  if (!serviceUrl) unknown('адрес сервиса не задан: нет паспорта проверки проекта или в нём нет urls.web')
  try {
    const r = await fetch(serviceUrl, { signal: AbortSignal.timeout(10000) })
    if (r.status >= 500) unknown(`стенд отвечает ${r.status}: ${serviceUrl}`)
  } catch (e) { unknown(`стенд не поднят или недоступен: ${serviceUrl} (${e.message})`) }
}
const svcUrl = (suffix) => {
  if (job.self_check) return refUrl(suffix)
  const s = suffix || ''
  if (!s) return `${serviceUrl}/`
  return s.startsWith('#') || s.startsWith('?') ? `${serviceUrl}/${s}` : `${serviceUrl}/${s.replace(/^\//, '')}`
}

let data = null
if (job.reference_data) {
  if (!existsSync(job.reference_data)) unknown(`данные эталона недоступны: ${job.reference_data}`)
  try { data = await loadDataHandler(job.reference_data, NOW || new Date().toISOString()) } catch (e) { unknown(`данные эталона не читаются: ${e.message}`) }
}
const pixelApplied = Boolean(data) || Boolean(job.self_check)

const chromium = loadChromium()
if (!chromium) unknown('нет playwright: модуль не найден (VC_PLAYWRIGHT, локальный или глобальный пакет)')
let browser
try { browser = await chromium.launch(launchOptions()) } catch (e) { unknown(`браузер не запускается: ${e.message.split('\n')[0]}`) }

const fixed = NOW ? new Date(NOW).getTime() : null
const initScript = ({ fixed, storage, theme, hide }) => {
  if (fixed) {
    const RealDate = Date
    class FDate extends RealDate { constructor(...a) { if (a.length === 0) super(fixed); else super(...a) } static now() { return fixed } }
    FDate.parse = RealDate.parse; FDate.UTC = RealDate.UTC
    window.Date = FDate
  }
  try {
    localStorage.clear()
    for (const [k, v] of Object.entries(storage || {})) localStorage.setItem(k, String(v).split('{theme}').join(theme))
  } catch { /* about:blank */ }
  const css = `*,*::before,*::after{animation:none!important;transition:none!important;caret-color:transparent!important;scroll-behavior:auto!important}${(hide || []).length ? `${hide.join(',')}{display:none!important}` : ''}`
  const add = () => { const s = document.createElement('style'); s.textContent = css; document.head.appendChild(s) }
  if (document.head) add(); else document.addEventListener('DOMContentLoaded', add)
}
const settle = async (page) => {
  await page.evaluate(() => document.fonts.ready).catch(() => {})
  await page.evaluate(() => { window.scrollTo(0, 0); for (const el of document.querySelectorAll('*')) { if (el.scrollLeft) el.scrollLeft = 0; if (el.scrollTop && el !== document.scrollingElement) el.scrollTop = 0 } }).catch(() => {})
  await page.waitForTimeout(450)
}
const runSteps = async (page, steps, notes, side) => {
  for (const st of steps || []) {
    try {
      if (st.click) await page.locator(st.click).first().click({ timeout: 4000 })
      else if (st.fill) await page.locator(st.fill).first().fill(String(st.value ?? ''), { timeout: 4000 })
      else if (st.hover) await page.locator(st.hover).first().hover({ timeout: 4000 })
      else if (st.press) await page.keyboard.press(String(st.press))
      else if (st.wait) await page.locator(st.wait).first().waitFor({ timeout: 8000 })
      else if (st.wait_ms) await page.waitForTimeout(Math.min(Number(st.wait_ms) || 0, 10000))
      else if (st.hash) await page.evaluate((h) => { location.hash = h }, String(st.hash).replace(/^#/, ''))
      await page.waitForTimeout(250)
    } catch { notes.push(`${side}: шаг не выполнен ${JSON.stringify(st).slice(0, 100)}`) }
  }
}
const open = async (page, url, wait, steps, notes, side) => {
  await page.goto('about:blank')
  try { await page.goto(url, { waitUntil: 'load', timeout: 30000 }) } catch (e) { notes.push(`${side}: страница не открылась (${e.message.split('\n')[0].slice(0, 120)})`) }
  if (wait) await page.locator(wait).first().waitFor({ timeout: 8000 }).catch(() => notes.push(`${side}: не дождались ${wait}`))
  else await page.waitForTimeout(900)
  await page.waitForTimeout(400)
  await runSteps(page, steps, notes, side)
  await settle(page)
}

mkdirSync(join(OUT, 'png'), { recursive: true })
const globalEls = Array.isArray(job.elements) ? job.elements : []
const results = []
const started = Date.now()
let variant = null
const tool = await browser.newPage()

for (const theme of THEMES) {
  for (const width of WIDTHS) {
    const ctxOpts = { viewport: { width, height: HEIGHT }, deviceScaleFactor: 1, timezoneId: job.timezone || 'Europe/Moscow', locale: job.locale || 'ru-RU', colorScheme: theme === 'dark' ? 'dark' : 'light', reducedMotion: 'reduce' }
    const rc = await browser.newContext(ctxOpts)
    await rc.addInitScript(initScript, { fixed, storage: job.ref_storage || {}, theme, hide: job.ref_hide || [] })
    const sc = await browser.newContext(ctxOpts)
    const selfSvc = Boolean(job.self_check)
    await sc.addInitScript(initScript, { fixed, storage: selfSvc ? job.ref_storage || {} : job.svc_storage || {}, theme, hide: selfSvc ? job.ref_hide || [] : job.svc_hide || [] })
    if (data && !selfSvc) {
      await sc.route(job.api_pattern || '**/api/**', async (route) => {
        const req = route.request()
        let r
        try { r = await data.handle(req.method(), req.url(), variant) } catch (e) { r = { status: 500, json: { detail: String(e.message || e).slice(0, 200) } } }
        if (r && r.sse) return route.fulfill({ status: 200, headers: { 'content-type': 'text/event-stream' }, body: r.body || ': vc\n\n' })
        if (r && typeof r.body === 'string' && r.json === undefined) return route.fulfill({ status: r.status || 200, body: r.body })
        return route.fulfill({ status: (r && r.status) || 200, contentType: 'application/json', body: JSON.stringify(r ? r.json ?? null : null) })
      })
    }
    const rp = await rc.newPage()
    const sp = await sc.newPage()
    const errs = []
    sp.on('pageerror', (e) => errs.push(e.message.slice(0, 160)))

    for (const s of scenarios) {
      const id = String(s.id || 'scenario').replace(/[^A-Za-z0-9_-]/g, '_').slice(0, 60)
      variant = s.variant || null
      const notes = []
      errs.length = 0
      await open(rp, refUrl(s.ref), s.ref_wait || s.wait, [...(s.steps || []), ...(s.ref_steps || [])], notes, 'эталон')
      await open(sp, svcUrl(s.svc ?? s.ref), s.svc_wait || s.wait, [...(s.steps || []), ...(s.svc_steps || [])], notes, 'сервис')

      const els = [...globalEls, ...(Array.isArray(s.elements) ? s.elements : [])].map((e) => (typeof e === 'string' ? { ref: e, svc: e } : { name: e.name, ref: e.ref, svc: e.svc || e.ref })).filter((e) => e.ref)
      const autoN = Math.min(Number(s.auto_elements || 0), 40)
      if (autoN > 0) for (const region of [].concat(s.region || [])) for (const k of await collectKeys(rp, region, autoN, MODIFIERS)) els.push({ ref: k, svc: k })
      const seen = new Set()
      const elements = els.filter((e) => { const key = `${e.ref}|${e.svc}`; if (seen.has(key)) return false; seen.add(key); return true })
      const missing = []
      const mismatches = []
      let found = 0
      for (const e of elements) {
        const rs = await styleOf(rp, e.ref, PROPS)
        if (!rs) continue
        found++
        const ss = await styleOf(sp, e.svc, PROPS)
        const label = e.name || (e.svc === e.ref ? e.ref : `${e.ref} ↔ ${e.svc}`)
        if (!ss) { missing.push(label); continue }
        const diffs = compareElement(rs, ss, PROPS, SIZE_TOL)
        if (diffs.length) mismatches.push({ element: label, diffs })
      }
      if (elements.length && !found) notes.push('в эталоне не найден ни один ключевой элемент — проверьте селекторы описания')
      const refCls = await pageClasses(rp, [].concat(s.region || [])[0])
      const svcCls = new Set(await pageClasses(sp, null))
      const classRatio = refCls.length ? refCls.filter((c) => svcCls.has(c)).length / refCls.length : null
      const [refPng, svcPng] = await Promise.all([rp.screenshot(), sp.screenshot()])
      const { ratio, diffPng } = await pixelDiff(tool, refPng, svcPng)
      const tag = `${id}__${theme}-${width}`
      const images = { ref: `png/${tag}-ref.png`, svc: `png/${tag}-svc.png`, diff: `png/${tag}-diff.png` }
      writeFileSync(join(OUT, images.ref), refPng)
      writeFileSync(join(OUT, images.svc), svcPng)
      writeFileSync(join(OUT, images.diff), diffPng)
      const pixelOk = !pixelApplied || ratio <= PIXEL_LIMIT
      const pass = pixelOk && missing.length === 0 && mismatches.length === 0 && (!elements.length || found > 0)
      results.push({ id: s.id || id, title: s.title || null, theme, width, pass, pixelRatio: Number(ratio.toFixed(4)), pixelApplied, classRatio: classRatio === null ? null : Number(classRatio.toFixed(3)), elements: found, missing, mismatches, notes, pageErrors: [...errs], images })
      process.stderr.write(`${pass ? 'OK  ' : 'FAIL'} ${tag} ${(ratio * 100).toFixed(2)}% нет ${missing.length}/${found} стили ${mismatches.length}\n`)
    }
    await rc.close(); await sc.close()
  }
}
await browser.close()

const failed = results.filter((r) => !r.pass)
const report = {
  now: NOW, pixelThreshold: PIXEL_LIMIT, sizeTolerance: SIZE_TOL, pixelApplied, properties: PROPS,
  service: job.self_check ? 'self-check' : job.service_dist ? `dist:${job.service_dist}` : serviceUrl,
  seconds: Math.round((Date.now() - started) / 1000), total: results.length, failed: failed.length,
  unmockedEndpoints: data ? [...data.unmocked].sort() : [], results,
}
writeFileSync(join(OUT, 'report.json'), JSON.stringify(report, null, 1))

const score = (r) => (r.pixelApplied ? r.pixelRatio : 0) + r.missing.length / Math.max(1, r.elements) + r.mismatches.length / 50
const short = (r) => {
  const miss = r.missing.slice(0, 3).join('; ')
  const m = r.mismatches[0]
  const st = m ? `; ${m.element}: ${m.diffs[0].prop} ${m.diffs[0].ref} → ${m.diffs[0].svc}` : ''
  const px = r.pixelApplied ? `${(r.pixelRatio * 100).toFixed(1)}%` : `${(r.pixelRatio * 100).toFixed(1)}% (справочно)`
  return `- ${r.id} ${r.theme}-${r.width}: ${px}, нет ${r.missing.length}/${r.elements}${miss ? ` (${miss})` : ''}, стили ${r.mismatches.length}${st}`
}
const head = [`${failed.length ? 'РАСХОЖДЕНИЯ' : 'СОВПАДАЕТ'}: ${results.length - failed.length}/${results.length} сценариев совпали с эталоном (порог ${(PIXEL_LIMIT * 100).toFixed(1)}% пикселей${pixelApplied ? '' : ' — не применяется: данные сервиса не подменены'}, допуск размеров ${SIZE_TOL} px)`]
const sorted = [...failed].sort((a, b) => score(b) - score(a))
writeFileSync(join(OUT, 'summary.txt'), [...head, ...sorted.map(short)].join('\n') + '\n')
let shown = sorted.slice(0, 20).map((r) => short(r).slice(0, 180))
const build = () => [...head, ...shown, ...(sorted.length > shown.length ? [`… ещё ${sorted.length - shown.length} сценариев — в отчёте сверки`] : [])].join('\n')
while (build().length > 1400 && shown.length) shown = shown.slice(0, -1)
finish(failed.length ? 1 : 0, build())
