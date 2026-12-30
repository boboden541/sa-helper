// Переходы и форс — trans (кнопки разрешённых переходов), trans-reasons
// (запреты с причинами) и details.force (форс-переход с обязательной причиной).
// Перенесено из TaskView.tsx 1:1. Ручная блокировка (0040) — вопрос тому, кто
// будет разбираться: что случилось и минимум два варианта решения.

import { useState } from 'react'
import { api, type BlockChoices, type TaskCard } from '../../../api/client'
import { S_LABEL } from '../../../shared/refs'
import { XIcon } from '../../../shared/chips'
import { toast } from '../../../shared/toast'

export function TransBlock({ code, card, L, reload }: {
  code: string
  card: TaskCard
  L: (key: string) => string
  reload: () => void
}) {
  const [forceTo, setForceTo] = useState('')
  const [forceReason, setForceReason] = useState('')
  const [comment, setComment] = useState('')
  const [blockOpen, setBlockOpen] = useState(false)
  const [choicesText, setChoicesText] = useState('')
  const [recommended, setRecommended] = useState('')
  const block = blockChoices(choicesText, recommended)

  return (
    <div className="blk">
      <div className="trans">
        <span className="cur">Сейчас: {L(card.statusKey)} →</span>
        {card.gate?.allowed.map((to) => (
          <button key={to} className="btn"
            title="Комментарий необязателен: без него в хронике будет «Перевод вручную»"
            onClick={async () => {
              if (to === 'blocked') { setBlockOpen(true); return }
              const r = await api.transition(code, to, comment)
              if (!r.applied) toast(r.reason ?? 'отказ', 'bad'); else toast({ code, text: ` → ${L(to)}` }, 'ok')
              setComment(''); reload()
            }}>{L(to)}</button>
        ))}
      </div>
      {card.gate && card.gate.allowed.length > 0 && (
        <textarea className="trans-comment" placeholder={blockOpen
          ? 'Что случилось и что нужно решить (обязательно)…'
          : 'Комментарий к переходу — что сделано и почему переводите (по желанию)…'}
          value={comment} onChange={(e) => setComment(e.target.value)} />
      )}
      {blockOpen && (
        <div className="block-form" data-testid="block-form">
          <BlockFields choicesText={choicesText} setChoicesText={setChoicesText}
            recommended={recommended} setRecommended={setRecommended} count={block.choices.length} />
          <div className="edit-actions">
            <button className="btn danger small" disabled={!comment.trim() || block.choices.length < 2}
              onClick={async () => {
                const r = await api.transition(code, 'blocked', comment, { ...block, question: comment })
                  .catch((e: Error) => ({ applied: false, reason: e.message }))
                if (!r.applied) { toast(r.reason ?? 'отказ', 'bad'); return }
                toast({ code, text: ` → ${L('blocked')}` }, 'ok')
                setComment(''); setChoicesText(''); setRecommended(''); setBlockOpen(false); reload()
              }}>Заблокировать</button>
            <button className="btn small" onClick={() => setBlockOpen(false)}>Отмена</button>
          </div>
        </div>
      )}
      {card.stoppedMerge && (
        <div className="trans-reasons" data-testid="stopped-merge">
          <div><span><XIcon /></span>
            <span>
              <b>{card.stoppedMerge.split('\n')[0]}</b>
              {card.stoppedMerge.includes('\n') && (
                <pre className="stopped-merge-list">{card.stoppedMerge.split('\n').slice(1).join('\n')}</pre>
              )}
            </span>
          </div>
        </div>
      )}
      {card.gate && card.gate.denied.length > 0 && (
        <div className="trans-reasons">
          {card.gate.denied.map((d) => (
            <div key={d.to}><span><XIcon /></span>
              {L(d.to)} — {d.reason}</div>
          ))}
        </div>
      )}
      <details className="force" id={`force-${code}`}>
        <summary>Форс-переход — с обязательной причиной</summary>
        <div className="fb">
          <textarea placeholder="Причина (обязательно)…"
            value={forceReason} onChange={(e) => setForceReason(e.target.value)} />
          <div className="fr">
            <select value={forceTo} onChange={(e) => setForceTo(e.target.value)}>
              <option value="">Куда…</option>
              {Object.entries({ ...S_LABEL, ...(card.gate?.labels ?? {}) }).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select>
            <button className="btn danger"
              disabled={!forceReason.trim() || !forceTo || (forceTo === 'blocked' && block.choices.length < 2)}
              onClick={async () => {
                try {
                  await api.force(code, forceTo, forceReason, forceTo === 'blocked' ? block : undefined)
                } catch (e) {
                  toast(`Форс не выполнен: ${(e as Error).message}`, 'bad')
                  return
                }
                toast({ code, text: `: форс → ${L(forceTo)}` }, 'auto')
                setForceReason(''); setForceTo(''); setChoicesText(''); setRecommended(''); reload()
              }}>Форс-переход</button>
            <span className="note">Пишется в хроники как «форс · ручное вмешательство»</span>
          </div>
          {forceTo === 'blocked' && (
            <BlockFields choicesText={choicesText} setChoicesText={setChoicesText}
              recommended={recommended} setRecommended={setRecommended} count={block.choices.length} />
          )}
        </div>
      </details>
    </div>
  )
}

export function blockChoices(text: string, recommended: string): BlockChoices {
  const choices = text.split('\n').map((c) => c.trim()).filter(Boolean)
  const n = Number(recommended)
  return { choices, recommended: n >= 1 && n <= choices.length ? n : null }
}

function BlockFields({ choicesText, setChoicesText, recommended, setRecommended, count }: {
  choicesText: string
  setChoicesText: (v: string) => void
  recommended: string
  setRecommended: (v: string) => void
  count: number
}) {
  return (
    <div className="block-fields">
      <div className="muted">
        Ручная блокировка — вопрос тому, кто будет разбираться: дайте минимум два варианта
        решения. Выбранный вариант вернёт задачу в работу и уйдёт агенту.
      </div>
      <textarea className="trans-comment" aria-label="Варианты решения"
        placeholder={'Варианты решения — по одному в строке, минимум два…'}
        value={choicesText} onChange={(e) => setChoicesText(e.target.value)} />
      <label className="muted">
        Рекомендую:{' '}
        <select value={recommended} onChange={(e) => setRecommended(e.target.value)} aria-label="Рекомендованный вариант">
          <option value="">без рекомендации</option>
          {Array.from({ length: count }, (_, i) => <option key={i} value={String(i + 1)}>вариант {i + 1}</option>)}
        </select>
      </label>
    </div>
  )
}
