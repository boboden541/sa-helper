// Машина состояний конвейера для каркаса (AH-293; СТ FNR_17 §5.1.1.6: загрузка
// состояния и переключение паузы — в каркасе, вид — в PipelineButton).
// Обновление (СТ §5.1.1.2.7, AC-5.1.1.7): первое открытие и смена экрана +
// события потока активности с дебаунсом ≤1 c + опрос раз в 60 c; после своего
// нажатия — мгновенно из ответа pipeline-pause, затем общим правилом.
// Ошибка запроса — фаза offline («нет связи», правило 10), следующий запрос
// идёт по общему правилу.

import { useCallback, useEffect, useRef, useState } from 'react'
import { api, type PipelineStatus } from '../../api/client'
import { subscribeLive } from '../../shared/live'
import { toast } from '../../shared/toast'
import {
  pauseConfirmText, pipelineStateKey, resumeConfirmText,
  type PipelinePhase, type PipelineStateKey,
} from './model'

// правило 7: событие потока → перечитать с задержкой не более 1 c
const LIVE_DEBOUNCE_MS = 800
// НФТ 2: без событий обновление не реже раза в 60 c
const POLL_MS = 60_000

export interface PipelineView {
  phase: PipelinePhase
  status: PipelineStatus | null
  stateKey: PipelineStateKey
  toggle: () => void
}

export function usePipeline(view: string): PipelineView {
  const [status, setStatus] = useState<PipelineStatus | null>(null)
  const [phase, setPhase] = useState<PipelinePhase>('loading')
  const seq = useRef(0)
  // зеркала для колбэков: toggle читает последнее состояние без пересоздания
  const latest = useRef<{ status: PipelineStatus | null; phase: PipelinePhase }>(
    { status: null, phase: 'loading' })

  const refresh = useCallback(() => {
    const n = ++seq.current
    void api.pipelineStatus().then((r) => {
      if (seq.current !== n) return // устаревший ответ не перезаписывает свежий
      latest.current = { status: r, phase: 'ready' }
      setStatus(r)
      setPhase('ready')
    }).catch(() => {
      if (seq.current !== n) return
      // правило 10: статус остаётся серым «нет связи», число и метка не
      // показываются; последний удачный ответ сохранён для восстановления
      latest.current = { status: latest.current.status, phase: 'offline' }
      setPhase('offline')
    })
  }, [])

  // первое открытие и смена экрана (СТ §5.1.1.2.7)
  useEffect(() => { refresh() }, [refresh, view])

  // события потока активности (изменение списка задач в работе) — дебаунс ≤1 c
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | null = null
    const off = subscribeLive(() => {
      if (timer) return
      timer = setTimeout(() => { timer = null; refresh() }, LIVE_DEBOUNCE_MS)
    })
    return () => { off(); if (timer) clearTimeout(timer) }
  }, [refresh])

  // ежеминутный опрос (НФТ 2) — покрывает «пауза из другой вкладки ≤60 c»
  useEffect(() => {
    const t = setInterval(refresh, POLL_MS)
    return () => clearInterval(t)
  }, [refresh])

  const toggle = useCallback(() => {
    const { status: s, phase: ph } = latest.current
    const key = pipelineStateKey(ph, s)
    if (key === 'loading' || key === 'offline' || !s) return // кнопка неактивна
    const to = key !== 'paused'
    const text = to
      ? pauseConfirmText(s.activeRuns, s.stopGraceSeconds, { daemonDown: key === 'daemon-down' })
      : resumeConfirmText()
    if (!window.confirm(text)) return
    void api.pipelinePause(to).then((r) => {
      // мгновенно из ответа паузы (правило 7), затем уточнится общим правилом
      if (latest.current.status) {
        const merged = { ...latest.current.status, paused: r.paused }
        latest.current = { status: merged, phase: 'ready' }
        setStatus(merged)
      }
      refresh()
    }).catch((err: Error) => toast(err.message, 'bad'))
  }, [refresh])

  return { phase, status, stateKey: pipelineStateKey(phase, status), toggle }
}
