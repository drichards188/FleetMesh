import { useEffect, useRef, useState } from 'react'
import type { ApproveExtra, Intent } from './decisions'
import { getOperator, intentAction, StepUpNeeded, stepsUp } from './decisions'
import { StepUpField } from './StepUp'
import { stepUpProof, stepUpReady, useStepUp } from './stepUpState'
import { reportView } from './operatorView'
import { type CardModel, type CardOption, type CardRow, cardModel, clockText, tombLine } from './cardModel'
import { navOf } from './delivery'
import { useDelivery } from './useDelivery'
import type { Vehicle } from './types'
import { callsign } from './types'
import './decisionCard.css'

export interface DecisionCardProps {
  intent: Intent
  vehicles: Vehicle[]
  now: () => number
  selected: boolean
  onFocus: () => void
  onDone: (text: string, tone: 'ok' | 'bad') => void
  /** what a vehicle is doing now, in the words of its order (orderWords.ts) */
  doing: (uid: string) => string
  /** an AI watch officer is on this run: its line is said even when it was not asked */
  officer?: boolean
  /** the order left the Inbox while the person had it: kept in place, said, its buttons off */
  gone?: boolean
}

const AI_LABEL: Record<NonNullable<CardModel['ai']>['state'], string> = {
  rec: 'AI officer recommends',
  notasked: 'AI officer not asked',
  late: 'AI officer ran out of time',
  unread: 'AI officer, without reading the details',
}

/** An Inbox decision card (bd fleetmesh-n15; cardModel.ts has the words): who asks and the clock
 *  with what zero does, the ask, the AI officer's line above the facts, at most five fact rows that
 *  open to a sentence, what passed and the details on request, and two options named by their
 *  outcomes. A card whose order left the Inbox while the person had it stays where it was, says
 *  what happened and that nothing was sent, with its buttons off. */
export function DecisionCard({ intent: i, vehicles, now, selected, onFocus, onDone, doing, officer, gone }: DecisionCardProps) {
  const feed = useDelivery()
  const [details, setDetails] = useState(false)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const stepUp = stepsUp() && i.policy?.step_up === true
  const [step, setStep] = useStepUp()
  const [stepUpError, setStepUpError] = useState(false)
  const byUid = new Map(vehicles.map((v) => [String(v.uid), v]))
  const m = cardModel(i, {
    name: (u) => (byUid.get(u) ? callsign(byUid.get(u) as Vehicle) : null),
    doing,
    nav: (u) => navOf(feed.nav, u),
    look: (z) => {
      const o = feed.places.drop_zones.find((d) => d.id === z)?.observation
      return o ? { state: o.state, count: o.count, ageS: o.age_s } : null
    },
    officer,
  })
  const tomb = gone ? (tombLine(i, now()) ?? 'It left the Inbox. Nothing was sent from this card.') : null
  const left = i.expires_t != null ? (i.expires_t - now()) / 1000 : null
  const expired = left != null && left <= 0
  const off = busy || expired || tomb != null

  // evaluation instrumentation (operatorView.ts): what the card's face shows, as it opened, closed or was decided
  const shown = { checks: i.checks.filter((c) => c.outcome !== 'pass').map((c) => (c.uid != null ? `${c.rule}:${c.uid}` : c.rule)), warnings: m.rows.map((r) => `${r.who}: ${r.val}`), rationale: false }
  const view = useRef({ openedAt: performance.now(), decided: false })
  useEffect(() => {
    const v = view.current
    reportView(i, 'open', v.openedAt, undefined, shown)
    return () => {
      if (!v.decided) reportView(i, 'close', v.openedAt, undefined, shown)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [i.id])

  const act = async (o: CardOption) => {
    setBusy(true)
    setError(null)
    view.current.decided = true
    reportView(i, 'decide', view.current.openedAt, o.act, shown)
    setStepUpError(false)
    try {
      const extra: ApproveExtra = {}
      if (o.act === 'approve' && stepUp) Object.assign(extra, await stepUpProof(step, { act: 'sign', intent: i.id }))
      setStep({ password: '' })
      const r = await intentAction(i.id, o.act, note, extra)
      const last = r.intent.history[r.intent.history.length - 1]
      if (o.act === 'reject') onDone(`i${i.id}: ${o.label} (${getOperator()})`, 'ok')
      else if (r.dispatched) onDone(`i${i.id}: ${o.label} by ${getOperator()}${r.intent.approval?.self_approved ? ' (self-approval)' : ''}, sent`, 'ok')
      else onDone(`i${i.id} ${r.intent.state}: ${last?.reason ?? ''}`, r.intent.state === 'voided' ? 'bad' : 'ok')
    } catch (e) {
      setStepUpError(e instanceof StepUpNeeded)
      setError((e as Error).message)
      setBusy(false)
    }
  }

  return (
    <article
      className={`dc${selected ? ' sel' : ''}${tomb ? ' gone' : ''}`}
      data-intent-id={i.id}
      aria-label={m.ask}
      tabIndex={0}
      onClick={onFocus}
      onKeyDown={(e) => {
        if (e.key === 'Enter' && e.target === e.currentTarget) onFocus()
      }}
    >
      <header className="dc-head">
        <div className="dc-tagline">
          <span className={`dc-tag ${m.tagTone}`}>{m.tag}</span>
          <span className="dc-who">{m.who}</span>
        </div>
        <div className="dc-clock">
          {tomb ? (
            <span className="dc-time muted">—</span>
          ) : left != null ? (
            <span className={`dc-time${expired ? ' out' : left < 30 ? ' urgent' : ''}`} title="time left to decide">
              {expired ? '0:00' : clockText(left)}
            </span>
          ) : null}
          {(tomb || m.clockSub) && <span className={`dc-zero${m.clockRisk && !tomb ? ' risk' : ''}`}>{tomb ? 'gone' : m.clockSub}</span>}
        </div>
      </header>

      <h3 className="dc-ask">{m.ask}</h3>

      <AiLine ai={m.ai} />
      {m.stake && <p className="dc-stake">Waiting costs: {m.stake}</p>}
      <Rows rows={m.rows} />

      {(m.more || m.details.length > 0) && (
        <div className="dc-more">
          <span>{m.more}</span>
          <button type="button" className="dc-details-btn" aria-expanded={details} onClick={(e) => (e.stopPropagation(), setDetails(!details))}>
            {details ? 'Less' : 'Details'}
          </button>
        </div>
      )}
      {details && (
        <div className="dc-details" onClick={(e) => e.stopPropagation()}>
          <ul>
            {m.details.map((d, n) => (
              <li key={n}>{d}</li>
            ))}
          </ul>
          <input className="dc-note" placeholder="A note with your decision (optional)" value={note} maxLength={300} disabled={off} onChange={(e) => setNote(e.target.value)} aria-label="Decision note" />
        </div>
      )}

      {tomb && (
        <p role="status" className="dc-tomb">
          {tomb}
        </p>
      )}

      <div className="dc-options" onClick={(e) => e.stopPropagation()}>
        {m.options.map((o) => (
          <button
            key={o.act}
            type="button"
            className={`dc-opt${o.tone ? ` ${o.tone}` : ''}`}
            disabled={off || (o.act === 'approve' && stepUp && !stepUpReady(step))}
            onClick={() => void act(o)}
          >
            <span className="dc-opt-label">{o.label}</span>
            {o.sub && (
              <span className="dc-opt-sub">
                <b>{o.tone === 'risk' ? 'Risk: ' : o.tone === 'lasting' ? 'Lasting: ' : ''}</b>
                {o.sub}
              </span>
            )}
          </button>
        ))}
      </div>
      {stepUp && !tomb && (
        <div onClick={(e) => e.stopPropagation()}>
          <StepUpField
            passwordLabel="Consequential: your password, to approve"
            purpose="to sign this approval"
            ariaLabel="Your password, to approve"
            value={step}
            onChange={setStep}
            busy={busy}
            bad={stepUpError}
            onEnter={() => !expired && void act(m.options[1])}
          />
        </div>
      )}
      {error && <p className="error ix-error">{error}</p>}
    </article>
  )
}

/** The AI officer's line, above a card's facts. */
export function AiLine({ ai }: { ai: CardModel['ai'] }) {
  if (!ai) return null
  return (
    <div className={`dc-ai ${ai.state}`}>
      <span className="dc-ai-k">{AI_LABEL[ai.state]}</span>
      {ai.text && <span className="dc-ai-says">{ai.text}</span>}
    </div>
  )
}

/** A card's fact rows, each opening to its sentence. */
export function Rows({ rows }: { rows: CardRow[] }) {
  const [open, setOpen] = useState<number | null>(null)
  return (
    <div role="list" aria-label="Why it asks you" className="dc-rows">
      {rows.map((r, n) => (
        <Row key={n} r={r} open={open === n} onToggle={(e) => (e.stopPropagation(), setOpen(open === n ? null : n))} />
      ))}
    </div>
  )
}

function Row({ r, open, onToggle }: { r: CardRow; open: boolean; onToggle: (e: React.MouseEvent) => void }) {
  return (
    <div role="listitem" className="dc-row">
      <button type="button" className="dc-row-btn" aria-expanded={open} onClick={onToggle}>
        <span className="dc-row-who">
          <span className="dc-row-name">{r.who}</span>
          {r.map && (
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="var(--air)" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" role="img" aria-label="on the map">
              <path d="M12 21s-7-6.2-7-11.5a7 7 0 0 1 14 0C19 14.8 12 21 12 21z" />
              <circle cx="12" cy="9.5" r="2.5" />
            </svg>
          )}
        </span>
        <span className={`dc-row-val ${r.tone}${r.words ? ' words' : ''}`}>{r.val}</span>
        <span className="dc-row-lim">
          {r.against && <span className="dc-row-against">{r.against}</span>}
          {r.bar && (
            <span className="dc-bar" aria-hidden="true">
              <span className={`dc-bar-fill ${r.tone}`} style={{ width: `${Math.round(r.bar.pos * 100)}%` }} />
              <span className="dc-bar-soft" style={{ left: `${Math.round(r.bar.soft * 100)}%` }} />
            </span>
          )}
        </span>
        <svg className="dc-chev" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="var(--muted)" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true">
          <path d="M9 6l6 6-6 6" />
        </svg>
      </button>
      {open && (
        <div className="dc-row-more">
          {r.more && <p>{r.more}</p>}
          {r.code && <code>{r.code}</code>}
        </div>
      )}
    </div>
  )
}
