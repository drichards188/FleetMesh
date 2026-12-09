import { useCallback, useEffect, useRef, useState } from 'react'

/** The simulator's speed, beside the clock: only on a run served from the simulator (`make start`
 *  with the fast clock; eval/headless/pace.py), whose bridge answers `GET /api/clock`. A full
 *  stack's bridge has no such route, and nothing is shown.
 *
 *  The speed asked for holds between the items that need the person. While one waits the clock is
 *  at real time, whatever was asked, so the time a decision takes is real; "Skip to next alert"
 *  runs as fast as the simulator goes until one arrives. Control of the simulator only: nothing
 *  here is a decision, and none of it is in the audit log. */

interface Pace {
  control: boolean
  /** asked for between the items that need the person */
  rate: number
  /** asked to run flat out until the next item needs the person */
  skip: boolean
  /** an item is waiting for the person: the clock is at real time */
  waiting: boolean
  /** the scenario's time is up: the run goes on at real time */
  ended: boolean
  rates: number[]
  /** the alerts a console has said it acknowledged: the pace does not count them */
  acked?: string[]
}

const POLL_MS = 1000

/** `acked`: the alerts acknowledged in this browser. The bridge does not record an
 *  acknowledgement, so the pace is told which alerts this console no longer counts as needing the
 *  person; otherwise the clock would stay at real time for an alert already acknowledged. */
export function ClockPace({ live, acked }: { live: boolean; acked: ReadonlySet<string> }) {
  const [pace, setPace] = useState<Pace | null>(null)
  const [open, setOpen] = useState(false)
  const box = useRef<HTMLSpanElement>(null)

  useEffect(() => {
    if (!live) return
    let on = true
    let id = 0
    const load = async () => {
      try {
        const res = await fetch('/api/clock')
        if (!on) return
        if (res.status === 404) {
          // a full stack's bridge: real time only, nothing to offer (asked again on a reconnect)
          setPace(null)
          return
        }
        if (res.ok) setPace((await res.json()) as Pace)
      } catch {
        // unreachable for now: keep the last answer
      }
      if (on) id = window.setTimeout(() => void load(), POLL_MS)
    }
    void load()
    return () => {
      on = false
      window.clearTimeout(id)
    }
  }, [live])

  useEffect(() => {
    if (!open) return
    const away = (e: MouseEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false)
    }
    const esc = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false)
    window.addEventListener('mousedown', away)
    window.addEventListener('keydown', esc)
    return () => {
      window.removeEventListener('mousedown', away)
      window.removeEventListener('keydown', esc)
    }
  }, [open])

  const ask = useCallback(async (body: { rate?: number; skip?: boolean }) => {
    setOpen(false)
    try {
      const res = await fetch('/api/clock', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      if (res.ok) setPace((await res.json()) as Pace)
    } catch {
      // the next poll says what is in force
    }
  }, [])

  // what is acknowledged here, kept the same at the pace (also after a new run starts)
  const mine = [...acked].sort().join('\n')
  const theirs = pace?.control ? [...(pace.acked ?? [])].sort().join('\n') : null
  useEffect(() => {
    if (theirs === null || theirs === mine) return
    void fetch('/api/clock', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ acked: mine ? mine.split('\n') : [] }) })
      .then(async (res) => {
        if (res.ok) setPace((await res.json()) as Pace)
      })
      .catch(() => {
        // the next poll tries again
      })
  }, [mine, theirs])

  if (!pace?.control) return null
  const held = pace.waiting || pace.ended
  const fast = !held && (pace.skip || pace.rate !== 1)
  const now = pace.skip && !held ? 'Skipping' : `${held ? 1 : pace.rate}x`
  const says = pace.waiting
    ? `Real time while something needs you${pace.rate !== 1 ? `; ${pace.rate}x again once nothing does` : ''}.`
    : pace.ended
      ? "Real time: the scenario's time is up."
      : pace.skip
        ? 'Skipping to the next item that needs you.'
        : pace.rate !== 1
          ? `${pace.rate}x while nothing needs you; real time as soon as something does.`
          : 'Real time.'
  return (
    <span className="views pace" ref={box}>
      <button
        className={`ghost platforms-btn pace-btn${open ? ' on' : ''}${fast ? ' fast' : ''}`}
        aria-expanded={open}
        aria-haspopup="menu"
        onClick={() => setOpen((o) => !o)}
        title={`The simulator's speed. ${says}`}
      >
        <span className="pace-k">Speed</span>
        {now}
      </button>
      {open && (
        <span className="views-menu pace-menu" role="menu">
          <span className="pace-says">{says}</span>
          {pace.rates.map((r) => (
            <button key={r} role="menuitemradio" aria-checked={pace.rate === r && !pace.skip} className={pace.rate === r ? 'on' : ''} onClick={() => void ask({ rate: r, skip: false })}>
              <span className="views-tick" aria-hidden="true">
                {pace.rate === r ? '✓' : ''}
              </span>
              {r === 1 ? 'Real time' : `${r}x`}
            </button>
          ))}
          <span className="views-rule" role="separator">
            Until something needs you
          </span>
          <button role="menuitem" disabled={held} onClick={() => void ask({ skip: !pace.skip })} title="Run as fast as the simulator goes until an approval, a review item or an alert to decide arrives, then real time.">
            <span className="views-tick" aria-hidden="true">
              {pace.skip ? '✓' : ''}
            </span>
            Skip to next alert
            {held && <span className="views-off">{pace.waiting ? 'one is waiting' : 'time is up'}</span>}
          </button>
        </span>
      )}
    </span>
  )
}
