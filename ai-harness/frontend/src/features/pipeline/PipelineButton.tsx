// Кнопка конвейера (AH-293, ADD по СТ FNR_17 §5.1.1.6) — презентационный
// компонент: вид целиком выводится из stateKey, нажатие отдаётся наверх.
// Макет утверждён владельцем 12.12.2026 (AH-293 dossier §9, риск R-08):
// значок пуск/пауза, индикатор, подпись состояния, число активных прогонов,
// постоянная подпись «весь конвейер», метка «пауза в N проектах» под кнопкой.
// Видимая индикация для e2e — data-state на кнопке и data-paused-projects на метке.

import {
  pausedProjectsLabel, pausedProjectsShort, showsRuns, STATE_ARIA, STATE_LABEL, stateHint,
  type PipelineStateKey,
} from './model'

// классы состояний для CSS (цвета R-08: красный/янтарный/серый/зелёный)
const STATE_CLASS: Record<PipelineStateKey, string> = {
  loading: 'is-loading',
  running: 'is-running',
  stopping: 'is-stopping',
  paused: 'is-paused',
  'daemon-down': 'is-down',
  offline: 'is-offline',
}

const PauseIcon = (
  <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
    <rect x="3" y="2.5" width="3" height="9" rx="1" fill="currentColor" />
    <rect x="8" y="2.5" width="3" height="9" rx="1" fill="currentColor" />
  </svg>
)

const PlayIcon = (
  <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
    <path d="M4 2.5v9l7.5-4.5z" fill="currentColor" />
  </svg>
)

export interface PipelineButtonProps {
  stateKey: PipelineStateKey
  activeRuns: number
  pausedProjects: number
  onToggle: () => void
}

export function PipelineButton({ stateKey, activeRuns, pausedProjects, onToggle }: PipelineButtonProps) {
  const passive = stateKey === 'loading' || stateKey === 'offline'
  // анимация только в «работает»: пульс при прогонах, спокойный пульс при нуле
  // (СТ §5.1.1.2.6); обе анимации гасятся режимом «уменьшить движение» (AC-5.1.1.8)
  const dotClass = stateKey === 'running' ? `dot ok ${activeRuns > 0 ? 'pulse' : 'calm'}` : 'dot'
  const hint = stateHint(stateKey)
  return (
    <span className="pipeline-wrap">
      <button type="button"
        className={`pipeline-btn ${STATE_CLASS[stateKey]}`}
        data-state={stateKey}
        disabled={passive}
        onClick={onToggle}
        title={hint}
        aria-label={`${STATE_ARIA[stateKey]}. ${hint}`}>
        {stateKey === 'paused' ? PlayIcon : PauseIcon}
        <span className={dotClass} />
        <span className="pl-label">{STATE_LABEL[stateKey]}</span>
        {showsRuns(stateKey) && <span className="pl-runs num">{activeRuns}</span>}
        <span className="pl-scope">весь конвейер</span>
      </button>
      {/* правило 10 (СТ §5.1.1.2.1): в служебных фазах (загрузка, «нет связи»)
        число и метка не показываются — pausedProjects может быть stale (BF-1) */}
      {!passive && pausedProjects > 0 && (
        <span className="pipeline-pp" data-paused-projects={pausedProjects}
          title="Проекты на паузе: глобальный рубильник конвейера их не меняет (5.2.1)">
          {/* узкий экран переключает пару pp-long/pp-short на «пауза: N» через CSS */}
          <span className="pp-long">{pausedProjectsLabel(pausedProjects)}</span>
          <span className="pp-short">{pausedProjectsShort(pausedProjects)}</span>
        </span>
      )}
    </span>
  )
}
