// AH-294 фаза C (прогон 3): №8 — две плашки пути (TQA + TQB)
const { chromium } = require('/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-294/ai-harness/frontend/node_modules/playwright');
const SHOTS = '/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/plans/AH-294/shots';
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  await page.goto('http://host.docker.internal:21188', { waitUntil: 'networkidle' });
  await page.waitForSelector('.warnbar', { timeout: 15000 });
  await page.waitForTimeout(500);
  const bars = await page.locator('.warnbar').allInnerTexts();
  const pathBars = bars.filter(t => t.includes('Путь проекта недоступен'));
  console.log('ALL BARS:', bars.length, 'PATH BARS:', pathBars.length);
  pathBars.forEach((t, i) => console.log(`  [${i}] ${t.replace(/\n/g, ' | ')}`));
  console.log('CHECK C1 всего плашек ровно 2 (провайдерной нет):', bars.length === 2);
  console.log('CHECK C2 обе «Путь проекта недоступен»:', pathBars.length === 2);
  console.log('CHECK C3 TQA со своим названием:', pathBars.some(t => t.includes('Проект Тест AH-294 (TQA): Путь проекта TQA недоступен')));
  console.log('CHECK C4 TQB со своим названием:', pathBars.some(t => t.includes('Проект Второй AH-294 (TQB): Путь проекта TQB недоступен')));
  const body = await page.evaluate(() => document.body.textContent);
  console.log('CHECK C5 «приостановлен» нет:', !body.includes('приостановлен'));
  await page.screenshot({ path: `${SHOTS}/run3-c1-two-bars.png`, fullPage: true });
  await browser.close();
})().catch(e => { console.error('SCRIPT ERROR:', e.message); process.exit(1); });
