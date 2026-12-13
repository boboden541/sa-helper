// AH-189 (T3 истории AH-185): перетаскивание колонок в «Правке доски».
// Протокол мыши — из dnd.spec.ts:21-36 (dnd-kit PointerSensor требует
// промежуточные pointermove с дистанцией ≥ 4px). Песочница (AC-T3-6):
// в beforeAll снимается слепок исходного порядка колонок, в afterAll каждой
// СВОЕЙ сдвинутой колонке PATCH-ом возвращается её position — мутации не
// оставляем в живой доске владельца (правило full-sweep.spec.ts:285-296).
//
// AH-304: файлы e2e гоняются ПАРАЛЛЕЛЬНО, и board-columns.spec двигает ту же
// первую тройку колонок — серверная сверка полного слепка orderById гонит оба
// файла (репро AH-304: AC-T3-1/2/3 и AC-T3-4 падали «Expected 2, Received 1»).
// Поэтому: (1) DnD этого файла живёт в ХВОСТЕ доски — последние колонки,
// вне зоны board-columns (его тройка — позиции 1..3); (2) слепок/восстановление
// и серверные ассерты — только по СВОИМ сдвинутым колонкам; (3) «панель не
// двигает колонки» проверяется по DOM страницы (чужие PATCH DOM не рисуют).
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { applyBoardScrollLeft, fitBoardInView } from './sandbox'

const BASE = process.env.PLAYWRIGHT_BASE_URL ?? 'http://localhost:8088'

interface Col { id: string; label: string; color: string; position: number }

// слепок исходного порядка — заполняется в beforeAll, используется в afterAll
let snapshot: Col[] = []
// колонки, сдвинутые ЭТИМ файлом (заполняется перед каждым drop)
const mutated: string[] = []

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
  expect(snapshot.length, 'колонок достаточно: хвостовой тройке есть куда встать и она не пересекается с первой тройкой board-columns').toBeGreaterThanOrEqual(6)
  // Дрейф песочницы e2e (AH-228): на живой доске может лежать колонка-сирота с
  // меткой существующей (вторая «Завершено», position 17, привязок нет) —
  // прежний хард-ассерт уникальности валил файл ДО браузерных шагов, и спек
  // не прогонялся вовсе. Спекам нужен детерминированный порядок первых трёх
  // колонок (id по data-col), а не уникальность меток всей доски: дубликаты
  // только предупреждаются, а idOf ниже отдаёт приоритет голове списка.
  const labels = snapshot.map((c) => c.label)
  const dupes = labels.filter((l, i) => labels.indexOf(l) !== i)
  if (dupes.length) {
    console.warn(`[sandbox] дубли меток колонок (дрейф песочницы e2e): ${[...new Set(dupes)].join(', ')}`)
  }
})

test.afterAll(async ({ request }) => {
  // вернуть исходные позиции ТОЛЬКО СВОИХ сдвинутых колонок (AH-304) и
  // сверить их со слепком
  const mine = [...new Set(mutated)]
  await restorePositions(request, mine)
})

// восстановление позиций своих колонок PATCH-ами по id (label обязателен в
// теле PATCH — схема AliasColumnIn: label: str, flow.py)
async function restorePositions(request: APIRequestContext, ids: string[]): Promise<void> {
  if (!ids.length) return
  const byId = new Map(snapshot.map((c) => [c.id, c]))
  for (const id of ids) {
    const c = byId.get(id)
    if (!c) continue
    const res = await request.patch(`${BASE}/api/v1/alias-columns/${id}`,
      { data: { label: c.label, position: c.position } })
    if (!res.ok()) throw new Error(`не вернуть позицию колонки ${c.label}: ${res.status()}`)
  }
  const restored = await orderById(request)
  expect(ids.map((id) => restored[id]), 'после прогона позиции своих колонок исходные')
    .toEqual(ids.map((id) => byId.get(id)!.position))
}

async function openEdit(page: Page): Promise<void> {
  // фильтр «Все» + «✎ Правка доски»
  await page.locator('.filters .chip-f', { hasText: 'Все' }).click()
  await page.locator('.filters button', { hasText: '✎ Правка доски' }).click()
  await expect(page.locator('.col-head.edit')).toHaveCount(snapshot.length)
}

// последние n колонок живого DOM правки — зона DnD ЭТОГО файла (AH-304):
// параллельный board-columns.spec двигает первую тройку, хвост не пересекается
async function tailCols(page: Page, n: number): Promise<string[]> {
  const cols = await headCols(page)
  expect(cols.length, 'в правке есть хвостовые колонки').toBeGreaterThan(n)
  return cols.slice(-n)
}

test('AC-T3-1/2/3: drag 1-й колонки на место 3-й меняет позиции и переживает reload и выход из правки', async ({ page }) => {
  await page.goto(`${BASE}/#board`)
  // «Правка доски» при фильтре «Все» показывает все колонки; тройка — ХВОСТ
  // доски (AH-304): сортировка модели доски (position, label). Перенесённая
  // получает position=N, соседние — N-2 и N-1 (AC-T3-1), N = snapshot.length
  await openEdit(page)
  const tail = [...snapshot]
    .sort((a, b) => a.position - b.position || a.label.localeCompare(b.label, 'ru'))
    .slice(-3)
  const N = snapshot.length
  const [l0, l1, l2] = tail.map((c) => c.label)
  const [i0, i1, i2] = tail.map((c) => c.id)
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
  // сдвинутая тройка известна до drop-а: восстановление в afterAll — по СВОИМ
  mutated.push(i0, i1, i2)
  await page.mouse.up()

  // AC-T3-1: сервер получил новые позиции — перенесённая = N, бывшие 2-я и 3-я = N-2 и N-1
  await expect.poll(async () => (await orderById(page.request))[i0], { timeout: 8000 }).toBe(N)
  const afterDrag = await orderById(page.request)
  expect(afterDrag[i1]).toBe(N - 2)
  expect(afterDrag[i2]).toBe(N - 1)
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
  // целевая колонка — хвост доски (AH-304): не зона DnD параллельных файлов
  const cols = await headCols(page)
  const targetId = cols[cols.length - 1]
  const target = page.locator(`.col-head.edit[data-col="${targetId}"]`)

  // клик по «статусы» открывает ColmapPanel и не двигает колонки — порядок
  // заголовков сверяем НА СТРАНИЦЕ (AH-304): чужие PATCH DOM не перерисовывают,
  // а свой drag/PATCH отразился бы в оптимистичном порядке сразу
  await target.locator('button.colh-map').click()
  await expect(page.locator('aside.colmap-panel')).toBeVisible()
  expect(await headCols(page), 'панель не двигает колонки').toEqual(cols)
  await page.locator('aside.colmap-panel .icon-btn').click()
  await expect(page.locator('aside.colmap-panel')).toHaveCount(0)

  // клик по «✕» вызывает window.confirm как сегодня; отменяем — колонка жива
  const dialogs: string[] = []
  page.on('dialog', (dialog) => {
    dialogs.push(dialog.message())
    void dialog.dismiss()
  })
  await target.locator('button.colh-x').click()
  await expect.poll(async () => dialogs.length, { timeout: 5000 }).toBeGreaterThan(0)
  expect(dialogs[0]).toContain('Удалить колонку')
  // отказ удаления: колонка жива, состав колонок не изменился, порядок на
  // странице прежний
  const after = await columns(page.request)
  expect(after.some((c) => c.id === targetId), 'колонка не удалена').toBeTruthy()
  expect(after.length, 'состав колонок не изменился').toBe(snapshot.length)
  expect(await headCols(page), 'отказ удаления не двигает колонки').toEqual(cols)
})

// AH-228: визуальная обратная связь DnD колонок. Все состояния проверяются по
// классам/атрибутам (план AH-228, риск 2: «живые» пиксельные величины —
// хрупкость e2e). Протокол мыши тот же, что выше (dnd-kit PointerSensor ≥ 4px).
// NB: id колонок берём из ЖИВОГО DOM после openEdit (хвостовые N заголовков),
// а не из слепка: ранние тесты файла мутируют порядок на сервере (откат —
// только в afterAll), слепок к этому моменту уже не соответствует доске.
test('AC-1/2/3: drag подсвечен и затеняет доску, оверлей следует за курсором, наклон — горизонталь на остановке', async ({ page }) => {
  await page.goto(`${BASE}/#board`)
  await openEdit(page)
  const [c0, c1] = await tailCols(page, 2)
  const first = page.locator(`.col-head.edit[data-col="${c0}"]`)
  const grab = first.locator('.colh-key')
  await first.scrollIntoViewIfNeeded()
  const sb = await grab.boundingBox()
  const start = { x: sb.x + sb.width / 2, y: sb.y + sb.height / 2 }
  await page.mouse.move(start.x, start.y)
  await page.mouse.down()
  await page.mouse.move(start.x + 10, start.y, { steps: 3 })

  // AC-1: маркер drag-состояния КОЛОНОК на body; исходник в сетке приглушён,
  // ровно один; карточный is-dragging не включён («is-col-» не матчится)
  await expect(page.locator('body')).toHaveClass(/is-col-dragging/)
  await expect(page.locator('body')).not.toHaveClass(/is-dragging/)
  await expect(page.locator('.col-head.edit.dragging')).toHaveCount(1)
  await expect(first).toHaveClass(/dragging/)

  // AC-2: оверлей-копия существует и соответствует захваченной колонке
  const overlay = page.locator('.col-overlay')
  await expect(overlay).toBeVisible()
  await expect(overlay).toHaveAttribute('data-col', c0)

  // AC-2: следует за курсором — сдвинули указатель на 180px, оверлей уехал с ним
  const before = await overlay.boundingBox()
  await page.mouse.move(start.x + 180, start.y, { steps: 8 })
  const afterBox = await overlay.boundingBox()
  expect(afterBox.x - before.x).toBeGreaterThan(120)

  // AC-3: движение вправо — наклон выставляется (по атрибуту, не пиксельно)
  for (let i = 0; i < 5; i++) await page.mouse.move(start.x + 200 + i * 24, start.y)
  await expect(overlay).not.toHaveAttribute('data-tilt', 'none', { timeout: 2000 })

  // AC-3: остановка курсора — горизонталь (скорость тает за кадры rAF)
  await expect(overlay).toHaveAttribute('data-tilt', 'none', { timeout: 3000 })
  await expect.poll(async () =>
    overlay.evaluate((el) => el.style.getPropertyValue('--tilt')), { timeout: 3000 },
  ).toBe('0deg')

  // drop в последнюю (живой порядок: предпоследняя → последняя = драг вправо,
  // позиция N): оверлей исчез, маркер снят, инвариант места
  const second = page.locator(`.col-head.edit[data-col="${c1}"]`)
  await second.scrollIntoViewIfNeeded()
  const tb = await second.boundingBox()
  await page.mouse.move(tb.x + tb.width / 2, tb.y + tb.height / 2, { steps: 4 })
  mutated.push(c0, c1)
  await page.mouse.up()
  await expect(overlay).toHaveCount(0)
  await expect(page.locator('body')).not.toHaveClass(/is-col-dragging/)
  await expect.poll(async () => (await orderById(page.request))[c0], { timeout: 8000 }).toBe(snapshot.length)
})

test('AC-4/AC-5: делиметр показывает место вставки, следует за курсором и drop встанет ровно в него', async ({ page }) => {
  await page.goto(`${BASE}/#board`)
  await openEdit(page)
  const [c0, c1, c2] = await tailCols(page, 3)
  const first = page.locator(`.col-head.edit[data-col="${c0}"]`)
  const second = page.locator(`.col-head.edit[data-col="${c1}"]`)
  const third = page.locator(`.col-head.edit[data-col="${c2}"]`)
  // доска под жест (AH-304, sandbox.ts fitBoardInView): беремся за .colh-key
  // правее сайдбара, третья колонка — в комфортной зоне окна. Прежние
  // scrollIntoViewIfNeeded ставили хвост вплотную к правому краю: у края
  // dnd-kit включал auto-scroll, доска уезжала из-под неподвижного указателя,
  // и делиметр вставал не над той колонкой (AC-4/5 «14 × "col-head edit"»)
  const geo = await fitBoardInView(page, `.col-head.edit[data-col="${c0}"] .colh-key`,
    `.col-head.edit[data-col="${c2}"]`)
  const sb = geo.source
  await page.mouse.move(sb.x + sb.width / 2, sb.y + sb.height / 2)
  await page.mouse.down()
  await page.mouse.move(sb.x + sb.width / 2 + 10, sb.y + sb.height / 2, { steps: 3 })

  // над захваченной колонкой делиметра нет (drop на себя — null)
  await expect(page.locator('.col-head.edit[class*="delim-"]')).toHaveCount(0)

  // курсор над второй: делиметр на её грани со стороны движения (тянем вправо
  // → правая грань цели: колонка встанет ПОСЛЕ неё), прежняя подсветка .over жива
  const tb2 = await second.boundingBox()
  await page.mouse.move(tb2.x + tb2.width / 2, tb2.y + tb2.height / 2, { steps: 6 })
  await expect(second).toHaveClass(/delim-right/)
  await expect(second).toHaveClass(/over/)
  await expect(first).not.toHaveClass(/delim-right/)
  await expect(page.locator('.col-head.edit[class*="delim-"]')).toHaveCount(1)

  // вне доски (левое поле, та же высота) — делиметр исчезает
  await page.mouse.move(4, sb.y + sb.height / 2, { steps: 6 })
  await expect(page.locator('.col-head.edit[class*="delim-"]')).toHaveCount(0)

  // укачивание от края: у левого поля dnd-kit успевает покрутить auto-scroll
  // влево — уводим указатель в нейтральную зону, возвращаем доску на
  // сохранённый scrollLeft и только потом читаем координаты третьей
  await page.mouse.move(600, sb.y + sb.height / 2, { steps: 4 })
  await applyBoardScrollLeft(page, geo.scrollLeft)

  // курсор над третьей — делиметр переехал за курсором
  const tb3 = await third.boundingBox()
  await page.mouse.move(tb3.x + tb3.width / 2, tb3.y + tb3.height / 2, { steps: 6 })
  await expect(third).toHaveClass(/delim-right/)
  await expect(second).not.toHaveClass(/delim-right/)

  // AC-5: drop — захваченная встаёт ровно в показанное место: тянем вправо →
  // после цели, позиция N (бывшие 2-я и 3-я — N-2 и N-1, как AC-T3-1)
  mutated.push(c0, c1, c2)
  await page.mouse.up()
  await expect.poll(async () => (await orderById(page.request))[c0], { timeout: 8000 }).toBe(snapshot.length)
  const afterDrop = await orderById(page.request)
  expect(afterDrop[c1]).toBe(snapshot.length - 2)
  expect(afterDrop[c2]).toBe(snapshot.length - 1)
})

test('AC-7: prefers-reduced-motion — drag/drop работает полностью, наклона нет', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${BASE}/#board`)
  await openEdit(page)
  const [c0, c1] = await tailCols(page, 2)
  const first = page.locator(`.col-head.edit[data-col="${c0}"]`)
  const second = page.locator(`.col-head.edit[data-col="${c1}"]`)
  const grab = first.locator('.colh-key')
  await first.scrollIntoViewIfNeeded()
  await second.scrollIntoViewIfNeeded()
  const sb = await grab.boundingBox()
  await page.mouse.move(sb.x + sb.width / 2, sb.y + sb.height / 2)
  await page.mouse.down()
  await page.mouse.move(sb.x + sb.width / 2 + 10, sb.y + sb.height / 2, { steps: 3 })

  // функциональность та же: маркер и оверлей на месте
  await expect(page.locator('body')).toHaveClass(/is-col-dragging/)
  const overlay = page.locator('.col-overlay')
  await expect(overlay).toBeVisible()

  // движение вправо — наклона нет вообще (matchMedia-гвард, AC-7)
  for (let i = 0; i < 5; i++) {
    await page.mouse.move(sb.x + sb.width / 2 + 30 + i * 24, sb.y + sb.height / 2)
  }
  await expect(overlay).toHaveAttribute('data-tilt', 'none')
  expect(await overlay.evaluate((el) => el.style.getPropertyValue('--tilt'))).toBe('0deg')

  // drop в последнюю — перестановка работает без потерь
  const tb = await second.boundingBox()
  await page.mouse.move(tb.x + tb.width / 2, tb.y + tb.height / 2, { steps: 4 })
  mutated.push(c0, c1)
  await page.mouse.up()
  await expect.poll(async () => (await orderById(page.request))[c0], { timeout: 8000 }).toBe(snapshot.length)
})
