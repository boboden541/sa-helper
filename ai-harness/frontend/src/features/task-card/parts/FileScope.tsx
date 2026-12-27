// Охват файлов задачи / зона истории (FNR-22 4.6.2, 4.6.4): шаблоны путей,
// которые задача меняет. По нему автостарт не пускает параллельно задачи
// с общим горячим файлом, ревьюер видит правки вне охвата.

import { useState } from 'react'
import { api } from '../../../api/client'
import { toast } from '../../../shared/toast'
import { PENCIL } from './common'

export function FileScopeItem({ code, type, scope, reload }: {
  code: string
  type: string
  scope: string[] | null | undefined
  reload: () => void
}) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const items = scope ?? []
  const label = type === 'story' ? 'Зона' : 'Охват'
  const hint = type === 'story'
    ? 'Зона истории: правки этих путей вне истории получают предупреждение'
    : 'Охват файлов: задачи с общим горячим файлом не стартуют параллельно, правки вне охвата видит ревьюер'

  const save = async () => {
    const lines = draft.split('\n').map((l) => l.trim()).filter(Boolean)
    try {
      await api.patchTask(code, { fileScope: lines })
      toast(lines.length ? `${label}: ${lines.length} шабл.` : `${label} снят`, 'ok')
      setEditing(false)
      reload()
    } catch (err) {
      toast((err as Error).message, 'bad')
    }
  }

  return (
    <>
      <span className="meta-item" title={`${hint}${items.length ? `\n${items.join('\n')}` : ''}`}>
        <span className="lbl">{label}</span>
        {items.length
          ? <span className="mono" data-testid="file-scope">{items.length === 1 ? items[0] : `${items[0]} +${items.length - 1}`}</span>
          : <span className="muted" data-testid="file-scope">не объявлен</span>}
        <button className="pencil" title={`Изменить: ${label.toLowerCase()}`}
          dangerouslySetInnerHTML={{ __html: PENCIL }}
          onClick={() => { setDraft(items.join('\n')); setEditing(true) }} />
      </span>
      {editing && (
        <span className="meta-item file-scope-edit">
          <textarea aria-label={`${label}: шаблоны путей, по одному в строке`} rows={4} style={{ minWidth: 280 }}
            value={draft} placeholder="frontend/src/board/**" onChange={(e) => setDraft(e.target.value)} />
          <button className="btn small" onClick={() => void save()}>Сохранить</button>
          <button className="btn small" onClick={() => setEditing(false)}>Отмена</button>
        </span>
      )}
    </>
  )
}
