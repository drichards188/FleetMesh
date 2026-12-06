// Rules 25 (docs/design/incidents.md section 7): the controls an alert offers, as buttons. Each is the
// request the bridge named (a play, a vehicle's action), made as the person: the console decides
// nothing itself and offers only what the bridge offered.
import { useState } from 'react'
import { type AlertControl, takeControl } from './decisions'

export function Controls({ controls, onDone }: { controls: AlertControl[]; onDone: (text: string, tone: 'ok' | 'bad') => void }) {
  const [busy, setBusy] = useState(false)
  const [said, setSaid] = useState<string | null>(null)
  if (controls.length === 0) return null
  const take = async (c: AlertControl) => {
    setBusy(true)
    try {
      await takeControl(c)
      setSaid(`${c.label}: done`)
      onDone(`${c.label}: done`, 'ok')
    } catch (e) {
      setSaid(`${c.label} refused: ${(e as Error).message}`)
      onDone(`${c.label} refused: ${(e as Error).message}`, 'bad')
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="dc-options stack" aria-label="What you can do">
      {controls.map((c) => (
        <button key={c.id} type="button" className="dc-opt" disabled={busy} title={c.why} onClick={() => void take(c)}>
          <span className="dc-opt-label">{c.label}</span>
          <span className="dc-opt-sub">{c.why}</span>
        </button>
      ))}
      {said && <p className="muted">{said}</p>}
    </div>
  )
}
