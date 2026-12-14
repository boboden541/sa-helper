// Каркас — точная DOM-структура design_mockup/index.html:11-128:
// side (logo/nav/proj/daemon/settings) + main (topbar/warnbar/filters/эраны)
// + scrim/drawer + eve-btn/eve-panel + modal + undo-chip + toasts.

import { useEffect, useRef, useState } from 'react'
declare const __APP_BUILD__: string
import { api, type PipelineProject, type PipelineWarning, type ProjectConveyorState, type ProjectInfo, type TaskCard } from '../api/client'
import { Board } from '../features/board/Board'
import { CreateDialog } from '../features/task-create/CreateDialog'
import { ListView } from '../features/task-list/ListView'
import { Settings } from '../features/settings/Settings'
import { TaskView } from '../features/task-card/TaskView'
import { EveChat } from '../features/assistant/Eve'
import { Login } from './Login'
import { useApp } from './store'
import { NotifRow, WarnBar } from './warnings'
import { currentToasts, subscribeToasts, toast } from '../shared/toast'
import { installUndoHotkey, lastUndoLabel, subscribeUndo, undoLast } from '../shared/undo'
import { approvalsMuted, refreshApprovals, subscribeApprovals, toggleApprovalsMute } from '../shared/approvals'
import { canceledOnly } from '../features/board/canceledFeed'
import { currentLiveProjects, subscribeLive } from '../shared/live'
import { mergeProjectStates, sameProjectStates } from '../features/projects/projectRowModel'
import { ProjectRow } from '../features/projects/ProjectRow'

const TYPE_FILTERS = [
  ['', 'Все'], ['story', 'Истории'], ['common_task', 'Задачи'],
  ['qa_task', 'QA'], ['bug', 'Баги'], ['analyse_task', 'Анализ'],
] as const

interface CreatePrefill { title?: string; descriptionMd?: string; type?: string; command?: string }

const TYPES_KEY = 'board.typeFilters'
// фильтр типов множественный: выбранные типы переживают перезагрузку
function loadTypeFilters(): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(TYPES_KEY) ?? '[]')
    return Array.isArray(value) ? value.filter((x): x is string => typeof x === 'string') : []
  } catch {
    return []
  }
}

// Команда может объявить тип задачи во frontmatter (task_type: analyse_task
// у /fnr-new-task): тогда диалог открывается с этим типом и пустым описанием —
// текст команды выполнит агент конвейера на первом этапе, а не человек
function commandTaskType(content: string): string | undefined {
  const fm = /^---\s*\n([\s\S]*?)\n---/.exec(content)
  return fm ? /^task_type:\s*([a-z0-9_]+)\s*$/m.exec(fm[1])?.[1] : undefined
}

// «⋯» в строке фильтров появляется, когда окно уже ~1200px; порог держится
// в одном месте — CSS-медиазапрос для этого меню не используется сознательно
export function useNarrowFilters(): boolean {
  const [narrow, setNarrow] = useState(() => window.matchMedia('(max-width: 1200px)').matches)
  useEffect(() => {
    const mq = window.matchMedia('(max-width: 1200px)')
    const h = (e: MediaQueryListEvent) => setNarrow(e.matches)
    mq.addEventListener('change', h)
    return () => mq.removeEventListener('change', h)
  }, [])
  return narrow
}

export function App() {
  const { view, theme, toggleTheme, applyHash, navigate, eveOpen, setEve } = useApp()
  const isTaskPage = view === 'task' && window.location.hash.endsWith('/page')
  const [tasks, setTasks] = useState<TaskCard[]>([])
  const [query, setQuery] = useState('')
  const [typeFilters, setTypeFilters] = useState<string[]>(loadTypeFilters)
  const [notifications, setNotifications] = useState<{ id: string; code: string; message: string }[]>([])
  const [createOpen, setCreateOpen] = useState(false)
  const [createPrefill, setCreatePrefill] = useState<CreatePrefill | undefined>()
  const [cmdOpen, setCmdOpen] = useState(false)
  const [cmds, setCmds] = useState<{ name: string; description?: string | null }[]>([])
  const fetchCmds = () => {
    if (cmds.length > 0) return
    void fetch('/api/v1/tools').then((r) => r.json()).then((d) => {
      setCmds((d.items ?? []).filter((i: { kind: string }) => i.kind === 'command').map(
        (i: { name: string; description?: string | null }) => ({ name: i.name, description: i.description })))
    }).catch(() => {})
  }
  const toggleCmds = () => {
    fetchCmds()
    setCmdOpen((v) => !v)
  }
  const runCommand = (name: string) => {
    setCmdOpen(false)
    void api.toolContent('command', name).then((t) => {
      const type = commandTaskType(t.content)
      setCreatePrefill(type
        ? { title: '', descriptionMd: '', type, command: name }
        : { title: name, descriptionMd: t.content })
      setCreateOpen(true)
    }).catch((err: Error) => toast(err.message, 'bad'))
  }
  const [undoLabel, setUndoLabel] = useState<string | null>(null)
  const [projects, setProjects] = useState<ProjectInfo[]>([])
  // живые состояния проектов (AH-295): поток ≤2 с, фолбэк-опрос ≤60 с ниже
  const [liveStates, setLiveStates] = useState<ProjectConveyorState[]>([])
  const [needLogin, setNeedLogin] = useState(false)
  const [boardEdit, setBoardEdit] = useState(false)
  const narrowFilters = useNarrowFilters()
  const [, force] = useState(0)

  useEffect(() => {
    applyHash(window.location.hash)
    const onHash = () => applyHash(window.location.hash)
    window.addEventListener('hashchange', onHash)
    const off = installUndoHotkey()
    return () => { window.removeEventListener('hashchange', onHash); off() }
  }, [applyHash])
  useEffect(() => subscribeUndo(() => setUndoLabel(lastUndoLabel())), [])
  useEffect(() => subscribeToasts(() => force((n) => n + 1)), [])

  const on401 = (err: Error & { status?: number }) => {
    if (err.status === 401) setNeedLogin(true)
    throw err
  }
  const project = useApp((s) => s.project)
  const setProject = useApp((s) => s.setProject)
  // фильтр «Скрыть завершённые» (решение владельца 28.10.2026): на доске
  // включён по умолчанию, в списке — нет; в будущем фильтров будет больше
  const [hideTerminal, setHideTerminal] = useState(view === 'board')
  useEffect(() => { setHideTerminal(view === 'board') }, [view])
  const [canceled, setCanceled] = useState<TaskCard[]>([])
  const reloadSeq = useRef(0)
  const canceledSeq = useRef(0)
  // Свёрнутая колонка «Отменено» + side-page отменённых (AH-191): отдельный
  // источник — не зависит от q/typeFilters/hideTerminal (счётчик при любом
  // фильтре типов), обновляется при смене проекта и вместе с reload (перевод
  // задачи в «Отменено» через доску двигает счётчик сразу). seq — как в reload:
  // устаревший ответ не перезаписывает свежий. Параметр status приносит T4
  // (AH-190); пока его нет, FastAPI молча игнорирует его — canceledOnly
  // замечает это по содержимому ответа и фильтрует на клиенте.
  const reloadCanceled = () => {
    const seq = ++canceledSeq.current
    void api.tasks({
      project: project ?? undefined,
      status: 'canceled',
      limit: '200',
    }).then((r) => { if (canceledSeq.current === seq) setCanceled(canceledOnly(r.items)) }).catch(on401)
  }
  const reload = () => {
    // лимит 200: доска/список не должны терять открытые задачи из-за
    // усечения выборки очередью (приоритет → баги → старые выше).
    // seq: устаревший ответ на быстрый ввод не перезаписывает свежий
    const seq = ++reloadSeq.current
    void api.tasks({
      q: query || undefined,
      type: typeFilters, // бэкенд принимает несколько значений type
      project: project ?? undefined,
      limit: '200',
      excludeTerminal: hideTerminal ? 'true' : undefined,
    }).then((r) => { if (reloadSeq.current === seq) setTasks(r.items) }).catch(on401)
    reloadCanceled()
  }
  // reloadCanceled вызывается внутри reload и читает project из свежего
  // замыкания — эффект и так перезапускается при смене проекта (deps ниже),
  // правило не видит сквозь двойную косвенность
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(reload, [query, typeFilters, view, project, hideTerminal])
  // «Система ждёт человека» — живой источник: опрос на тиках live-слоя и
  // раз в 10 с, при новых заявках — звук, уведомление браузера, заголовок
  const [approvalsMute, setApprovalsMute] = useState(approvalsMuted)
  useEffect(() => subscribeApprovals((items) => setNotifications(items)), [])
  useEffect(() => {
    try { localStorage.setItem(TYPES_KEY, JSON.stringify(typeFilters)) } catch { /* приватный режим */ }
  }, [typeFilters])
  const loadProjects = () => {
    void api.projects().then((list) => setProjects(list)).catch(() => {})
  }
  useEffect(loadProjects, [view])
  // Живые состояния проектов (AH-295, AC-5.2.1.9 ≤2 с): тот же live-слой, второй
  // EventSource на вкладку не заводится; сравнение по содержимому — тик потока
  // без изменений не перерисовывает строки
  useEffect(() => subscribeLive(() => {
    const next = currentLiveProjects()
    setLiveStates((cur) => (sameProjectStates(cur, next) ? cur : next))
  }), [])
  // Пауза поменялась не из этой вкладки — перечитать /projects (мета подсказки:
  // время, автор, причина живут только там)
  const pauseSig = useRef('')
  useEffect(() => {
    const sig = liveStates.map((x) => `${x.mnemonic}:${x.paused ? 1 : 0}`).sort().join(',')
    if (pauseSig.current !== '' && sig !== pauseSig.current) loadProjects()
    pauseSig.current = sig
  }, [liveStates])
  const [warnings, setWarnings] = useState<PipelineWarning[]>([])
  const [pipelineProjects, setPipelineProjects] = useState<PipelineProject[]>([])
  const [pipelinePaused, setPipelinePaused] = useState(false)
  const loadPipeline = () => {
    void api.pipelineStatus().then((r) => {
      setWarnings(r.warnings)
      // имя и время проверки пути плашка берёт из projects[] того же ответа —
      // один снимок на плашку и кнопку (СТ FNR_17 §5.1.2.2 п.7)
      setPipelineProjects(r.projects ?? [])
      setPipelinePaused(Boolean(r.paused))
      const projectsLive = r.projects ?? []
      setLiveStates((cur) => (sameProjectStates(cur, projectsLive) ? cur : projectsLive))
    }).catch(() => {})
  }
  const [connInfo, setConnInfo] = useState<{ name: string; model: string } | null | undefined>(undefined)
  useEffect(() => {
    loadPipeline()
    // фолбэк ≤60 с (AC-5.2.1.9): опрос состояния конвейера страхует поток —
    // при мёртвом SSE остаётся единственным каналом обновления строк
    const timer = setInterval(loadPipeline, 60000)
    void api.requestProviders().then((list) => {
      const a = list.find((c) => c.isActive)
      setConnInfo(a ? { name: a.name, model: a.model } : null)
    }).catch(() => setConnInfo(null))
    return () => clearInterval(timer)
  }, [view])

  const togglePipeline = () => {
    const to = !pipelinePaused
    const label = to ? 'Поставить конвейер на паузу?' : 'Возобновить конвейер?'
    const detail = to
      ? 'Автоматика остановлена: агенты не запускаются, зеркала историй и автоблокировки не исполняются — статусы задач зафиксированы, можно «подержать задачу» в любом статусе. Чат Eve продолжит работать.'
      : 'Демон возобновит автоматике: запуск агентов, зеркала историй, автоблокировки.'
    if (!window.confirm(`${label}\n\n${detail}`)) return
    void api.pipelinePause(to).then(() => setPipelinePaused(to))
      .catch((err: Error) => { toast(err.message, 'bad') })
  }

  const onEveCreate = () => setCreateOpen(true)
  useEffect(() => {
    const h = () => setCreateOpen(true)
    window.addEventListener('eve-open-create', h)
    return () => window.removeEventListener('eve-open-create', h)
  }, [])

  if (needLogin) return <Login onDone={() => { setNeedLogin(false); reload() }} />

  // ключ вида плашки — мнемоника проекта (warnings[].project): имя и
  // pathCheckedAt берутся из projects[] того же ответа pipeline-status
  const projectsByName = Object.fromEntries(pipelineProjects.map((p) => [p.mnemonic, p]))

  // строки реестра команд: общий вид для «⚡ Команда» (широкий экран) и «⋯» (узкий)
  const cmdRows = (closeMenu: boolean) => (
    <>
      {cmds.length === 0 && <div className="muted" style={{ fontSize: 12 }}>Реестр пуст — просканируйте папку в «Настройки → Инструменты»</div>}
      {cmds.map((c) => (
        <div key={c.name} className="rel" onClick={(e) => {
          if (closeMenu) e.currentTarget.closest('details')?.removeAttribute('open')
          runCommand(c.name)
        }}>
          <span className="code">/{c.name}</span>
          <span className="rt">{(c.description ?? '').slice(0, 70)}</span>
        </div>
      ))}
    </>
  )

  const filters = (
    <div className="filters" role="group" aria-label="Фильтр по типам задач — можно выбрать несколько">
      {TYPE_FILTERS.map(([key, label]) => key === '' ? (
        <button key={key} className={`chip-f ${typeFilters.length === 0 ? 'active' : ''}`}
          title="Показать задачи всех типов"
          aria-pressed={typeFilters.length === 0}
          onClick={() => setTypeFilters([])}>{label}</button>
      ) : (
        <button key={key} className={`chip-f ${typeFilters.includes(key) ? 'active' : ''}`}
          title="Можно выбрать несколько типов — колонки выбранных типов объединяются без дублей"
          aria-pressed={typeFilters.includes(key)}
          onClick={() => setTypeFilters((cur) => cur.includes(key) ? cur.filter((x) => x !== key) : [...cur, key])}>
          {label}</button>
      ))}
      <button className={`chip-f ${hideTerminal ? 'active' : ''}`}
        title="Терминальные статусы («Завершено», «Отменено») не показываются"
        onClick={() => setHideTerminal(!hideTerminal)}>скрыть завершённые</button>
      <span className="cnt">{tasks.length} задач</span>
      {view === 'board' && !narrowFilters && (
        <button className={`btn small ${boardEdit ? 'primary' : ''}`}
          title="Создавайте колонки, меняйте названия, цвета и порядок"
          onClick={() => setBoardEdit(!boardEdit)}>✎ Правка доски</button>
      )}
      <button className="btn small primary" onClick={() => setCreateOpen(true)}>+ Задача</button>
      {narrowFilters ? (
        // «⋯» собирает редкие действия доски; «+ Задача» видна на любой ширине
        <details className="pop filters-more"
          onToggle={(e) => { if ((e.target as HTMLDetailsElement).open) fetchCmds() }}>
          <summary className="icon-btn" title="Правка доски и команды"
            aria-label="Дополнительные действия доски">⋯</summary>
          <div className="pop-body">
            {view === 'board' && (
              <button className={`btn small ${boardEdit ? 'primary' : ''}`}
                onClick={(e) => {
                  setBoardEdit(!boardEdit)
                  e.currentTarget.closest('details')?.removeAttribute('open')
                }}>✎ Правка доски</button>
            )}
            <div className="ph">Команды</div>
            {cmdRows(true)}
          </div>
        </details>
      ) : (
        <div style={{ position: 'relative' }}>
          <button className="btn small" onClick={toggleCmds} title="Команды из папки инструментов">⚡ Команда</button>
          {cmdOpen && (
            <div className="proj-drop" style={{ right: 0 }}>
              {cmdRows(false)}
            </div>
          )}
        </div>
      )}
    </div>
  )

  return (
    <div className="app">
      <aside className="side">
        <div className="logo" title={`Сборка: ${__APP_BUILD__ ?? 'dev'}`}>
          <span className="logo-mark">
            <svg width="16" height="16" viewBox="0 0 16 16"><path d="M3 10.5L8 3l5 7.5M5.5 13l2.5-4 2.5 4" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"/></svg>
          </span>
          <div><b>AI-Harness</b><span>конвейер задач</span></div>
        </div>
        <button className={`nav-btn ${view === 'board' ? 'active' : ''}`} onClick={() => navigate('#board')}>Доска</button>
        <button className={`nav-btn ${view === 'list' ? 'active' : ''}`} onClick={() => navigate('#list')}>Список</button>
        <div className="side-h">Проекты</div>
        {mergeProjectStates(projects, liveStates).filter((p) => !p.isArchived).map((p) => (
          <ProjectRow key={p.mnemonic} row={p} active={project === p.mnemonic}
            onSelect={() => setProject(project === p.mnemonic ? null : p.mnemonic)}
            onSync={() => { loadProjects(); loadPipeline() }} />
        ))}
        <div className="side-foot">
          <div className="daemon">
            {pipelinePaused
              ? <><span className="dot" style={{ background: '#cf4436' }} /> Демон · ПАУЗА — статусы зафиксированы</>
              : <><span className="dot ok pulse" /> Демон · тик 30 с · агенты на своих статусах</>}
          </div>
          <button className={`ghost-btn ${view === 'settings' ? 'active' : ''}`} style={{ width: '100%' }}
            onClick={() => navigate('#settings/flow')}>⚙ Настройки</button>
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <h1 id="viewTitle">{view === 'list' ? 'Список задач' : view === 'settings' ? 'Настройки' : 'Доска задач'}</h1>
          <div className="seg" role="tablist" aria-label="Вид">
            <button className={view === 'board' ? 'active' : ''} onClick={() => navigate('#board')}>Доска</button>
            <button className={view === 'list' ? 'active' : ''} onClick={() => navigate('#list')}>Список</button>
          </div>
          <label className="search">
            <svg width="14" height="14" viewBox="0 0 16 16"><circle cx="7" cy="7" r="4.6" fill="none" stroke="currentColor" strokeWidth="1.5"/><path d="M10.5 10.5L14 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/></svg>
            <input type="search" placeholder="Поиск по названию или коду…"
              value={query} onChange={(e) => setQuery(e.target.value)} aria-label="Поиск задач" />
            <kbd>поиск</kbd>
          </label>
          {connInfo !== null ? (
            <span className="conn" title={`Активное ИИ-подключение: ${connInfo?.name} (${connInfo?.model})`}>
              <span className="dot" style={{ background: '#25935b' }} /> <span className="conn-label">{connInfo?.name}</span>
            </span>
          ) : (
            <button className="conn off" title="Активное ИИ-подключение не выбрано — нажмите, чтобы перейти к настройкам"
              onClick={() => navigate('#settings/providers')}>
              <span className="dot" style={{ background: '#c07d1e' }} /> <span className="conn-label">Подключение не настроено</span>
            </button>
          )}
          <details className="pop">
            <summary className="icon-btn" aria-label="Уведомления">
              <svg width="16" height="16" viewBox="0 0 16 16"><path d="M8 2a4.2 4.2 0 014.2 4.2c0 3 .9 4.2 1.5 4.8H2.3c.6-.6 1.5-1.8 1.5-4.8A4.2 4.2 0 018 2zM6.5 13.2a1.6 1.6 0 003 0" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round"/></svg>
              {notifications.length > 0 && <span className="badge num">{notifications.length > 99 ? '99+' : notifications.length}</span>}
            </summary>
            <div className="pop-body" style={{ maxHeight: 440, overflowY: 'auto' }}>
              <div className="ph" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                <span>Система ждёт человека</span>
                <button className="btn small" style={{ padding: '2px 8px' }}
                  title={approvalsMute ? 'Звук уведомлений выключен — включить' : 'Звук уведомлений включён — выключить'}
                  aria-label="Звук уведомлений"
                  onClick={() => setApprovalsMute(toggleApprovalsMute())}>{approvalsMute ? '🔇' : '🔊'}</button>
              </div>
              {notifications.map((n) => (
                <NotifRow key={n.id} n={n} navigate={navigate} onResolve={(id) => {
                  // код задачи: обработано человеком — снимаем из «Система ждёт
                  // человека», счётчик падает; код-проект резолвит NotifRow нельзя —
                  // снятие делает демон при ok (СТ FNR_17 §5.1.2.2 п.10, ticks.py:391)
                  void api.notificationResolve(id).catch(() => {}).finally(() => refreshApprovals())
                }} />
              ))}
              {notifications.length === 0 && (
                <div className="notif"><div className="nb"><div className="nt">Всё разрешено</div></div></div>
              )}
            </div>
          </details>
          <button className={`pipeline-btn ${pipelinePaused ? 'paused' : ''}`}
            onClick={togglePipeline}
            title={pipelinePaused ? 'Конвейер на паузе — автоматика остановлена, статусы зафиксированы. Нажмите, чтобы возобновить.'
              : 'Конвейер работает — нажмите, чтобы поставить на паузу (агенты не запускаются, зеркала и автоблокировки не исполняются).'}
            aria-label="Рубильник конвейера">
            {pipelinePaused ? (
              <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
                <path d="M4 2.5v9l7.5-4.5z" fill="currentColor" />
              </svg>
            ) : (
              <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
                <rect x="3" y="2.5" width="3" height="9" rx="1" fill="currentColor" />
                <rect x="8" y="2.5" width="3" height="9" rx="1" fill="currentColor" />
              </svg>
            )}
            <span className="dot" style={{ background: pipelinePaused ? '#cf4436' : '#25935b' }} />
            <span className="pl-label">{pipelinePaused ? 'пауза' : 'конвейер'}</span>
          </button>
          <button className="icon-btn" onClick={toggleTheme} aria-label="Переключить тему">
            {theme === 'dark' ? '☀' : '☾'}
          </button>
        </header>

        {warnings.map((w, i) => (
          // заголовок по ТИПУ предупреждения (СТ FNR_17 §5.1.2): прежний выбор
          // по уровню заменён на warningView по kind (AC-5.1.2.1)
          <WarnBar key={i} w={w} projectsByName={projectsByName} navigate={navigate} />
        ))}
        {view !== 'settings' && !isTaskPage && filters}
        {view !== 'settings' && !isTaskPage && project && (
          <div className="proj-active">
            Проект <b>{project}</b>
            <button className="btn small" onClick={() => setProject(null)}>✕ все проекты</button>
          </div>
        )}
        {(view === 'board' || (view === 'task' && !isTaskPage)) && (
          <Board tasks={tasks} reload={reload} boardEdit={boardEdit} typeFilters={typeFilters} canceled={canceled} />
        )}
        {view === 'list' && <ListView tasks={tasks} />}
        {view === 'task' && <TaskView />}
        {view === 'settings' && <Settings reload={reload} />}
      </main>

      {createOpen && <CreateDialog onClose={() => { setCreateOpen(false); setCreatePrefill(undefined); reload() }} prefill={createPrefill} />}
      <EveChat open={eveOpen} setOpen={setEve} navigate={navigate} onOpenCreate={onEveCreate} />
      {undoLabel && (
        <button className="undo-chip" onClick={() => void undoLast()}>
          ↩ Отменить: {undoLabel} <span className="key">Ctrl+Z</span>
        </button>
      )}
      <div className="toasts">
        {currentToasts().map((t) => (
          <div key={t.id} className={`toast ${t.kind}`}>{t.code && <b>{t.code}</b>}{t.text}</div>
        ))}
      </div>
    </div>
  )
}
