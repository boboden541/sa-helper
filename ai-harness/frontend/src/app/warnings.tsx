// Плашки предупреждений конвейера по ТИПУ (СТ FNR_17 §5.1.2): заголовок и состав
// плашки выбираются по kind предупреждения из состояния конвейера (4.5.2), а не
// по уровню; тип неизвестен — запасной заголовок «Требуется внимание»/«Предупреждение»
// (СТ §5.1.2.2 п.2). Чистый хелпер + тонкие компоненты — 7 AC в юнит-тестах без App.

import type { PipelineProject, PipelineWarning } from '../api/client'
import { isTaskCode } from './store'

export interface WarningView {
  title: string
  text: string
  // технический блок — только у недоступного пути (СТ §5.1.2.2 п.4): деталь + время проверки
  tech?: string
}

// «дд.мм чч:мм» — формат времени как в журнале прогонов (RunLogPanel.tsx:185)
function formatCheckedAt(iso: string): string {
  const d = new Date(iso)
  return Number.isNaN(d.getTime())
    ? ''
    : d.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
}

// Вид одной плашки. projectsByName — projects[] того же ответа pipeline-status,
// ключ — мнемоника (имя и pathCheckedAt в warnings[] не приходят, досье AH-294 §3):
// проекта нет в списке (гонка/архив) → мнемоника вместо названия, плашка не падает.
export function warningView(
  w: PipelineWarning,
  projectsByName: Record<string, PipelineProject>,
): WarningView {
  const proj = w.project ? projectsByName[w.project] : undefined
  const name = proj?.name ?? w.project

  if (w.kind === 'project_path_unavailable') {
    const tech = w.techDetail && proj?.pathCheckedAt
      ? `${w.techDetail} · проверено ${formatCheckedAt(proj.pathCheckedAt)}`
      : w.techDetail || undefined
    return {
      title: 'Путь проекта недоступен',
      text: name ? `Проект ${name} (${w.project}): ${w.message}` : w.message,
      tech,
    }
  }
  if (w.kind === 'no_active_connection') {
    return { title: 'ИИ-провайдер не подключён', text: w.message }
  }
  // тип неизвестен (нет или не из перечисленных) — запасной заголовок по уровню (СТ §5.1.2.2 п.2)
  return { title: w.level === 'danger' ? 'Требуется внимание' : 'Предупреждение', text: w.message }
}

// Одна плашка (по одной на предупреждение, порядок как в ответе — СТ §5.1.2.2 п.6).
// Рендер тонкий: решение о заголовке/тексте/техблоке принимает warningView;
// стили — существующие .warnbar и .warnbar details/summary/pre (styles.css:183-201).
export function WarnBar(props: {
  w: PipelineWarning
  projectsByName: Record<string, PipelineProject>
  navigate: (hash: string) => void
}) {
  const { w, projectsByName, navigate } = props
  const { title, text, tech } = warningView(w, projectsByName)
  return (
    <div className="warnbar">
      <span className="wi">⚠</span>
      <span><b>{title}</b> — {text}</span>
      {tech && (
        <details>
          <summary>Технические детали</summary>
          <pre>{tech}</pre>
        </details>
      )}
      {w.goto && <button className="btn small" onClick={() => navigate(w.goto!)}>Перейти в настройки</button>}
    </div>
  )
}

// Строка «Система ждёт человека»: клик по уведомлению задачи открывает карточку
// и снимает уведомление (обработано человеком — как раньше); клик по коду-проекту
// (мнемоника — событие недоступного пути) открывает вкладку «Проекты» БЕЗ резолва:
// снятие делает демон при восстановлении пути (СТ §5.1.2.2 п.10,
// daemon/scheduler/ticks.py:391), ручной резолв потерял бы предупреждение.
export function NotifRow(props: {
  n: { id: string; code: string; message: string }
  navigate: (hash: string) => void
  onResolve: (id: string) => void
}) {
  const { n, navigate, onResolve } = props
  const task = isTaskCode(n.code)
  return (
    <div className="notif" onClick={() => {
      if (task) {
        navigate(`#${n.code}`)
        onResolve(n.id)
      } else {
        navigate('#settings/projects')
      }
    }}>
      <div className="nb">
        <div className="nt">{n.message}</div>
        <div className="ns">{task ? 'клик — открыть задачу' : 'клик — открыть проекты'}</div>
      </div>
      <span className="nc">{n.code}</span>
    </div>
  )
}
