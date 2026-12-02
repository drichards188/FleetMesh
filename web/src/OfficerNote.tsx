import { useState } from 'react'
import type { TriageNote } from './decisions'
import { fmtWorldZ } from './scenarioClock'
import { countsLine, type Desk, officerDesk, panelLines, STALL_RUN, summaryView, type TriageRecord } from './officerDesk'
import { useTriage } from './useTriage'
import type { TaskingApi } from './useTasking'
import { instructionStatus, type InstructionState } from './tasking'
import { composeKey, sendState } from './officer'
import { spanText } from './delivery'
import './officer.css'

/** The AI watch officer on an Inbox card (rules 7, docs/design/watch-officer.md): its
 *  recommendation, bottom line first, on an item it passed on to the person; or the mark of one
 *  that reached the person without its verdict. Nothing for an item that went straight to the
 *  person or with no officer on the run. */
export function OfficerNote({ triage }: { triage?: TriageNote | null }) {
  if (!triage) return null
  if (triage.stage === 'escalated') {
    const lines = (triage.recommendation ?? '').split('\n').map((l) => l.trim()).filter(Boolean)
    const [bottom, ...rest] = lines
    const bullets = rest.filter((l) => l.startsWith('- ')).map((l) => l.slice(2))
    return (
      <div className="of-note" role="note">
        <span className="of-k">AI watch officer recommends</span>
        {bottom && <p className="of-bottom">{bottom}</p>}
        {bullets.length > 0 && (
          <ul>
            {bullets.map((b, k) => (
              <li key={k}>{b}</li>
            ))}
          </ul>
        )}
        {triage.note && <p className="of-why">Its note: {triage.note}</p>}
      </div>
    )
  }
  if (triage.stage === 'untriaged') {
    const why = triage.why === 'officer_absent' ? 'the officer went quiet' : 'it did not decide it before its deadline'
    return (
      <div className="of-note untriaged" role="note">
        <span className="of-k">Untriaged</span>
        <p className="of-why">The AI watch officer held this first, but {why}: you have it as the engine raised it.</p>
      </div>
    )
  }
  return null
}

const STAGE_LABEL: Record<TriageRecord['stage'], string> = {
  with_officer: 'With the officer',
  bypassed: 'Straight to you',
  handled: 'Handled',
  escalated: 'Escalated',
  turned_down: 'Turned down',
  untriaged: 'Untriaged',
}

type Filter = 'settled' | 'escalated' | 'untriaged' | 'all'
const FILTERS: { id: Filter; label: string; stages: TriageRecord['stage'][] | null }[] = [
  { id: 'settled', label: 'Handled by the officer', stages: ['handled', 'turned_down'] },
  { id: 'escalated', label: 'Passed to you', stages: ['escalated'] },
  { id: 'untriaged', label: 'Untriaged', stages: ['untriaged'] },
  { id: 'all', label: 'All', stages: null },
]

function what(r: TriageRecord): string {
  const a = r.about ?? {}
  if (r.class === 'held') return `${r.kind} i${a.intent ?? r.item.replace('intent:', '')}${a.uids?.length ? ` on ${a.uids.join(', ')}` : ''}`
  return `${r.kind.replaceAll('_', ' ')}${a.callsign ? ` ${a.callsign}` : a.uid != null ? ` vehicle ${a.uid}` : ''}`
}

/** The Officer log: every Inbox item the AI watch officer triaged this run, for the person's own
 *  audit of what it settled without them (the maintainer's choice: nothing it handled is sampled
 *  into the Inbox). The audit log's `triage.*` events are the record. */
export function OfficerLog() {
  const { state, error } = useTriage()
  const [filter, setFilter] = useState<Filter>('settled')
  if (!state) return <p className="empty">{error ?? 'Reading the officer log'}</p>
  const all = [...state.open, ...state.history]
  const f = FILTERS.find((x) => x.id === filter) ?? FILTERS[0]
  const shown = f.stages ? all.filter((r) => f.stages?.includes(r.stage)) : all
  return (
    <div className="of-log">
      <p className="of-head">
        {state.officer ? `${state.officer} is ${state.counts.on_watch ? 'on watch' : 'off watch'}` : 'No watch officer in this run'}: {state.counts.handled} settled
        without you, {state.counts.with_officer} with it now.
      </p>
      <div className="of-filters seg" role="radiogroup" aria-label="Show">
        {FILTERS.map((x) => (
          <button key={x.id} role="radio" aria-checked={filter === x.id} className={filter === x.id ? 'on' : ''} onClick={() => setFilter(x.id)}>
            {x.label} ({x.stages ? all.filter((r) => x.stages?.includes(r.stage)).length : all.length})
          </button>
        ))}
      </div>
      {shown.length === 0 && <p className="empty">Nothing here yet</p>}
      {shown.map((r) => (
        <article key={`${r.item}@${r.entered_t}`} className="of-row">
          <header>
            <span className={`of-stage ${r.stage}`}>{STAGE_LABEL[r.stage]}</span>
            <span className="of-what">{what(r)}</span>
            <span className="of-when">{fmtWorldZ((r.at_t ?? r.entered_t) * 1000)}</span>
          </header>
          {r.note && <p>{r.note}</p>}
          {r.recommendation && <p className="of-detail">Recommended: {r.recommendation.split('\n')[0]}</p>}
          {r.intents && r.intents.length > 0 && <p className="of-detail">Orders: {r.intents.map((i) => `i${i}`).join(', ')}</p>}
          {r.about?.detail && <p className="of-detail">{r.about.detail}</p>}
          {r.ended && <p className="of-detail">Left the Inbox: {r.ended}</p>}
        </article>
      ))}
    </div>
  )
}

/** The AI watch officer's panel (bd fleetmesh-n15): its own, on the map's top left, always shown
 *  while the run has an officer, never inside the Inbox's list. Its situation line, what the person
 *  must decide now, the rest of its lines on request, and its counts in one line; plainly, when its
 *  decisions are not landing. Read-only: the Officer log has every item. */
export function OfficerPanel({ now, nameOf, onLog, tasking }: { now: () => number; nameOf: (uid: number | string) => string; onLog: () => void; tasking?: TaskingApi }) {
  const { state } = useTriage()
  const [more, setMore] = useState(false)
  const [folded, setFolded] = useState(false)
  if (!state?.officer) return null
  const d: Desk = officerDesk(state, now(), nameOf)
  const sum = summaryView(state.summary, now())
  const p = sum ? panelLines(sum) : null
  return (
    <section className={`of-panel${d.stalled ? ' stalled' : ''}${d.onWatch ? '' : ' off'}${sum?.stale ? ' stale' : ''}`} aria-label="The AI watch officer" aria-live="polite">
      <header>
        <button className="of-fold" aria-expanded={!folded} onClick={() => setFolded((f) => !f)} title={folded ? 'Show its lines' : 'Fold to its first line'}>
          <span className={`of-live${d.onWatch ? ' on' : ''}`} aria-hidden="true" />
          <span className="of-k">AI watch officer</span>
        </button>
        <span className="of-state">
          {d.onWatch ? 'on watch' : 'off watch'}
          {sum ? ` · ${spanText(sum.ageS)} ago` : ''}
        </span>
        <button className="link of-open" onClick={onLog}>
          Log
        </button>
      </header>
      {p ? <p className="of-lead">{p.lead}</p> : <p className="of-lead quiet">{d.onWatch ? 'No summary yet.' : 'Off watch: everything comes straight to you.'}</p>}
      {!folded && (
        <>
          {p?.decide && <p className="of-decide">{p.decide}</p>}
          {p && p.more.length > 0 && (
            <>
              {more && (
                <ul className="of-more">
                  {p.more.map((l, k) => (
                    <li key={k}>{l}</li>
                  ))}
                </ul>
              )}
              <button className="link of-more-btn" aria-expanded={more} onClick={() => setMore((m) => !m)}>
                {more ? 'Less' : `${p.more.length} more`}
              </button>
            </>
          )}
          {d.stalled && (
            <p className="of-stall" role="alert">
              Its last {STALL_RUN} items reached you at their deadlines undecided.
            </p>
          )}
          {d.onWatch && <p className="of-counts">{countsLine(d)}</p>}
          {tasking && tasking.status !== 'missing' && <Instruct api={tasking} />}
        </>
      )}
    </section>
  )
}

const STATE_LABEL: Record<InstructionState, string> = {
  sent: 'Sent',
  received: 'Received',
  processing: 'Processing',
  completed: 'Completed',
  modified: 'Modified',
  rejected: 'Rejected',
  unanswered: 'No answer',
  withdrawn: 'Withdrawn',
}

/** How many of the person's instructions the panel lists (the newest; the Officer drawer has all). */
const SHOWN = 3

/** The person's instructions to the officer, on its panel: a box (Enter sends; the officer is
 *  woken for it at once) and the newest few, each with where it stands and the officer's answer
 *  in its own words. A request gives the officer no authority (agents/watch/tasking.md). */
function Instruct({ api }: { api: TaskingApi }) {
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const ok = sendState(draft, api.status, api.reader, busy)
  // the bridge's clock at its last answer (the items' times are in it)
  const nowMs = api.reader.t
  const send = async () => {
    if (!ok.ok) return
    const sent = draft
    setBusy(true)
    const item = await api.post(sent)
    setBusy(false)
    if (item) setDraft((d) => (d === sent ? '' : d))
  }
  const mine = api.items.slice(0, SHOWN)
  return (
    <div className="of-instruct">
      <form
        className="of-ask"
        onSubmit={(e) => {
          e.preventDefault()
          void send()
        }}
      >
        <textarea
          rows={2}
          value={draft}
          placeholder="Instruct the officer (Enter sends)"
          aria-label="An instruction to the watch officer"
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (composeKey(e.nativeEvent) === 'send') {
              e.preventDefault()
              void send()
            }
          }}
        />
        <button type="submit" className="of-send" disabled={!ok.ok}>
          Send
        </button>
      </form>
      {ok.why && <p className="of-why-not">{ok.why}</p>}
      {api.error && <p className="of-why-not">{api.error}</p>}
      {mine.length > 0 && (
        <ul className="of-asked" aria-label="Your instructions">
          {mine.map((it) => {
            const st = instructionStatus(it, nowMs)
            return (
              <li key={it.id}>
                <span className={`of-st ${st.state}`}>{STATE_LABEL[st.state]}</span>
                <span className="of-asked-text">{it.text}</span>
                {st.detail && <span className={`of-asked-detail ${st.state}`}>{st.detail}</span>}
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
