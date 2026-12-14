// AH-294 финальный раунд №7 (13.12), фаза C — №22: восстановление после правки пути
// через UI (фикс AH-306, UI-уровень поверх API-пробы раунда №6).
// Предусловия (до запуска, bash): docker exec harness-ah294-daemon mkdir -p /tmp/ah294-fnl-ok;
// PATCH /api/v1/projects/{TQF-id} {"path":"/tmp/ah294-fnl-ok"} → pathStatus=unknown НЕМЕДЛЕННО
// (фиксируется curl'ом до запуска). Скрипт ждёт тик (≤30s + запас) и проверяет снятие в UI.
const { chromium } = require('/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/worktrees/AH-294/ai-harness/frontend/node_modules/playwright');
const SHOTS = '/app/host-home/Desktop/my_projects/sa-helper-github/sa-helper/.harness/plans/AH-294/shots';
const BASE = 'http://host.docker.internal:21188';
let pass = 0, fail = 0; const results = [];
function check(id, desc, cond, detail = '') {
  if (cond) { pass++; results.push(`PASS ${id} ${desc}`); }
  else { fail++; results.push(`FAIL ${id} ${desc} :: ${detail}`); }
}
const badgeText = async (p) => {
  // скоуп к колокольчику (после AH-295 .badge.num есть и у ProjectRow.tsx:121 —
  // см. комментарий в run7-phaseB.js)
  const sel = 'summary.icon-btn[aria-label="Уведомления"] .badge.num';
  await p.waitForSelector(sel, { timeout: 8000 }).catch(() => null);
  return await p.locator(sel).innerText().catch(() => 'НЕТ');
};
// снятие уведомления — работа ДЕМОНА на тике (≤60 с): плашка исчезает сразу
// (pipeline-status считается из текущего pathStatus), а уведомление демон снимает
// только на очередном тике (unknown→ok, ticks.py) — ждём API, не UI
const waitDaemonResolved = async () => {
  for (let t = 0; t <= 100; t += 12) {
    try {
      const r = await fetch('http://host.docker.internal:21100/api/v1/notifications');
      const d = await r.json();
      const open = (d.items || []).filter(i => i.message.includes('Путь проекта TQF недоступен'));
      if (open.length === 0) return t;
    } catch { /* API недоступен — тикнем позже */ }
    await new Promise(res => setTimeout(res, 12000));
  }
  return -1;
};
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  // мнемоника второго проекта параметризована (TQG удалён — mnemonic не переиспользуется,
  // в этом прогоне второй проект = TQH, см. run7-phaseB.js)
  const MNEM2 = process.env.MNEM2 || 'TQG';

  // 0) стартовое состояние: плашки TQF+второй+провайдер, бейдж «2» (два пути)
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForSelector('.warnbar', { timeout: 20000 });
  const badge0 = await badgeText(page);
  check('C0', `до пробы: бейдж «2» (TQF-путь + ${MNEM2}-путь), факт «${badge0}»`, badge0 === '2', badge0);

  // 1) ждём исчезновения плашки TQF (тик ≤30s, опрос каждые 12s до 110s)
  let tqfGone = false, waited = 0;
  while (waited <= 110) {
    await page.goto(BASE, { waitUntil: 'networkidle' });
    await page.waitForSelector('.warnbar', { timeout: 20000 }).catch(() => {});
    const texts = await page.locator('.warnbar').allInnerTexts().catch(() => []);
    if (!texts.some(t => t.includes('TQF'))) { tqfGone = true; break; }
    await page.waitForTimeout(12000); waited += 12;
  }
  check('C1', `плашка пути TQF исчезла после правки пути (ожидание ~${waited}s)`, tqfGone,
    'плашка TQF не исчезла за 110s');
  await page.screenshot({ path: `${SHOTS}/run7-c1-after-patch.png`, fullPage: true });

  // 2) соседняя плашка второго проекта осталась
  const texts2 = await page.locator('.warnbar').allInnerTexts().catch(() => []);
  check('C2', `плашка ${MNEM2} осталась (не задета)`, texts2.some(t => t.includes(MNEM2)), JSON.stringify(texts2));

  // 3) уведомление TQF снято ДЕМОНОМ (AH-306 unknown→ok): ждём тик, бейдж «2»→«1»
  const resolvedAt = await waitDaemonResolved();
  const badge1 = await badgeText(page);
  check('C3', `бейдж после снятия демоном «1» (ожидание ~${resolvedAt}s), факт «${badge1}»`,
    badge1 === '1', `resolvedAt=${resolvedAt} badge=${badge1}`);

  // 4) в колокольчике: TQF-уведомления нет (снято, не скрыто), у второго проекта есть
  await page.locator('summary.icon-btn[aria-label="Уведомления"]').click();
  await page.waitForTimeout(400);
  const rows = await page.locator('.notif').allInnerTexts();
  check('C4a', 'TQF-уведомление в колокольчике снято', !rows.some(r => r.includes('Путь проекта TQF недоступен')),
    JSON.stringify(rows.map(r => r.replace(/\n/g, ' | '))));
  check('C4b', `${MNEM2}-уведомление осталось`, rows.some(r => r.includes(`Путь проекта ${MNEM2} недоступен`)), '');
  await page.screenshot({ path: `${SHOTS}/run7-c2-bell-after.png`, fullPage: true });

  console.log(`TOTAL pass=${pass} fail=${fail}`);
  results.forEach(r => console.log(r));
  await browser.close();
  process.exit(fail > 0 ? 1 : 0);
})().catch(e => { console.error('SCRIPT ERROR', e); process.exit(2); });
