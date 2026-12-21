// Вкладка «Агенты и матрица» — agents-grid + agent-editor (скиллы, tools_dir, MCP)
// и матрица назначений table.mx с ag-cell/AgCellPopover. Перенесено из монолита
// Settings.tsx разметка 1:1.

import { useEffect, useRef, useState } from 'react'
import { api } from '../../../api/client'
import { toast } from '../../../shared/toast'
import { FLOW_TYPES } from '../shared'

export function AgentsAndMatrix() {
  const [agents, setAgents] = useState<{ id: string; name: string; role: string; connectionId: string; isPreset: boolean; model: string; allowedTools: string[]; mcpServers: Record<string, unknown> | null; agentDir: string; skills: string[] }[]>([])
  const [users, setUsers] = useState<{ id: string; name: string; userType: string }[]>([])
  const [editor, setEditor] = useState<{ id?: string; name: string; conn: string; model: string; tools: string; mcpJson: string; agentDir: string; skills: string[] } | null>(null)
  // инструменты реестра — скиллы и команды: этап конвейера (/fnr-*) — команда,
  // она вызывается в начале прогона так же, как скилл
  const [regSkills, setRegSkills] = useState<{ name: string; status: string; kind: string }[]>([])
  const [conns, setConns] = useState<{ id: string; name: string; protocol: string; model: string; isActive: boolean }[]>([])
  const [note, setNote] = useState<string | null>(null)
    const reload = async () => {
    void fetch('/api/v1/tools').then((r) => r.json()).then((d) => setRegSkills(
      (d.items ?? []).filter((i: { kind: string }) => i.kind === 'skill' || i.kind === 'command').map(
        (i: { name: string; status: string; kind: string }) => (
          { name: i.name, status: i.status, kind: i.kind })))).catch(() => {})
    setAgents(await api.agents())
    setUsers(await api.users())
    void api.requestProviders().then(setConns).catch(() => {})
  }
  useEffect(() => { void reload() }, [])


  const clone = async (id: string) => {
    const res = await fetch(`/api/v1/agents/${id}/clone`, { method: 'POST' })
    const body = await res.json().catch(() => ({}))
    if (!res.ok) setNote(body.message)
    else { toast(`Клонирован: ${body.name}`, 'ok'); void reload() }
  }
  const remove = async (id: string, name: string) => {
    const res = await fetch(`/api/v1/agents/${id}`, { method: 'DELETE' })
    const body = await res.json().catch(() => ({}))
    if (!res.ok) setNote(body.message)
    else { toast(`Агент ${name} удалён`, 'ok'); void reload() }
  }
  const saveEditor = async () => {
    if (!editor) return
    let mcp: Record<string, unknown> | null = null
    if (editor.mcpJson.trim()) {
      try { mcp = JSON.parse(editor.mcpJson) } catch { setNote('MCP-серверы: некорректный JSON'); return }
    }
    const payload = { name: editor.name,
      connectionId: editor.conn,
      model: editor.model.trim(),
      allowedTools: editor.tools.split(/[\s,]+/).filter(Boolean),
      mcpServers: mcp, agentDir: editor.agentDir.trim(), skills: editor.skills }
    const res = editor.id
      ? await fetch(`/api/v1/agents/${editor.id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload) })
      : await fetch('/api/v1/agents', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload) })
    const body = await res.json().catch(() => ({}))
    if (!res.ok) { setNote(body.message); return }
    setEditor(null); setNote(null); void reload()
  }

  return (
    <div className="set-body">
      {note && <div className="check-row err">{note}</div>}
      <div className="flow-toolbar">
        <div className="q-sec" style={{ margin: 0 }}>Пользователи-агенты</div>
        <span className="sp" />
        <button className="btn primary small" onClick={() => setEditor({
          name: '', conn: '', model: '',
          tools: '', mcpJson: '', agentDir: '', skills: [] })}>＋ Агент</button>
      </div>
      <div className="agents-grid">
        {agents.map((a) => (
          <div key={a.id} className="agent-card">
            <div className="flex">
              <span className="eve-ava" style={{ background: 'var(--surface3)', color: 'var(--text2)' }}>{a.name.slice(0, 1)}</span>
              <b>{a.name}</b>
              {a.isPreset && <span className="mini-chip">предустановленный</span>}
              <span className="sp" />
              <button className="link" style={{ fontSize: 12 }} onClick={() => setEditor({ id: a.id, name: a.name, conn: a.connectionId ?? '', model: a.model ?? '', tools: (a.allowedTools ?? []).join(', '), mcpJson: a.mcpServers ? JSON.stringify(a.mcpServers, null, 2) : '', agentDir: a.agentDir ?? '', skills: a.skills ?? [] })}>править</button>
              <span className="muted">·</span>
              <button className="link" style={{ fontSize: 12 }} onClick={() => void clone(a.id)}>клонировать</button>
              <span className="muted">·</span>
              <button className="link" style={{ fontSize: 12, color: 'var(--danger)' }} onClick={() => void remove(a.id, a.name)}>удалить</button>
            </div>
            <div className="muted" style={{ fontSize: 12.5, marginTop: 6 }}>{a.role}</div>
            <div className="flex mt8" style={{ flexWrap: 'wrap' }}>
              <span className="mini-chip">{a.connectionId ? `подключение: ${conns.find((c) => c.id === a.connectionId)?.name ?? 'своё'}` : 'активное подключение'}</span>
              {a.model && <span className="mini-chip">модель: {a.model}</span>}
              {a.agentDir && <span className="mini-chip">папка скиллов</span>}
              {!!a.skills?.length && <span className="mini-chip">инструменты: {a.skills.join(', ')}</span>}
              {a.mcpServers && <span className="mini-chip">MCP: {Object.keys(a.mcpServers).length}</span>}
              {!!a.allowedTools?.length && <span className="mini-chip">инструменты: {a.allowedTools.length}</span>}
            </div>
          </div>
        ))}
      </div>
      {editor && (
        <div className="agent-editor mt12">
          <div className="q-sec">{editor.id ? 'Правка агента' : 'Новый агент'}</div>
          <div className="ag-fields">
            <div className="f-field"><label>Название</label>
              <input value={editor.name} onChange={(e) => setEditor({ ...editor, name: e.target.value })} /></div>
            <div className="f-field"><label>Модель прогона (переопределение поверх подключения; пусто — модель подключения)</label>
              <input
                value={editor.model}
                placeholder={`по умолчанию: ${(conns.find((c) => c.id === editor.conn) ?? conns.find((c) => c.isActive))?.model ?? 'из подключения'}`}
                onChange={(e) => setEditor({ ...editor, model: e.target.value })}
              /></div>
            <div className="f-field"><label>Подключение (провайдер) — чей токен и адрес использует агент; пусто — глобальное активное</label>
              <select value={editor.conn} onChange={(e) => setEditor({ ...editor, conn: e.target.value, model: '' })}>
                <option value="">Глобальное активное</option>
                {conns.map((c) => (
                  <option key={c.id} value={c.id}>{c.name} · {c.protocol} · {c.model}{c.isActive ? ' · активное' : ''}</option>
                ))}
              </select></div>
            <div className="f-field"><label>Инструменты через запятую (пусто — стандартный набор: Read, Grep, Glob, Edit, Write, Bash)</label>
              <input value={editor.tools} placeholder="Read, Edit, Bash"
                onChange={(e) => setEditor({ ...editor, tools: e.target.value })} /></div>

            <div className="f-field" style={{ gridColumn: '1 / -1' }}>
              <label>Инструменты из реестра — скиллы и команды. Первый в списке вызывается в начале прогона (этап конвейера — команда вида /fnr-*), остальные приложены к промту справочно; пусто — агент сам найдёт скиллы в папке инструментов</label>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                {regSkills.map((s) => (
                  <span key={s.name} className="mini-chip" style={{ cursor: 'pointer' }}
                    title={s.kind === 'command' ? 'Команда — вызывается как /имя в начале прогона, если стоит первой' : 'Скилл — роль и методология агента'}
                    onClick={() => setEditor({ ...editor, skills: editor.skills.includes(s.name)
                      ? editor.skills.filter((x) => x !== s.name)
                      : [...editor.skills, s.name] })}>
                    {editor.skills.includes(s.name) ? '✓ ' : ''}
                    {editor.skills[0] === s.name ? '▶ ' : ''}
                    {s.kind === 'command' ? '/' : ''}{s.name}
                  </span>
                ))}
                {regSkills.length === 0 && <span className="muted" style={{ fontSize: 12 }}>
                  Реестр пуст — просканируйте папку в «Настройки → Инструменты»</span>}
              </div>
            </div>
            <div className="f-field" style={{ gridColumn: '1 / -1' }}>
              <label>Папка агентов на вашем компьютере (необязательно) — подключается к работе агента без копий: скиллы, команды, субагенты. Если пусто — берётся глобальная папка инструментов</label>
              <input className="mono" value={editor.agentDir} placeholder="например /Users/me/projects/sa-helper/.claude"
                onChange={(e) => setEditor({ ...editor, agentDir: e.target.value })} /></div>
            <div className="f-field" style={{ gridColumn: '1 / -1' }}>
              <label>MCP-серверы — JSON (необязательно), например {'{"graph": {"type": "http", "url": "http://host.docker.internal:8000/mcp"}}'} (пусто — без MCP)</label>
              <textarea rows={3} className="mono" value={editor.mcpJson}
                onChange={(e) => setEditor({ ...editor, mcpJson: e.target.value })} /></div>
          </div>
          <div className="flex mt12">
            <button className="btn primary" onClick={() => void saveEditor()}>Сохранить</button>
            <button className="btn" onClick={() => setEditor(null)}>Отмена</button>
          </div>
        </div>
      )}

      <Matrix agentsAndUsers={users} />
    </div>
  )
}

function Matrix({ agentsAndUsers }: { agentsAndUsers: { id: string; name: string; userType: string }[] }) {
  const [typeKey, setTypeKey] = useState('common_task')
  const [statuses, setStatuses] = useState<{ key: string; label: string; stageDesc?: string }[]>([])
  const [matrix, setMatrix] = useState<Record<string, { userId: string; name: string; mode: string }[]>>({})
  const [note, setNote] = useState<string | null>(null)

  useEffect(() => {
    void api.flow(typeKey).then((f) => setStatuses(f.statuses.map((s) => ({ key: s.key, label: s.label, stageDesc: s.stageDesc }))))
    void api.matrix(typeKey).then((m) => setMatrix(m.matrix))
  }, [typeKey])

  const setEntries = async (statusKey: string, entries: { userId: string; mode: string }[]) => {
    try {
      await api.setMatrix(typeKey, statusKey, entries)
      setMatrix((m) => ({ ...m, [statusKey]: entries.map((e) => ({
        userId: e.userId, name: agentsAndUsers.find((p) => p.id === e.userId)?.name ?? '?', mode: e.mode })) }))
      setNote(null)
    } catch (err) { setNote((err as Error).message) }
  }

  return (
    <>
      <div className="q-sec" style={{ marginTop: 24 }}>Матрица назначений — кто работает на каждом статусе</div>
      <div className="flow-toolbar">
        <div className="seg">
          {FLOW_TYPES.map(([k, l]) => (
            <button key={k} className={typeKey === k ? 'active' : ''} onClick={() => setTypeKey(k)}>{l}</button>
          ))}
        </div>
        <span className="muted">несколько агентов — «параллельно» или «замещение»</span>
        {note && <span className="check-row err">{note}</span>}
      </div>
      <table className="tasks mx">
        <thead><tr><th className="mx-c1">Статус</th><th>Что происходит</th><th className="mx-c3">Агенты</th><th className="mx-c4">Режим</th></tr></thead>
        <tbody>
          {statuses.map((s) => {
            const entries = matrix[s.key] ?? []
            const mode = entries[0]?.mode ?? 'replacement'
            return (
              <tr key={s.key}>
                <td><b>{s.label}</b><br /><span className="muted mono" style={{ fontSize: 10 }}>{s.key}</span></td>
                <td className="muted">{s.stageDesc ?? ''}</td>
                <td>
                  <div className="ag-cell">
                    {entries.map((e) => (
                      <span key={e.userId} className="mini-chip" style={{ display: 'inline-flex', gap: 4, alignItems: 'center' }}>
                        {e.name}
                        <button title="Снять назначение" style={{ color: 'inherit' }}
                          onClick={() => void setEntries(s.key, entries.filter((x) => x.userId !== e.userId))}>✕</button>
                      </span>
                    ))}
                    <AgCellPopover statusKey={s.key} people={agentsAndUsers} entries={entries}
                      defaultMode={mode} onApply={(next) => void setEntries(s.key, next)} />
                  </div>
                </td>
                <td>
                  <select value={mode} onChange={(e) =>
                    void setEntries(s.key, entries.map((x) => ({ userId: x.userId, mode: e.target.value })))}
                    disabled={entries.length === 0}>
                    <option value="replacement">замещение</option>
                    <option value="parallel">параллельно</option>
                  </select>
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </>
  )
}

function AgCellPopover({ statusKey, people, entries, defaultMode, onApply }: {
  statusKey: string
  people: { id: string; name: string; userType: string }[]
  entries: { userId: string; name: string; mode: string }[]
  defaultMode: string
  onApply: (entries: { userId: string; mode: string }[]) => void
}) {
  const [open, setOpen] = useState(false)
  const [picked, setPicked] = useState<Record<string, boolean>>({})
  const [search, setSearch] = useState('')
  const [placement, setPlacement] = useState<'down' | 'up'>('down')
  const [align, setAlign] = useState<'left' | 'right'>('left')
  const containerRef = useRef<HTMLSpanElement>(null)
  const triggerRef = useRef<HTMLButtonElement>(null)

  const toggleOpen = () => {
    if (!open) {
      setPicked(Object.fromEntries(entries.map((e) => [e.userId, true])))
      setSearch('')
      if (triggerRef.current) {
        const rect = triggerRef.current.getBoundingClientRect()
        // boundary — скролл-контейнер вкладки настроек (.settings), не вьюпорт:
        // поповер клипается им, а не окном (анализ 06.11)
        const clip = triggerRef.current.closest('.settings')?.getBoundingClientRect()
        const bottomEdge = clip ? clip.bottom : window.innerHeight
        const topEdge = clip ? clip.top : 0
        const spaceBelow = bottomEdge - rect.bottom
        const spaceAbove = rect.top - topEdge
        setPlacement(spaceBelow < 380 && spaceAbove > spaceBelow ? 'up' : 'down')
        setAlign(rect.left + 330 > window.innerWidth ? 'right' : 'left')
      }
      setOpen(true)
    } else {
      setOpen(false)
    }
  }

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent | TouchEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false)
      }
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  const filteredPeople = people.filter((p) => {
    if (!search.trim()) return true
    const q = search.toLowerCase()
    const typeLabel = p.userType === 'agent' ? 'агент' : 'человек'
    return p.name.toLowerCase().includes(q) || typeLabel.includes(q)
  })

  return (
    <span ref={containerRef} style={{ position: 'relative' }}>
      <button ref={triggerRef} className="btn small" onClick={toggleOpen}>＋ назначить</button>
      {open && (
        <div
          className={`ag-pop ag-pop-${placement} ag-pop-${align}`}
          onClick={(e) => e.stopPropagation()}
        >
          <div className="ag-pop-head">
            <span style={{ fontWeight: 600 }}>Назначить на статус</span>
            <span className="muted mono" style={{ fontSize: 11 }}>{statusKey}</span>
          </div>

          {people.length > 5 && (
            <div className="ag-pop-search-wrap">
              <input
                type="text"
                className="ag-pop-search"
                placeholder="Поиск агента или человека..."
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                autoFocus
              />
            </div>
          )}

          <div className="ag-pop-list">
            {filteredPeople.map((p) => (
              <label key={p.id} className="f-check ag-pop-item">
                <input
                  type="checkbox"
                  checked={Boolean(picked[p.id])}
                  onChange={(e) => setPicked((prev) => ({ ...prev, [p.id]: e.target.checked }))}
                />
                <span className="ag-pop-name">{p.name}</span>
                <span className="muted" style={{ fontSize: 11, flexShrink: 0 }}>
                  ({p.userType === 'agent' ? 'агент' : 'человек'})
                </span>
              </label>
            ))}
            {filteredPeople.length === 0 && (
              <div className="muted" style={{ fontSize: 12, padding: '8px 4px', textAlign: 'center' }}>
                Ничего не найдено
              </div>
            )}
          </div>

          <div className="ag-pop-actions">
            <button
              className="btn small primary"
              onClick={() => {
                onApply(
                  Object.entries(picked)
                    .filter(([, on]) => on)
                    .map(([userId]) => ({
                      userId,
                      mode: entries.find((e) => e.userId === userId)?.mode ?? defaultMode,
                    }))
                )
                setOpen(false)
              }}
            >
              Применить
            </button>
            <button className="btn small" onClick={() => setOpen(false)}>
              Отмена
            </button>
          </div>
        </div>
      )}
    </span>
  )
}
