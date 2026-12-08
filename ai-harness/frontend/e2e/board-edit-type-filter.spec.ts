// AH-188 (T2 истории AH-185): в «Правке доски» — только колонки статусов
// выбранного типа (включая терминальные), колонки без привязок — только при
// «Все». Режим просмотра не меняется: терминальных колонок там нет.
// AC-T2-1..4 плана §6 T2 (sa_documentation/AH/AH-185/plan.md).
//
// Оракулы — из API, не хардкод: /api/v1/all-statuses (привязка статусов к
// колонкам + терминальность) и /api/v1/alias-columns (все колонки доски).
// Мутаций нет — только чтение DOM и API: правило песочницы
// (full-sweep.spec.ts:285) не задействовано.
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

const BASE = process.env.PLAYWRIGHT_BASE_URL ?? 'http://localhost:8088'

interface Col { id: string; label: string; color: string; position: number }
interface StatusMeta { key: string; label: string; terminal: boolean; aliasColumnId: string }
interface TypeStatuses { type: string; typeLabel: string; statuses: StatusMeta[] }

async function aliasColumns(request: APIRequestContext): Promise<Col[]> {
  const res = await request.get(`${BASE}/api/v1/alias-columns`)
  expect(res.ok()).toBeTruthy()
  return (await res.json()) as Col[]
}

async function allStatuses(request: APIRequestContext): Promise<TypeStatuses[]> {
  const res = await request.get(`${BASE}/api/v1/all-statuses`)
  expect(res.ok()).toBeTruthy()
  return (await res.json()) as TypeStatuses[]
}

// колонки типа: уникальные aliasColumnId его статусов — терминальные тоже
// входят (в правке «Готово»/«Отменено» двигать можно, boardModel.ts columnsForEdit)
function typeColumns(statuses: TypeStatuses[], type: string): string[] {
  const t = statuses.find((x) => x.type === type)
  return [...new Set((t?.statuses ?? []).map((s) => s.aliasColumnId).filter(Boolean))]
}

// колонки типа без терминальных — как рисует режим просмотра (columnsForTypes)
function nonTerminalColumns(statuses: TypeStatuses[], type: string): string[] {
  const t = statuses.find((x) => x.type === type)
  return [...new Set(
    (t?.statuses ?? []).filter((s) => !s.terminal).map((s) => s.aliasColumnId).filter(Boolean),
  )]
}

// подписи колонок по id (порядок не важен — проверяется состав)
function labelsOf(columns: Col[], ids: string[]): string[] {
  return ids
    .map((id) => columns.find((c) => c.id === id)?.label ?? `?${id}`)
    .filter((l) => !l.startsWith('?'))
}

// подписи заголовков доски: в правке — input.colh-name, в просмотре — <b>
// (паттерн column-dnd.spec.ts:28-38); ghost-заглушка новой колонки не считается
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

async function openBoard(page: Page): Promise<void> {
  await page.goto(`${BASE}/#board`)
  await expect(page.locator('.board-grid').first()).toBeVisible()
}

async function pickType(page: Page, label: string): Promise<void> {
  await page.locator('.filters .chip-f', { hasText: label }).click()
}

async function toggleEdit(page: Page): Promise<void> {
  await page.locator('.filters button', { hasText: '✎ Правка доски' }).click()
}

test('ac_t2_1: правка+«Анализ» — .col-head.edit = уникальным колонкам analyse_task из API и не всей доске', async ({ page, request }) => {
  const cols = await aliasColumns(request)
  const st = await allStatuses(request)
  const analyse = typeColumns(st, 'analyse_task')
  const analyseView = nonTerminalColumns(st, 'analyse_task')

  await openBoard(page)
  await pickType(page, 'Анализ')
  // реестр загружен: в просмотре уже видны только нетерминальные колонки типа
  await expect(page.locator('.board-grid .col-head')).toHaveCount(analyseView.length)
  await toggleEdit(page)
  // в правке терминальные входят: счёт = уникальным aliasColumnId типа
  await expect(page.locator('.col-head.edit')).toHaveCount(analyse.length)
  // и это не вся доска (на стенде 11 ≠ 18; числа из API, не хардкод)
  expect(analyse.length).not.toBe(cols.length)
})

test('ac_t2_2: правка+«Все» — .col-head.edit = всем колонкам /alias-columns', async ({ page, request }) => {
  const cols = await aliasColumns(request)
  await openBoard(page)
  await pickType(page, 'Все')
  await toggleEdit(page)
  await expect(page.locator('.col-head.edit')).toHaveCount(cols.length)
})

test('ac_t2_3: правка+«Баги» — есть «Отменено» и «Готово», нет «Дебаты» и «Аудит кода»', async ({ page, request }) => {
  const st = await allStatuses(request)
  const bug = typeColumns(st, 'bug')

  await openBoard(page)
  await pickType(page, 'Баги')
  await toggleEdit(page)
  await expect(page.locator('.col-head.edit')).toHaveCount(bug.length)
  const labels = await headLabels(page)
  expect(labels, 'терминальные колонки бага видны в правке').toEqual(expect.arrayContaining(['Отменено', 'Готово']))
  expect(labels, 'чужие колонки «Анализ» в правке бага не видны').not.toEqual(expect.arrayContaining(['Дебаты', 'Аудит кода']))
})

test('ac_t2_4: просмотр+«Анализ» — терминальных колонок нет, правка не изменила просмотр', async ({ page, request }) => {
  const st = await allStatuses(request)
  const cols = await aliasColumns(request)
  const view = nonTerminalColumns(st, 'analyse_task')
  const terminalLabels = labelsOf(cols, typeColumns(st, 'analyse_task'))
    .filter((l) => !labelsOf(cols, view).includes(l))

  await openBoard(page)
  await pickType(page, 'Анализ')
  // правка выключена: заголовков правки нет, счёт — нетерминальные колонки типа
  expect(await page.locator('.col-head.edit').count()).toBe(0)
  await expect(page.locator('.board-grid .col-head')).toHaveCount(view.length)
  const labels = await headLabels(page)
  expect(labels, `терминальных колонок (${terminalLabels.join(', ')}) в просмотре нет`)
    .not.toEqual(expect.arrayContaining(terminalLabels))
})
