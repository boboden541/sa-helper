// Диалог создания — .modal > .modal-card > .cr-form (design_mockup/app.js:1623-1669):
// ввод переживает перерисовки, после успеха поля очищаются, проект/тип/автор — стартовые.

import { useEffect, useState } from 'react'
import { api } from '../../api/client'
import { RichText } from '../../shared/editor/RichText'
import { useApp } from '../../app/store'
import { attachmentsApi, type AttachmentDraft } from '../../api/attachments'
import { AttachmentForm } from '../task-card/parts/AttachmentForm'
import { toast } from '../../shared/toast'

interface CreateState {
  projectId: string
  type: string
  title: string
  priority: string
  authorTag: string
  tags: string
  descriptionMd: string
  descMode: 'visual' | 'md'
  psiPath: string
  repoPath: string
}

// черновик формы между открытиями диалога (переживает размонтирование)
let lastCreateState: CreateState | null = null

export function CreateDialog({ onClose, prefill }: {
  onClose: () => void
  prefill?: { title?: string; descriptionMd?: string; type?: string; command?: string }
}) {
  const [state, setState] = useState<CreateState>(() => ({
    ...(lastCreateState ?? {
      projectId: 'AH', type: 'common_task', title: '', priority: '',
      authorTag: 'by_human', tags: '', descriptionMd: '', descMode: 'visual', psiPath: '',
      repoPath: '',
    }),
    ...(prefill
      ? {
          title: prefill.title ?? '',
          descriptionMd: prefill.descriptionMd ?? '',
          // команда этапа открывает задачу своего типа (task_type во frontmatter)
          ...(prefill.type ? { type: prefill.type } : {}),
        }
      : {}),
  }))
  const [error, setError] = useState<string | null>(null)
  // вложения (СТ FNR-22 5.5): путь проверяется сразу в форме, прикрепляются
  // после создания задачи — у вложения есть код задачи только тогда
  const [attachments, setAttachments] = useState<AttachmentDraft[]>([])
  const [addingAtt, setAddingAtt] = useState(false)
  const [psiWarn, setPsiWarn] = useState<{ custom: string } | null>(null)
  const [projects, setProjects] = useState<{ mnemonic: string; name: string; isArchived: boolean }[]>([])
  const [projQ, setProjQ] = useState<string | null>(null)
  useEffect(() => {
    void api.projects().then((list) => {
      setProjects(list)
      // дефолт — реальный проект (активный фильтр доски, иначе первый в списке):
      // раньше был захардкожен внутренний 'AH', которого у клиента нет
      setState((s) => {
        const active = useApp.getState().project
        if (active && list.some((x) => x.mnemonic === active)) return { ...s, projectId: active }
        if (list.some((x) => x.mnemonic === s.projectId)) return s
        return { ...s, projectId: list[0]?.mnemonic ?? s.projectId }
      })
    }).catch(() => {})
  }, [])
  const set = (patch: Partial<CreateState>) => setState((s) => ({ ...s, ...patch }))
  useEffect(() => { lastCreateState = state }, [state])
  const [repos, setRepos] = useState<{ label: string; repoPath: string | null }[]>([])
  useEffect(() => {
    if (!['common_task', 'story', 'bug'].includes(state.type) || !state.projectId) return
    void api.projectRepos(state.projectId).then((r) => setRepos(r.repos)).catch(() => setRepos([]))
  }, [state.projectId, state.type])

  const submit = async (psiPath?: string) => {
    try {
      const created = await api.createTask({
        projectId: state.projectId, type: state.type, title: state.title,
        priority: state.priority, authorTag: state.authorTag,
        tags: state.tags.split(/[\s,]+/).filter(Boolean),
        descriptionMd: state.descriptionMd,
        psiPath: psiPath ?? (state.psiPath.trim() || undefined),
        repoPath: state.repoPath.trim() || undefined,
      })
      for (const d of attachments) {
        try {
          await attachmentsApi.addDraft(created.code, d)
        } catch (e) {
          toast(`${created.code}: вложение ${d.name} не прикреплено — ${(e as Error).message}`, 'bad')
        }
      }
      setAttachments([])
      setState((s) => ({ ...s, title: '', priority: '', tags: '', descriptionMd: '', psiPath: '', repoPath: '' }))
      onClose()
    } catch (err) {
      setError((err as Error).message)
    }
  }

  return (
    <div className="modal" onClick={psiWarn ? undefined : onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()}>
        {psiWarn && (
          <div className="modal psi-warn" onClick={(e) => e.stopPropagation()}>
            <div className="modal-card">
              <div className="blk-h"><h3 style={{ fontSize: 15 }}>Не указан путь сохранения документа ПСИ</h3></div>
              <div className="f-field">
                <label>Указать путь вручную</label>
                <div style={{ display: 'flex', gap: 8 }}>
                  <input value={psiWarn.custom} placeholder="/Users/…/документы/psi.md или папка внутри проекта"
                    onChange={(e) => setPsiWarn({ custom: e.target.value })} />
                  <button className="btn primary" disabled={!psiWarn.custom.trim()}
                    onClick={() => {
                      const pp = psiWarn.custom.trim()
                      set({ psiPath: pp })
                      setPsiWarn(null)
                      void submit(pp)
                    }}>Указать путь</button>
                </div>
              </div>
              <div className="f-field">
                <label>Продолжить со стандартным путём (недоступно для изменения)</label>
                <div style={{ display: 'flex', gap: 8 }}>
                  <input value=".harness/psi/<код истории>/psi.md" disabled className="mono" />
                  <button className="btn" onClick={() => {
                    set({ psiPath: '' })
                    setPsiWarn(null)
                    void submit('')
                  }}>Продолжить</button>
                </div>
              </div>
              <div className="edit-actions">
                <button className="btn" onClick={() => setPsiWarn(null)}>Вернуться к форме</button>
              </div>
            </div>
          </div>
        )}
        <div className="blk-h"><h3 style={{ fontSize: 15 }}>Новая задача</h3></div>
        {error && <div className="callout bad"><span className="ci">!</span><div className="body">{error}</div></div>}
        <div className="cr-form">
          <div className="f-field" style={{ position: 'relative' }}>
            <label>Проект (поиск по названию или мнемонике)</label>
            <input value={projQ ?? state.projectId}
              placeholder="AH — AI Harness…"
              onChange={(e) => { setProjQ(e.target.value); set({ projectId: e.target.value.toUpperCase() }) }} />
            {projQ !== null && (
              <div className="proj-drop">
                {projects.filter((pr) => !pr.isArchived && (
                  !projQ.trim() || pr.name.toLowerCase().includes(projQ.toLowerCase())
                  || pr.mnemonic.toLowerCase().includes(projQ.toLowerCase()))).map((pr) => (
                  <div key={pr.mnemonic} className="rel" onClick={() => { set({ projectId: pr.mnemonic }); setProjQ(null) }}>
                    <span className="code">{pr.mnemonic}</span><span className="rt">{pr.name}</span>
                  </div>
                ))}
                {!projects.filter((pr) => !pr.isArchived && (
                  !projQ.trim() || pr.name.toLowerCase().includes(projQ.toLowerCase())
                  || pr.mnemonic.toLowerCase().includes(projQ.toLowerCase()))).length
                  && <div className="muted" style={{ fontSize: 12 }}>Проект не найден — проверьте мнемонику в «Настройки → Проекты»</div>}
              </div>)}
          </div>
          <div className="f-field"><label>Тип задачи</label>
            <select value={state.type} onChange={(e) => set({ type: e.target.value })}>
              {['common_task', 'story', 'qa_task', 'bug', 'analyse_task'].map((t) => <option key={t}>{t}</option>)}
            </select></div>
          {['common_task', 'story', 'bug'].includes(state.type) && repos.length > 1 && (
            <div className="f-field"><label>Репозиторий доработки</label>
              <select value={state.repoPath} onChange={(e) => set({ repoPath: e.target.value })}>
                <option value="">— не указан —</option>
                {repos.map((r) => <option key={r.repoPath ?? ''} value={r.repoPath ?? ''}>{r.label}</option>)}
              </select></div>
          )}
          {state.type === 'story' && (
            <div className="f-field" style={{ gridColumn: '1 / -1' }}>
              <label>Путь сохранения документа ПСИ (необязательно)</label>
              <input value={state.psiPath}
                placeholder="ПСИ: например /Users/me/Документы/psi.md — если пусто, стандартный путь"
                onChange={(e) => set({ psiPath: e.target.value })} />
            </div>)}
          <div className="f-field" style={{ gridColumn: '1 / -1' }}><label>Название (1–64)</label>
            <input value={state.title} maxLength={64} onChange={(e) => set({ title: e.target.value })} /></div>
          <div className="f-field"><label>Приоритет — обязателен, по умолчанию не проставлен</label>
            <select value={state.priority} onChange={(e) => set({ priority: e.target.value })}>
              <option value="">— не проставлен —</option>
              {['low', 'medium', 'high', 'critical'].map((p) => <option key={p}>{p}</option>)}
            </select></div>
          <div className="f-field"><label>Автор</label>
            <select value={state.authorTag} onChange={(e) => set({ authorTag: e.target.value })}>
              <option value="by_human">Человек</option>
              <option value="by_ai">Агент</option>
            </select></div>
          <div className="f-field" style={{ gridColumn: '1 / -1' }}><label>Теги (до 5, через пробел; авторский добавится сам)</label>
            <input value={state.tags} onChange={(e) => set({ tags: e.target.value })} /></div>
          {prefill?.command && (
            <div className="muted" style={{ gridColumn: '1 / -1', fontSize: 12.5 }}>
              Задачу возьмёт агент конвейера: на первом этапе он выполнит{' '}
              <span className="code">/{prefill.command}</span>. Опишите проблему в описании — это его вход.
            </div>
          )}
          <div className="f-field" style={{ gridColumn: '1 / -1' }}>
            <label>Описание <span className="mode-tabs" style={{ marginLeft: 8 }}>
              <button className={state.descMode === 'visual' ? 'active' : ''} onClick={() => set({ descMode: 'visual' })}>Визуально</button>
              <button className={state.descMode === 'md' ? 'active' : ''} onClick={() => set({ descMode: 'md' })}>Markdown</button>
            </span></label>
            {state.descMode === 'visual'
              ? <RichText markdown={state.descriptionMd} onChange={(md) => set({ descriptionMd: md })} />
              : <textarea rows={6} value={state.descriptionMd} onChange={(e) => set({ descriptionMd: e.target.value })} />}
          </div>
          <div className="f-field" style={{ gridColumn: '1 / -1' }}>
            <label>Вложения (файлы и пути на устройстве; в git не попадают)</label>
            {attachments.map((d, i) => (
              <div key={`${d.name}-${i}`} className="rel">
                <span className="code">{d.name}</span>
                <span className="rt">{d.description} · {d.mode === 'upload' ? d.file?.name : d.sourcePath}{d.isReference ? ' · эталон' : ''}</span>
                <button className="btn small" onClick={() => setAttachments((list) => list.filter((_, j) => j !== i))}>Убрать</button>
              </div>
            ))}
            {addingAtt ? (
              <AttachmentForm submitLabel="Добавить" onCancel={() => setAddingAtt(false)}
                onSubmit={async (d) => {
                  if (attachments.some((x) => x.name === d.name)) throw new Error('имя уже есть среди вложений задачи')
                  setAttachments((list) => [...list, d])
                  setAddingAtt(false)
                }} />
            ) : (
              <button className="btn small" style={{ justifySelf: 'start' }} onClick={() => setAddingAtt(true)}>＋ вложение</button>
            )}
          </div>
        </div>
        <div className="edit-actions" style={{ justifyContent: 'flex-end' }}>
          <button className="btn" onClick={onClose}>Отмена</button>
          <button className="btn primary" onClick={() => {
            if (state.type === 'story' && !state.psiPath.trim() && psiWarn === null) {
              setPsiWarn({ custom: '' })
              return
            }
            void submit()
          }}>Создать</button>
        </div>
      </div>
    </div>
  )
}
