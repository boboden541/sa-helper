// AH-294 фаза A (прогон 3): плашки №2,№3,№4,№5,№6 + наблюдения №13 + разведка колокольчика
const { chromium } = require('/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-294/ai-harness/frontend/node_modules/playwright');
const SHOTS = '/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/plans/AH-294/shots';
const BASE = 'http://host.docker.internal:21188';
let pass = 0, fail = 0; const results = [];
function check(id, desc, cond, detail = '') {
  if (cond) { pass++; results.push(`PASS ${id} ${desc}`); }
  else { fail++; results.push(`FAIL ${id} ${desc} :: ${detail}`); }
}
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('.warnbar', { timeout: 15000 });

  const bars = page.locator('.warnbar');
  const n = await bars.count();
  check('A0', 'ровно 2 плашки (провайдер + TQA; AH ушла после фикса пути)', n === 2, `фактически ${n}`);

  const texts = await bars.allInnerTexts();
  const full = texts.join('\n');

  // №2: заголовок и текст плашки пути
  const tqa = texts.find(t => t.includes('TQA')) || '';
  check('A1', '№2 заголовок «Путь проекта недоступен»', tqa.includes('Путь проекта недоступен'), tqa);
  check('A2', '№2 текст «Проект Тест AH-294 (TQA): Путь проекта TQA недоступен»',
    tqa.includes('Проект Тест AH-294 (TQA): Путь проекта TQA недоступен'), tqa);
  await page.screenshot({ path: `${SHOTS}/run3-a1-bars.png`, fullPage: true });

  // №3: «приостановлен» нет нигде на экране
  const body = await page.evaluate(() => document.body.textContent);
  check('A3', '№3 «приостановлен» отсутствует на экране', !body.includes('приостановлен'),
    body.includes('приостановлен') ? 'найдено слово' : '');

  // №4: техблок раскрытие/сворачивание
  const det = page.locator('.warnbar', { hasText: 'TQA' }).locator('details');
  const detCount = await det.count();
  check('A4a', '№4 блок «Технические детали» есть у плашки пути', detCount === 1, `details=${detCount}`);
  await det.locator('summary').click();
  await page.waitForTimeout(200);
  const preText = await det.locator('pre').innerText();
  check('A4b', '№4 деталь в техблоке', preText.includes('Каталог не существует: /tmp/ah294-missing'), preText);
  const timeMatch = preText.match(/проверено\s+(\d{2}\.\d{2},\s*\d{2}:\d{2})/);
  check('A4c', '№4 «проверено <дд.мм, чч:мм>» присутствует', !!timeMatch, preText);
  check('A4d', '№13 время свежее (20:0x-20:1x при текущем ~20:1x)', !!timeMatch && /20:0\d|20:1\d/.test(timeMatch[1]), timeMatch && timeMatch[1]);
  await page.screenshot({ path: `${SHOTS}/run3-a2-tech-open.png`, fullPage: true });
  await det.locator('summary').click();
  await page.waitForTimeout(200);
  const visibleAfter = await det.locator('pre').isVisible();
  check('A4e', '№4 повторный клик сворачивает блок', !visibleAfter, `visible=${visibleAfter}`);

  // №5: кнопка на плашке пути → Проекты
  await page.locator('.warnbar', { hasText: 'TQA' }).locator('button', { hasText: 'Перейти в настройки' }).click();
  await page.waitForTimeout(400);
  check('A5a', '№5 кнопка пути открывает вкладку «Проекты»', page.url().includes('#settings/projects'), page.url());
  const projVisible = await page.locator('h2, h3, [role="heading"], .tab-title').filter({ hasText: 'Проекты' }).first().isVisible().catch(() => false);
  check('A5b', '№5 заголовок «Проекты» виден', projVisible, 'not found');
  await page.screenshot({ path: `${SHOTS}/run3-a3-projects-tab.png`, fullPage: true });

  // №6: провайдерная плашка
  await page.goto(BASE + '#', { waitUntil: 'networkidle' });
  await page.waitForSelector('.warnbar', { timeout: 15000 });
  const bars2 = await page.locator('.warnbar').allInnerTexts();
  const prov = bars2.find(t => t.includes('ИИ-провайдер')) || '';
  check('A6a', '№6 заголовок «ИИ-провайдер не подключён»', prov.includes('ИИ-провайдер не подключён'), prov);
  check('A6b', '№6 текст «агенты конвейера не запустятся»', prov.includes('агенты конвейера не запустятся'), prov);
  const provDetails = await page.locator('.warnbar', { hasText: 'ИИ-провайдер' }).locator('details').count();
  check('A6c', '№6 у провайдерной плашки НЕТ техблока', provDetails === 0, `details=${provDetails}`);
  await page.locator('.warnbar', { hasText: 'ИИ-провайдер' }).locator('button', { hasText: 'Перейти в настройки' }).click();
  await page.waitForTimeout(400);
  check('A6d', '№6 кнопка провайдера открывает вкладку провайдеров', page.url().includes('#settings/providers'), page.url());
  const provTab = await page.locator('h2, h3, [role="heading"]').filter({ hasText: 'ровайдер' }).first().isVisible().catch(() => false);
  check('A6e', '№6 вкладка провайдеров видна', provTab, 'not found');
  await page.screenshot({ path: `${SHOTS}/run3-a4-providers-tab.png`, fullPage: true });

  // №13: у обеих плашек кнопка перехода есть
  await page.goto(BASE + '#', { waitUntil: 'networkidle' });
  await page.waitForSelector('.warnbar', { timeout: 15000 });
  const allBars = page.locator('.warnbar');
  const cnt = await allBars.count();
  let withBtn = 0;
  for (let i = 0; i < cnt; i++) {
    if (await allBars.nth(i).locator('button', { hasText: 'Перейти в настройки' }).count() === 1) withBtn++;
  }
  check('A13a', `№13 кнопка есть у каждой плашки (${withBtn}/${cnt})`, withBtn === cnt && cnt > 0, `${withBtn}/${cnt}`);
  // №13: нет висячего «проверено » без времени
  const body2 = await page.evaluate(() => document.body.textContent);
  check('A13b', '№13 нет висячего «проверено » без времени', !/проверено\s*[·—-]?\s*$/.test(body2.trim()) && !/проверено\s+\./.test(body2), '');

  // Разведка колокольчика (№10-подготовка): открыть, перечислить строки
  await page.locator('summary.icon-btn[aria-label="Уведомления"]').click();
  await page.waitForTimeout(300);
  const notifs = await page.locator('.notif').allInnerTexts();
  console.log('BELL ROWS:');
  notifs.forEach((t, i) => console.log(`  [${i}] ${t.replace(/\n/g, ' | ')}`));
  await page.screenshot({ path: `${SHOTS}/run3-a5-bell-open.png`, fullPage: true });

  console.log(`\n=== ${pass} PASS / ${fail} FAIL ===`);
  results.forEach(r => console.log(r));
  await browser.close();
})().catch(e => { console.error('SCRIPT ERROR:', e.message); process.exit(1); });
