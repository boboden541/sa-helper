// «Ждёт вас» (0040; прототип card.js — блок «Сейчас» с .ask): решение по
// остановке — варианты с последствиями и рекомендацией, свой ответ, «Снять
// блокировку» и «Перевести вручную…». Выбор исполняет система: задача
// возвращается на этап, где её остановили, решение уходит агенту.

import { useState } from 'react'
import { api, type DecisionOption, type TaskCard } from '../../../api/client'
import { renderMarkdown } from '../../../shared/markdown'
import { toast } from '../../../shared/toast'

const SELF_RESOLVING = new Set(['LINKS', 'M4'])

export function decisionOf(card: TaskCard) {
  return (card.questions ?? []).find((q) => q.kind === 'decision' && q.status === 'open') ?? null
}

// текст решения без «Что случилось» — причина уже показана строкой выше
export function decisionDetails(question: string, reason: string | null | undefined): string {
  const text = question.trim()
  if (!reason) return text
  if (text === reason.trim()) return ''
  const head = `**Что случилось.** ${reason.trim()}`
  return text.startsWith(head) ? text.slice(head.length).trim() : text
}

export function WaitingBlock({ code, card, L, reload, onManual }: {
  code: string
  card: TaskCard
  L: (key: string) => string
  reload: () => void
  onManual: () => void
}) {
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const decision = decisionOf(card)
  const blocked = card.statusKey === 'blocked'
  if (!blocked && !decision) return null

  const waitsLinks = blocked && SELF_RESOLVING.has(card.blockedRule ?? '')
  const back = card.blockedFrom ? L(card.blockedFrom) : null
  const options: DecisionOption[] = decision
    ? (decision.options?.length ? decision.options : decision.choices.map((label) => ({ label, effect: '' })))
    : []
  const rec = decision?.recommended ?? null
  const details = decision ? decisionDetails(decision.question, card.blockedReason) : ''
  const title = waitsLinks
    ? 'Ждёт связанную задачу'
    : decision ? 'Ждёт вашего решения' : 'Работа остановлена — нужна ваша помощь'

  const done = (status: string | null | undefined, applied: boolean, reason?: string | null) => {
    if (!applied && reason) toast(`Ответ сохранён, но задача пока в блоке: ${reason}`, 'bad')
    else toast({ code, text: status ? ` → ${L(status)}` : ': решение принято' }, 'ok')
    setText('')
    reload()
  }

  const decide = async (choice?: number) => {
    if (!decision) return
    setBusy(true)
    try {
      const r = await api.answerQuestion(code, decision.id, {
        answer: text.trim(), ...(choice !== undefined ? { choice } : {}),
      })
      done(r.status, r.resumed !== false, r.reason)
    } catch (e) {
      toast(`Решение не отправлено: ${(e as Error).message}`, 'bad')
    } finally {
      setBusy(false)
    }
  }

  const unblock = async () => {
    setBusy(true)
    try {
      const r = await api.resumeTask(code, text.trim())
      done(r.status, r.applied, r.reason)
    } catch (e) {
      toast(`Блокировка не снята: ${(e as Error).message}`, 'bad')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className={`waiting ${waitsLinks ? 'calm' : 'need'}`} aria-label="Ждёт вас" data-testid="waiting-block">
      <div className="waiting-head">
        <span className="dot" />
        <b>{title}</b>
        {blocked && back && <span className="waiting-side">остановлена на этапе «{back}»</span>}
      </div>
      <div className="waiting-reason">{card.blockedReason || (decision ? '' : 'Причина не указана')}</div>
      {waitsLinks && (
        <div className="waiting-hint">Вернётся в работу сама, когда связанная задача закроется.</div>
      )}
      {details && <div className="waiting-details md" dangerouslySetInnerHTML={{ __html: renderMarkdown(details) }} />}
      {options.length > 0 && (
        <div className="waiting-options" role="group" aria-label="Варианты решения">
          {options.map((o, i) => (
            <button key={o.label} type="button" className={`waiting-opt${i === rec ? ' rec' : ''}`}
              disabled={busy} onClick={() => void decide(i)}>
              <span className="lbl">
                {o.label}
                {i === rec && <span className="rec-tag">рекомендую</span>}
              </span>
              {o.effect && <span className="eff">{o.effect}</span>}
            </button>
          ))}
        </div>
      )}
      <textarea className="trans-comment" value={text} disabled={busy}
        aria-label="Комментарий к решению"
        placeholder={decision
          ? 'Комментарий к выбору — агент получит его вместе с решением (по желанию)…'
          : 'Комментарий — агент получит его, когда задача вернётся в работу (по желанию)…'}
        onChange={(e) => setText(e.target.value)} />
      <div className="edit-actions">
        {decision && (
          <button className="btn small" disabled={busy || !text.trim()} onClick={() => void decide()}>
            Ответить своими словами
          </button>
        )}
        {blocked && (
          <button className={`btn small${decision ? '' : ' primary'}`} disabled={busy} onClick={() => void unblock()}
            title={back ? `Вернуть на этап «${back}» без выбора варианта` : 'Вернуть в работу без выбора варианта'}>
            Снять блокировку
          </button>
        )}
        {blocked && <button className="btn small" onClick={onManual}>Перевести вручную…</button>}
      </div>
    </section>
  )
}
