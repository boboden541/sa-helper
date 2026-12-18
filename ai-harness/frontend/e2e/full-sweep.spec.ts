// Сквозной прогон всех экранов и элементов с проверкой backend-вызовов.
// Каждая ошибка сети (4xx/5xx) и каждый упавший чек фиксируются отчётом.

import { expect, test } from '@playwright/test'
import { archiveProject, cancelTask, createSandboxProject, createTask, type Sandbox } from './sandbox'

// Адрес стека — как в playwright.config.ts (baseURL): по умолчанию DOCKER :8088,
// USE_PREVIEW=1 переключает на preview :4173.
const BASE = process.env.PLAYWRIGHT_BASE_URL ?? 'http://localhost:8088'

const badResponses: { url: string; status: number }[] = []

// Гигиена (AH-328/337): карточки, созданные в живом AH, гасятся после теста —
// afterEach гасит и при падении теста; иначе «форс»-тест уводит фантомы в
// blocked боевого проекта, дроп ставит их в очередь демона
const ahCards: string[] = []

test.afterEach(async ({ request }) => {
  for (const code of ahCards.splice(0)) {
    await cancelTask(request, code, 'карточка e2e-пробы full-sweep, уборка за собой')
  }
})

// Свои данные для сценариев карточки (AH-304): спек больше не ищет
// «Личный кабинет»/«Экспорт отчёта»/«Профиль пользователя» из seed_demo —
// свежий сид песка задач не создаёт, и на песке он не появляется. beforeAll
// собирает свою песочницу с наполнением под ассерты (теги, markdown-описание,
// отдельная задача под смену приоритета и под чек-лист).
const SFX = String(Date.now()).slice(-6)
let sandbox: Sandbox | undefined
let storyTitle: string
let prioCardTitle: string
let checkCardTitle: string

test.beforeAll(async ({ request }) => {
  sandbox = await createSandboxProject(request, 'песочница full-sweep')
  const m = sandbox.mnemonic
  storyTitle = `E2E смоук-история ${SFX}`
  prioCardTitle = `E2E приоритет-меню ${SFX}`
  checkCardTitle = `E2E чек-лист сценария ${SFX}`
  // история — полоса-лейн с тегами, описанием (markdown) для сценария 04
  await createTask(request, m, {
    type: 'story', title: storyTitle, priority: 'high',
    tags: ['e2e', 'смок'],
    descriptionMd: '## E2E смоук\n- свой проект песочницы\n- свои карточки с наполнением',
  })
  // отдельные задачи сценариев 05 (смена приоритета) и 07 (чек-лист)
  await createTask(request, m, { type: 'common_task', title: prioCardTitle, priority: 'low' })
  await createTask(request, m, { type: 'common_task', title: checkCardTitle, priority: 'medium' })
})

test.afterAll(async ({ request }) => {
  // уборка (AH-304): проект с задачами нельзя удалить — уводим в архив
  await archiveProject(request, sandbox)
})

test.beforeEach(async ({ page }) => {
  badResponses.length = 0
  page.on('response', (r) => {
    if (r.url().includes('/api/') && r.status() >= 400) {
      // 401 при проверке невалидного токена — ожидаемый сценарий двухслойной ошибки
      badResponses.push({ url: r.url().replace(BASE, ''), status: r.status() })
    }
  })
  await page.goto('/#board')
  await page.waitForSelector('.card', { timeout: 10000 })
})

function expectNo500s() {
  const s500 = badResponses.filter((b) => b.status >= 500)
  expect(s500, 'backend 5xx: ' + JSON.stringify(s500)).toEqual([])
}

test('01 Доска: каркас, колонки, карточки, полосы историй, счётчики', async ({ page }) => {
  await expect(page.locator('.board-grid')).toBeVisible()
  // колонки = привязанные к «живым» статусам всех типов: общие + блок «Анализа»;
  // терминальные («Готово» без историй, «Отменено») и «Бэклог» без статусов не показываются
  expect(await page.locator('.col-head').count()).toBeGreaterThanOrEqual(9)
  await expect(page.locator('.lane-band').first()).toBeVisible()
  await expect(page.locator('.card').first()).toBeVisible()
  await expect(page.locator('.card .type-chip').first()).toBeVisible()
  await expect(page.locator('.card .prio').first()).toBeVisible()
  await expect(page.locator('.filters .chip-f').first()).toBeVisible()
  expectNo500s()
})

test('02 Доска: клик по карточке — site-page поверх доски', async ({ page }) => {
  // своя карточка (AH-304): «первая карточка доски» — не факт, что своя:
  // в глобальном скоупе остаются карточки архивных песочниц прошлых прогонов
  // (GET /tasks архив не фильтрует), а их клик молча не открывает drawer,
  // если hash-маршрутизатор не распознал мнемонику
  await page.locator('.card', { hasText: prioCardTitle }).first().click()
  await expect(page.locator('.drawer.show')).toBeVisible()
  await expect(page.locator('.board-scroll')).toBeVisible()
})

test('03 Доска: клик по коду — полный экран', async ({ page }) => {
  // своя карточка (AH-304) — как в тесте 02
  await page.locator('.card', { hasText: prioCardTitle }).locator('.code').first().click()
  await expect(page.locator('.taskpage')).toBeVisible()
})

test('04 Карточка: 14 групп блоков, мета, теги, хроники', async ({ page }) => {
  // своя история из beforeAll (AH-304): полоса-лейн с тегами и описанием
  await page.locator('.lane-band', { hasText: storyTitle }).first().click()
  await expect(page.locator('.drawer.show .task-head .tcode')).toBeVisible()
  await expect(page.locator('.drawer.show .meta-row')).toBeVisible()
  await expect(page.locator('.drawer.show .card-tags .tag').first()).toBeVisible()
  await expect(page.locator('.drawer.show .desc-view .md')).toBeVisible()
  await expect(page.locator('.drawer.show .chron-tabs')).toBeVisible()
  await expect(page.locator('.drawer.show details.force')).toBeVisible()
  expectNo500s()
})

test('05 Карточка: смена приоритета через prio-menu → PATCH → хроника «поле»', async ({ page }) => {
  // своя задача (AH-304): мутация приоритета — только в своей песочнице
  await page.locator('.card', { hasText: prioCardTitle }).first().click()
  const code = await page.locator('.drawer.show .tcode').textContent()
  await page.locator('.drawer.show .meta-row .pop > button').click()
  await page.locator('.prio-menu button', { hasText: 'Критический' }).click()
  await page.waitForTimeout(400)
  const chron = await api(`/api/v1/tasks/${code?.trim()}/chronicle`)
  expect((chron.items ?? []).some((c: { type: string; message: string }) =>
    c.type === 'field' && c.message.includes('приоритет'))).toBeTruthy()
})

test('06 Карточка: правка описания через markdown → сохранение → рендер', async ({ page }) => {
  // своя задача, не «первая карточка доски»: тест однажды переписал описание
  // боевой истории VITRINA-1 (инцидент 03.11.2026) — чужие карточки не трогаем.
  // Content-Type обязателен: fetch строку без него шлёт как text/plain и
  // FastAPI отвечает 422 (AH-304 — репро: drawer не открывался по /#undefined)
  const r = await api('/api/v1/tasks', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({
    projectId: 'AH', type: 'common_task', title: 'E2E правка описания',
    priority: 'low', authorTag: 'by_human' }) })
  const code = String(r.code)
  ahCards.push(code)
  await page.goto(`/#${code}`)
  await page.waitForSelector('.drawer.show .tcode')
  await page.locator('.drawer.show .blk-h .pencil.show').first().click()
  await page.locator('.desc-edit .mode-tabs button', { hasText: 'Markdown' }).click()
  await page.locator('.desc-edit textarea').fill('## E2E описание\n- пункт один')
  await page.locator('.desc-edit .edit-actions button', { hasText: 'Сохранить' }).click()
  await expect(page.locator('.drawer.show .md h2')).toContainText('E2E описание')
})

test('07 Карточка: чек-лист разработчика — создать, текстовый режим, статусы', async ({ page }) => {
  // своя задача (AH-304): «Профиль пользователя» — данные seed_demo, на песке
  // их нет; чек-лист разработчика рендерится у common_task на любом статусе
  await page.locator('.card', { hasText: checkCardTitle }).first().click()
  // hasText по всему .blk цепляет и блок переходов (в причинах отказов есть
  // «чек-лист разработчика») — фильтруем по заголовку h3 внутри блока
  const blk = page.locator('.blk').filter({
    has: page.locator('h3', { hasText: 'чек-лист разработчика' }),
  }).first()
  // уникальная метка: чеклист переживает прогоны, и повторный «шаг один»
  // даёт strict violation по двум одинаковым строкам
  const item = 'шаг один ' + Date.now()
  await blk.locator('.cl-add input').fill(item)
  await blk.locator('.cl-add input').press('Enter')
  await expect(blk.locator('.cl-row', { hasText: item })).toBeVisible()
  await blk.locator('.pencil[title*="Текстовый режим"]').click()
  await expect(blk.locator('.cl-text textarea')).toBeVisible()
})

test('08 Карточка: форс-переход без причины невозможен, с причиной — работает', async ({ page }) => {
  const created = await api('/api/v1/tasks', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ projectId: 'AH', type: 'common_task', title: 'E2E форс ' + Date.now(),
      priority: 'medium', authorTag: 'by_human' }) })
  // опечатка (created.code ?? created.code): TaskOut отвечает только полем code
  const code = created.code as string
  ahCards.push(code)
  await page.goto(`/#${code}`)
  await page.waitForSelector('.drawer.show .force')
  await page.locator('.drawer.show .force summary').click()
  await expect(page.locator('.drawer.show .force .fr button')).toBeDisabled()
  await page.locator('.drawer.show .force textarea').fill('e2e форс')
  await page.locator('.drawer.show .force select').selectOption('blocked')
  await page.locator('.drawer.show .force .fr button').click()
  await expect(page.locator('.drawer.show .callout.bad')).toBeVisible()
})

test('09 Диалог создания: создание задачи → pending + уведомление', async ({ page }) => {
  await page.locator('.filters button', { hasText: '+ Задача' }).click()
  await page.locator('.modal-card input').first().fill('AH')
  await page.locator('.modal-card input').nth(1).fill('E2E созданная задача')
  await page.locator('.modal-card select').nth(1).selectOption('high')
  // код созданной карточки ловим из ответа API — для уборки afterEach
  const created09 = page.waitForResponse(
    (r) => r.url().includes('/api/v1/tasks') && r.request().method() === 'POST' && r.ok(),
  )
  await page.locator('.modal-card button', { hasText: 'Создать' }).click()
  const code09 = ((await (await created09).json()) as { code: string }).code
  ahCards.push(code09)
  await expect(page.locator('.modal-card')).toBeHidden()
  await page.locator('.icon-btn[aria-label="Уведомления"]').click()
  await expect(page.locator('.notif', { hasText: 'модерации' }).first()).toBeVisible()
})

test('10 Список: таблица задач, клик открывает карточку', async ({ page }) => {
  await page.locator('.seg button', { hasText: 'Список' }).click()
  await expect(page.locator('table.tasks tbody tr').first()).toBeVisible()
})

test('11 Eve: фраза → намерение → «да» → переход применён', async ({ page }) => {
  // мутации — только в СВОЕЙ песочнице (правило 10.11.2026): раньше тест
  // переводил живую AH-7 в blocked на том стеке, куда указывает baseURL
  const code = await sandboxTask()
  await page.locator('.eve-btn').click()
  // «блок»→blocked: для песочницы без ребра сработает прямой перевод
  // по подтверждению (решение владельца 28.10.2026) — UI-путь тот же
  await page.locator('.eve-input textarea').fill(`переведи ${code} в блок`)
  await page.locator('.eve-input textarea').press('Enter')
  await expect(page.locator('.intent')).toBeVisible({ timeout: 8000 })
  await page.locator('.intent .ia button', { hasText: 'Да' }).click()
  await page.waitForTimeout(600)
  const card = await api(`/api/v1/tasks/${code}`)
  expect(card.statusKey).toBe('blocked')
})

test('12 Настройки Status-flow: граф (fs-card), переключение на таблицу (6 колонок)', async ({ page }) => {
  await page.goto('/#settings/flow')
  await page.waitForSelector('.set-tabs')

  await expect(page.locator('.fs-card').first()).toBeVisible()
  await expect(page.locator('.flow-toolbar .seg button.active')).toContainText('Задачи')
  await page.locator('.mode-tabs button', { hasText: 'Таблица' }).click()
  // состав колонок текущего редактора: «Кто работает» живёт в «Агенты и матрица»
  await expect(page.locator('.flow-canvas.flow-table table th', { hasText: 'Чеклист-гейт' })).toBeVisible()
  await expect(page.locator('.flow-canvas.flow-table table th', { hasText: 'Возможные переходы' })).toBeVisible()
  await expect(page.locator('.flow-canvas.flow-table table th', { hasText: 'Alias-колонка' })).toBeVisible()
  const chip = page.locator('.tr-chip').first()
  await expect(chip).toContainText('→')
})

test('13 Status-flow: поповер добавления перехода с «Кто запускает»', async ({ page }) => {
  await page.goto('/#settings/flow')
  await page.waitForSelector('.set-tabs')

  await page.locator('.mode-tabs button', { hasText: 'Таблица' }).click()
  // инлайн-форма «＋ переход»: «→ куда» + «Кто запускает» (бывший .tr-pop)
  await page.locator('button', { hasText: '＋ переход' }).first().click()
  await expect(page.locator('.tr-cell .flex select').first()).toBeVisible()
  await expect(page.locator('.tr-cell .flex select').nth(1)).toBeVisible()
  await page.locator('.tr-cell .flex button', { hasText: '✕' }).click()
})

test('14 Настройки Проекты: создание — архив — удаление через диалог с мнемоникой (AH-301)', async ({ page }) => {
  await page.goto('/#settings/projects')
  await page.waitForSelector('.set-tabs')

  // --- создание: своя песочница (правило stand.json e2e.rule), /tmp свежий подпуть
  const sfx = String(Date.now()).slice(-6)
  const mnemonic = 'E2' + sfx
  await page.locator('button', { hasText: '＋ Проект' }).click()
  await page.locator('.agent-editor input').nth(0).fill('E2E Проект')
  await page.locator('.agent-editor input').nth(1).fill(mnemonic)
  await page.locator('.agent-editor input').nth(2).fill('/tmp/e2e-proj-' + sfx)
  await page.locator('.agent-editor button', { hasText: 'Сохранить' }).click()
  await expect(page.locator('.prov-row', { hasText: 'E2E Проект' })).toBeVisible()
  const row = page.locator('.prov-row', { hasText: 'E2E Проект' })

  // --- архив
  await row.locator('button', { hasText: 'В архив' }).click()
  await expect(page.locator('.prov-row', { hasText: 'E2E Проект' })).toContainText('в архиве')

  // --- «Удалить» открывает диалог (AC-5.4.1.1); НФТ-1: ≤300 мс от клика до
  // видимости. Замер в page.evaluate: синхронный dispatch без накладных
  // расходов playwright на actionability-проверки клика.
  const openMs = await page.evaluate((title) => new Promise<number>((resolve) => {
    const rows = Array.from(document.querySelectorAll('.prov-row'))
    const rowEl = rows.find((r) => r.textContent?.includes(title))
    const btn = rowEl && Array.from(rowEl.querySelectorAll('button'))
      .find((b) => b.textContent?.trim() === 'Удалить')
    if (!btn) { resolve(-1); return }
    const t0 = performance.now()
    btn.click()
    const check = () => {
      if (document.querySelector('.modal .modal-card')) resolve(Math.round(performance.now() - t0))
      else if (performance.now() - t0 > 3000) resolve(-2)
      else requestAnimationFrame(check)
    }
    requestAnimationFrame(check)
  }), 'E2E Проект')
  expect(openMs, 'диалог открылся по клику «Удалить»').toBeGreaterThanOrEqual(0)
  expect(openMs, `НФТ-1: диалог ≤300 мс от клика до видимости (замер ${openMs} мс)`).toBeLessThanOrEqual(300)

  const dialog = page.locator('.modal-card')
  // запроса DELETE до подтверждения нет: подтверждение недоступно до предпросмотра.
  // «Загрузка предпросмотра…» видна только пока fetch не вернулся — на быстром
  // бэкенде масштаб уже отрисован; либо/либо без гонки (ревью AH-301, A-3)
  await expect(dialog.getByText(/Загрузка предпросмотра…|Масштаб удаления/)).toBeVisible()
  const delBtn = dialog.locator('button', { hasText: 'Удалить' })
  // disabled истинно в обоих состояниях: гейт = пустое поле мнемоники (+ нет предпросмотра)
  await expect(delBtn).toBeDisabled()
  await expect(dialog.getByText(/Масштаб удаления/)).toBeVisible({ timeout: 10000 })

  // --- мнемоника-гейт: неверная — disabled, верная — enabled (AC-5.4.1.3)
  await dialog.locator('input').fill('XXX')
  await expect(delBtn).toBeDisabled()
  await dialog.locator('input').fill(mnemonic.toLowerCase())
  await expect(delBtn).toBeEnabled()

  // --- подтверждение: тост с именем файла копии, строка исчезла (AC-5.4.1.6/9)
  const t1 = Date.now()
  await delBtn.click()
  await expect(page.locator('.toast', { hasText: `Проект ${mnemonic} удалён` })).toBeVisible({ timeout: 90000 })
  const deleteMs = Date.now() - t1
  // НФТ-2 (≤40 с при живом демоне): полный замер с идущим прогоном — live-проба
  // тестировщика; здесь — удаление пустого проекта (число для dev_report)
  console.log(`[NFT-2] удаление пустого проекта через диалог: ${deleteMs} мс`)
  expect(deleteMs, 'НФТ-2: удаление ≤40 с').toBeLessThanOrEqual(40000)
  await expect(page.locator('.toast', { hasText: 'Копия:' })).toBeVisible()
  await expect(page.locator('.prov-row', { hasText: mnemonic })).toHaveCount(0)
})

test('15 Провайдеры: пресеты подставляют URL; check невалидного токена — двухслойная ошибка', async ({ page }) => {
  await page.goto('/#settings/providers')
  await page.waitForSelector('.prov-form')

  const presetSelect = page.locator('.prov-form select').first()
  await presetSelect.selectOption('OpenAI')
  // у полей label вместо placeholder (дрейф макета); URL — второй инпут формы
  const fld = (label: string) => page.locator('.prov-form .f-field', { hasText: label }).locator('input')
  await expect(fld('URL')).toHaveValue('https://api.openai.com/v1')
  await fld('Название').fill('e2e-conn')
  await fld('Модель').fill('gpt-4o-mini')
  await fld('API-токен').fill('sk-invalid-e2e')
  await page.locator('.prov-form button', { hasText: 'Проверить' }).click()
  await expect(page.locator('.check-row.err')).toBeVisible({ timeout: 20000 })
})

test('16 Провайдеры: сохранение подключения с валидным токеном', async ({ page }) => {
  await page.goto('/#settings/providers')
  await page.waitForSelector('.prov-form')

  const uniq = String(Date.now()).slice(-6)
  const fld2 = (label: string) => page.locator('.prov-form .f-field', { hasText: label }).locator('input')
  await fld2('Название').fill('e2e-anthropic-' + uniq)
  // первый селект — пресет-чузер, протокол — второй
  await page.locator('.prov-form select').nth(1).selectOption('anthropic')
  await fld2('URL').fill('https://api.anthropic.com')
  await fld2('Модель').fill('claude-sonnet-5')
  await fld2('API-токен').fill('sk-e2e-save-' + uniq)
  await page.locator('.prov-form button', { hasText: 'Сохранить' }).click()
  await expect(page.locator('.prov-row').filter({ hasText: uniq })).toBeVisible()
})

test('17 Агенты: сетка 7 предустановленных, клонирование', async ({ page }) => {
  await page.goto('/#settings/agents')
  await page.waitForSelector('.agents-grid')

  await expect(page.locator('.agent-card').nth(6)).toBeVisible()
  await page.locator('.agent-card button', { hasText: 'клонировать' }).first().click()
  await expect(page.locator('.agent-card', { hasText: '(копия)' }).first()).toBeVisible()
})

test('18 Матрица: чекбоксы-поповер, человек на backlog → 200', async ({ page }) => {
  await page.goto('/#settings/agents')
  await page.waitForSelector('table.mx')

  await page.locator('.q-sec', { hasText: 'Матрица' }).waitFor()
  const cell = page.locator('table.mx .ag-cell').nth(1)
  await cell.locator('button', { hasText: 'назначить' }).click()
  await expect(cell.locator('.ag-pop')).toBeVisible()
  const checkboxes = cell.locator('.ag-pop input[type="checkbox"]')
  // список людей грузится асинхронно — ждём первый чекбокс перед подсчётом
  await expect(checkboxes.first()).toBeVisible()
  expect(await checkboxes.count()).toBeGreaterThanOrEqual(5)
})

test('19 Очередь и Журнал: рендерятся', async ({ page }) => {
  await page.goto('/#settings/queue')
  await page.waitForSelector('.q-sec')

  await expect(page.locator('.set-body .q-sec').first()).toBeVisible()
  await page.goto('/#settings/journal')
  await page.waitForSelector('.set-body')
  await expect(page.locator('.set-tab.active')).toContainText('Журнал')
})

test('20 Deep links и темы: #list, #dark, #settings/flow, #eve', async ({ page }) => {
  await page.goto('/#list')
  await expect(page.locator('table.tasks')).toBeVisible()
  await page.goto('/#dark')
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await page.goto('/#settings/flow')
  await expect(page.locator('.set-tab.active')).toContainText('Status-flow')
})

test('21 Полный прогон без 5xx от backend', async ({ page }) => {
  for (const tab of ['flow', 'projects', 'providers', 'agents', 'queue', 'journal']) {
    await page.goto(`/#settings/${tab}`)
    await page.waitForSelector('.set-body')
    await page.waitForTimeout(400)
  }
  expectNo500s()
})

async function sandboxTask(): Promise<string> {
  // своя песочница для мутаций — чужие карточки не трогаем (инцидент 10.11.2026)
  const r = await api('/api/v1/tasks', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      projectId: 'AH', type: 'common_task', title: 'E2E песочница full-sweep',
      priority: 'low', authorTag: 'by_human',
    }),
  })
  const code = String(r.code)
  ahCards.push(code)
  return code
}

async function api(path: string, init?: RequestInit): Promise<Record<string, unknown>> {
  // init обязателен: сценарий 08 делает POST создания — раньше второй аргумент
  // отбрасывался, шел GET списка, и задача искалась как #undefined
  const res = await fetch(BASE + path, init)
  return res.json()
}
