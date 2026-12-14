// AH-294 фаза E (прогон 3): №14 — пауза конвейера: красная точка, плашки от паузы не появились, возобновление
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
  page.on('dialog', d => { console.log('DIALOG:', d.message().split('\n')[0]); return d.accept(); });
  await page.goto('http://host.docker.internal:21188', { waitUntil: 'networkidle' });
  await page.waitForTimeout(800);
  const btn = page.locator('button.pipeline-btn');
  check('E1', 'рубильник конвейера найден', (await btn.count()) === 1, `count=${await btn.count()}`);
  const pausedBefore = await btn.getAttribute('class');
  check('E2', 'исходно конвейер НЕ на паузе', !(pausedBefore || '').includes('paused'), pausedBefore || '');
  const barsBefore = await page.locator('.warnbar').count();

  // Поставить на паузу
  await btn.click();
  await page.waitForTimeout(900);
  const clsAfter = (await btn.getAttribute('class')) || '';
  check('E3', '№14 после клика кнопка в состоянии паузы', clsAfter.includes('paused'), clsAfter);
  const dot = await btn.locator('.dot, .paused-dot, span').count();
  console.log('внутри кнопки элементов:', dot, '| классы:', clsAfter);
  await page.screenshot({ path: `${SHOTS}/run3-e1-paused.png`, fullPage: true });
  const barsDuring = await page.locator('.warnbar').count();
  const bodyTxt = await page.evaluate(() => document.body.textContent);
  check('E4', '№14 плашки от самой паузы НЕ появились', barsDuring <= barsBefore && !bodyTxt.includes('приостановлен'),
    `bars ${barsBefore}→${barsDuring}`);

  // Возобновить
  await btn.click();
  await page.waitForTimeout(900);
  const clsResume = (await btn.getAttribute('class')) || '';
  check('E5', '№14 повторный клик возобновил конвейер', !clsResume.includes('paused'), clsResume);
  await page.screenshot({ path: `${SHOTS}/run3-e2-resumed.png`, fullPage: true });

  console.log(`\n=== ${pass} PASS / ${fail} FAIL ===`);
  results.forEach(r => console.log(r));
  await browser.close();
})().catch(e => { console.error('SCRIPT ERROR:', e.message); process.exit(1); });
