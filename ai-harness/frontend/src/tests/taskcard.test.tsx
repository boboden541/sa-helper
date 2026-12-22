// Vitest: карточка доски (TaskCardView) обязана давать тот же DOM, что прежний
// cardHtml() из Board.tsx (HTML-строка через dangerouslySetInnerHTML) — на
// разметку завязаны Playwright e2e (.card, .code[data-open-page], .card-top,
// merged-чип статуса, .card.top у блоков, .agent.live, .token-row, .card-sub).

import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import type { TaskCard } from '../api/client'
import { fmtTokens, type LiveTask } from '../shared/live'
import { PRIO, SC, S_LABEL, TYPE } from '../shared/refs'
import { TaskCardView } from '../features/board/TaskCard'

// Сравниваем DOM-дерево: строки могут отличаться самозакрытыми тегами и
// пробелами между тегами (наследие шаблонной строки). Пробельные текстовые
// узлы не влияют ни на CSS (flex их игнорирует), ни на Playwright-селекторы
// (toContainText/hasText нормализуют пробелы) — схлопываем.
const dom = (html: string): string => {
  const el = document.createElement('div')
  el.innerHTML = html
  return el.innerHTML.replace(/>\s+</g, '><')
}

// Эталон: прежние HTML-хелперы чипов из shared/refs.tsx (удалены после
// унификации — разметка дословная, чтобы пин продолжал работать).
const esc = (s: string): string =>
  (s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')

function prioSvg(p: string): string {
  const c = `fill="none" stroke="${PRIO[p]?.c ?? '#8792a3'}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"`
  if (p === 'critical')
    return `<svg width="13" height="13" viewBox="0 0 14 14"><path d="M3 12.5l4-4 4 4M3 7.5l4-4 4 4" ${c}/></svg>`
  if (p === 'high')
    return `<svg width="13" height="13" viewBox="0 0 14 14"><path d="M3 11.5l4-7 4 7" ${c}/></svg>`
  if (p === 'low')
    return `<svg width="13" height="13" viewBox="0 0 14 14"><path d="M3 2.5l4 7 4-7" ${c}/></svg>`
  return `<svg width="13" height="13" viewBox="0 0 14 14"><path d="M3 5.5h8M3 8.5h8" ${c}/></svg>`
}

const prioBadge = (p: string, withLabel?: boolean): string =>
  `<span class="prio ${p}" style="--pc:${PRIO[p]?.c ?? '#8792a3'}" title="Приоритет: ${PRIO[p]?.label ?? p}">${prioSvg(p)}${withLabel ? `<span>${PRIO[p]?.label ?? p}</span>` : ''}</span>`

const typeChip = (t: string): string =>
  `<span class="type-chip" style="--tc:${TYPE[t]?.c ?? '#8792a3'}">${TYPE[t]?.label ?? t}</span>`

const stChip = (st: string): string =>
  `<span class="st-chip" style="--st:${SC[st] ?? '#8792a3'}"><span class="sdot"></span>${S_LABEL[st] ?? st}</span>`

const tagHtml = (x: string): string =>
  `<span class="tag ${x === 'by_human' || x === 'by_ai' ? 'sys' : ''}">#${esc(x)}</span>`

// Эталон: прежняя сборка карточки HTML-строкой (Board.tsx до рефакторинга).
function legacyCardHtml(t: TaskCard, merged: boolean, live?: LiveTask): string {
  const STATUS_COLORS: Record<string, string> = {
    pending: '#c07d1e', backlog: '#8792a3', todo: '#1f8fb5', progress: '#3d63d2', in_progress: '#3d63d2',
    review_ready: '#7d4fd1', in_review: '#7d4fd1', qa_ready: '#c2601a', in_testing: '#c2601a',
    done: '#25935b', canceled: '#8792a3', blocked: '#cf4436',
  }
  return `<article class="card ${t.statusKey === 'blocked' ? 'top' : ''}" data-code="${t.code}" style="--st:${STATUS_COLORS[t.statusKey] ?? '#8792a3'}">
    <div class="card-top">
      <span class="code" data-open-page="${t.code}">${t.code}</span>
      ${typeChip(t.type)}
      <span class="sp"></span>
      ${merged ? stChip(t.statusKey) : ''}
      ${prioBadge(t.priority)}
    </div>
    <div class="card-title">${esc(t.title)}</div>
    <div class="card-tags">${(t.tags ?? []).map(tagHtml).join('')}</div>
    ${live
      ? `<div class="agent live">${live.stale ? '⚠' : '<span class="dot pulse" style="background:#25935b"></span>'}${esc(live.agent)} работает · ${live.minutes} мин${live.total ? ` · ${fmtTokens(live.total)} токенов` : ''}</div>`
      : t.agent ? `<div class="agent"><span class="dot pulse" style="background:#7d4fd1"></span>${esc(t.agent.name)}</div>` : ''}
    ${(live?.total || t.tokensUsed) ? `<div class="token-row tok-click" title="Токены, потраченные агентами на задачу — клик раскрывает вход/выход/кэш"><span class="mini-chip mc-violet">${live?.total ? `${fmtTokens(live.total)} · сейчас` : `${fmtTokens(t.tokensUsed ?? 0)} токенов`}</span></div>` : ''}
    ${t.statusKey === 'blocked' ? `<div class="card-sub">✕ Требуется человек: ${esc(t.blockedReason ?? '')}</div>` : ''}
  </article>`
}

const base: TaskCard = {
  code: 'AH-123',
  title: 'Профиль <пользователя> & права',
  priority: 'high',
  type: 'common_task',
  statusKey: 'progress',
  tags: ['by_human', 'ui'],
  agent: { name: 'Агент <Разработчик>' },
  tokensUsed: 1543,
}

function render(t: TaskCard, merged = false, live?: LiveTask): string {
  return dom(renderToStaticMarkup(
    <TaskCardView task={t} merged={merged} live={live}
      onOpen={() => {}} onOpenPage={() => {}} />))
}

describe('карточка доски: React === прежний cardHtml', () => {
  it('обычная карточка с агентом и токенами', () => {
    expect(render(base)).toBe(dom(legacyCardHtml(base, false)))
  })
  it('merged-вариант — чип статуса рядом с типом', () => {
    const merged = { ...base, statusKey: 'review_ready' }
    expect(render(merged, true)).toBe(dom(legacyCardHtml(merged, true)))
  })
  it('заблокированная — .top и .card-sub', () => {
    const blocked: TaskCard = { ...base, statusKey: 'blocked', blockedReason: 'нужен доступ <к API>' }
    expect(render(blocked)).toBe(dom(legacyCardHtml(blocked, false)))
  })
  it('AH-379: длинная причина блокировки — на карточке ЦЕЛИКОМ, без обрезки', () => {
    // Инцидент AH-377: причина вырезалась из хвоста summary и начиналась
    // с оборванного полуслова («…очнице (одна цепочка…»). Карточка обязана
    // показать полную связную фразу blocked_reason: и начало, и конец на
    // месте; компонент не вставляет многоточия и не режет посреди фразы.
    const reason =
      'Нет доступа к БД стенда: нужен пароль от postgres и разблокировка порта 5433. ' +
      'Работа стоит с 21.12.2026 — после доступа продолжу цепочку миграций контекста.'
    const blocked: TaskCard = { ...base, statusKey: 'blocked', blockedReason: reason }
    const html = render(blocked)
    const rendered = html.split('card-sub">')[1] ?? ''
    expect(rendered.startsWith('✕ Требуется человек: ')).toBe(true)
    expect(rendered.startsWith(`✕ Требуется человек: ${esc(reason)}`)).toBe(true)
    expect(rendered).toContain(esc(reason.slice(-40)))
    expect(rendered).not.toContain('…')
  })
  it('живой прогон — .agent.live с точкой и токенами «сейчас»', () => {
    const live: LiveTask = { code: 'AH-123', title: '', agent: 'Агент', minutes: 7,
      stale: false, input: 0, output: 0, cache: 0, total: 20481 }
    expect(render(base, false, live)).toBe(dom(legacyCardHtml(base, false, live)))
  })
  it('живой прогон со stale — ⚠ вместо точки', () => {
    const live: LiveTask = { code: 'AH-123', title: '', agent: 'Агент', minutes: 3,
      stale: true, input: 0, output: 0, cache: 0, total: 0 }
    const noTokens = { ...base, tokensUsed: undefined }
    expect(render(noTokens, false, live)).toBe(dom(legacyCardHtml(noTokens, false, live)))
  })
  it('минимальная карточка — без тегов, агента и токенов', () => {
    const bare: TaskCard = { code: 'QA-9', title: 'Пустая', priority: 'low', type: 'qa_task', statusKey: 'todo' }
    expect(render(bare)).toBe(dom(legacyCardHtml(bare, false)))
  })
  it('неизвестный статус — серая полоса, фолбэк классов', () => {
    const odd: TaskCard = { ...base, statusKey: 'custom_status' }
    expect(render(odd)).toBe(dom(legacyCardHtml(odd, false)))
  })
})

// Разбивка токенов (фича 30.10.2026): клик по сумме раскрывает вход/выход/кэш;
// в закрытом состоянии разметка карточки не меняется (эталон выше это фиксирует).
describe('токены: клик по сумме раскрывает разбивку', () => {
  it('вход/выход/кэш из данных задачи', async () => {
    const { createRoot } = await import('react-dom/client')
    const { act } = await import('react')

    const t: TaskCard = { ...base, tokensInput: 1300, tokensOutput: 250, tokensCache: 900 }
    const div = document.createElement('div')
    document.body.appendChild(div)
    const root = createRoot(div)
    await act(async () => {
      root.render(<TaskCardView task={t} merged={false} onOpen={() => {}} onOpenPage={() => {}} />)
    })
    expect(div.querySelector('.tok-split')).toBeNull()

    const row = div.querySelector('.token-row') as HTMLElement
    await act(async () => {
      row.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    })
    const split = (div.querySelector('.tok-split') as HTMLElement).textContent ?? ''
    expect(split).toContain('вход'); expect(split).toContain('1К')
    expect(split).toContain('выход'); expect(split).toContain('250')
    expect(split).toContain('кэш'); expect(split).toContain('900')

    // повторный клик сворачивает
    await act(async () => {
      row.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    })
    expect(div.querySelector('.tok-split')).toBeNull()
    root.unmount()
    div.remove()
  })

  it('живой прогон — значения потока вместо накопленных', async () => {
    const { createRoot } = await import('react-dom/client')
    const { act } = await import('react')

    const t: TaskCard = { ...base }
    const live = { code: 'AH-123', agent: 'Разработчик', minutes: 2, stale: false, title: 'AH-123',
      input: 500, output: 100, cache: 40, total: 640 }
    const div = document.createElement('div')
    document.body.appendChild(div)
    const root = createRoot(div)
    await act(async () => {
      root.render(<TaskCardView task={t} merged={false} live={live} onOpen={() => {}} onOpenPage={() => {}} />)
    })
    const row = div.querySelector('.token-row') as HTMLElement
    await act(async () => {
      row.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    })
    const split = (div.querySelector('.tok-split') as HTMLElement).textContent ?? ''
    expect(split).toContain('500')
    root.unmount()
    div.remove()
  })
})
