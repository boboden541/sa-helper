// Строка проекта боковой панели (AH-295, СТ FNR_17 §5.2.1) — макет «вариант А»,
// утверждён владельцем 12.12.2026 (риск R-08):
// [мнемоника][название][⚠ путь][◼ остановка][⏸/▶ пауза][счётчик] — значки и
// кнопка прижаты к правому краю, счётчик крайний справа.
// Строка — кнопка выбора проектного фильтра, поэтому правые элементы гасят
// всплытие (stopPropagation) — клик по значку не переключает проект.
// Пауза/возобновление — с подтверждением и причиной (СТ §5.2.1.2 п.3, AH-352).

import { useEffect, useState } from 'react'
import { api } from '../../api/client'
import { toast } from '../../shared/toast'
import { useApp } from '../../app/store'
import {
  pathTooltip, pathUnavailable, projectRowTitle,
  type ProjectRowData,
} from './projectRowModel'

export function ProjectRow({ row, active, onSelect, onSync }: {
  row: ProjectRowData
  active: boolean
  onSelect: () => void
  /** запись прошла: перечитать /projects и /pipeline-status (живой срез догонит) */
  onSync: () => void
}) {
  const navigate = useApp((s) => s.navigate)
  // Оптимистичное состояние: клик инвертирует паузу ДО запроса; сброс — только
  // когда данные после перезагрузки согласились с override (устаревшее сообщение
  // потока не мигает строкой). Ошибка — откат к прежнему состоянию (Board.tsx).
  const [override, setOverride] = useState<boolean | null>(null)
  // Подтверждение паузы/возобновления + причина (СТ §5.2.1.2 п.3, AH-352:
  // одно нажатие ставило паузу без диалога и причины)
  const [confirmTo, setConfirmTo] = useState<boolean | null>(null)
  const [reason, setReason] = useState('')
  const [graceMin, setGraceMin] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    setOverride((cur) => (cur !== null && row.paused === cur ? null : cur))
  }, [row.paused])
  const paused = override ?? row.paused

  const openConfirm = () => {
    if (busy) return
    const to = !paused
    setConfirmTo(to)
    setReason('')
    if (to) {
      // «до M минут» — из ответа о состоянии конвейера (СТ §5.2.1.2 п.3)
      void api.pipelineStatus().then((st) => {
        setGraceMin(Math.max(1, Math.ceil(st.stopGraceSeconds / 60)))
      }).catch(() => setGraceMin(null))
    }
  }

  const apply = () => {
    if (busy || confirmTo === null) return
    if (confirmTo && !reason.trim()) return
    setBusy(true)
    setOverride(confirmTo)
    void api.projectPause(row.id, confirmTo, confirmTo ? reason.trim() : null)
      .then((r) => {
        toast(confirmTo
          ? `Проект ${row.mnemonic} на паузе. Агентов к остановке: ${r.stopRequested}`
          : `Проект ${row.mnemonic} возобновлён`)
        setConfirmTo(null)
        setReason('')
        onSync()
      })
      .catch((err: Error) => {
        setOverride(null) // строка остаётся в прежнем состоянии, тост с текстом ошибки
        toast(err.message, 'bad')
      })
      .finally(() => setBusy(false))
  }

  return (
    <>
      <button
        className={`proj ${active ? 'active' : ''} ${paused ? 'paused' : ''}`}
        title={projectRowTitle(row, active)}
        onClick={onSelect}
      >
        <span className="mn">{row.mnemonic}</span>
        <span className="nm">{row.name}</span>
        <span className="proj-ics">
          {pathUnavailable(row) && (
            <span
              className="proj-ic warn"
              role="button"
              tabIndex={0}
              aria-label="Путь проекта недоступен — перейти к проектам"
              title={pathTooltip(row)}
              onClick={(e) => { e.stopPropagation(); navigate('#settings/projects') }}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault()
                  e.stopPropagation()
                  navigate('#settings/projects')
                }
              }}
            >
              <svg width="13" height="13" viewBox="0 0 16 16" aria-hidden="true">
                <path d="M8 2.2 14.6 13.4H1.4z" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" />
                <path d="M8 6.4v3.2" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                <circle cx="8" cy="11.6" r="0.9" fill="currentColor" />
              </svg>
            </span>
          )}
          {row.stopping && (
            <span className="proj-ic stop" aria-label="Идёт остановка прогонов"
              title="Идёт остановка: агенты завершают работу — значок исчезнет после закрытия прогонов">
              <svg width="11" height="11" viewBox="0 0 14 14" aria-hidden="true">
                <rect x="3" y="3" width="8" height="8" rx="1.5" fill="currentColor" />
              </svg>
            </span>
          )}
          <span
            className={`proj-pause ${busy ? 'busy' : ''}`}
            role="button"
            tabIndex={0}
            aria-label={paused ? `Снять паузу проекта ${row.mnemonic}` : `Поставить проект ${row.mnemonic} на паузу`}
            title={paused ? `Снять паузу — «пуск» (сейчас: пауза с ${row.pausedAt ? new Date(row.pausedAt).toLocaleString('ru-RU') : '—'})` : 'Поставить проект на паузу: агенты этого проекта не запускаются (подтверждение и причина)'}
            onClick={(e) => { e.stopPropagation(); openConfirm() }}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault()
                e.stopPropagation()
                openConfirm()
              }
            }}
          >
            {paused ? (
              <svg width="11" height="11" viewBox="0 0 14 14" aria-hidden="true">
                <path d="M4 2.5v9l7.5-4.5z" fill="currentColor" />
              </svg>
            ) : (
              <svg width="11" height="11" viewBox="0 0 14 14" aria-hidden="true">
                <rect x="3" y="2.5" width="3" height="9" rx="1" fill="currentColor" />
                <rect x="8" y="2.5" width="3" height="9" rx="1" fill="currentColor" />
              </svg>
            )}
          </span>
        </span>
        <span className="badge num">{row.openCount}</span>
      </button>
      {confirmTo !== null && (
        <div
          className="callout warn"
          role="dialog"
          aria-label={confirmTo ? 'Подтверждение паузы проекта' : 'Подтверждение возобновления проекта'}
          onClick={(e) => e.stopPropagation()}
        >
          {confirmTo ? (
            <>
              <div style={{ margin: '4px 0' }}>
                Поставить проект {row.name} ({row.mnemonic}) на паузу? Задачи проекта не
                запускаются, автоматика по проекту остановлена, работающие агенты завершат
                работу с документом передачи{graceMin ? ` — до ${graceMin} минут` : ''}.
                Остальные проекты продолжают работать.
              </div>
              <input
                className="cl-add"
                style={{ flex: 1 }}
                placeholder="Причина паузы…"
                value={reason}
                autoFocus
                onChange={(e) => setReason(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter' && reason.trim()) apply() }}
              />
              <div className="edit-actions">
                <button className="btn primary small" disabled={busy || !reason.trim()} onClick={apply}>
                  Поставить на паузу
                </button>
                <button className="btn small" onClick={() => { setConfirmTo(null); setReason('') }}>
                  Отмена
                </button>
              </div>
            </>
          ) : (
            <>
              <div style={{ margin: '4px 0' }}>
                Возобновить проект {row.name} ({row.mnemonic})? Демон вернёт запуск задач
                проекта на следующем тике.
              </div>
              <div className="edit-actions">
                <button className="btn primary small" disabled={busy} onClick={apply}>Возобновить</button>
                <button className="btn small" onClick={() => setConfirmTo(null)}>Отмена</button>
              </div>
            </>
          )}
        </div>
      )}
    </>
  )
}
