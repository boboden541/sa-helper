// AH-294 финальный раунд №7 (13.12), фаза B — №20.5 (AC-5.1.2.5) + №21 (AC-5.1.2.7).
// Предусловия (до запуска, bash): создан проект TQG «Вторая приёмка» (path=/tmp/ah294-fnl-тоже-нет)
// и задача в TQF (POST /api/v1/tasks — уведомление «ждёт модерации» с кодом задачи).
// Скрипт сам ждёт тик демона для TQG, затем проверяет две проектные плашки и клики.
const { chromium } = require('/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-294/ai-harness/frontend/node_modules/playwright');
const SHOTS = '/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/plans/AH-294/shots';
const BASE = 'http://host.docker.internal:21188';
let pass = 0, fail = 0; const results = [];
function check(id, desc, cond, detail = '') {
  if (cond) { pass++; results.push(`PASS ${id} ${desc}`); }
  else { fail++; results.push(`FAIL ${id} ${desc} :: ${detail}`); }
}
// бейдж появляется, когда загрузится список апрувов (subscribeApprovals → refresh
// асинхронно, гонка видна в фазе A: BADGE_BEFORE=0 при открытом уведомлении) —
// ждём элемент, как в run5-phaseB:12-15 (прошёл раунд №5), а не читаем сразу
const badge = async (p) => {
  // скоуп к колокольчику: после слияния AH-295 класс .badge.num есть и у строки проекта
  // (ProjectRow.tsx:121 — счётчик открытых уведомлений проекта), без скоупа строгий
  // режим Playwright бросает на нескольких совпадениях → catch → «0» (дефект прогона
  // 06:5x: функциональные проверки прошли, бейдж-чтения дали «0»)
  const sel = 'summary.icon-btn[aria-label="Уведомления"] .badge.num';
  await p.waitForSelector(sel, { timeout: 8000 }).catch(() => null);
  return await p.locator(sel).innerText().catch(() => '0');
};
const TASK_REF = process.env.TASK_REF || 'TQF-1';
// мнемоника второго проекта параметризована: TQG принадлежала удалённому проекту
// и не переиспользуется («Мнемоника TQG принадлежала удалённому проекту…») —
// пересоздана как TQH с тем же битым путём
const MNEM2 = process.env.MNEM2 || 'TQG';
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();

  // 1) ждём появления плашки второго проекта (тик ≤30s, опрос каждые 12s до 110s)
  let tqgSeen = false, waited = 0;
  while (waited <= 110) {
    await page.goto(BASE, { waitUntil: 'networkidle' });
    await page.waitForSelector('.warnbar', { timeout: 20000 }).catch(() => {});
    const texts = await page.locator('.warnbar').allInnerTexts().catch(() => []);
    if (texts.some(t => t.includes(MNEM2))) { tqgSeen = true; break; }
    await page.waitForTimeout(12000); waited += 12;
  }
  check('B1', `плашка ${MNEM2} появилась после создания (ожидание ~${waited}s)`, tqgSeen,
    `плашка ${MNEM2} не поднялась за 110s`);

  // 2) AC-5.1.2.5: две проектные плашки одновременно, каждая со своим названием
  const texts2 = await page.locator('.warnbar').allInnerTexts().catch(() => []);
  const nBars = texts2.length;
  const tqfBar = texts2.find(t => t.includes('TQF')) || '';
  const tqgBar = texts2.find(t => t.includes(MNEM2)) || '';
  check('B2a', `три плашки: провайдер + TQF + ${MNEM2}`, nBars === 3, `фактически ${nBars}: ${JSON.stringify(texts2)}`);
  check('B2b', 'плашка TQF со своим названием «Проект Финальная приёмка (TQF):»',
    tqfBar.includes('Проект Финальная приёмка (TQF):'), tqfBar);
  check('B2c', `плашка ${MNEM2} со своим названием «Проект Вторая приёмка (${MNEM2}):»`,
    tqgBar.includes(`Проект Вторая приёмка (${MNEM2}):`), tqgBar);
  const body = await page.evaluate(() => document.body.textContent);
  check('B2d', '«приостановлен» по-прежнему нет на экране', !body.includes('приостановлен'), '');
  await page.screenshot({ path: `${SHOTS}/run7-b1-two-bars.png`, fullPage: true });

  // 3) №21 (AC-5.1.2.7): колокольчик — 3 открытых уведомления (TQF-путь, TQG-путь, задача TQF-1)
  const badgeBefore = await badge(page);
  check('B3a', `бейдж «3» (TQF + ${MNEM2} + задача), факт «${badgeBefore}»`, badgeBefore === '3', badgeBefore);
  await page.locator('summary.icon-btn[aria-label="Уведомления"]').click();
  await page.waitForTimeout(400);
  const rows = await page.locator('.notif').allInnerTexts();
  const tqfNotif = page.locator('.notif', { hasText: 'Путь проекта TQF недоступен' });
  check('B3b', 'уведомление TQF-пути с подписью «клик — открыть проекты»',
    (await tqfNotif.count()) === 1 && (await tqfNotif.innerText()).includes('клик — открыть проекты'),
    JSON.stringify(rows.map(r => r.replace(/\n/g, ' | '))));

  // 3а) клик по уведомлению-ПРОЕКТУ → вкладка «Проекты», уведомление остаётся открытым
  await tqfNotif.click();
  await page.waitForTimeout(400);
  check('B4a', 'клик проектного уведомления открыл «Проекты»', page.url().includes('#settings/projects'), page.url());
  await page.screenshot({ path: `${SHOTS}/run7-b2-project-click.png`, fullPage: true });
  await page.locator('summary.icon-btn[aria-label="Уведомления"]').click();
  await page.waitForTimeout(400);
  const tqfStill = await page.locator('.notif', { hasText: 'Путь проекта TQF недоступен' }).count();
  const badgeMid = await badge(page);
  check('B4b', `проектное уведомление осталось открытым (бейдж «3», факт «${badgeMid}»)`,
    tqfStill === 1 && badgeMid === '3', `rows=${tqfStill} badge=${badgeMid}`);
  await page.locator('body').click({ position: { x: 5, y: 300 } }); // закрыть поповер
  await page.waitForTimeout(200);

  // 3б) клик по уведомлению-ЗАДАЧЕ → карточка задачи (как раньше, без регресса)
  await page.locator('summary.icon-btn[aria-label="Уведомления"]').click();
  await page.waitForTimeout(400);
  const taskRow = page.locator('.notif', { hasText: TASK_REF });
  check('B5a', `строка ${TASK_REF} с подписью «клик — открыть задачу»`,
    (await taskRow.count()) === 1 && (await taskRow.innerText()).includes('клик — открыть задачу'),
    (await taskRow.count()).toString());
  await taskRow.click();
  await page.waitForTimeout(400);
  check('B5b', `клик открыл карточку задачи ${TASK_REF}`, page.url().includes(`#${TASK_REF}`), page.url());
  const cardText = await page.evaluate(() => document.body.textContent);
  check('B5c', 'на карточке заголовок задачи «Задача клика AH-294 финал»', cardText.includes('Задача клика AH-294 финал'), '');
  await page.screenshot({ path: `${SHOTS}/run7-b3-task-card.png`, fullPage: true });
  // закрыть карточку задачи: drawer перекрывает шапку (TimeoutError прогона 06:5x) —
  // кнопка «Закрыть» карточки (TaskView.tsx:91) уводит на #board
  await page.locator('aside.drawer[aria-label="Карточка задачи"]').locator('button[aria-label="Закрыть"]').click();
  await page.waitForTimeout(300);
  await page.locator('summary.icon-btn[aria-label="Уведомления"]').click();
  await page.waitForTimeout(400);
  const badgeAfterTask = await badge(page);
  const taskStill = await page.locator('.notif', { hasText: TASK_REF }).count();
  check('B5d', `уведомление задачи снято после клика (бейдж «2», факт «${badgeAfterTask}»)`,
    taskStill === 0 && badgeAfterTask === '2', `rows=${taskStill} badge=${badgeAfterTask}`);

  console.log(`TOTAL pass=${pass} fail=${fail}`);
  results.forEach(r => console.log(r));
  await browser.close();
  process.exit(fail > 0 ? 1 : 0);
})().catch(e => { console.error('SCRIPT ERROR', e); process.exit(2); });
