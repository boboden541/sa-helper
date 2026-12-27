// Внешние оракулы (0021): последняя пачка программных проверок (.harness/checks.json),
// утверждения последнего отчёта с результатом проверки ссылок, открытые
// неизвестности. Человек закрывает неизвестность, если знает ответ.

import { useState } from 'react'
import { api, type TaskCheck, type TaskClaim, type TaskUnknown } from '../../../api/client'
import { toast } from '../../../shared/toast'
import { Collapsible } from './Collapsible'
import { checkState, DesignReviewList, VisualGallery } from './VisualReport'

const CONFIDENCE: Record<string, string> = { observed: 'видел в коде', derived: 'вывел', inferred: 'предположил' }
const CLAIM_STATUS: Record<string, { label: string; mark: string }> = {
  verified: { label: 'подтверждено', mark: '✅' },
  mismatch: { label: 'ссылки не сошлись', mark: '❌' },
  unverified: { label: 'без доказательств', mark: '○' },
}
const SEVERITY: Record<string, string> = { low: 'низкая', medium: 'средняя', high: 'высокая', critical: 'критическая' }

function checkOk(c: TaskCheck): boolean {
  return c.passed && c.unknowns.length === 0
}

export function ChecksBlock({ code, checks, claims, unknowns, reload }: {
  code: string
  checks: TaskCheck[]
  claims: TaskClaim[]
  unknowns: TaskUnknown[]
  reload: () => void
}) {
  const [resolutions, setResolutions] = useState<Record<string, string>>({})
  if (!checks.length && !claims.length && !unknowns.length) return null
  const openUnknowns = unknowns.filter((u) => u.status !== 'resolved')
  const resolvedUnknowns = unknowns.filter((u) => u.status === 'resolved')
  const failedChecks = checks.filter((c) => !checkOk(c)).length
  const mismatched = claims.filter((c) => c.status === 'mismatch').length
  const blocking = failedChecks + mismatched + openUnknowns.filter((u) => u.severity === 'high' || u.severity === 'critical').length
  return (
    <Collapsible id="oracles" taskId={code} title="Проверки и доказательства"
      badge={blocking ? <span className="badge" style={{ ['--bc' as string]: '#c0392b' }}>блокирует: {blocking}</span>
        : <span className="badge" style={{ ['--bc' as string]: '#25935b' }}>чисто</span>}>
      {checks.length > 0 && (
        <>
          <div className="muted">Программные проверки проекта (.harness/checks.json) — последняя пачка:</div>
          {checks.map((c) => {
            // FNR-22 5.2: визуальная сверка и дизайн-ревью — статус словами, галерея, отличия
            const kind = c.artifacts?.kind
            const st = checkState(c)
            return (
              <div key={c.id}>
                <div className="check-row" style={{ marginTop: 6 }}>
                  <span>{st.tone === 'off' ? '○' : checkOk(c) ? '✅' : '❌'} <b>{c.title}</b>
                    {kind && <span className={`vr-state ${st.tone}`}>{st.label}</span>}</span>
                  <span className="muted"> · {c.origin === 'agent' ? 'самопроверка агента' : 'демон'}
                    {c.durationMs != null ? ` · ${(c.durationMs / 1000).toFixed(1)} с` : ''}</span>
                  {c.unknowns.map((u, i) => <div key={i} className="muted">не удалось проверить: {u}</div>)}
                  {st.tone === 'off' && c.detail && <div className="muted">{c.detail}</div>}
                  {!checkOk(c) && c.detail && (
                    <details className="tech"><summary>вывод</summary><pre>{c.detail}</pre></details>
                  )}
                </div>
                {kind === 'visual' && <VisualGallery code={code} check={c} />}
                {kind === 'design_review' && <DesignReviewList check={c} />}
              </div>
            )
          })}
        </>
      )}
      {claims.length > 0 && (
        <>
          <div className="muted" style={{ marginTop: checks.length ? 12 : 0 }}>Утверждения последнего отчёта (ссылки проверяет программа):</div>
          {claims.map((c) => {
            const st = CLAIM_STATUS[c.status] ?? { label: c.status, mark: '?' }
            return (
              <div key={c.id} className="check-row" style={{ marginTop: 6 }}>
                <span>{st.mark} {c.text}</span>
                <span className="muted"> · {CONFIDENCE[c.confidence] ?? c.confidence} · {st.label}</span>
                {c.verification.filter((v) => !v.ok).map((v, i) => (
                  <div key={i} className="muted" style={{ color: 'var(--danger)' }}>{v.ref} — {v.detail}</div>
                ))}
              </div>
            )
          })}
        </>
      )}
      {openUnknowns.length > 0 && (
        <>
          <div className="muted" style={{ marginTop: checks.length || claims.length ? 12 : 0 }}>
            Открытые неизвестности — высокая и критическая важность не дают закрыть задачу:
          </div>
          {openUnknowns.map((u) => (
            <div key={u.id} className="check-row" style={{ marginTop: 6 }}>
              <div>
                <span className="badge" style={{ ['--bc' as string]: u.severity === 'critical' || u.severity === 'high' ? '#c0392b' : '#c07d1e' }}>
                  {SEVERITY[u.severity] ?? u.severity}
                </span>{' '}<span>{u.question}</span>
              </div>
              <div className="edit-actions">
                <input className="cl-add" style={{ flex: 1 }} placeholder="Чем закрыть (ответ/решение)"
                  value={resolutions[u.id] ?? ''} onChange={(e) => setResolutions((d) => ({ ...d, [u.id]: e.target.value }))} />
                <button className="btn small" disabled={!(resolutions[u.id] ?? '').trim()}
                  onClick={() => {
                    void api.resolveUnknown(code, u.id, resolutions[u.id] ?? '')
                      .then(reload)
                      .catch((err: Error) => toast(`Не закрыто: ${err.message}`, 'bad'))
                  }}>Закрыть</button>
              </div>
            </div>
          ))}
        </>
      )}
      {resolvedUnknowns.length > 0 && (
        <details className="tech">
          <summary>Закрытые неизвестности ({resolvedUnknowns.length})</summary>
          {resolvedUnknowns.map((u) => (
            <div key={u.id} className="muted" style={{ marginTop: 4 }}>{u.question} — <i>{u.resolution}</i></div>
          ))}
        </details>
      )}
    </Collapsible>
  )
}
