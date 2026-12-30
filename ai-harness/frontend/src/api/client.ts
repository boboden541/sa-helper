// Типизированный клиент REST API (СТ §4.1.2, Приложение В)

export interface DecisionOption { label: string; effect: string }

export interface TaskQuestion {
  id: string
  kind: string              // question | command | decision (решение по остановке)
  question: string
  choices: string[]
  options?: DecisionOption[] // варианты решения с последствиями (0040)
  recommended?: number | null // номер рекомендованного варианта с нуля
  status: string            // open | answered | expired | cancelled
  answer: string | null
  allow: boolean | null
  always: boolean | null
  answeredBy?: string | null
  createdAt: string
  answeredAt?: string | null
  expiresAt?: string | null
}

export interface TaskUnknown {
  id: string
  question: string
  severity: string          // low | medium | high | critical
  status: string            // open | investigating | blocked | resolved
  probes: string[]
  evidenceFor: string[]
  evidenceAgainst: string[]
  resolution: string | null
  createdAt: string
  updatedAt?: string | null
}

export interface TaskCheck {
  id: string
  batchId: string
  origin: string            // daemon | agent
  check: string
  title: string
  passed: boolean
  unknowns: string[]
  claims: { title?: string; passed?: boolean; detail?: string }[]
  detail: string | null
  durationMs: number | null
  artifacts?: CheckArtifacts | null
  createdAt: string
}

// FNR-22 4.3.2 / 4.3.3: отчёт визуальной сверки и дизайн-ревью (task_check.artifacts);
// пути файлов — относительно корня проекта, файл отдаёт checkArtifactUrl
export interface VisualStyleDiff { prop: string; ref: string; svc: string }
export interface VisualScenario {
  id: string
  title?: string | null
  theme: string
  width: number
  pass: boolean
  pixelRatio: number
  pixelApplied: boolean
  classRatio?: number | null
  elements?: number
  missing: string[]
  mismatches: { element: string; diffs: VisualStyleDiff[] }[]
  notes?: string[]
  images: { ref?: string; svc?: string; diff?: string }
}
export interface DesignDifference {
  screen: string
  place: string
  reference: string
  service: string
  verdict: 'violation' | 'allowed'
  ref?: string | null
  note?: string
}
export interface CheckArtifacts {
  kind?: 'visual' | 'design_review'
  state?: string            // done | unknown | not_connected | error
  report?: string
  pixelThreshold?: number
  pixelApplied?: boolean
  total?: number
  failed?: number
  scenarios?: VisualScenario[]
  differences?: DesignDifference[]
  allowed?: { id: string; text: string; source: string }[]
}

export const checkArtifactUrl = (code: string, checkId: string, path: string) =>
  `/api/v1/tasks/${encodeURIComponent(code)}/checks/${encodeURIComponent(checkId)}/artifact?path=${encodeURIComponent(path)}`

export interface TaskClaim {
  id: string
  text: string
  confidence: string        // observed | derived | inferred
  status: string            // verified | mismatch | unverified
  evidence: (string | { path?: string; line?: number; quote?: string })[]
  verification: { ref: string; ok: boolean; detail: string }[]
  createdAt: string
}

export interface TaskCard {
  code: string
  title: string
  priority: string
  type: string
  statusKey: string
  refVersion?: number
  refHash?: string | null
  project?: string
  storyCode?: string | null
  psiPath?: string | null
  repoPath?: string | null
  dossierPath?: string | null
  fileScope?: string[] | null
  repoUrl?: string | null
  branch?: string | null
  branchParent?: string | null
  prUrl?: string | null
  tags?: string[]
  agent?: { name: string } | null
  tokensUsed?: number
  tokensInput?: number
  tokensOutput?: number
  tokensCache?: number
  gate?: { allowed: string[]; denied: { to: string; reason: string }[]; labels?: Record<string, string> }
  descriptionMd?: string
  changedByOther?: boolean
  relations?: { id: string; kind: string; code: string; title: string }[]
  blockedReason?: string | null
  blockedRule?: string | null
  blockedFrom?: string | null  // этап, на котором задачу остановили (туда она вернётся)
  createdAt?: string
  updatedAt?: string
  // верификация и диалог (0021): вопросы агента, неизвестности, проверки, доказательства
  questions?: TaskQuestion[]
  unknowns?: TaskUnknown[]
  checks?: TaskCheck[]
  claims?: TaskClaim[]
  allowedCommands?: string[]
  // FNR-22 UI 5.4: остановленное вливание (удаляет работу соседа / ломает проверки истории)
  stoppedMerge?: string | null
}

// ручная блокировка — вопрос и минимум два варианта; recommended — номер с единицы
export interface BlockChoices { question?: string; choices: string[]; recommended?: number | null }

// «Ждут вас» (0040): решение по остановке, вопрос агента или блок без решения
export interface WaitingItem {
  code: string
  title: string
  kind: 'decision' | 'question' | 'command' | 'blocked'
  line: string
  since: string | null
}

export interface GateInfo { allowed: string[]; denied: { to: string; reason: string }[] }

// Предупреждение конвейера (СТ FNR_17 §4.5.2.4, backend usecase/settings/pipeline.py):
// kind выбирает заголовок плашки на фронте (§5.1.2); project/techDetail заполняются
// только у недоступного пути проекта; кнопка конвейера и строка демона (AH-293)
// читают level/message/goto
export interface PipelineWarning {
  kind?: string
  level: string
  message: string
  goto?: string
  project?: string
  techDetail?: string
}

// Состояние проекта в ответе pipeline-status (projects[]): имя и время проверки
// пути нужны плашке — текст «Проект <название> (<мнемоника>)» и техблок «проверено»
// (AH-294); состав шире живого ProjectConveyorState — name в REST всегда есть
// (backend usecase/settings/pipeline.py)
export interface PipelineProject {
  mnemonic: string
  name: string
  paused: boolean
  pathStatus: string
  pathDetail: string | null
  pathCheckedAt: string | null
  stopping: boolean
}

// Состояние конвейера — полный ответ GET /pipeline-status (контракт AH-285,
// СТ FNR_17 §4.5.2.4); раньше тип содержал только warnings и paused читался
// кастомом в каркасе (AH-293, пункт 2 чеклиста)
export interface PipelineStatus {
  paused: boolean
  daemonAlive: boolean        // пульс демона свежее 150 с (§8.1)
  activeRuns: number
  stoppingRuns: number        // прогоны с запросом на остановку
  pausedProjects: number
  stopGraceSeconds: number
  warnings: PipelineWarning[]
  projects: PipelineProject[]
}

// Проект: строка GET /api/v1/projects — состояние конвейера читается из базы
// (СТ FNR_17 §4.5.2.5); поля паузы пишет POST /projects/{id}/pause (AH-284)
export interface ProjectInfo {
  id: string
  name: string
  mnemonic: string
  isArchived: boolean
  path?: string
  baseBranch?: string
  description?: string | null
  openCount?: number
  isPaused?: boolean
  pausedAt?: string | null
  pausedBy?: string | null       // имя автора; учётная запись удалена → null (SET NULL)
  pauseReason?: string | null
  pathStatus?: string | null     // ok | missing | readonly | unknown
  pathDetail?: string | null
  commandPolicyMode?: string     // '' | auto | interactive | enforce | off
}

// Паспорт проверки проекта (FNR-22 4.2.1, UI 5.3): GET /api/v1/projects/passports
export interface ProjectPassport {
  state: 'filled' | 'missing' | 'error'
  reason?: string
  start?: string
  auth?: string
  seed?: string | null
  urls?: Record<string, string>
  viewports?: number[]
  themes?: string[]
}

// Живое состояние проекта: раздел projects потока /api/v1/activity/stream (AH-295)
// и тот же состав в GET /api/v1/pipeline-status (§4.5.2) — слияние на клиенте
export interface ProjectConveyorState {
  mnemonic: string
  name?: string
  paused: boolean
  stopping: boolean
  pathStatus: string
  pathDetail: string | null
  pathCheckedAt: string | null
}

// Предпросмотр удаления (AH-301, СТ FNR_17 §4.7.2.4): масштаб — ровно 7 чисел,
// связи — ровно 4 группы (все всегда в ответе, даже пустые)
export interface DeletePreviewProject { id: string; mnemonic: string; name: string; path: string }

export interface DeleteCounts {
  tasks: number
  openTasks: number
  runs: number
  chronicle: number
  psiDocuments: number
  relations: number
  activeRuns: number
}

// a) связи задач, где ровно одна из двух задач в удаляемом проекте
export interface CrossRelationItem {
  id: string
  kind: string                 // blocked_by | do_after
  direction: 'outgoing' | 'incoming'
  task: string                 // код задачи проекта
  otherTask: string
  otherTaskTitle: string
  otherProject: string         // мнемоника чужого проекта
}
// b) задачи других проектов в историях удаляемого проекта
export interface StoryChildOutsideItem { task: string; taskTitle: string; otherProject: string; story: string }
// c) задачи удаляемого проекта в историях других проектов
export interface TaskInOutsideStoryItem { task: string; story: string; storyProject: string }
// d) пункты ПСИ историй других проектов, ссылающиеся на задачи проекта
export interface PsiLinkItem {
  story: string
  storyProject: string
  itemPosition: number
  linkKind: 'bug_task' | 'coverage'
  task: string
}

export interface DeleteCrossProject {
  relations: CrossRelationItem[]
  storyChildrenOutside: StoryChildOutsideItem[]
  tasksInOutsideStories: TaskInOutsideStoryItem[]
  psiLinks: PsiLinkItem[]
}

export interface DeletePreview {
  project: DeletePreviewProject
  counts: DeleteCounts
  crossProject: DeleteCrossProject
  hasCrossProject: boolean
}

// Ответ удаления (СТ §4.7.3.4): exportFile — имя файла копии для тоста
export interface DeleteResult {
  ok: boolean
  deleted: { mnemonic: string; tasks: number; runs: number; stoppedRuns: number; exportFile: string }
}

// Глобальный поиск (AH-382, контракт GET /api/v1/search истории AH-381 BE):
// три группы результатов, сниппеты с готовой нарезкой before/hit/after.
// q короче 2 символов бэкенд отвечает пустыми группами (не ошибкой)
export interface SearchSnippet { before: string; hit: string; after: string }

export interface SearchTaskHit {
  code: string
  title: string
  statusKey: string
  statusLabel: string
  project: string
  storyCode?: string
  type: string
}

export interface SearchArtifactHit {
  taskCode: string
  taskTitle: string
  statusKey: string
  statusLabel: string
  kind: string
  version: number
  snippet: SearchSnippet
}

export interface SearchCommentHit {
  taskCode: string
  taskTitle: string
  statusKey: string
  statusLabel: string
  author: string
  authorType: string          // human | agent — «агент» помечается на фронте
  createdAt: string
  snippet: SearchSnippet
}

export interface SearchResponse {
  tasks: SearchTaskHit[]
  artifacts: SearchArtifactHit[]
  comments: SearchCommentHit[]
  tookMs: number
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    credentials: 'same-origin',
    ...init,
  })
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    const err = new Error(body.message || `HTTP ${res.status}`) as Error & { tech?: string; status?: number }
    err.tech = body.techDetail
    err.status = res.status
    throw err
  }
  return res.json() as Promise<T>
}

export const api = {
  login: (name: string, password: string) =>
    request<{ user: string }>('/api/v1/auth/login', {
      method: 'POST', body: JSON.stringify({ name, password }),
    }),
  logout: () => request<{ ok: boolean }>('/api/v1/auth/logout', { method: 'POST' }),
  matrix: (typeKey: string) =>
    request<{ type: string; matrix: Record<string, { userId: string; name: string; mode: string }[]> }>(`/api/v1/matrix/${typeKey}`),
  setMatrix: (typeKey: string, statusKey: string, entries: { userId: string; mode: string }[]) =>
    request<{ ok: boolean }>(`/api/v1/matrix/${typeKey}/${statusKey}`, {
      method: 'PUT', body: JSON.stringify({ statusKey, entries }),
    }),
  agents: () => request<{ id: string; name: string; role: string; connectionId: string; isPreset: boolean; model: string; allowedTools: string[]; mcpServers: Record<string, unknown> | null; agentDir: string; skills: string[] }[]>('/api/v1/agents'),
  toolContent: (kind: string, name: string) => request<{ kind: string; name: string; relPath: string; description?: string; content: string; changed: boolean }>(`/api/v1/tools/${kind}/${name}`),
  toolWrite: (kind: string, name: string, content: string) => request<{ ok: boolean; hash: string }>(`/api/v1/tools/${kind}/${name}`, { method: 'PUT', body: JSON.stringify({ content }) }),
  users: () => request<{ id: string; name: string; userType: string }[]>('/api/v1/users'),
  // глобальный поиск по задачам, отчётам и комментариям (AH-382, образец — users)
  search: (q: string) =>
    request<SearchResponse>(`/api/v1/search?q=${encodeURIComponent(q)}`),
  createColumn: (payload: { label: string; color?: string }) =>
    request<{ id: string }>('/api/v1/alias-columns', { method: 'POST', body: JSON.stringify(payload) }),
  updateColumn: (id: string, payload: { label?: string; color?: string; position?: number }) =>
    request<{ id: string }>(`/api/v1/alias-columns/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteColumn: (id: string) =>
    request<{ ok: boolean }>(`/api/v1/alias-columns/${id}`, { method: 'DELETE' }),
  tasks: (params: Record<string, string | string[] | undefined>) => {
    const q = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (Array.isArray(v)) v.forEach((x) => q.append(k, x))
      else if (v) q.set(k, v)
    })
    return request<{ total: number; items: TaskCard[] }>(`/api/v1/tasks?${q}`)
  },
  task: (code: string) => request<TaskCard>(`/api/v1/tasks/${code}`),
  projectRepos: (key: string) =>
    request<{ repos: { label: string; repoPath: string | null }[] }>(`/api/v1/projects/${key}/repos`),
  createTask: (payload: unknown) =>
    request<TaskCard>('/api/v1/tasks', { method: 'POST', body: JSON.stringify(payload) }),
  patchTask: (code: string, payload: unknown) =>
    request<TaskCard>(`/api/v1/tasks/${code}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  flowPredicates: () =>
    request<{ items: { name: string; description: string }[] }>('/api/v1/flow/predicates'),
  flowBehaviors: () =>
    request<{ behaviors: { name: string; description: string }[]; kinds: { name: string; description: string }[] }>('/api/v1/flow/behaviors'),
  transition: (code: string, to: string, comment = '', block?: BlockChoices) =>
    request<{ applied: boolean; reason?: string }>(`/api/v1/tasks/${code}/transitions`, {
      method: 'POST', body: JSON.stringify({ to, comment, ...(block ?? {}) }),
    }),
  // «Снять блокировку» (0040): задача возвращается на этап, где её остановили
  resumeTask: (code: string, comment = '') =>
    request<{ applied: boolean; reason?: string | null; status?: string | null }>(
      `/api/v1/tasks/${code}/resume`, { method: 'POST', body: JSON.stringify({ comment }) }),
  waiting: () => request<{ items: WaitingItem[] }>('/api/v1/waiting'),
  // откат последнего перехода (AH-376, контракт задачи T1 / AH-374): бэкенд сам
  // находит предыдущий статус по журналу и применяет правила REVERT
  revertTransition: (code: string) =>
    request<{ applied: boolean; reason?: string; status?: string }>(
      `/api/v1/tasks/${code}/revert-transition`, { method: 'POST' },
    ),
  force: (code: string, to: string, reason: string, block?: BlockChoices) =>
    request<{ applied: boolean }>(`/api/v1/tasks/${code}/force`, {
      method: 'POST', body: JSON.stringify({ to, reason, ...(block ?? {}) }),
    }),
  runs: (code: string) =>
    request<{ id: string; attempt: number; running: boolean; stale: boolean; outcome: string | null; agent: string; input: number; output: number; cache: number; tokens: number; lastContextTokens?: number; modelUsed?: string; connectionName?: string; startedAt: string; heartbeatAt: string | null; finishedAt: string | null; statusKey: string; logPruned: boolean; logRetentionDays: number }[]>(`/api/v1/tasks/${code}/runs`),
  runLog: (runId: string, after = 0) =>
    request<{ items: { seq: number; kind: string; text: string | null; data?: { [k: string]: unknown } | null; at: string }[]; last: number }>(`/api/v1/runs/${runId}/log?after=${after}`),
  runOutput: async (runId: string, toolUseId: string) => {
    const r = await fetch(`/api/v1/runs/${runId}/outputs/${encodeURIComponent(toolUseId)}`)
    if (!r.ok) throw new Error(String(r.status))
    return r.text()
  },
  runlogRetention: () =>
    request<{ days: number }>('/api/v1/runlog-retention'),
  runlogRetentionSet: (days: number) =>
    request<{ ok: boolean; days: number }>('/api/v1/runlog-retention', { method: 'POST', body: JSON.stringify({ days }) }),
  commandPolicyMode: () =>
    request<{ mode: string }>('/api/v1/command-policy-mode'),
  commandPolicyModeSet: (mode: string) =>
    request<{ ok: boolean; mode: string }>('/api/v1/command-policy-mode', { method: 'PUT', body: JSON.stringify({ mode }) }),
  interrupt: (code: string, reason: string) =>
    request<{ ok: boolean }>(`/api/v1/tasks/${code}/interrupt`, { method: 'POST', body: JSON.stringify({ reason }) }),
  chronicle: (code: string) =>
    request<{ items: { id: string; type: string; authorKind: string; ruleCode?: string; message: string; at: string }[] }>(
      `/api/v1/tasks/${code}/chronicle`),
  notifications: () =>
    request<{ items: { id: string; code: string; eventKey: string; message: string; techDetail?: string }[] }>(
      '/api/v1/notifications'),
  notificationResolve: (id: string) =>
    request<{ ok: boolean }>(`/api/v1/notifications/${id}/resolve`, { method: 'POST' }),
  psi: (code: string) =>
    request<{ versions: { version: number }[]; items: { position: number; docNumber?: number | null; kind: string; text: string; expected?: string; actual?: string; status: string; bugTaskId?: string }[]; runs: { id: string; passed: number; failed: number; at: string }[] }>(
      `/api/v1/stories/${code}/psi`),
  psiRun: (code: string, results: { position: number; passed: boolean; actual: string }[]) =>
    request<{ passed: number; failed: number; bugProposals: { position: number; action: string; expected: string; actual: string }[] }>(
      `/api/v1/stories/${code}/psi/runs`, { method: 'POST', body: JSON.stringify({ results }) }),
  psiRework: (code: string) =>
    request<{ resetItems: number }>(`/api/v1/stories/${code}/psi/rework`, { method: 'POST' }),
  comments: (code: string) =>
    request<{ id: string; author: string; body: string; at: string }[]>(`/api/v1/tasks/${code}/comments`),
  addRelation: (code: string, toCode: string, kind: string) =>
    request<{ id: string }>(`/api/v1/tasks/${code}/relations`, { method: 'POST', body: JSON.stringify({ toCode, kind }) }),
  delRelation: (code: string, relationId: string) =>
    request<{ ok: boolean }>(`/api/v1/tasks/${code}/relations/${relationId}`, { method: 'DELETE' }),
  storyLink: (code: string, storyCode: string | null) =>
    request<{ ok: boolean }>(`/api/v1/tasks/${code}/story-link`, { method: 'POST', body: JSON.stringify({ storyCode }) }),
  addComment: (code: string, body: string) =>
    request<{ id: string }>(`/api/v1/tasks/${code}/comments`, { method: 'POST', body: JSON.stringify({ body }) }),
  artifact: (code: string, kind: string) =>
    request<{ versions: { version: number; bodyMd: string; at: string }[] }>(`/api/v1/tasks/${code}/artifacts/${kind}`),
  addArtifact: (code: string, kind: string, bodyMd: string) =>
    request<{ version: number }>(`/api/v1/tasks/${code}/artifacts/${kind}`, { method: 'POST', body: JSON.stringify({ bodyMd }) }),
  patchTags: (code: string, tags: string[]) =>
    request<TaskCard>(`/api/v1/tasks/${code}`, { method: 'PATCH', body: JSON.stringify({ tags }) }),
  answerQuestion: (code: string, id: string, payload: { answer: string; allow?: boolean | null; always?: boolean; choice?: number }) =>
    request<{ ok: boolean; question: TaskQuestion; resumed?: boolean; status?: string | null; reason?: string | null }>(`/api/v1/tasks/${code}/questions/${id}/answer`, {
      method: 'POST', body: JSON.stringify(payload),
    }),
  resolveUnknown: (code: string, id: string, resolution: string) =>
    request<{ ok: boolean; unknown: TaskUnknown }>(`/api/v1/tasks/${code}/unknowns/${id}/resolve`, {
      method: 'POST', body: JSON.stringify({ resolution }),
    }),
  forgetAllowedCommand: (code: string, command: string) =>
    request<{ ok: boolean; removed: boolean }>(`/api/v1/tasks/${code}/allowed-commands`, {
      method: 'DELETE', body: JSON.stringify({ command }),
    }),
  validateFlow: (typeKey: string) =>
    request<{ errors: string[]; warnings: string[]; ok: boolean }>(`/api/v1/flows/${typeKey}/validate`),
  pipelinePause: (paused: boolean, reason?: string) =>
    request<{ ok: boolean; paused: boolean; stopRequested: number }>('/api/v1/pipeline-pause', {
      method: 'POST', body: JSON.stringify({ paused, reason: reason || null }),
    }),
  // полный контракт GET /pipeline-status (AH-285): PipelineStatus — надмножество
  // инлайн-типа каркаса, состав PipelineProject совместим с ProjectConveyorState
  pipelineStatus: () => request<PipelineStatus>('/api/v1/pipeline-status'),
  queue: () => request<{ working: { code: string; status: string; agent: string; minutes?: number }[]; waiting: { code: string; status: string; attempts: number }[]; blocked: { code: string; reason: string }[] }>('/api/v1/queue'),
  pipelineHealth: (hours = 24) =>
    request<{
      hours: number;
      runs: { total: number; success: number; failed: number; interrupted: number; blocked: number; waste_share: number };
      tokens: { total: number; waste: number; waste_share: number };
      agent_hours: number;
      consents: { total: number; expired: number; avg_wait_minutes: number };
      auto_transitions: { code: string; count: number }[];
      top_waste_tasks: { code: string; runs: number; tokens: number }[];
      alerts: { code: string; message: string }[];
    }>(`/api/v1/pipeline-health?hours=${hours}`),
  projects: () => request<ProjectInfo[]>('/api/v1/projects'),
  projectPassports: () => request<Record<string, ProjectPassport>>('/api/v1/projects/passports'),
  // предпросмотр удаления — только чтение (СТ FNR_17 §4.7.2); ошибки —
  // двухслойный request(): err.message + err.status
  deletePreview: (id: string) =>
    request<DeletePreview>(`/api/v1/projects/${id}/delete-preview`),
  // удаление (СТ §4.7.3.4): confirm — мнемоника (регистр не учитывается бэкендом,
  // projects.py:403); acknowledgeCrossProject — отметка связей (схема extra="forbid",
  // лишних ключей не отправлять). 503 «агенты не остановились» — повтор идемпотентен
  deleteProject: (id: string, body: { confirm: string; acknowledgeCrossProject?: boolean }) =>
    request<DeleteResult>(`/api/v1/projects/${id}`, {
      method: 'DELETE',
      body: JSON.stringify(
        body.acknowledgeCrossProject === undefined
          ? { confirm: body.confirm }
          : { confirm: body.confirm, acknowledgeCrossProject: body.acknowledgeCrossProject },
      ),
    }),
  projectPause: (id: string, paused: boolean, reason: string | null = null) =>
    // пауза строки проекта — с подтверждением и причиной (СТ FNR_17 §5.2.1.2 п.3,
    // AH-352); stopRequested — число агентов к остановке для тоста (AH-284)
    request<{ ok: boolean; paused: boolean; stopRequested: number }>(
      `/api/v1/projects/${id}/pause`, { method: 'POST', body: JSON.stringify({ paused, reason }) },
    ),
  flow: (typeKey: string) =>
    request<{ version: number; isPublished: boolean; statuses: { key: string; label: string; aliasColumnId: string; gate?: string; stageDesc?: string; entry: boolean; terminal: boolean; blocking: boolean }[]; transitions: { from: string; to: string; runner: string; display: string; rule?: string }[] }>(
      `/api/v1/flows/${typeKey}`),
  requestProviders: () =>
    request<{ id: string; name: string; protocol: string; url: string; model: string; fastModel?: string; contextWindowTokens?: number; tokenTail: string; checkStatus: string; isActive: boolean }[]>('/api/v1/connections'),
  aliasColumns: () => request<{ id: string; label: string; color: string; position: number }[]>('/api/v1/alias-columns'),
  saveDraft: (typeKey: string, definition: unknown) =>
    request<{ version: number }>(`/api/v1/flows/${typeKey}/draft`, { method: 'PUT', body: JSON.stringify(definition) }),
  publishFlow: (typeKey: string, migrations?: Record<string, string>) =>
    request<{ version: number }>(`/api/v1/flows/${typeKey}/publish`, {
      method: 'POST', body: JSON.stringify({ migrations: migrations ?? null }),
    }),
}
