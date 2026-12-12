// AH-294 фаза B2 (прогон 3): №7 UI-подтверждение после стабилизации
const { chromium } = require('/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-294/ai-harness/frontend/node_modules/playwright');
const SHOTS = '/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/plans/AH-294/shots';
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  await page.goto('http://host.docker.internal:21188', { waitUntil: 'networkidle' });
  await page.waitForSelector('.warnbar', { timeout: 15000 });
  await page.waitForTimeout(500);
  const barTexts = await page.locator('.warnbar').allInnerTexts();
  const joined = barTexts.join('\n');
  const body = await page.evaluate(() => document.body.textContent);
  console.log('BARS:', JSON.stringify(barTexts));
  console.log('CHECK B2 провайдерная плашка исчезла:', !joined.includes('ИИ-провайдер не подключён'));
  console.log('CHECK B3 плашка TQA осталась:', joined.includes('Путь проекта недоступен') && joined.includes('TQA'));
  console.log('CHECK приостановлен отсутствует:', !body.includes('приостановлен'));
  await page.screenshot({ path: `${SHOTS}/run3-b3-after-provider.png`, fullPage: true });
  await browser.close();
})().catch(e => { console.error('SCRIPT ERROR:', e.message); process.exit(1); });
