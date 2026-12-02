// The pattern card's content (docs/design/incidents.md; the design is the canvas in bd fleetmesh-n15):
// many held orders of one cause at one hub, one decision for them. The same skeleton as an order's
// card (cardModel.ts): what it is, the clock to its first expiry, one ask, the AI officer's line above
// the facts, its scope (how many orders, of what kind, and the drones in the air its answer
// reaches), at most five rows (the hub's wind against its limits, each reason's worst figure among
// the orders from their rules 10 facts), what is separate, the details on request. Pure: patternModel.check.ts. Display only.
import type { Check, CheckFact, Intent } from './decisions.ts'
import { type CardAi, type CardRow, factRow, num } from './cardModel.ts'
import type { HubWind } from './hubSummary.ts'
import { judgeWind } from './hubSummary.ts'
import type { Incident, PlayRec } from './playWords.ts'
import { incidentStand, incidentTitle } from './playWords.ts'

export interface PatternModel {
  /** what the answer reaches: its held orders, by kind, and the hub's drones in the air */
  scope: { orders: number; kinds: string; out: number }
  tag: string
  who: string
  ask: string
  ai: CardAi | null
  rows: CardRow[]
  /** what at the hub is not part of it, in a line */
  more: string
  details: string[]
}

export interface PatternInput {
  incident: Incident
  hubName: string
  weather: HubWind | null
  rec: PlayRec | null
  /** its hub's vehicles out on deliveries now */
  out: number
  /** its held orders in the person's Inbox */
  members: Intent[]
  /** the other items at its hub, of another cause, in words */
  others: string[]
  /** an AI watch officer is on watch */
  officer: boolean
}

const KIND_WORDS: Record<string, [string, string]> = {
  pickup: ['pickup', 'pickups'],
  deliver: ['delivery', 'deliveries'],
  reroute: ['reroute', 'reroutes'],
  return_to_hub: ['return', 'returns'],
}

/** "7 pickups · 2 deliveries" */
export function kindsLine(members: Pick<Intent, 'kind'>[]): string {
  const by = new Map<string, number>()
  for (const m of members) by.set(m.kind, (by.get(m.kind) ?? 0) + 1)
  return [...by.entries()].map(([k, n]) => `${n} ${(KIND_WORDS[k] ?? [k.replace(/_/g, ' '), `${k.replace(/_/g, ' ')}s`])[n === 1 ? 0 : 1]}`).join(' · ')
}

/** The officer's recommended play, in its card's line: the play, then its first sentence, short. */
export function recLine(rec: PlayRec): string {
  const play = rec.kind === 'ground_stop' ? 'Ground stop' : 'Fly within limits'
  const first = (rec.why.split('\n').map((l) => l.trim()).find(Boolean) ?? '').replace(/^(ground stop|limits|within limits)\s*[:,.-]\s*/i, '')
  const sentence = first.split(/(?<=[.;])\s/)[0].replace(/[.;]$/, '')
  const words = sentence.split(/\s+/)
  const short = words.length > 12 ? `${words.slice(0, 12).join(' ')}…` : sentence
  return short ? `${play}: ${short}${short.endsWith('…') ? '' : '.'}` : `${play}.`
}

/** Each reason's worst figure among the orders (the highest gust at a zone, the closest approach). */
function worstFacts(members: Intent[], skip: Set<string>): { f: CheckFact; outcome: string; n: number; places: number }[] {
  const by = new Map<string, { f: CheckFact; outcome: string; n: number; abouts: Set<string> }>()
  for (const i of members) {
    for (const c of i.checks as Check[]) {
      if (c.outcome === 'pass') continue
      for (const f of c.facts ?? []) {
        if (skip.has(f.code) || f.value == null) continue
        const cur = by.get(f.code)
        const worse = !cur || (f.floor ? f.value < (cur.f.value ?? Infinity) : f.value > (cur.f.value ?? -Infinity))
        if (!cur) by.set(f.code, { f, outcome: c.outcome, n: 1, abouts: new Set(f.about ? [f.about] : []) })
        else {
          cur.n += 1
          if (f.about) cur.abouts.add(f.about)
          if (worse) cur.f = f
        }
      }
    }
  }
  return [...by.values()].map((x) => ({ f: x.f, outcome: x.outcome, n: x.n, places: x.abouts.size }))
}

export function patternModel(p: PatternInput): PatternModel {
  const { incident: inc, hubName, members } = p
  const title = incidentTitle(inc, hubName)
  const windy = title.startsWith('Wind')
  const rows: CardRow[] = []
  // the hub's wind against the limits of what is based there
  const w = judgeWind(p.weather)
  if (w && w.hard != null) {
    rows.push({
      who: `${w.by === 'gust' ? 'Gust' : 'Wind'} at hub`,
      val: `${num(w.value)} m/s`,
      against: w.soft != null ? `soft ${num(w.soft)} · hard ${num(w.hard)}` : `hard ${num(w.hard)}`,
      tone: w.band === 'over' ? 'over' : w.band === 'marginal' ? 'near' : 'ok',
      bar: w.soft != null ? { pos: Math.min(1, w.value / w.hard), soft: Math.min(1, w.soft / w.hard) } : null,
      map: false,
      code: null,
      more: 'The wind at the hub now, against the limits of the drones based there: over the soft limit a departure waits for a person, over the hard one it is refused.',
      words: false,
    })
  }
  // each other reason's worst figure among the orders (the hub's own wind code is the row above)
  const skip = new Set(w ? ['WX_GUST_LIMIT_MARGINAL', 'WX_WIND_LIMIT_MARGINAL'] : [])
  for (const x of worstFacts(members, skip)) {
    const r = factRow(x.f, x.outcome, () => null)
    if (x.places > 1) r.who = r.who.replace(/ at zone$/, ' at zones')
    if (x.n > 1) r.more = `${r.more} The worst of ${x.n} orders.`
    rows.push(r)
  }
  const ai: CardAi | null = p.rec ? { state: 'rec', text: recLine(p.rec) } : p.officer ? { state: 'notasked', text: '' } : null
  const more = p.others.length === 1 ? `${p.others[0]} is separate` : p.others.length > 1 ? `${p.others.length} other orders at the hub are separate` : ''
  const details: string[] = []
  if (p.rec) details.push(`The AI officer, word for word: “${p.rec.why.replace(/\n+/g, ' ')}”`)
  const stand = incidentStand(inc)
  if (stand) details.push(`${stand[0].toUpperCase()}${stand.slice(1)}.`)
  for (const o of p.others) details.push(`Separate: ${o}.`)
  if (windy) details.push('A ground stop lifts itself once the gust has stayed under the soft limit for five minutes, or when you lift it. Urgent parcels still come to you.')
  const orders = members.length || inc.held
  return {
    scope: { orders, kinds: kindsLine(members), out: p.out },
    tag: `PATTERN · ONE DECISION FOR ${orders} ORDER${orders === 1 ? '' : 'S'}`,
    who: `Engine · ${hubName}`,
    ask: windy ? `${title.replace(/^Wind/, 'Gusts')}: keep flying, or stop?` : `${title}: one decision for all of them?`,
    ai,
    rows: rows.slice(0, 5),
    more,
    details,
  }
}
