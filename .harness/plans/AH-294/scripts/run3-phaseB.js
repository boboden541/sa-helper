// AH-294 фаза B v2 (прогон 3): №7 — провайдер через UI (исправленные селекторы: форма .prov-form)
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
  await page.goto(BASE + '/#settings/providers', { waitUntil: 'networkidle' });
  await page.waitForSelector('.prov-form', { timeout: 10000 });
  const form = page.locator('.prov-form');
  const fi = form.locator('input');
  const n = await fi.count();
  console.log('form inputs:', n); // ожидаем 4: name, url, model, token(password)
  await fi.nth(0).fill('LiteLLM-песок');
  await fi.nth(1).fill('http://litellm:4000');
  await fi.nth(2).fill('claude-3-5-sonnet');
  await form.locator('input[type="password"]').fill('sk-harness-bridge');
  await page.screenshot({ path: `${SHOTS}/run3-b1-provider-form.png`, fullPage: true });

  // «Проверить» — фиксируем факт (в песочном litellm нет моделей; отказ не блокирует пункт)
  await form.locator('button', { hasText: 'Проверить' }).click();
  await page.waitForTimeout(3000);
  const afterCheck = await page.locator('.prov-form').innerText();
  console.log('CHECK RESULT TEXT:', afterCheck.replace(/\n+/g, ' | ').slice(0, 300));

  // «Сохранить»
  await form.locator('button', { hasText: 'Сохранить' }).click();
  await page.waitForTimeout(1000);
  const act = page.locator('.prov-row button', { hasText: 'Сделать активным' });
  const actN = await act.count();
  check('B1', '№7 подключение сохранено, есть «Сделать активным»', actN >= 1, `count=${actN}`);
  if (actN >= 1) {
    await act.first().click();
    await page.waitForTimeout(1000);
  }
  await page.screenshot({ path: `${SHOTS}/run3-b2-activated.png`, fullPage: true });

  // Перезагрузка: провайдерная плашка ушла, TQA осталась
  await page.goto(BASE + '/#', { waitUntil: 'networkidle' });
  await page.waitForTimeout(1000);
  const barTexts = await page.locator('.warnbar').allInnerTexts();
  const joined = barTexts.join('\n');
  console.log('BARS AFTER ACTIVATE:', JSON.stringify(barTexts));
  check('B2', '№7 провайдерная плашка исчезла', !joined.includes('ИИ-провайдер не подключён'), joined.slice(0, 200));
  check('B3', '№7 плашка пути TQA осталась', joined.includes('Путь проекта недоступен') && joined.includes('TQA'), joined.slice(0, 200));
  const body = await page.evaluate(() => document.body.textContent);
  check('B4', '«приостановлен» нет на экране', !body.includes('приостановлен'), '');
  await page.screenshot({ path: `${SHOTS}/run3-b3-after-provider.png`, fullPage: true });

  console.log(`\n=== ${pass} PASS / ${fail} FAIL ===`);
  results.forEach(r => console.log(r));
  await browser.close();
})().catch(e => { console.error('SCRIPT ERROR:', e.message); process.exit(1); });
