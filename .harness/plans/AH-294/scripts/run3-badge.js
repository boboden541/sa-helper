const { chromium } = require('/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-294/ai-harness/frontend/node_modules/playwright');
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  await page.goto('http://host.docker.internal:21188', { waitUntil: 'networkidle' });
  await page.waitForTimeout(800);
  const badge = page.locator('summary[aria-label="Уведомления"] .badge.num');
  const cnt = await page.locator('.notif').count();
  console.log('badge text:', await badge.innerText().catch(() => 'NOT FOUND'), '| открытые уведомления API:', cnt);
  // сверка с API
  const api = await page.evaluate(async () => (await (await fetch('/api/v1/notifications')).json()).items.length);
  console.log('API open notifications:', api);
  await browser.close();
})().catch(e => { console.error('ERR:', e.message); process.exit(1); });
