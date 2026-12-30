// Вопросы агента человеку (0021): открытый вопрос — сверху карточки с кнопками
// вариантов и полем свободного ответа; для команды — «Разрешить / Разрешить
// всегда / Запретить». История ответов и список «всегда разрешённых» команд.

import { useState } from 'react'
import { api, type TaskQuestion } from '../../../api/client'
import { toast } from '../../../shared/toast'
import { Collapsible } from './Collapsible'

export function consentOf(choice: string): { allow: boolean; always: boolean } {
  const t = choice.toLowerCase()
  const allow = ['разреш', 'да', 'yes', 'allow'].some((p) => t.startsWith(p))
  return { allow, always: t.includes('всегда') }
}

export function QuestionsBlock({ code, questions, allowedCommands, reload }: {
  code: string
  questions: TaskQuestion[]
  allowedCommands: string[]
  reload: () => void
}) {
  const [drafts, setDrafts] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState<string | null>(null)
  // решение по остановке показывает блок «Ждёт вас» вверху карточки
  const open = questions.filter((q) => q.status === 'open' && q.kind !== 'decision')
  // история — свежие сверху: владелец первым делом видит последние вопросы
  const history = questions
    .filter((q) => q.status !== 'open')
    .slice()
    .sort((a, b) => (b.createdAt ?? '').localeCompare(a.createdAt ?? ''))
  const expiredCount = history.filter((q) => q.status === 'expired').length
  const answer = async (q: TaskQuestion, text: string, extra?: { allow?: boolean | null; always?: boolean }) => {
    if (!text.trim()) return
    setBusy(q.id)
    try {
      await api.answerQuestion(code, q.id, { answer: text, ...(extra ?? {}) })
      reload()
    } catch (err) {
      toast(`Ответ не отправлен: ${(err as Error).message}`, 'bad')
    } finally {
      setBusy(null)
    }
  }
  if (!open.length && !history.length && !allowedCommands.length) return null
  return (
    <>
      {open.map((q) => (
        <div key={q.id} className="callout warn" role="status" aria-live="polite">
          <span className="ci">{q.kind === 'command' ? '🛡' : '❓'}</span>
          <div className="body">
            <b>{q.kind === 'command' ? 'Агент запрашивает разрешение на команду' : 'Агент ждёт ответа человека'}</b>
            {q.kind === 'command' && q.question.includes('\n') ? (
              <pre className="mono" style={{ whiteSpace: 'pre-wrap', margin: '6px 0' }}>
                {q.question.split('\n').slice(1).join('\n')}
              </pre>
            ) : (
              <div style={{ margin: '6px 0' }}>{q.question}</div>
            )}
            {q.choices.length > 0 && (
              <div className="edit-actions" style={{ flexWrap: 'wrap' }}>
                {q.choices.map((c) => (
                  <button key={c} className="btn small" disabled={busy === q.id}
                    onClick={() => {
                      const consent = q.kind === 'command' ? consentOf(c) : undefined
                      void answer(q, c, q.kind === 'command' ? { allow: consent?.allow, always: consent?.always } : undefined)
                    }}>{c}</button>
                ))}
              </div>
            )}
            <div className="edit-actions">
              <input className="cl-add" style={{ flex: 1 }} placeholder={q.kind === 'command' ? 'Или свой ответ…' : 'Свой ответ…'}
                value={drafts[q.id] ?? ''} disabled={busy === q.id}
                onChange={(e) => setDrafts((d) => ({ ...d, [q.id]: e.target.value }))}
                onKeyDown={(e) => { if (e.key === 'Enter') void answer(q, drafts[q.id] ?? '') }} />
              <button className="btn primary small" disabled={busy === q.id || !(drafts[q.id] ?? '').trim()}
                onClick={() => void answer(q, drafts[q.id] ?? '')}>Ответить</button>
            </div>
            <div className="muted" style={{ fontSize: 11 }}>
              До истечения ожидания агент продолжит с лучшим предположением и укажет его в отчёте.
            </div>
          </div>
        </div>
      ))}
      {(history.length > 0 || allowedCommands.length > 0) && (
        <Collapsible id="questions" taskId={code} title="Вопросы агента и согласия"
          badge={
            <span style={{ display: 'inline-flex', gap: 6 }}>
              {history.length > 0 && <span className="badge">{history.length}</span>}
              {expiredCount > 0 && (
                <span className="badge expired" title="Вопросы, на которые не ответили до истечения окна">
                  истёкших: {expiredCount}
                </span>
              )}
            </span>
          }>
          {history.map((q) => (
            <div key={q.id} className="cmt">
              <span className="ava">{(q.answeredBy ?? 'А').slice(0, 1)}</span>
              <div className="b">
                <div className="h">
                  <b>{q.kind === 'decision' ? 'Решение по остановке' : 'Агент'}</b> · {q.createdAt.slice(0, 16).replace('T', ' ')}
                  {q.status === 'expired' && (
                    <span className="badge expired" title="Окно ожидания истекло — агент продолжил с лучшим предположением">
                      истёк без ответа
                    </span>
                  )}
                  {q.status === 'cancelled' && (
                    <span className="badge" title={q.kind === 'decision'
                      ? 'Задачу вернули в работу другим способом — решение не понадобилось'
                      : 'Прогон завершился — открытые вопросы отменены'}>
                      {q.kind === 'decision' ? 'не понадобилось' : 'прогон завершён'}
                    </span>
                  )}
                </div>
                <div className="tx">{q.question}</div>
                {q.answer
                  ? <div className="tx" style={{ marginTop: 4 }}>
                      <b>{q.answeredBy ?? 'Человек'}</b>{q.kind === 'command' ? (q.allow ? ' разрешил' : ' запретил') : ' ответил'}: {q.answer}
                    </div>
                  : <div className="muted" style={{ marginTop: 4 }}>
                      {q.status === 'expired'
                        ? 'Без ответа — истекло окно ожидания, агент продолжил с предположением'
                        : 'Без ответа — агент продолжил с предположением'}
                    </div>}
              </div>
            </div>
          ))}
          {allowedCommands.length > 0 && (
            <>
              <div className="muted" style={{ margin: '10px 0 4px' }}>Команды, разрешённые навсегда для этого проекта:</div>
              {allowedCommands.map((c) => (
                <div key={c} className="edit-actions" style={{ marginTop: 4 }}>
                  <code className="mono" style={{ flex: 1, wordBreak: 'break-all' }}>{c}</code>
                  <button className="btn small danger" title="Больше не разрешать автоматически"
                    onClick={() => { void api.forgetAllowedCommand(code, c).then(reload) }}>×</button>
                </div>
              ))}
            </>
          )}
        </Collapsible>
      )}
    </>
  )
}
