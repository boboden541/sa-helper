const { chromium } = require('/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-294/ai-harness/frontend/node_modules/playwright');
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  await page.goto('http://localhost:4173', { waitUntil: 'networkidle' });
  await page.waitForTimeout(800);
  await page.locator('summary.icon-btn[aria-label="Уведомления"]').click();
  await page.waitForTimeout(400);
  const rows = await page.locator('.notif').allInnerTexts();
  console.log('ROWS:', JSON.stringify(rows));
  const html = await page.evaluate(() => {
    const el = document.querySelector('.notif');
    return el ? el.outerHTML.slice(0, 300) : 'none';
  });
  console.log('HTML:', html);
  await browser.close();
})().catch(e => { console.error('ERR:', e.message); process.exit(1); });
