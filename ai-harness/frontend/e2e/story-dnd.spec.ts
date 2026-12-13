import { test, expect } from '@playwright/test';
import { cancelTask, fitBoardInView } from './sandbox';

// Карточка САМОЙ истории должна быть на доске в своём лейне и ходить по flow
// (замечание владельца 03.11.2026, AH-138: история была только полосой-лейна —
// перетащить её по статусам было нечем; рёбра у истории при этом были).
const BASE = process.env.PLAYWRIGHT_BASE_URL ?? 'http://localhost:8088';

// метка колонки статуса по оракулу из API (образец dnd.spec.ts:10-20):
// «тип → статус → aliasColumnId», метка читается из /alias-columns
async function labelOfStoryQaReadyColumn(request: import('@playwright/test').APIRequestContext): Promise<string> {
  const statuses = await (await request.get(`${BASE}/api/v1/all-statuses`)).json() as
    { type: string; statuses: { key: string; aliasColumnId: string }[] }[]
  const colId = statuses
    .find((t) => t.type === 'story')?.statuses.find((s) => s.key === 'qa_ready')?.aliasColumnId
  const columns = await (await request.get(`${BASE}/api/v1/alias-columns`)).json() as
    { id: string; label: string }[]
  const label = columns.find((c) => c.id === colId)?.label
  if (!label) throw new Error('в реестре нет статуса qa_ready истории, привязанного к колонке')
  return label
}

test('DnD: карточка истории ходит по flow — «В работе» → «Готово к тестированию»', async ({ page }) => {
  const res = await page.request.post(`${BASE}/api/v1/tasks`, {
    headers: { 'Content-Type': 'application/json' },
    data: { projectId: 'AH', type: 'story', title: 'E2E story dnd ' + Date.now(),
      priority: 'medium', authorTag: 'by_human' },
  })
  const { code } = await res.json()
  // pending → todo → in_progress через API (рёбра story.yaml; человек вправе
  // проводить любые валидные рёбра, включая auto — domain/transition/engine.py).
  // ФТ-FNR15-07: переход без комментария → 400, поэтому comment обязателен
  // (AH-304: раньше спек шлёл { to } без comment и падал «applied=undefined»)
  for (const to of ['todo', 'in_progress']) {
    const r = await page.request.post(`${BASE}/api/v1/tasks/${code}/transitions`, {
      headers: { 'Content-Type': 'application/json' },
      data: { to, comment: `e2e: перевод истории в ${to}` },
    })
    expect((await r.json()).applied, `переход в ${to}`).toBeTruthy()
  }

  await page.goto(`${BASE}/`);
  await page.waitForSelector('.card', { timeout: 15000 });
  await page.waitForTimeout(1000);

  const card = page.locator(`.lane-cells .card[data-code="${code}"]`);
  await expect(card, 'карточка истории видна в своём лейне').toBeVisible();
  // цель DnD — «Готово к тестированию» (qa_ready): у истории НЕТ ребра в
  // «На рассмотрении» (story.yaml:59-84 — из in_progress рёбра только
  // qa_ready/blocked/canceled), прежняя цель теста недостижима flow-ом (AH-304);
  // метка колонки — из API, не хардкод (колонки переименовывают, dnd.spec.ts:8-9)
  const qaLabel = await labelOfStoryQaReadyColumn(page.request)
  const target = page.locator('.lane', { has: page.locator(`.card[data-code="${code}"]`) })
    .locator(`.cell[data-drop="${qaLabel}"]`);
  await expect(target).toBeVisible();

  // drop по доске идёт через UI-переход: ФТ-FNR15-07 → окно prompt за
  // комментарием (Board.tsx applyDrop). Playwright без хендлера dismiss-ит
  // диалог — комментарий пуст, переход не применяется. Отвечаем сами.
  page.on('dialog', (d) => void d.accept('e2e: перевод истории через доску'));

  // Разместить доску под жест (AH-304, sandbox.ts fitBoardInView): источник
  // доступен указателю (не под сайдбаром), центр цели — в комфортной зоне
  // вьюпорта. Раньше здесь был scrollIntoViewIfNeeded цели: он ставил ячейку
  // вплотную к правому краю, во время жеста dnd-kit включал auto-scroll,
  // доска уезжала из-под указателя и drop падал в соседнюю ячейку (probe7:
  // «под указателем — В работе» вместо «На тестировании», scroll 116→296)
  const cardSel = `.lane-cells .card[data-code="${code}"]`;
  const targetSel = `.lane:has(.card[data-code="${code}"]) .cell[data-drop="${qaLabel}"]`;
  let { source: sb, target: tb } = await fitBoardInView(page, cardSel, targetSel);
  if (sb.y < 80) {
    // карточка под липким топбаром — крутим колесо над доской (грабля 03.11.2026)
    await page.mouse.move(sb.x + sb.width / 2, Math.max(sb.y + 120, 200));
    await page.mouse.wheel(0, 200);
    await page.waitForTimeout(300);
    sb = (await card.boundingBox())!;
    tb = (await target.boundingBox())!;
  }
  // dnd-kit: промежуточные pointermove ≥ 4px (драйф сида, 30.10.2026)
  await page.mouse.move(sb.x + sb.width / 2, sb.y + sb.height / 2);
  await page.mouse.down();
  await page.mouse.move(sb.x + sb.width / 2 + 10, sb.y + sb.height / 2, { steps: 3 });
  await page.mouse.move(tb.x + tb.width / 2, tb.y + tb.height / 2, { steps: 10 });
  await page.waitForTimeout(200);
  await page.mouse.up();

  await expect.poll(async () => {
    const r = await page.request.get(`${BASE}/api/v1/tasks/${code}`);
    return (await r.json()).statusKey;
  }, { timeout: 8000 }).toBe('qa_ready');

  // уборка: своя карточка — гасим в «Отменено» (терминальный статус: не висит
  // в очереди и не даёт конвейеру поднимать прогон по забытой истории)
  await cancelTask(page.request, code, 'карточка сценария story-dnd, уборка за собой');
});
