// Форма добавления вложения (СТ FNR-22 5.5): «Загрузить файл» или «Указать
// путь», имя, описание, маска для папки, «Это эталон». Путь проверяется сразу
// (кнопка «Проверить» и при отправке) — ошибка видна до прикрепления.
// Общая для карточки задачи и диалога создания.

import { useState } from 'react'
import { attachmentsApi, draftError, parseMask, type AttachmentDraft, type PathCheck } from '../../../api/attachments'

export const READ_LABEL: Record<string, string> = {
  full: 'агенты прочтут',
  partial: 'частично',
  none: 'не прочтут',
}

const EMPTY: AttachmentDraft = {
  mode: 'path', name: '', description: '', sourcePath: '', includeMask: '', isReference: false, file: null,
}

export function AttachmentForm({ onSubmit, onCancel, submitLabel = 'Прикрепить' }: {
  onSubmit: (draft: AttachmentDraft) => Promise<void>
  onCancel: () => void
  submitLabel?: string
}) {
  const [d, setD] = useState<AttachmentDraft>(EMPTY)
  const [error, setError] = useState<string | null>(null)
  const [check, setCheck] = useState<PathCheck | null>(null)
  const [busy, setBusy] = useState(false)
  const set = (patch: Partial<AttachmentDraft>) => { setD((s) => ({ ...s, ...patch })); setError(null) }

  const runCheck = async (): Promise<boolean> => {
    if (d.mode !== 'path') return true
    if (!d.sourcePath.trim()) { setError('укажите путь к файлу или папке на устройстве'); return false }
    try {
      setCheck(await attachmentsApi.check(d.sourcePath.trim(), parseMask(d.includeMask)))
      return true
    } catch (e) {
      setCheck(null)
      setError((e as Error).message)
      return false
    }
  }

  const submit = async () => {
    const invalid = draftError(d)
    if (invalid) { setError(invalid); return }
    setBusy(true)
    try {
      if (!(await runCheck())) return
      await onSubmit(d)
      setD(EMPTY); setCheck(null)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="att-form" style={{ display: 'grid', gap: 8, marginTop: 8 }}>
      <div className="mode-tabs">
        <button type="button" className={d.mode === 'upload' ? 'active' : ''} onClick={() => set({ mode: 'upload' })}>Загрузить файл</button>
        <button type="button" className={d.mode === 'path' ? 'active' : ''} onClick={() => set({ mode: 'path' })}>Указать путь</button>
      </div>
      {error && <div className="callout bad" role="alert"><span className="ci">!</span><div className="body">{error}</div></div>}
      <div className="f-field"><label htmlFor="att-name">Имя (латиница, цифры, дефис — для ссылок {'{att:имя}'})</label>
        <input id="att-name" value={d.name} placeholder="prototype" onChange={(e) => set({ name: e.target.value })} /></div>
      <div className="f-field"><label htmlFor="att-desc">Описание — что это и зачем (для агента)</label>
        <input id="att-desc" value={d.description} placeholder="Прототип экранов, эталон вёрстки"
          onChange={(e) => set({ description: e.target.value })} /></div>
      {d.mode === 'upload' ? (
        <div className="f-field"><label htmlFor="att-file">Файл</label>
          <input id="att-file" type="file" onChange={(e) => set({ file: e.target.files?.[0] ?? null })} /></div>
      ) : (
        <>
          <div className="f-field"><label htmlFor="att-path">Путь на устройстве (файл или папка)</label>
            <div style={{ display: 'flex', gap: 8 }}>
              <input id="att-path" value={d.sourcePath} placeholder="/Users/…/design/prototype"
                onChange={(e) => { set({ sourcePath: e.target.value }); setCheck(null) }} />
              <button type="button" className="btn small" onClick={() => void runCheck()}>Проверить</button>
            </div></div>
          <div className="f-field"><label htmlFor="att-mask">Маска для папки (необязательно, через запятую)</label>
            <input id="att-mask" value={d.includeMask} placeholder="prototype/**, inventory.md"
              onChange={(e) => { set({ includeMask: e.target.value }); setCheck(null) }} /></div>
          {check && (
            <div className="muted" style={{ fontSize: 12 }}>
              Путь виден: {check.isFolder ? `папка, ${check.files} файлов` : 'файл'} ·{' '}
              {READ_LABEL[check.readability]}
              {check.isFolder && ` (прочтут ${check.readabilityCounts.full}, частично ${check.readabilityCounts.partial}, не прочтут ${check.readabilityCounts.none})`}
            </div>
          )}
        </>
      )}
      <label style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 13 }}>
        <input type="checkbox" checked={d.isReference} onChange={(e) => set({ isReference: e.target.checked })} />
        Это эталон (с ним сравнивает визуальная сверка)
      </label>
      <div className="callout warn"><span className="ci">⚠</span>
        <div className="body">Агенты прочтут содержимое вложения — не прикладывайте секреты: ключи, пароли, персональные данные.</div></div>
      <div className="edit-actions">
        <button type="button" className="btn primary" disabled={busy} onClick={() => void submit()}>{submitLabel}</button>
        <button type="button" className="btn" onClick={onCancel}>Отмена</button>
      </div>
    </div>
  )
}
