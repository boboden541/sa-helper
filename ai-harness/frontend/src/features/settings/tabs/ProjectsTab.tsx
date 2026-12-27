// Вкладка «Проекты» — cm-row с CRUD (правка/архив/удаление). Перенесено из
// монолита Settings.tsx разметка 1:1. AH-301 (СТ FNR_17 §5.4.1): «Удалить»
// открывает диалог подтверждения (ProjectDeleteDialog) вместо прямого DELETE;
// строка показывает состояние паузы (время, автор, причина) и значок
// недоступного пути — модель строки переиспользуется из projectRowModel (5.2.1).

import { useEffect, useState } from 'react'
import { api, type ProjectInfo, type ProjectPassport } from '../../../api/client'
import { toast } from '../../../shared/toast'
import { fmtWhen, mergeProjectStates, pathTooltip, pathUnavailable } from '../../projects/projectRowModel'
import { PassportLine } from './PassportLine'
import { ProjectDeleteDialog } from './ProjectDeleteDialog'

export function Projects() {
  const [list, setList] = useState<ProjectInfo[]>([])
  const [edit, setEdit] = useState<{ id?: string; name: string; mnemonic: string; path: string; baseBranch: string; description: string; commandPolicyMode: string } | null>(null)
  const [del, setDel] = useState<{ id: string; mnemonic: string; name: string } | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [passports, setPassports] = useState<Record<string, ProjectPassport>>({})
  const reload = () => {
    void api.projects().then(setList).catch((err: Error) => setNote(err.message))
    // паспорт проверки (FNR-22 UI 5.3): отдельный запрос — сбой не мешает списку
    void api.projectPassports().then(setPassports).catch(() => setPassports({}))
  }
  useEffect(reload, [])
  // модель строки боковой панели (AH-295): pathUnavailable/pathTooltip — переиспользование
  const rows = mergeProjectStates(list, [])

  const save = async () => {
    if (!edit) return
    const res = edit.id
      ? await fetch(`/api/v1/projects/${edit.id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: edit.name, path: edit.path, baseBranch: edit.baseBranch, description: edit.description, commandPolicyMode: edit.commandPolicyMode }) })
      : await fetch('/api/v1/projects', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: edit.name, mnemonic: edit.mnemonic, path: edit.path, baseBranch: edit.baseBranch, description: edit.description, commandPolicyMode: edit.commandPolicyMode }) })
    const body = await res.json().catch(() => ({}))
    if (!res.ok) { setNote(body.message); return }
    setNote(null); setEdit(null); reload()
  }

  return (
    <div className="set-body">
      <div className="flow-toolbar">
        <button className="btn primary small" onClick={() => setEdit({ name: '', mnemonic: '', path: '', baseBranch: 'main', description: '', commandPolicyMode: '' })}>＋ Проект</button>
        {note && <span className="check-row err">{note}</span>}
      </div>
      {edit && (
        <div className="agent-editor mt12">
          <div className="q-sec">{edit.id ? 'Правка проекта' : 'Новый проект'}</div>
          <div className="ag-fields">
            <div className="f-field"><label>Название</label>
              <input value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })} /></div>
            <div className="f-field"><label>Мнемоника (2–10, A-Z0-9; неизменна)</label>
              <input value={edit.mnemonic} disabled={Boolean(edit.id)}
                onChange={(e) => setEdit({ ...edit, mnemonic: e.target.value.toUpperCase() })} /></div>
            <div className="f-field"><label>Путь на диске (репозиторий или мультирепозиторий; если папки нет — будет создана с git)</label>
              <input value={edit.path} onChange={(e) => setEdit({ ...edit, path: e.target.value })} /></div>
            <div className="f-field"><label>Базовая ветка</label>
              <input value={edit.baseBranch} onChange={(e) => setEdit({ ...edit, baseBranch: e.target.value })} /></div>
            <div className="f-field"><label>Политика команд агентов (переопределение для проекта)</label>
              <select value={edit.commandPolicyMode} onChange={(e) => setEdit({ ...edit, commandPolicyMode: e.target.value })}>
                <option value="">Как в глобальных настройках</option>
                <option value="auto">Auto — полная автономность (щит живого стека активен)</option>
                <option value="interactive">Интерактивный (спрашивать ASK)</option>
                <option value="off">Выкл (отладка)</option>
              </select></div>
            <div className="f-field" style={{ gridColumn: '1 / -1' }}><label>Описание</label>
              <input value={edit.description} onChange={(e) => setEdit({ ...edit, description: e.target.value })} /></div>
          </div>
          <div className="flex mt12">
            <button className="btn primary" onClick={() => void save()}>Сохранить</button>
            <button className="btn" onClick={() => setEdit(null)}>Отмена</button>
          </div>
        </div>
      )}
      {/* удаление — только через диалог с предпросмотром и мнемоникой (AH-301) */}
      {del && (
        <ProjectDeleteDialog
          project={del}
          onClose={() => setDel(null)}
          onSuccess={(r) => {
            toast(`Проект ${r.deleted.mnemonic} удалён. Копия: ${r.deleted.exportFile}`)
            setDel(null)
            reload()
          }}
          onSync={reload}
          onLoadError={(message) => { setDel(null); setNote(message) }}
        />
      )}
      <div className="col-mgr mt12">
        {rows.map((p) => (
          <div key={p.id} className={`prov-row ${p.isArchived ? 'proj-arch' : ''} ${p.paused ? 'proj-hold' : ''}`}>
            <div className="pr-main">
              <b><span className="mono">{p.mnemonic}</span> · {p.name}
                {p.commandPolicyMode && <span className="mini-chip" style={{ marginLeft: 6 }}>policy: {p.commandPolicyMode}</span>}
                {pathUnavailable(p) && <span className="path-warn" title={pathTooltip(p)}> ⚠</span>}
              </b>
              <div className="muted">
                {p.path} · ветка {p.baseBranch}{p.isArchived ? ' · в архиве' : ''}
                {/* состояние паузы: время, автор, причина (AC-5.4.1.8) */}
                {p.paused && ` · на паузе с ${fmtWhen(p.pausedAt)}, ${p.pausedBy ?? '—'}: ${p.pauseReason ?? 'причина не указана'}`}
              </div>
              <PassportLine passport={passports[p.id]} />
            </div>
            <div className="pr-actions">
              <button className="btn small" onClick={() => setEdit({ id: p.id, name: p.name, mnemonic: p.mnemonic, path: p.path ?? '', baseBranch: p.baseBranch ?? 'main', description: p.description ?? '', commandPolicyMode: p.commandPolicyMode ?? '' })}>Править</button>
              <button className="btn small" onClick={async () => {
                const res = await fetch(`/api/v1/projects/${p.id}/archive?archived=${!p.isArchived}`, { method: 'POST' })
                const body = await res.json().catch(() => ({}))
                if (!res.ok) setNote(body.message || 'Не удалось изменить архив'); else reload()
              }}>{p.isArchived ? 'Из архива' : 'В архив'}</button>
              <button className="btn danger small" onClick={() => setDel({ id: p.id, mnemonic: p.mnemonic, name: p.name })}>Удалить</button>
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}
