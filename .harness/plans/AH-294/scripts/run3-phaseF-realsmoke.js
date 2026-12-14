// AH-294 фаза F (прогон 3): №16 real-smoke — :4173 свежий dist+живые данные, :8088 старый бандл (наблюдение)
const { chromium } = require('/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-294/ai-harness/frontend/node_modules/playwright');
const SHOTS = '/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/plans/AH-294/shots';
let pass = 0, fail = 0; const results = [];
function check(id, desc, cond, detail = '') {
  if (cond) { pass++; results.push(`PASS ${id} ${desc}`); }
  else { fail++; results.push(`FAIL ${id} ${desc} :: ${detail}`); }
}
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();

  // ===== :4173 свежий бандл + живые данные =====
  await page.goto('http://localhost:4173', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1000);
  const logo = page.locator('.logo, [class*="logo"]').first();
  const logoTitle = await logo.getAttribute('title').catch(() => null);
  console.log('штамп :4173 (title логотипа):', logoTitle);
  check('F1', '№16 штамп = HEAD ветки (1be1a5e)', (logoTitle || '').includes('1be1a5e'), String(logoTitle));
  await page.waitForSelector('.warnbar', { timeout: 15000 }).catch(() => {});
  const bars = await page.locator('.warnbar').allInnerTexts();
  console.log('БАРЫ :4173:', JSON.stringify(bars));
  const joined = bars.join('\n');
  check('F2', '№16 ровно 1 плашка (живое предупреждение TEST)', bars.length === 1, `count=${bars.length}`);
  check('F3', '№16 заголовок по типу «Путь проекта недоступен»', joined.includes('Путь проекта недоступен'), joined.slice(0,150));
  check('F4', '№16 название+мнемоника живого проекта', joined.includes('Проект Тестовый проект (TEST): Путь проекта TEST недоступен'), joined.slice(0,200));
  check('F5', '№16 «приостановлен» на плашках нет', !joined.includes('приостановлен'), '');
  const det = page.locator('.warnbar details');
  if (await det.count()) {
    await det.locator('summary').click();
    await page.waitForTimeout(200);
    const pre = await det.locator('pre').innerText();
    check('F6', '№16 техблок живой: деталь + реальное время проверки',
      pre.includes('Каталог не существует: /Users/rustam/Desktop/test_project') && /проверено\s+\d{2}\.\d{2},\s*\d{2}:\d{2}/.test(pre), pre);
  } else check('F6', '№16 техблок живой', false, 'details не найден');
  // колокольчик: открытых уведомлений на живом 0 — бейдж скрыт, поповер пуст
  const badgeCount = await page.locator('summary[aria-label="Уведомления"] .badge.num').count();
  check('F7', '№16 бейдж колокольчика скрыт (открытых уведомлений 0)', badgeCount === 0, `badges=${badgeCount}`);
  await page.locator('summary.icon-btn[aria-label="Уведомления"]').click();
  await page.waitForTimeout(400);
  const notifRows = await page.locator('.notif').count();
  check('F8', '№16 поповер колокольчика пуст', notifRows === 0, `rows=${notifRows}`);
  await page.screenshot({ path: `${SHOTS}/run3-f1-preview-4173.png`, fullPage: true });

  // ===== :8088 живой бандл (наблюдение, старый код) =====
  await page.goto('http://host.docker.internal:8088', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1200);
  const logo2 = page.locator('.logo, [class*="logo"]').first();
  const title2 = await logo2.getAttribute('title').catch(() => null);
  console.log('штамп :8088 (title логотипа):', title2);
  check('F9', '№16 :8088 штамп НЕ ветки AH-294 (старый бандл 11.12)', !(title2 || '').includes('1be1a5e'), String(title2));
  const bars2 = await page.locator('.warnbar').allInnerTexts().catch(() => []);
  console.log('БАРЫ :8088:', JSON.stringify(bars2));
  const body2 = await page.evaluate(() => document.body.textContent);
  console.log('«приостановлен» на :8088 встречается:', body2.includes('приостановлен'));
  await page.screenshot({ path: `${SHOTS}/run3-f2-live-8088.png`, fullPage: true });

  console.log(`\n=== ${pass} PASS / ${fail} FAIL ===`);
  results.forEach(r => console.log(r));
  await browser.close();
})().catch(e => { console.error('SCRIPT ERROR:', e.message); process.exit(1); });
