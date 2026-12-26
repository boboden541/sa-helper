// Чеклисты (.cl): cbx-циклы статусов, .badge с цветом, cl-x, заголовки cl-h,
// текстовый режим .cl-text (markdown со статусами `- ~ x + ! ?`). Экспортировался
// из TaskView.tsx — теперь отсюда; разметка 1:1. «Не выполнено» и «неактуален»
// показывают причину строкой под текстом (FNR-22 4.1.1).

import { useEffect, useState } from 'react'
import {
  parseChecklist,
  REASON_STATUSES,
  serializeChecklist,
  type ChecklistLine,
} from '../../../shared/checklist'
import { XIcon } from '../../../shared/chips'
import { toast } from '../../../shared/toast'
import { PENCIL } from './common'
import { Collapsible } from './Collapsible'

export function ChecklistBlock({
  code,
  kind,
  title,
  liveItems,
  isRunning,
}: {
  code: string
  kind: string
  title: string
  liveItems?: ChecklistLine[]
  isRunning?: boolean
}) {
  const [lines, setLines] = useState<ChecklistLine[]>([])
  const [textMode, setTextMode] = useState(false)
  const [draft, setDraft] = useState('')
  const [newLine, setNewLine] = useState('')

  // ошибка загрузки НЕ превращается в «пустой чеклист»: сохранение в этом
  // состоянии запрещено, иначе правка затирала реальный список (11.11.2026)
  const [loadErr, setLoadErr] = useState(false)
  const reload = () => {
    void fetch(`/api/v1/tasks/${code}/checklists/${kind}`)
      .then(async (r) => {
        if (!r.ok) throw new Error(String(r.status))
        return r.json()
      })
      .then((d) => {
        setLoadErr(false)
        setLines((d.items ?? []).map((i: { kind: string; text: string; status: string; level?: number; reason?: string | null }) =>
          i.kind === 'heading'
            ? { kind: 'heading', level: i.level ?? 1, text: i.text }
            : { kind: 'item', text: i.text, status: i.status as ChecklistLine['status'], reason: i.reason ?? undefined }))
      })
      .catch(() => { setLoadErr(true); toast('Чеклист не загружен — сохранение заблокировано', 'bad') })
  }
  useEffect(reload, [code, kind])

  // FNR-21 FR-1.3: живое обновление чеклиста через SSE-поток карточки
  useEffect(() => {
    if (liveItems && !textMode) {
      setLoadErr(false)
      setLines(liveItems)
    }
  }, [liveItems, textMode])

  const save = async (next: ChecklistLine[]) => {
    if (loadErr) { toast('Чеклист не загружен — правки не сохраняются', 'bad'); return }
    setLines(next)
    const r = await fetch(`/api/v1/tasks/${code}/checklists/${kind}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ lines: serializeChecklist(next) }),
    })
    if (!r.ok) {
      toast('Не удалось сохранить чеклист', 'bad')
    }
  }

  const items = lines.filter((l) => l.kind === 'item')
  const closed = items.filter((l) => ['done', 'closed'].includes(l.status ?? '')).length
  const activeCount = items.filter((l) => l.status === 'in_progress').length

  const CLS_COLORS: Record<string, string> = {
    todo: '#8792a3', in_progress: '#3d63d2', closed: '#b98a12', done: '#25935b', failed: '#cf4436',
    not_done: '#b4541a',
  }
  const STATUS_LABEL: Record<string, string> = { not_done: 'не выполнено', closed: 'неактуален' }
  const cbxGlyph = (st?: string) => (
    st === 'done' || st === 'closed' ? '✓' : st === 'in_progress' ? '●' : st === 'failed' ? '!'
      : st === 'not_done' ? '?' : ''
  )

  return (
    <Collapsible id={`cl-${kind}`} taskId={code} title={title}
      badge={<>
        <span className="muted">владелец: {kind === 'developer' ? 'разработчик' : kind === 'reviewer' ? 'ревьюер' : 'тестировщик'}</span>
        {isRunning && activeCount > 0 && (
          <span className="mini-chip mc-accent cl-live-chip">в работе: {activeCount}</span>
        )}
        <span className="bar"><i style={{ width: items.length ? `${(closed / items.length) * 100}%` : '0%' }} /></span>
        <span className="progr">{closed}/{items.length}</span>
      </>}
      right={<button className="pencil" title="Текстовый режим (markdown со статусами)" aria-label="Текстовый режим" dangerouslySetInnerHTML={{ __html: PENCIL }} onClick={() => { setDraft(serializeChecklist(lines)); setTextMode(!textMode) }} />}>
      {textMode ? (
        <div className="cl-text">
          <div className="cl-gutter">{draft.split('\n').map((_, i) => <div key={i}>{i + 1}</div>)}</div>
          <textarea rows={Math.max(4, lines.length + 1)} value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={() => { void save(parseChecklist(draft)); setTextMode(false) }} />
        </div>
      ) : (
        <div className="cl">
          {lines.map((l, idx) => (
            <div key={idx} className={`cl-row ${l.status === 'done' || l.status === 'closed' ? 'done' : ''} ${l.status === 'in_progress' ? 'is-active' : ''}`}>
              {l.kind === 'item' ? (
                <>
                  <button className={`cbx ${l.status === 'in_progress' ? 'cbx-active' : ''} ${l.status === 'not_done' ? 'cbx-not-done' : ''}`} title="Сменить статус" onClick={() => {
                    const order: ChecklistLine['status'][] = ['todo', 'in_progress', 'done']
                    const cur = order.indexOf(l.status as ChecklistLine['status'])
                    const next = [...lines]
                    next[idx] = { ...l, status: order[(cur + 1) % order.length], reason: undefined }
                    void save(next)
                  }}>{cbxGlyph(l.status)}</button>
                  <span className="cl-t">
                    {l.text}
                    {l.reason && REASON_STATUSES.includes(l.status ?? '') && (
                      <span className="cl-reason">Причина: {l.reason}</span>
                    )}
                  </span>
                  <span className="badge" style={{ ['--bc' as string]: CLS_COLORS[l.status ?? 'todo'] }}>{STATUS_LABEL[l.status ?? ''] ?? l.status}</span>
                </>
              ) : (
                <span className={`cl-h${l.level ?? 1}`}>{'#'.repeat(l.level ?? 1)} {l.text}</span>
              )}
              <button className="cl-x" onClick={() => void save(lines.filter((_, i) => i !== idx))}>
                <span><XIcon /></span>
              </button>
            </div>
          ))}
          <div className="cl-add">
            <input placeholder="Новый пункт — Enter добавляет"
              value={newLine}
              onChange={(e) => setNewLine(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && newLine.trim()) {
                  void save([...lines, ...parseChecklist(newLine)])
                  setNewLine('')
                }
              }} />
          </div>
          <div className="cl-hint">Текстовый режим: <code>- ~ x + ! ?</code> статусы пунктов (<code>?</code> — не выполнено; причина у <code>?</code> и <code>x</code> — после « — »), <code>#…#####</code> заголовки</div>
        </div>
      )}
    </Collapsible>
  )
}
