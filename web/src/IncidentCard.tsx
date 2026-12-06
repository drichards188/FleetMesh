import { useState, type ReactNode } from 'react'
import type { AlertControl, Intent } from './decisions'
import { Controls } from './Controls'
import type { HubWind } from './hubSummary'
import { DEFAULT_LIMITS, type Incident, liftWords, PLAY_CODES, type Play, type PlayAsk, type PlayRec, playWords, recallWords } from './playWords'
import { patternModel } from './patternModel'
import { clockText } from './cardModel'
import { AiLine, Rows } from './DecisionCard'
import './decisionCard.css'
import { adoptPlay, liftPlay } from './plays'
import './incident.css'

interface Props {
  incident: Incident
  hubName: string
  /** the wind at its hub against the limits of what is based there */
  weather: HubWind | null
  /** the plays in force at its hub */
  plays: Play[]
  /** the watch officer's recommendation for it */
  rec: PlayRec | null
  /** its hub's vehicles out on deliveries now (outbound or at their zones) */
  out?: number
  /** its items' cards, as the Inbox would show each */
  members: ReactNode[]
  /** its held orders, for its rows (their rules 10 facts) */
  memberIntents?: Intent[]
  /** seconds to its first order's expiry */
  firstLeftS?: number | null
  /** the other items at its hub, of another cause, in words */
  others: string[]
  /** an AI watch officer is on watch */
  officer?: boolean
  /** rules 25: what its latest alert offers (a pattern of vehicles down: a closure, a stand-down) */
  controls?: AlertControl[]
  onDone: (text: string, tone: 'ok' | 'bad') => void
}

/** One card for the items of one cause at one hub (docs/design/incidents.md), in the decision card's
 *  skeleton (patternModel.ts): the clock to its first expiry, one ask, the officer's play above the
 *  facts, at most five rows, what is separate, the details on request, and one decision for it: a
 *  ground stop (until the wind drops, or the weather clears), limits within which orders go, the
 *  controls its alerts offer, or each item decided as before.
 *  A play in force says how its end stands and can be lifted. */
export function IncidentCard({ incident, hubName, weather, plays, rec, out = 0, members, memberIntents = [], firstLeftS = null, others, officer = false, controls = [], onDone }: Props) {
  const [open, setOpen] = useState(false)
  const [details, setDetails] = useState(false)
  const [limitsOpen, setLimitsOpen] = useState(false)
  const [limits, setLimits] = useState(DEFAULT_LIMITS)
  const [busy, setBusy] = useState(false)
  const m = patternModel({ incident, hubName, weather, rec: plays.length ? null : rec, out, members: memberIntents, others, officer: officer && plays.length === 0 })
  const codes = incident.codes.filter((c) => PLAY_CODES.includes(c))
  // what the stop lifts by: the wind, or (rules 25) the weather back within limits; neither when the
  // pattern is not the weather's
  const windy = incident.codes.some((c) => c.startsWith('WX_GUST') || c.startsWith('WX_WIND') || c === 'DZ_GUST_AT_ZONE')
  const lift: PlayAsk['lift'] = weather && windy ? 'wind' : incident.family === 'weather' ? 'conditions' : undefined
  const until = lift === 'wind' ? ' until the wind drops' : lift === 'conditions' ? ' until the weather clears' : ''
  const act = async (what: string, f: () => Promise<unknown>) => {
    setBusy(true)
    try {
      await f()
      onDone(what, 'ok')
    } catch (e) {
      onDone(`${what} refused: ${(e as Error).message}`, 'bad')
    } finally {
      setBusy(false)
    }
  }
  const adopt = (ask: PlayAsk, what: string) => act(what, () => adoptPlay(ask))
  const n = members.length
  return (
    <article className="dc pattern" aria-label={m.ask}>
      <header className="pt-band">
        <div className="dc-tagline">
          <span className="pt-tag">{m.tag}</span>
          <span className="dc-who">{m.who}</span>
        </div>
        {firstLeftS != null && (
          <div className="dc-clock">
            <span className={`dc-time${firstLeftS < 30 ? ' urgent' : ''}`} title="time left on its first order">
              {clockText(firstLeftS)}
            </span>
            <span className="dc-zero">first expiry</span>
          </div>
        )}
      </header>
      <h3 className="dc-ask pt-ask">{m.ask}</h3>
      <div className="pt-scope" aria-label="What your answer reaches">
        <span className="pt-pips" aria-hidden="true">
          {Array.from({ length: Math.min(m.scope.orders, 24) }, (_, k) => (
            <span key={k} className="pt-pip" />
          ))}
          {Array.from({ length: Math.min(m.scope.out, 24) }, (_, k) => (
            <span key={`o${k}`} className="pt-pip air" />
          ))}
        </span>
        <span className="pt-counts">
          <span>
            <b>{m.scope.orders}</b> order{m.scope.orders === 1 ? '' : 's'} held{m.scope.kinds ? ` (${m.scope.kinds})` : ''}
          </span>
          {m.scope.out > 0 && (
            <span>
              <b>{m.scope.out}</b> drone{m.scope.out === 1 ? '' : 's'} in the air
            </span>
          )}
        </span>
      </div>
      <AiLine ai={m.ai} />
      <Rows rows={m.rows} />
      <div className="dc-more">
        <span>{m.more}</span>
        {m.details.length > 0 && (
          <button type="button" className="dc-details-btn" aria-expanded={details} onClick={() => setDetails(!details)}>
            {details ? 'Less' : 'Details'}
          </button>
        )}
      </div>
      {details && (
        <div className="dc-details">
          <ul>
            {m.details.map((d, k) => (
              <li key={k}>{d}</li>
            ))}
          </ul>
        </div>
      )}

      {plays.map((p) => (
        <PlayInForce key={p.id} play={p} onDone={onDone} />
      ))}

      <div className="dc-options stack">
        {plays.length === 0 && (
          <button
            type="button"
            className="dc-opt lasting"
            disabled={busy}
            onClick={() => adopt({ kind: 'ground_stop', hub: incident.hub, lift, except_priority: 3, recall: true }, 'Ground stop adopted: the drones in the air are coming home')}
          >
            <span className="dc-opt-label">Ground stop{until}</span>
            <span className="dc-opt-sub">
              <b>Lasting: </b>
              {out > 0 ? `${out} drone${out === 1 ? ' comes' : 's come'} home; nothing takes off` : 'nothing takes off without you'}
            </span>
          </button>
        )}
        {plays.length === 0 && codes.length > 0 && (
          <button type="button" className="dc-opt" disabled={busy} aria-expanded={limitsOpen} onClick={() => setLimitsOpen((o) => !o)}>
            <span className="dc-opt-label">Fly within limits…</span>
          </button>
        )}
        {limitsOpen && plays.length === 0 && (
          <form
            className="inc-limits"
            onSubmit={(e) => {
              e.preventDefault()
              void adopt({ kind: 'limits', hub: incident.hub, codes, limits, lift: lift === 'wind' ? 'wind' : undefined, except_priority: 3 }, 'Limits adopted')
            }}
          >
            <label>
              Trip up to <input type="number" min={100} step={100} value={limits.max_trip_m} onChange={(e) => setLimits({ ...limits, max_trip_m: Number(e.target.value) })} /> m
            </label>
            <label>
              Parcel up to <input type="number" min={0.1} step={0.1} value={limits.max_mass_kg} onChange={(e) => setLimits({ ...limits, max_mass_kg: Number(e.target.value) })} /> kg
            </label>
            <label>
              Battery at least <input type="number" min={0} max={100} step={5} value={limits.min_battery_pct} onChange={(e) => setLimits({ ...limits, min_battery_pct: Number(e.target.value) })} /> %
            </label>
            <button className="inc-play-btn primary" disabled={busy} type="submit">
              Adopt these limits
            </button>
          </form>
        )}
        {plays.length === 0 && controls.length > 0 && <Controls controls={controls.filter((c) => c.id !== 'ack')} onDone={onDone} />}
        {n > 0 && (
          <button type="button" className="dc-opt link" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
            <span className="dc-opt-label">{open ? 'Hide the orders' : `Decide each of the ${n}`}</span>
          </button>
        )}
      </div>
      {open && <div className="inc-members">{members}</div>}
    </article>
  )
}

/** A play in force (rules 8): what it does, who adopted it, how its end stands, and the way to lift
 *  it. In its incident's card, or on its own at the head of the Inbox once its items have gone. */
export function PlayInForce({ play: p, hubName, onDone }: { play: Play; hubName?: string; onDone: (text: string, tone: 'ok' | 'bad') => void }) {
  const [busy, setBusy] = useState(false)
  const lift = async () => {
    setBusy(true)
    try {
      await liftPlay(p.id)
      onDone(`Play ${p.id} lifted`, 'ok')
    } catch (e) {
      onDone(`Lifting play ${p.id} refused: ${(e as Error).message}`, 'bad')
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="inc-play" role="status">
      <p>
        <b>{playWords(p)}</b>
        {hubName ? ` at ${hubName}` : ''}, play {p.id} by {p.by}
      </p>
      {recallWords(p) && <p>{recallWords(p)[0].toUpperCase() + recallWords(p).slice(1)}.</p>}
      <p className="muted">{liftWords(p)}. Urgent parcels still come to you.</p>
      <button className="ghost mini" disabled={busy} onClick={() => void lift()}>
        Lift it now
      </button>
    </div>
  )
}
