// Блок «Передача работы» (СТ FNR_17 §5.3.1): версии handoff-документа из
// GET /tasks/{code}/artifacts/handoff (§4.5.3, AH-291). Писать документ может
// только демон (§4.3.3) — формы добавления, в отличие от ArtifactBlock, нет;
// пометка «Составлен демоном» и пометка обрезки приходят В ТЕКСТЕ документа
// (handoff.py) и рендерятся как есть. Блок без документов не показывается —
// ручной перехват handoff не пишет (AC-5.3.1.2, AC-5.3.1.5).

import { useEffect, useRef, useState } from 'react'
import { api } from '../../../api/client'
import { type LiveRun } from './common'

export function HandoffBlock({ code, liveRun }: { code: string; liveRun: LiveRun | null }) {
  const [versions, setVersions] = useState<{ version: number; bodyMd: string; at: string }[]>([])
  const prevRun = useRef<LiveRun | null>(null)
  const reload = () => { void api.artifact(code, 'handoff').then((d) => setVersions(d.versions ?? [])) }
  useEffect(reload, [code])
  // Live-появление (AC-5.3.1.4): своей SSE-подписки нет — сигнал из потока
  // карточки (тик 1.5 с, streams.py шлёт event:run с пустым payload при
  // закрытии прогона). Переход «прогон был → прогона нет» — перечитать:
  // демон мог дописать документ передачи уже после открытия карточки.
  useEffect(() => {
    const was = prevRun.current
    prevRun.current = liveRun
    if (was !== null && liveRun === null) {
      void api.artifact(code, 'handoff').then((d) => setVersions(d.versions ?? []))
    }
  }, [liveRun, code])
  if (versions.length === 0) return null
  const last = versions[versions.length - 1]
  return (
    <div className="blk">
      <div className="blk-h"><h3>Передача работы</h3><span className="progr">v{last.version}</span></div>
      {versions.map((v, i) => (
        <details key={v.version} className="tech" open={i === versions.length - 1 || undefined}>
          <summary>Версия v{v.version} · {v.at.slice(0, 16).replace('T', ' ')}</summary>
          <pre>{v.bodyMd}</pre>
        </details>
      ))}
    </div>
  )
}
