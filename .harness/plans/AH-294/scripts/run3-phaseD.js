// AH-294 фаза D (прогон 3): №10 клик TQA-строки → Проекты, уведомление живёт; №11 клик TQA-1 → карточка, снято
const { chromium } = require('/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-294/ai-harness/frontend/node_modules/playwright');
const SHOTS = '/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/plans/AH-294/shots';
const BASE = 'http://host.docker.internal:21188';
let pass = 0, fail = 0; const results = [];
function check(id, desc, cond, detail = '') {
  if (cond) { pass++; results.push(`PASS ${id} ${desc}`); }
  else { fail++; results.push(`FAIL ${id} ${desc} :: ${detail}`); }
}
const badge = (p) => p.locator('.badge.num').innerText().catch(() => '0');
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('.warnbar', { timeout: 15000 });

  // №10: открыть колокольчик
  const badgeBefore = await badge(page);
  await page.locator('summary.icon-btn[aria-label="Уведомления"]').click();
  await page.waitForTimeout(400);
  let rows = await page.locator('.notif').allInnerTexts();
  console.log('BELL BEFORE:', JSON.stringify(rows.map(r => r.replace(/\n/g, ' | '))));
  const tqaRow = page.locator('.notif', { hasText: 'Путь проекта TQA недоступен' });
  check('D1', '№10 строка TQA с подписью «клик — открыть проекты»',
    (await tqaRow.count()) === 1 && (await tqaRow.innerText()).includes('клик — открыть проекты'),
    (await tqaRow.count().toString()));
  await page.screenshot({ path: `${SHOTS}/run3-d1-bell-open.png`, fullPage: true });
  await tqaRow.click();
  await page.waitForTimeout(600);
  check('D2', '№10 клик открыл вкладку «Проекты»', page.url().includes('#settings/projects'), page.url());
  // уведомление TQA ОСТАЛОСЬ
  await page.locator('summary.icon-btn[aria-label="Уведомления"]').click();
  await page.waitForTimeout(400);
  const badgeAfterTqa = await badge(page);
  const tqaStill = await page.locator('.notif', { hasText: 'Путь проекта TQA недоступен' }).count();
  check('D3', '№10 уведомление TQA осталось (счётчик не упал)', tqaStill === 1 && badgeAfterTqa === badgeBefore,
    `rows=${tqaStill} badge ${badgeBefore}→${badgeAfterTqa}`);
  await page.screenshot({ path: `${SHOTS}/run3-d2-after-project-click.png`, fullPage: true });
  await page.keyboard.press('Escape');
  await page.locator('body').click({ position: { x: 5, y: 300 } }); // закрыть поповер
  await page.waitForTimeout(300);

  // №11: клик строки задачи TQA-1
  await page.locator('summary.icon-btn[aria-label="Уведомления"]').click();
  await page.waitForTimeout(400);
  const taskRow = page.locator('.notif', { hasText: 'TQA-1' });
  check('D4', '№11 строка TQA-1 с подписью «клик — открыть задачу»',
    (await taskRow.count()) === 1 && (await taskRow.innerText()).includes('клик — открыть задачу'),
    (await taskRow.count().toString()));
  await taskRow.click();
  await page.waitForTimeout(700);
  check('D5', '№11 клик открыл карточку задачи TQA-1', page.url().includes('#TQA-1'), page.url());
  const cardText = await page.evaluate(() => document.body.textContent);
  check('D6', '№11 на карточке заголовок задачи', cardText.includes('Задача для проверки уведомления AH-294'), '');
  await page.screenshot({ path: `${SHOTS}/run3-d3-task-card.png`, fullPage: true });
  // уведомление снялось
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('.warnbar', { timeout: 15000 });
  await page.locator('summary.icon-btn[aria-label="Уведомления"]').click();
  await page.waitForTimeout(400);
  const badgeAfterTask = await badge(page);
  const taskStill = await page.locator('.notif', { hasText: 'TQA-1' }).count();
  check('D7', '№11 уведомление TQA-1 исчезло (счётчик упал)', taskStill === 0 && parseInt(badgeAfterTask) === parseInt(badgeBefore) - 1,
    `rows=${taskStill} badge ${badgeBefore}→${badgeAfterTask}`);
  const rowsFinal = await page.locator('.notif').allInnerTexts();
  console.log('BELL AFTER:', JSON.stringify(rowsFinal.map(r => r.replace(/\n/g, ' | '))));
  await page.screenshot({ path: `${SHOTS}/run3-d4-bell-final.png`, fullPage: true });

  console.log(`\n=== ${pass} PASS / ${fail} FAIL ===`);
  results.forEach(r => console.log(r));
  await browser.close();
})().catch(e => { console.error('SCRIPT ERROR:', e.message); process.exit(1); });
