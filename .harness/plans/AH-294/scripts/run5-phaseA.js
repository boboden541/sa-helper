// AH-294 раунд 5 (13.12), фаза A — №18а шаги 2 и 4: регресс механизма плашек на HEAD
// (ветка task/AH-294 @ 6f4c05f, образы :ah-294r3 — qa_prep v3). Проекты TQA/TQB с битыми
// путями созданы API до запуска; демону проставить недоступность — тик 30 c (сделано).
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
  await page.waitForSelector('.warnbar', { timeout: 20000 });

  const bars = page.locator('.warnbar');
  const n = await bars.count();
  const texts = await bars.allInnerTexts();
  check('A0', 'три плашки (провайдер + TQA + TQB) на :ah-294r3', n === 3, `фактически ${n}: ${JSON.stringify(texts)}`);

  // №18а шаг 2 (AC-5.1.2.1): заголовок и текст плашки пути по ТИПУ
  const tqa = texts.find(t => t.includes('TQA')) || '';
  check('A1', 'заголовок «Путь проекта недоступен»', tqa.includes('Путь проекта недоступен'), tqa);
  check('A2', 'текст с названием и мнемоникой «Проект Путь AH-294 R5 (TQA): …»',
    tqa.includes('Проект Путь AH-294 R5 (TQA):'), tqa);
  await page.screenshot({ path: `${SHOTS}/run5-a1-bars.png`, fullPage: true });

  // AC-5.1.2.5 (регресс): две проектные плашки со своими названиями/мнемониками
  const tqb = texts.find(t => t.includes('TQB')) || '';
  check('A2b', 'плашка TQB со своим названием', tqb.includes('Проект Второй AH-294 R5 (TQB):'), tqb);

  // AC-5.1.2.1-негатив: «приостановлен» нигде на экране
  const body = await page.evaluate(() => document.body.textContent);
  check('A3', 'слово «приостановлен» отсутствует на экране', !body.includes('приостановлен'),
    body.includes('приостановлен') ? 'найдено слово' : '');

  // AC-5.1.2.2: техблок раскрытие (деталь + время проверки)
  const det = page.locator('.warnbar', { hasText: 'TQA' }).locator('details');
  const detCount = await det.count();
  check('A4a', 'блок «Технические детали» есть у плашки пути', detCount === 1, `details=${detCount}`);
  await det.locator('summary').click();
  await page.waitForTimeout(200);
  const preText = await det.locator('pre').innerText();
  check('A4b', 'в техблоке деталь недоступности', preText.includes('Каталог не существует: /tmp/ah294r3-missing'), preText);
  const timeMatch = preText.match(/проверено\s+(\d{2}\.\d{2},\s*\d{2}:\d{2})/);
  check('A4c', '«проверено <дд.мм, чч:мм>» присутствует', !!timeMatch, preText);
  await page.screenshot({ path: `${SHOTS}/run5-a2-tech-open.png`, fullPage: true });
  await det.locator('summary').click();
  await page.waitForTimeout(200);
  const visibleAfter = await det.locator('pre').isVisible();
  check('A4d', 'повторный клик сворачивает блок', !visibleAfter, `visible=${visibleAfter}`);

  // AC-5.1.2.3: кнопка плашки пути → Проекты
  await page.locator('.warnbar', { hasText: 'TQA' }).locator('button', { hasText: 'Перейти в настройки' }).click();
  await page.waitForTimeout(400);
  check('A5', 'кнопка пути открывает вкладку «Проекты»', page.url().includes('#settings/projects'), page.url());
  await page.screenshot({ path: `${SHOTS}/run5-a3-projects-tab.png`, fullPage: true });

  // №18а шаг 4 (AC-5.1.2.4): провайдерная плашка и кнопка к провайдерам
  await page.goto(BASE + '#', { waitUntil: 'networkidle' });
  await page.waitForSelector('.warnbar', { timeout: 15000 });
  const bars2 = await page.locator('.warnbar').allInnerTexts();
  const prov = bars2.find(t => t.includes('ИИ-провайдер')) || '';
  check('A6a', 'заголовок «ИИ-провайдер не подключён»', prov.includes('ИИ-провайдер не подключён'), prov);
  const provDetails = await page.locator('.warnbar', { hasText: 'ИИ-провайдер' }).locator('details').count();
  check('A6b', 'у провайдерной плашки НЕТ техблока', provDetails === 0, `details=${provDetails}`);
  await page.locator('.warnbar', { hasText: 'ИИ-провайдер' }).locator('button', { hasText: 'Перейти в настройки' }).click();
  await page.waitForTimeout(400);
  check('A6c', 'кнопка провайдера открывает вкладку провайдеров', page.url().includes('#settings/providers'), page.url());
  await page.screenshot({ path: `${SHOTS}/run5-a4-providers-tab.png`, fullPage: true });

  // Уведомления о путях в колокольчике (для шага 3 — контрольная проба снимет TQA демоном)
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('.warnbar', { timeout: 15000 });
  const badgeBefore = await badge(page);
  await page.locator('summary.icon-btn[aria-label="Уведомления"]').click();
  await page.waitForTimeout(400);
  const rows = await page.locator('.notif').allInnerTexts();
  const tqaNotif = rows.find(r => r.includes('Путь проекта TQA недоступен')) || '';
  check('A7a', 'в колокольчике уведомление «Путь проекта TQA недоступен»', tqaNotif !== '', JSON.stringify(rows.map(r => r.replace(/\n/g, ' | '))));
  check('A7b', 'у уведомления пути подпись «клик — открыть проекты»', tqaNotif.includes('клик — открыть проекты'), tqaNotif);
  await page.screenshot({ path: `${SHOTS}/run5-a5-bell.png`, fullPage: true });
  console.log(`BADGE_BEFORE=${badgeBefore}`);
  console.log(`TOTAL pass=${pass} fail=${fail}`);
  results.forEach(r => console.log(r));
  await browser.close();
  process.exit(fail > 0 ? 1 : 0);
})().catch(e => { console.error('SCRIPT ERROR', e); process.exit(2); });
