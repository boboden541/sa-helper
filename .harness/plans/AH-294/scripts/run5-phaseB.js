// AH-294 раунд 5 (13.12), фаза B — №18а шаг 3: контрольная проба механизма (missing→ok)
// ДО запуска: docker exec harness-ah294-daemon mkdir -p /tmp/ah294r3-missing (каталог пути TQA создан)
// Скрипт сам ждёт тик демона (≤30s + запас), перезагружая страницу; затем проверяет снятие.
const { chromium } = require('/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-294/ai-harness/frontend/node_modules/playwright');
const SHOTS = '/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/plans/AH-294/shots';
const BASE = 'http://host.docker.internal:21188';
let pass = 0, fail = 0; const results = [];
function check(id, desc, cond, detail = '') {
  if (cond) { pass++; results.push(`PASS ${id} ${desc}`); }
  else { fail++; results.push(`FAIL ${id} ${desc} :: ${detail}`); }
}
const badgeText = async (p) => {
  await p.waitForSelector('.badge.num', { timeout: 8000 }).catch(() => null);
  return await p.locator('.badge.num').innerText().catch(() => 'НЕТ');
};
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();

  // 0) стартовое состояние: плашки TQA+TQB, бейдж «2» (два открытых уведомления)
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('.warnbar', { timeout: 20000 });
  const badge0 = await badgeText(page);
  check('B0', `до пробы: бейдж «2» (TQA+TQB), факт «${badge0}»`, badge0 === '2', badge0);

  // 1) ждём исчезновения плашки TQA (тик ≤30s, опрос каждые 12s до 100s)
  let tqaGone = false, waited = 0;
  while (waited <= 100) {
    await page.goto(BASE, { waitUntil: 'networkidle' });
    await page.waitForSelector('.warnbar', { timeout: 20000 }).catch(() => {});
    const texts = await page.locator('.warnbar').allInnerTexts().catch(() => []);
    if (!texts.some(t => t.includes('TQA'))) { tqaGone = true; break; }
    await page.waitForTimeout(12000); waited += 12;
  }
  check('B1', `плашка пути TQA исчезла после mkdir (ожидание ~${waited}s)`, tqaGone,
    'плашка TQA не исчезла за 100s');
  await page.screenshot({ path: `${SHOTS}/run5-b1-after-mkdir.png`, fullPage: true });

  // 2) соседняя плашка TQB осталась
  const texts2 = await page.locator('.warnbar').allInnerTexts().catch(() => []);
  check('B2', 'плашка TQB осталась (не задета)', texts2.some(t => t.includes('TQB')), JSON.stringify(texts2));

  // 3) уведомление TQA снято ДЕМОНОМ: бейдж упал до «1»
  const badge1 = await badgeText(page);
  check('B3', `бейдж после снятия «1», факт «${badge1}»`, badge1 === '1', badge1);

  // 4) в колокольчике: TQA-уведомления нет, TQB есть
  await page.locator('summary.icon-btn[aria-label="Уведомления"]').click();
  await page.waitForTimeout(400);
  const rows = await page.locator('.notif').allInnerTexts();
  check('B4a', 'TQA-уведомление в колокольчике снято', !rows.some(r => r.includes('Путь проекта TQA недоступен')),
    JSON.stringify(rows.map(r => r.replace(/\n/g, ' | '))));
  check('B4b', 'TQB-уведомление осталось', rows.some(r => r.includes('Путь проекта TQB недоступен')), '');
  await page.screenshot({ path: `${SHOTS}/run5-b2-bell-after.png`, fullPage: true });

  console.log(`TOTAL pass=${pass} fail=${fail}`);
  results.forEach(r => console.log(r));
  await browser.close();
  process.exit(fail > 0 ? 1 : 0);
})().catch(e => { console.error('SCRIPT ERROR', e); process.exit(2); });
