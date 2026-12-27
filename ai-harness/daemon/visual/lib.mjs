// Общие части визуальной сверки (СТ FNR-22 4.3.2): браузер, статика, данные эталона,
// вычисленные стили, попиксельная разница. Без внешних зависимостей, кроме playwright:
// пиксели сравниваются в самом браузере (canvas), алгоритм цветовой разницы — как у pixelmatch.
import { execFileSync } from 'node:child_process'
import { existsSync, readFileSync, statSync } from 'node:fs'
import { createServer } from 'node:http'
import { createRequire } from 'node:module'
import { dirname, extname, join, normalize } from 'node:path'
import { pathToFileURL } from 'node:url'

const MAC_CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'

// Где взять playwright: VC_PLAYWRIGHT (каталог пакета) > локальные пакеты > глобальные
// (в образе демона — npm install -g playwright@1.64.1). ESM не читает NODE_PATH, поэтому require.
export function loadChromium() {
  const req = createRequire(import.meta.url)
  const cands = [process.env.VC_PLAYWRIGHT, 'playwright-core', 'playwright'].filter(Boolean)
  try {
    const root = execFileSync('npm', ['root', '-g'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 15000 }).trim()
    if (root) cands.push(join(root, 'playwright-core'), join(root, 'playwright'))
  } catch { /* npm недоступен — только локальные варианты */ }
  for (const c of cands) {
    try {
      const m = req(c)
      if (m && m.chromium) return m.chromium
    } catch { /* следующий кандидат */ }
  }
  return null
}

export function launchOptions() {
  const opts = { headless: true, args: ['--font-render-hinting=none', '--disable-lcd-text', '--force-color-profile=srgb'] }
  if (process.env.VC_CHROME) opts.executablePath = process.env.VC_CHROME
  else if (process.platform === 'darwin' && existsSync(MAC_CHROME)) opts.executablePath = MAC_CHROME
  return opts
}

const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif', '.webp': 'image/webp', '.woff2': 'font/woff2', '.woff': 'font/woff', '.ttf': 'font/ttf', '.ico': 'image/x-icon' }

// Статика каталога с SPA-фолбэком: эталон и собранный фронтенд сервиса
export function serveDir(dir, fallback = 'index.html') {
  const root = normalize(dir)
  const server = createServer((req, res) => {
    let path
    try { path = decodeURIComponent(new URL(req.url, 'http://x').pathname) } catch { res.writeHead(400); return res.end() }
    let file = normalize(join(root, path))
    if (file !== root && !file.startsWith(root.endsWith('/') ? root : root + '/')) { res.writeHead(403); return res.end() }
    if (!existsSync(file) || statSync(file).isDirectory()) {
      const idx = join(file, 'index.html')
      file = existsSync(idx) ? idx : join(root, fallback)
    }
    if (!existsSync(file)) { res.writeHead(404); return res.end() }
    res.writeHead(200, { 'content-type': TYPES[extname(file).toLowerCase()] || 'application/octet-stream', 'cache-control': 'no-store' })
    res.end(readFileSync(file))
  })
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve({ url: `http://127.0.0.1:${server.address().port}`, close: () => server.close() })))
}

// Данные эталона для подмены ответов API сервиса:
//   .json — таблица {routes: [{method?, path? | pattern?, variant?, status?, json?, body?, sse?}], default?}
//   .mjs/.js — модуль с createHandler({now, root}) или default-функцией → {handle(method, url, variant), unmocked?}
export async function loadDataHandler(file, nowIso) {
  if (/\.(m?js)$/i.test(file)) {
    const mod = await import(pathToFileURL(file).href)
    const make = mod.createHandler || mod.default
    if (typeof make !== 'function') throw new Error('модуль данных эталона не экспортирует createHandler')
    const h = await make({ now: nowIso, root: dirname(file) })
    if (!h || typeof h.handle !== 'function') throw new Error('createHandler не вернул handle(method, url, variant)')
    return { handle: h.handle, unmocked: h.unmocked instanceof Set ? h.unmocked : new Set() }
  }
  const data = JSON.parse(readFileSync(file, 'utf8'))
  const routes = (Array.isArray(data) ? data : data.routes || []).map((r) => ({ ...r, re: r.pattern ? new RegExp(r.pattern) : null }))
  const fallback = Array.isArray(data) || !('default' in data) ? { status: 200, json: { items: [] } } : data.default
  const unmocked = new Set()
  const handle = (method, url, variant) => {
    const p = new URL(url).pathname
    for (const r of routes) {
      if (r.method && r.method.toUpperCase() !== method.toUpperCase()) continue
      if (r.variant && r.variant !== variant) continue
      if (r.path && r.path !== p) continue
      if (r.re && !r.re.test(p)) continue
      if (!r.path && !r.re) continue
      if (r.sse) return { sse: true, body: r.body || ': vc\n\n' }
      return { status: r.status || 200, json: r.json ?? null, body: r.body }
    }
    unmocked.add(`${method} ${p}`)
    if (!fallback) return { status: 404, json: { detail: 'нет в данных эталона' } }
    return { status: fallback.status || 200, json: fallback.json ?? null }
  }
  return { handle, unmocked }
}

export const DEFAULT_PROPS = ['font-family', 'font-size', 'font-weight', 'line-height', 'color', 'background-color', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left', 'border-top-left-radius']

// Стили первого видимого элемента по селектору (CSS, role=…, text=… — движки playwright)
export async function styleOf(page, sel, props) {
  try {
    return await page.locator(sel).evaluateAll((els, props) => {
      const el = els.find((e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 })
      if (!el) return null
      const cs = getComputedStyle(el)
      const r = el.getBoundingClientRect()
      const o = { w: Math.round(r.width), h: Math.round(r.height), text: (el.innerText || '').trim().slice(0, 40) }
      for (const p of props) o[p] = cs.getPropertyValue(p)
      if (o['font-family'] !== undefined) o['font-family'] = (o['font-family'] || '').split(',')[0].replace(/["']/g, '').trim()
      return o
    }, props)
  } catch {
    return null
  }
}

export function compareElement(ref, svc, props, sizeTol) {
  const diffs = []
  for (const p of props) if (ref[p] !== svc[p]) diffs.push({ prop: p, ref: ref[p], svc: svc[p] })
  if (Math.abs(ref.w - svc.w) > sizeTol) diffs.push({ prop: 'width', ref: `${ref.w}px`, svc: `${svc.w}px` })
  if (Math.abs(ref.h - svc.h) > sizeTol) diffs.push({ prop: 'height', ref: `${ref.h}px`, svc: `${svc.h}px` })
  return diffs
}

// Ключевые элементы из области эталона: по одному классу на элемент (классы эталона в сервисе)
export function collectKeys(page, region, limit, modifiers) {
  return page.evaluate(({ region, limit, mods }) => {
    const MOD = new Set(mods)
    const root = document.querySelector(region)
    if (!root) return []
    const vis = (el) => { const r = el.getBoundingClientRect(); return r.width >= 6 && r.height >= 6 && r.bottom > 0 && r.top < innerHeight && r.left < innerWidth }
    const out = []
    const used = new Set()
    for (const el of root.querySelectorAll('[class]')) {
      if (out.length >= limit) break
      if (!vis(el)) continue
      const cls = [...el.classList].find((c) => !MOD.has(c) && /^[a-z][a-z0-9_-]*$/i.test(c))
      if (!cls || used.has(cls)) continue
      used.add(cls)
      out.push(`${region} .${cls}`)
    }
    return out
  }, { region, limit, mods: modifiers }).catch(() => [])
}

export function pageClasses(page, region) {
  return page.evaluate((region) => {
    const root = (region && document.querySelector(region)) || document.body
    if (!root) return []
    const s = new Set()
    for (const el of [root, ...root.querySelectorAll('[class]')]) for (const c of el.classList || []) s.add(c)
    return [...s]
  }, region || null).catch(() => [])
}

// Доля отличающихся пикселей и карта разницы — в браузере (canvas); цветовая разница YIQ,
// порог как у pixelmatch (threshold 0.1). Область вне пересечения размеров — отличие.
export async function pixelDiff(page, pngA, pngB, threshold = 0.1) {
  const r = await page.evaluate(async ({ a, b, threshold }) => {
    const load = async (b64) => {
      const bin = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))
      return createImageBitmap(new Blob([bin], { type: 'image/png' }))
    }
    const [ia, ib] = await Promise.all([load(a), load(b)])
    const w = Math.min(ia.width, ib.width)
    const h = Math.min(ia.height, ib.height)
    const W = Math.max(ia.width, ib.width)
    const H = Math.max(ia.height, ib.height)
    const pixels = (img) => { const c = new OffscreenCanvas(w, h); const x = c.getContext('2d'); x.drawImage(img, 0, 0); return x.getImageData(0, 0, w, h).data }
    const da = pixels(ia)
    const db = pixels(ib)
    const out = new OffscreenCanvas(W, H)
    const ox = out.getContext('2d')
    ox.fillStyle = 'rgb(255,0,0)'
    ox.fillRect(0, 0, W, H)
    const od = ox.createImageData(w, h)
    const blend = (c, al) => 255 + (c - 255) * al
    const yy = (r, g, bl) => r * 0.29889531 + g * 0.58662247 + bl * 0.11448223
    const ii = (r, g, bl) => r * 0.59597799 - g * 0.2741761 - bl * 0.32180189
    const qq = (r, g, bl) => r * 0.21147017 - g * 0.52261711 + bl * 0.31114694
    const maxDelta = 35215 * threshold * threshold
    let diff = 0
    for (let k = 0; k < da.length; k += 4) {
      let r1 = da[k], g1 = da[k + 1], b1 = da[k + 2]
      let r2 = db[k], g2 = db[k + 1], b2 = db[k + 2]
      const a1 = da[k + 3] / 255
      const a2 = db[k + 3] / 255
      let delta = 0
      if (!(r1 === r2 && g1 === g2 && b1 === b2 && da[k + 3] === db[k + 3])) {
        if (a1 < 1) { r1 = blend(r1, a1); g1 = blend(g1, a1); b1 = blend(b1, a1) }
        if (a2 < 1) { r2 = blend(r2, a2); g2 = blend(g2, a2); b2 = blend(b2, a2) }
        const y = yy(r1, g1, b1) - yy(r2, g2, b2)
        const i = ii(r1, g1, b1) - ii(r2, g2, b2)
        const q = qq(r1, g1, b1) - qq(r2, g2, b2)
        delta = 0.5053 * y * y + 0.299 * i * i + 0.1957 * q * q
      }
      if (delta > maxDelta) {
        diff++
        od.data[k] = 255; od.data[k + 1] = 0; od.data[k + 2] = 0; od.data[k + 3] = 255
      } else {
        const v = 255 + (yy(r1, g1, b1) - 255) * 0.1
        od.data[k] = v; od.data[k + 1] = v; od.data[k + 2] = v; od.data[k + 3] = 255
      }
    }
    ox.putImageData(od, 0, 0)
    const blob = await out.convertToBlob({ type: 'image/png' })
    const buf = new Uint8Array(await blob.arrayBuffer())
    let s = ''
    for (let k = 0; k < buf.length; k += 0x8000) s += String.fromCharCode.apply(null, buf.subarray(k, k + 0x8000))
    return { ratio: (diff + (W * H - w * h)) / (W * H), png: btoa(s) }
  }, { a: pngA.toString('base64'), b: pngB.toString('base64'), threshold })
  return { ratio: r.ratio, diffPng: Buffer.from(r.png, 'base64') }
}
