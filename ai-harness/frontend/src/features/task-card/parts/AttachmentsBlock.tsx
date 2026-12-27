// Блок «Вложения» карточки задачи (СТ FNR-22 5.5): материалы задачи вне git —
// загруженные файлы и пути на устройстве с версиями в хранилище конвейера.
// Унаследованные от истории — «из истории <код>», только чтение.

import { useEffect, useState } from 'react'
import { attachmentsApi, type Attachment, type VersionFiles } from '../../../api/attachments'
import { toast } from '../../../shared/toast'
import { AttachmentForm, READ_LABEL } from './AttachmentForm'
import { Collapsible } from './Collapsible'

const IMG = /\.(png|jpe?g|gif|webp)$/i
const TEXT = /\.(txt|md|markdown|json|csv|tsv|ya?ml|sql|css|scss|html?|js|mjs|ts|tsx|jsx|py|xml|svg|toml|ini|sh|log|puml)$/i

function when(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getDate())}.${p(d.getMonth() + 1)} ${p(d.getHours())}:${p(d.getMinutes())}`
}

export function AttachmentsBlock({ code }: { code: string }) {
  const [items, setItems] = useState<Attachment[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)
  const [open, setOpen] = useState<string | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  const reload = () => {
    void attachmentsApi.list(code)
      .then((r) => { setItems(r.items); setLoadError(null) })
      .catch((e: Error) => { setItems(null); setLoadError(e.message) })
  }
  useEffect(reload, [code])

  const act = (p: Promise<unknown>, ok: string) => {
    void p.then(() => { toast(ok, 'auto'); reload() }).catch((e: Error) => toast(e.message, 'bad'))
  }

  return (
    <Collapsible id="attachments" taskId={code} title="Вложения"
      badge={items?.length ? <span className="progr">{items.length}</span> : undefined}
      right={<button className="btn small" onClick={() => setAdding(!adding)}>＋ вложение</button>}>
      {loadError && (
        <div className="callout bad" role="alert"><span className="ci">!</span>
          <div className="body">Список вложений не загрузился: {loadError}{' '}
            <button className="btn small" onClick={reload}>Повторить</button></div></div>
      )}
      {items === null && !loadError && <div className="muted" style={{ fontSize: 12 }}>Загрузка…</div>}
      {items?.length === 0 && !adding && (
        <div className="muted" style={{ fontSize: 12 }}>
          Вложений нет. Приложите файл или укажите путь к файлу или папке на устройстве: в git они не попадут,
          агенты получат копию-версию.
        </div>
      )}
      {items?.map((a) => (
        <div key={a.name} className="att-row" data-name={a.name} style={{ padding: '6px 0', borderBottom: '1px solid var(--border)' }}>
          <div style={{ display: 'flex', gap: 8, alignItems: 'baseline', flexWrap: 'wrap' }}>
            <b className="mono">{a.name}</b>
            {a.isReference && <span className="linkchip hard">эталон</span>}
            <span className="muted" style={{ fontSize: 12 }}>
              {a.sourceKind === 'upload' ? 'файл' : a.isFolder ? 'путь · папка' : 'путь'}
              {a.version !== null && ` · v${a.version} от ${when(a.versionAt)}`}
              {' · '}{READ_LABEL[a.readability] ?? a.readability}
              {a.isFolder && ` (${a.files.length} файлов: прочтут ${a.readabilityCounts.full}, частично ${a.readabilityCounts.partial}, не прочтут ${a.readabilityCounts.none})`}
            </span>
            {a.inheritedFrom && <span className="linkchip">из истории {a.inheritedFrom}</span>}
          </div>
          <div style={{ fontSize: 13, margin: '2px 0' }}>{a.description}</div>
          {a.warning && (
            <div className="callout warn"><span className="ci">⚠</span><div className="body">{a.warning}</div></div>
          )}
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <button className="btn small" onClick={() => setOpen(open === a.name ? null : a.name)}>
              {open === a.name ? 'Скрыть' : 'Открыть'}</button>
            {!a.inheritedFrom && (
              <>
                {a.sourceKind === 'path' ? (
                  <button className="btn small" onClick={() => act(attachmentsApi.refresh(code, a.name), `Вложение ${a.name}: версия снята`)}>Обновить сейчас</button>
                ) : (
                  <label className="btn small">Заменить файл
                    <input type="file" hidden onChange={(e) => {
                      const f = e.target.files?.[0]
                      e.target.value = '' // тот же файл ещё раз — снова событие change
                      if (f) act(attachmentsApi.refresh(code, a.name, f), `Вложение ${a.name}: файл заменён`)
                    }} />
                  </label>
                )}
                <button className="btn small" onClick={() => setEditing(editing === a.name ? null : a.name)}>Изменить</button>
                <button className="btn small" onClick={() => {
                  if (window.confirm(`Убрать вложение ${a.name} из задачи? Версии сохранятся для истории проверок.`)) {
                    act(attachmentsApi.remove(code, a.name), `Вложение ${a.name} убрано`)
                  }
                }}>Убрать</button>
              </>
            )}
          </div>
          {editing === a.name && (
            <EditAttachment item={a} onCancel={() => setEditing(null)}
              onSave={async (body) => {
                await attachmentsApi.patch(code, a.name, body)
                toast(`Вложение ${a.name} изменено`, 'auto')
                setEditing(null)
                reload()
              }} />
          )}
          {open === a.name && a.version !== null && <AttachmentViewer code={code} item={a} />}
        </div>
      ))}
      {adding && (
        <AttachmentForm onCancel={() => setAdding(false)}
          onSubmit={async (d) => {
            await attachmentsApi.addDraft(code, d)
            toast(`Вложение ${d.name} прикреплено`, 'auto')
            setAdding(false)
            reload()
          }} />
      )}
    </Collapsible>
  )
}

function EditAttachment({ item, onSave, onCancel }: {
  item: Attachment
  onSave: (body: { description?: string; isReference?: boolean }) => Promise<void>
  onCancel: () => void
}) {
  const [description, setDescription] = useState(item.description)
  const [isReference, setIsReference] = useState(item.isReference)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  // форма закрывается только после ответа API: ошибка остаётся рядом с правкой
  const save = () => {
    setBusy(true)
    void onSave({ description, isReference })
      .catch((e: Error) => setError(e.message))
      .finally(() => setBusy(false))
  }
  return (
    <div style={{ display: 'grid', gap: 6, marginTop: 6 }}>
      {error && <div className="callout bad" role="alert"><span className="ci">!</span><div className="body">{error}</div></div>}
      <input aria-label="Описание вложения" value={description} onChange={(e) => setDescription(e.target.value)} />
      <label style={{ display: 'flex', gap: 6, alignItems: 'center', fontSize: 13 }}>
        <input type="checkbox" checked={isReference} onChange={(e) => setIsReference(e.target.checked)} /> Это эталон
      </label>
      <div className="edit-actions">
        <button className="btn primary" disabled={busy} onClick={save}>Сохранить</button>
        <button className="btn" onClick={onCancel}>Отмена</button>
      </div>
    </div>
  )
}

function AttachmentViewer({ code, item }: { code: string; item: Attachment }) {
  const version = item.version ?? 1
  const [listing, setListing] = useState<VersionFiles | null>(null)
  const [path, setPath] = useState<string | null>(item.isFolder ? null : item.files[0] ?? null)
  useEffect(() => {
    if (item.isFolder) void attachmentsApi.files(code, item.name, version).then(setListing).catch(() => setListing({ files: [], derived: [] }))
  }, [code, item.name, item.isFolder, version])
  return (
    <div className="att-view" style={{ margin: '6px 0' }}>
      {item.isFolder && (
        <div style={{ maxHeight: 220, overflow: 'auto', fontSize: 12 }}>
          {listing?.files.map((f) => (
            <button key={f.path} type="button" className="rel" aria-pressed={path === f.path}
              style={{ width: '100%', textAlign: 'left', background: 'none', border: 'none', font: 'inherit', color: 'inherit' }}
              onClick={() => setPath(f.path)}>
              <span className="mono rt">{f.path}</span>
              <span className="muted">{f.readability ? READ_LABEL[f.readability] : ''}</span>
            </button>
          ))}
          {listing && !listing.files.length && <div className="muted">Файлов нет</div>}
        </div>
      )}
      {path && <FilePreview url={attachmentsApi.fileUrl(code, item.name, version, item.isFolder ? path : undefined)} path={path} />}
    </div>
  )
}

function FilePreview({ url, path }: { url: string; path: string }) {
  const [text, setText] = useState<string | null>(null)
  const isText = TEXT.test(path)
  useEffect(() => {
    setText(null)
    if (!isText) return
    // переключение файла отменяет прежний запрос: ответ старого не затрёт новый
    const ctrl = new AbortController()
    void fetch(url, { credentials: 'same-origin', signal: ctrl.signal })
      .then((r) => {
        if (!r.ok) throw new Error(`файл не открылся (HTTP ${r.status})`)
        return r.text()
      })
      .then((t) => setText(t.slice(0, 20000)))
      .catch((e: Error) => { if (!ctrl.signal.aborted) setText(`⚠ ${e.message}`) })
    return () => ctrl.abort()
  }, [url, isText])
  if (IMG.test(path)) return <img src={url} alt={path} style={{ maxWidth: '100%', marginTop: 6 }} />
  if (/\.pdf$/i.test(path)) {
    return (
      <div style={{ marginTop: 6 }}>
        <a href={url} target="_blank" rel="noreferrer">Открыть PDF в новой вкладке</a>
        <iframe title={path} src={url} style={{ width: '100%', height: 420, border: '1px solid var(--border)', marginTop: 6 }} />
      </div>
    )
  }
  if (isText) return <pre className="mono" style={{ maxHeight: 320, overflow: 'auto', fontSize: 12, marginTop: 6 }}>{text ?? 'Загрузка…'}</pre>
  return <a href={url} style={{ display: 'inline-block', marginTop: 6 }}>Скачать {path}</a>
}
