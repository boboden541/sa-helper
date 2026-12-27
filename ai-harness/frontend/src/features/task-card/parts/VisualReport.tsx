// Отчёт визуальной сверки и дизайн-ревью в блоке «Проверки» (СТ FNR-22 5.2):
// галерея по сценариям — «эталон / сервис / разница» с переключателем, таблица
// расхождений вычисленных стилей, отсутствующие ключевые элементы; у дизайн-ревью —
// перечень отличий с вердиктом «разрешено (ссылка)» или «нарушение».

import { useState } from 'react'
import { checkArtifactUrl, type DesignDifference, type TaskCheck, type VisualScenario } from '../../../api/client'
import './visualReport.css'

type View = 'ref' | 'svc' | 'diff'
const VIEWS: { key: View; label: string }[] = [
  { key: 'ref', label: 'Эталон' },
  { key: 'svc', label: 'Сервис' },
  { key: 'diff', label: 'Разница' },
]

const pct = (x: number | null | undefined) => `${((x ?? 0) * 100).toFixed(1)}%`

export function checkState(c: TaskCheck): { label: string; tone: 'ok' | 'bad' | 'unknown' | 'off' } {
  if (c.artifacts?.state === 'not_connected') return { label: 'не подключено', tone: 'off' }
  if (c.unknowns.length) return { label: 'неизвестность', tone: 'unknown' }
  return c.passed ? { label: 'пройдена', tone: 'ok' } : { label: 'провал', tone: 'bad' }
}

function Scenario({ code, checkId, s, threshold }: { code: string; checkId: string; s: VisualScenario; threshold?: number }) {
  const [view, setView] = useState<View>(s.pass ? 'svc' : 'diff')
  const path = s.images[view]
  return (
    <div className="vr-scn">
      <div className="vr-views" role="group" aria-label="Снимок">
        {VIEWS.map((v) => (
          <button key={v.key} type="button" className={`btn small${view === v.key ? ' on' : ''}`}
            aria-pressed={view === v.key} disabled={!s.images[v.key]} onClick={() => setView(v.key)}>{v.label}</button>
        ))}
        <span className="muted">
          пиксели {pct(s.pixelRatio)}{s.pixelApplied ? ` при пороге ${pct(threshold ?? 0.01)}` : ' — справочно, данные не подменены'}
          {s.classRatio != null ? ` · классы эталона в сервисе ${pct(s.classRatio)}` : ''}
        </span>
      </div>
      {path && (
        <a href={checkArtifactUrl(code, checkId, path)} target="_blank" rel="noreferrer">
          <img className="vr-img" loading="lazy" src={checkArtifactUrl(code, checkId, path)}
            alt={`${s.id} · ${s.theme} · ${s.width}: ${VIEWS.find((v) => v.key === view)?.label}`} />
        </a>
      )}
      {s.missing.length > 0 && (
        <div className="vr-missing">Нет в сервисе: {s.missing.join(', ')}</div>
      )}
      {s.mismatches.length > 0 && (
        <table className="vr-table">
          <thead><tr><th>Элемент</th><th>Свойство</th><th>Эталон</th><th>Сервис</th></tr></thead>
          <tbody>
            {s.mismatches.flatMap((m) => m.diffs.map((d, i) => (
              <tr key={`${m.element}-${d.prop}`}>
                <td>{i === 0 ? m.element : ''}</td><td>{d.prop}</td><td>{d.ref}</td><td>{d.svc}</td>
              </tr>
            )))}
          </tbody>
        </table>
      )}
      {(s.notes ?? []).map((n, i) => <div key={i} className="muted">{n}</div>)}
    </div>
  )
}

export function VisualGallery({ code, check }: { code: string; check: TaskCheck }) {
  const scenarios = check.artifacts?.scenarios ?? []
  const firstBad = Math.max(0, scenarios.findIndex((s) => !s.pass))
  const [sel, setSel] = useState(firstBad)
  if (!scenarios.length) return null
  const cur = scenarios[Math.min(sel, scenarios.length - 1)]
  const failed = scenarios.filter((s) => !s.pass).length
  return (
    <details className="tech vr" open={failed > 0}>
      <summary>Снимки и расхождения: {scenarios.length} сценариев, с расхождениями — {failed}</summary>
      <div className="vr-list" role="tablist" aria-label="Сценарии сверки">
        {scenarios.map((s, i) => (
          <button key={`${s.id}-${s.theme}-${s.width}`} type="button" role="tab" aria-selected={i === sel}
            className={`vr-chip${i === sel ? ' on' : ''}${s.pass ? '' : ' bad'}`} onClick={() => setSel(i)}>
            {s.pass ? '✓' : '✕'} {s.title || s.id} · {s.theme} · {s.width}
          </button>
        ))}
      </div>
      <Scenario key={`${cur.id}-${cur.theme}-${cur.width}`} code={code} checkId={check.id} s={cur}
        threshold={check.artifacts?.pixelThreshold} />
    </details>
  )
}

export function DesignReviewList({ check }: { check: TaskCheck }) {
  const diffs: DesignDifference[] = check.artifacts?.differences ?? []
  if (check.artifacts?.state !== 'done') return null
  if (!diffs.length) return <div className="muted">Отличий от эталона не найдено.</div>
  return (
    <ul className="vr-dr">
      {diffs.map((d, i) => (
        <li key={i} className={d.verdict === 'violation' ? 'bad' : 'ok'}>
          <span className="vr-verdict">{d.verdict === 'violation' ? 'нарушение' : `разрешено (${d.ref})`}</span>{' '}
          <b>{d.screen}</b>{d.place ? ` · ${d.place}` : ''}: эталон — {d.reference}; сервис — {d.service}
          {d.note && <div className="muted">{d.note}</div>}
        </li>
      ))}
    </ul>
  )
}
