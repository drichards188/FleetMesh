// An Inbox decision card's content, from an order as the bridge gives it (bd fleetmesh-n15; the
// design is the canvas linked there): what kind of card, who asks, the ask in one line, what zero
// does, the AI watch officer's line above the facts, at most five fact rows (who, value, limit),
// and two options named by their outcomes with any risk or lasting effect on the button. The rows
// come from the facts the engine logs with each reason code (rules 10, `CheckFact`); an older log's
// code with no facts gives a row of its reason's title. Pure: cardModel.check.ts. Display only:
// nothing here decides, and the engine's own words stay one click away in the details.
import type { Check, CheckFact, Intent, TriageNote } from './decisions.ts'
import { evidenceOf, heldChecks, lookInRationale, reasonOf } from './deliveryReasons.ts'

export type RowTone = 'over' | 'near' | 'stale' | 'info' | 'ok' | 'policy'

export interface CardRow {
  who: string
  val: string
  /** the limit it is held against ("min 50 m"), or empty */
  against: string
  tone: RowTone
  /** a band: where the value sits and where the rule starts to hold, as fractions of the limit */
  bar: { pos: number; soft: number } | null
  /** whom it is about is drawn on the map (another vehicle, a track) */
  map: boolean
  code: string | null
  /** the reason in a sentence, for when the row is opened */
  more: string
  /** the value is words, not a figure */
  words: boolean
}

export type AiState = 'rec' | 'notasked' | 'late' | 'unread'

export interface CardAi {
  state: AiState
  text: string
}

export interface CardOption {
  act: 'approve' | 'reject'
  label: string
  sub?: string
  tone?: 'risk' | 'lasting'
}

export interface CardModel {
  tag: string
  tagTone: 'plain' | 'warn' | 'bad' | 'violet'
  who: string
  ask: string
  /** what happens at zero, where it is not plainly "not sent" */
  clockSub: string | null
  /** zero carries a risk (a landing not made) */
  clockRisk: boolean
  /** the AI watch officer's line; null when no officer saw this run's Inbox */
  ai: CardAi | null
  /** what waiting costs: the parcel's commitment, minutes left and penalty (null: no priced parcel) */
  stake: string | null
  rows: CardRow[]
  /** a line under the rows: what passed, and what more there is */
  more: string
  details: string[]
  options: [CardOption, CardOption]
}

/** What the card reads beside the order: the fleet's names, what each vehicle does now, its
 *  navigation now, and a confirm order's latest look at its zone. */
export interface CardWorld {
  /** a vehicle's callsign by uid, or null for an id that is no vehicle of ours */
  name: (uid: string) => string | null
  doing?: (uid: string) => string
  /** the vehicle's navigation trust now (the bridge's feed) */
  nav?: (uid: string) => string | null
  /** a confirm order's zone: its latest look now */
  look?: (zone: string) => { state: string; count: number; ageS: number } | null
  /** whether an AI watch officer is on this run */
  officer?: boolean
}

/** The kinds this card is for: the delivery orders (DeliveryHolds.tsx). */
export const CARD_KINDS = new Set(['pickup', 'deliver', 'reroute', 'return_to_hub', 'land_now', 'abort', 'swap_battery', 'confirm_drop_zone', 'hold'])

const MAX_ROWS = 5

// ---- numbers in words -----------------------------------------------------------------------

/** A figure: no trailing zeros ("8", "8.5", "2.44"). */
export function num(v: number, places = 1): string {
  const s = v.toFixed(places)
  return s.includes('.') ? s.replace(/\.?0+$/, '') : s
}

/** A span of seconds as a person says it: "14 s", "20 min", "2 h". */
export function span(s: number): string {
  const n = Math.max(0, s)
  if (n < 90) return `${Math.round(n)} s`
  if (n < 90 * 60) return `${Math.round(n / 60)} min`
  return `${num(n / 3600, 1)} h`
}

/** The time left on the clock: "4:12", "0:04". */
export function clockText(leftS: number): string {
  const n = Math.max(0, Math.ceil(leftS))
  if (n >= 3600) return `${Math.floor(n / 3600)}:${String(Math.floor((n % 3600) / 60)).padStart(2, '0')}:${String(n % 60).padStart(2, '0')}`
  return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, '0')}`
}

// ---- who asks, and the ask ------------------------------------------------------------------

/** Who proposed it: "AI dispatcher", a person by their id. */
export function proposerWords(source: Intent['source']): string {
  if (source.kind === 'handover') return 'Previous watch'
  if (source.kind === 'agent') return `AI ${source.id.replace(/^agent[-_]/, '').replace(/[-_]/g, ' ')}`
  return source.id
}

type P = Record<string, unknown>
const idOf = (x: unknown): string | null => (typeof x === 'string' ? x : x && typeof x === 'object' && typeof (x as P).id === 'string' ? ((x as P).id as string) : null)

/** The ask in one line: "Deliver p-0016 · DRONE 37 → dz-wind-19". */
export function askLine(i: Pick<Intent, 'kind' | 'params' | 'uids'>, name: (uid: string) => string): string {
  const p = i.params as P
  const who = i.uids.length ? i.uids.map(name).join(', ') : 'no vehicle'
  const parcel = (p.parcel as string) ?? 'a parcel'
  switch (i.kind) {
    case 'deliver':
      return `Deliver ${parcel} · ${who} → ${(p.drop_zone as string) ?? 'a drop zone'}`
    case 'pickup':
      return `Pick up ${parcel} · ${who} at ${idOf(p.site) ?? 'a point'}`
    case 'reroute':
      return `Reroute ${who}`
    case 'swap_battery':
      return `Swap ${who}’s battery at ${idOf(p.hub) ?? 'a hub'}`
    case 'return_to_hub':
      return idOf(p.hub) ? `Bring ${who} home to ${idOf(p.hub)}` : `Bring ${who} home`
    case 'land_now':
      return idOf(p.site) ? `Land ${who} at ${idOf(p.site)}` : `Land ${who} where it is`
    case 'abort':
      return `Stop ${who}’s order`
    case 'hold':
      return `Hold ${who} where it is`
    case 'confirm_drop_zone':
      return `Is ${(p.drop_zone as string) ?? 'the drop zone'} fit for ${parcel}?`
    default:
      return `${i.kind.replace(/_/g, ' ')} · ${who}`
  }
}

// ---- the AI officer's line ---------------------------------------------------------------------

/** The officer's line: its recommendation's first line (its bottom line), and how it stands. Null
 *  when the run has no officer (or the item came before its watch). */
export function aiLine(t: TriageNote | null | undefined, officer: boolean): CardAi | null {
  if (!t) return officer ? { state: 'notasked', text: '' } : null
  switch (t.stage) {
    case 'escalated': {
      const all = t.recommendation ?? ''
      const first = all.split('\n').map((l) => l.trim()).find(Boolean) ?? t.note ?? ''
      // agents/watch/prompt.md: an order it did not read begins "Not read:" (an older officer said so at the end)
      const unread = /^not read:/i.test(first) || /did not read the detail/i.test(all)
      return { state: unread ? 'unread' : 'rec', text: first.replace(/^not read:\s*/i, '') }
    }
    case 'untriaged':
      return { state: 'late', text: t.why === 'officer_absent' ? 'It went quiet before deciding.' : 'It did not decide before its deadline.' }
    case 'bypassed':
      return { state: 'notasked', text: '' }
    default:
      return null
  }
}

// ---- rows from facts ---------------------------------------------------------------------------

const WHAT: Record<string, string> = {
  gust: 'Gust',
  wind: 'Wind',
  visibility: 'Visibility',
  precipitation: 'Rain',
  current: 'Current',
  depth: 'Water depth',
  clearance: 'Flood margin',
  freeboard: 'Dock deck',
  battery: 'Battery',
  report_age: 'Battery',
  parcel: 'Payload',
  picture_age: 'Traffic picture',
  people: 'People',
  look_age: 'Last look',
  approval: 'Approval',
  confirmed_age: 'Confirmed',
  accuracy: 'Fix accuracy',
  satellites: 'Satellites',
  hdop: 'HDOP',
  jump: 'Position',
  position_age: 'Position',
  range_error: 'Radio range',
  speed: 'Speed',
  link_gap: 'Link',
  failsafe: 'Failsafe',
  trusted_for: 'Fix',
  fix: 'Fix',
  slope: 'Slope',
}

/** A reason code's family, for a row with no fact behind it. */
const FAMILY: [RegExp, string][] = [
  [/^SEP_/, 'Traffic'],
  [/^DZ_/, 'Drop zone'],
  [/^NAV_/, 'Position'],
  [/^LINK_/, 'Link'],
  [/^(WX_|TIDE_)/, 'Weather'],
  [/^ENERGY_/, 'Battery'],
  [/^PAYLOAD_/, 'Payload'],
  [/^GEOFENCE_/, 'Airspace'],
  [/^(ORDER_|HUB_|ABORT_)/, 'Order'],
]

const AGES = new Set(['report_age', 'picture_age', 'look_age', 'position_age', 'confirmed_age'])
const PLACED = new Set(['gust', 'wind', 'visibility', 'precipitation', 'current', 'depth', 'clearance'])

function placeWord(id: string): string {
  return id.startsWith('hub') ? 'hub' : id.startsWith('dz') ? 'zone' : id
}

/** Who a fact is about, as the row's first column. */
function whoOf(f: CheckFact, name: CardWorld['name']): string {
  if (f.about && (f.what === 'approach' || f.what === 'ahead' || f.what === 'report_age')) return f.label ?? name(f.about) ?? f.about
  const what = WHAT[f.what] ?? f.what.replace(/_/g, ' ')
  if (f.about && PLACED.has(f.what)) return `${what} at ${placeWord(f.about)}`
  return what.charAt(0).toUpperCase() + what.slice(1)
}

function unitOf(v: number, unit: string | undefined): string {
  const u = unit ?? ''
  if (u === 'kg') return `${v.toFixed(2)} kg`
  if (u === '%') return `${Math.round(v)}%`
  if (u === 's') return span(v)
  if (u === 'deg') return `${num(v)}°`
  if (u === 'count' || u === '') return num(v)
  if (u === 'm') return v >= 20 ? `${Math.round(v)} m` : `${num(v, 2)} m`
  return `${num(v)} ${u}`
}

function limitsText(f: CheckFact): string {
  const u = (v: number) => unitOf(v, f.unit)
  const softWord = f.code === 'DZ_GUST_AT_ZONE' ? 'descent' : 'soft'
  if (f.floor) {
    if (f.hard != null) return `min ${u(f.hard)}`
    if (f.soft != null) return `min ${u(f.soft)}`
    return ''
  }
  if (f.soft != null && f.hard != null) return `${softWord} ${num(f.soft)} · hard ${num(f.hard)}`
  if (f.hard != null) return `max ${u(f.hard)}`
  if (f.soft != null) return `max ${u(f.soft)}`
  return ''
}

/** One fact as a row. */
export function factRow(f: CheckFact, outcome: string, name: CardWorld['name']): CardRow {
  const v = f.value
  const r: CardRow = {
    who: whoOf(f, name),
    val: '',
    against: '',
    tone: outcome === 'fail' ? 'over' : AGES.has(f.what) ? 'stale' : 'near',
    bar: null,
    map: false,
    code: f.code,
    more: reasonOf(f.code).plain,
    words: false,
  }
  switch (f.what) {
    case 'parcel':
      r.val = v != null && f.hard != null ? `${v.toFixed(2)} of ${f.hard.toFixed(2)} kg` : v != null ? unitOf(v, 'kg') : ''
      break
    case 'battery':
      r.val = v != null ? `${Math.round(v)}%` : (f.state ?? '')
      r.against = f.hard != null ? `needs ${Math.round(f.hard)}%` : ''
      break
    case 'approach':
      if (f.code === 'SEP_HUB_ZONE') {
        r.val = f.in_s ? `at the hub in ${span(f.in_s)}` : 'at the hub too'
        r.tone = 'info'
        r.words = true
      } else {
        r.val = v != null ? `${Math.round(v)} m${f.in_s != null ? ` in ${span(f.in_s)}` : ''}` : ''
        r.against = f.hard != null ? `min ${Math.round(f.hard)} m` : ''
      }
      r.map = true
      break
    case 'ahead':
      r.val = f.in_s != null ? `crosses ahead in ${span(f.in_s)}` : 'crosses ahead'
      r.map = true
      r.words = true
      break
    case 'report_age':
      r.val = v != null ? `heard ${span(v)} ago` : 'not heard'
      r.map = f.about != null
      break
    case 'picture_age':
    case 'position_age':
      r.val = v != null ? `${span(v)} old` : ''
      r.against = f.hard != null ? `max ${span(f.hard)}` : ''
      break
    case 'look_age':
      r.val = v != null ? `${span(v)} ago` : (f.state ?? 'none')
      r.against = f.hard != null ? `max ${span(f.hard)}` : ''
      r.words = v == null
      break
    case 'confirmed_age':
      r.val = v != null ? `${span(v)} ago` : (f.state ?? 'never')
      r.against = f.hard != null ? `within ${span(f.hard)}` : ''
      break
    case 'people':
      r.val = v != null ? `${num(v)} seen` : ''
      r.against = f.age_s != null ? `look ${span(f.age_s)} ago` : ''
      break
    case 'jump':
      r.val = v != null ? `jumped ${Math.round(v)} m` : 'jumped'
      r.words = true
      break
    case 'link_gap':
      r.val = v != null ? `down ${span(v)} on the route` : ''
      r.against = f.soft != null ? `max ${span(f.soft)}` : ''
      r.words = true
      break
    case 'trusted_for':
      r.val = v != null ? `good for ${span(v)}` : ''
      r.against = f.soft != null ? `needs ${span(f.soft)}` : ''
      break
    default:
      if (v != null) {
        r.val = unitOf(v, f.unit)
        r.against = limitsText(f)
      } else {
        r.val = f.state ?? ''
        r.words = true
      }
  }
  if (f.state != null && v == null) r.words = true
  // a band, where a figure sits under a ceiling with a soft limit below it
  if (!f.floor && v != null && f.hard != null && f.hard > 0 && f.soft != null && f.unit !== 's' && f.unit !== 'count') {
    r.bar = { pos: Math.min(1, Math.max(0, v / f.hard)), soft: Math.min(1, Math.max(0, f.soft / f.hard)) }
    // the payload row says its limit in the value; the others carry theirs on the right
    if (f.what === 'parcel') r.against = ''
  }
  return r
}

/** A code with no fact behind it (an older log, or a reason with no figure): its family and its
 *  title. */
function codeRow(code: string, outcome: string): CardRow {
  const family = FAMILY.find(([re]) => re.test(code))?.[1] ?? 'Check'
  const r = reasonOf(code)
  return { who: family, val: r.title, against: '', tone: outcome === 'fail' ? 'over' : 'near', bar: null, map: false, code, more: r.plain, words: true }
}

/** The policy's route, when it is the reason a person is asked: a few words for the tier. */
const TIER_WORDS: Record<string, string> = {
  'land-elsewhere': 'away from a hub',
  'abort-otherwise': 'over people, late, or to land away',
  'confirm-is-human': 'a new delivery point',
  'outside-approved-area': 'leaves the approved area',
  'endurance-unknown': 'endurance unknown',
  'everything-else': 'no rule sends it alone',
}

/** The rows: the facts behind each reason code (holds first), then, where no check holds it, why
 *  the policy asks a person. */
export function cardRows(i: Pick<Intent, 'kind' | 'checks' | 'policy' | 'params' | 'rationale' | 'uids'>, world: CardWorld): { rows: CardRow[]; extra: number } {
  const rows: CardRow[] = []
  const seen = new Set<string>()
  const push = (r: CardRow) => {
    const k = `${r.who}|${r.val}`
    if (seen.has(k)) return
    seen.add(k)
    rows.push(r)
  }
  for (const c of heldChecks(i.checks as Check[])) {
    const facts = (i.checks as Check[]).find((k) => k.rule === c.rule && k.uid === c.uid && k.outcome === c.outcome)?.facts ?? []
    for (const code of c.codes) {
      const mine = facts.filter((f) => f.code === code)
      if (mine.length) mine.forEach((f) => push(factRow(f, c.outcome, world.name)))
      else push(codeRow(code, c.outcome))
    }
    if (!c.codes.length) push({ ...codeRow('', c.outcome), who: c.rule.replace(/_/g, ' '), val: c.outcome.replace(/_/g, ' '), more: c.detail })
  }
  // a tier of its own (land-elsewhere), not the policy's mark for a check's hold (`(hold)`)
  const policyAsks = i.policy?.tier === 'human' && !i.policy.rule.startsWith('(') && i.policy.rule !== 'everything-else'
  if (policyAsks || !rows.length) {
    const rule = i.policy?.rule ?? ''
    const words = TIER_WORDS[rule] ?? (i.policy?.reason ? i.policy.reason.split(/[:;(]/)[0] : 'the policy asks a person')
    rows.unshift({ who: 'Why you', val: words, against: '', tone: 'policy', bar: null, map: false, code: rule ? `policy: ${rule}` : null, more: i.policy?.reason ? `The policy: ${i.policy.reason}.` : '', words: true })
  }
  // a safety order: the vehicle's navigation now, and what is below it (not known to the order)
  if (i.kind === 'land_now' || i.kind === 'abort') {
    for (const u of i.uids.slice(0, 1)) {
      const nav = world.nav?.(u)
      if (nav && nav !== 'trusted') rows.push({ who: 'Navigation', val: `${nav} now`, against: '', tone: nav === 'untrusted' ? 'over' : 'near', bar: null, map: false, code: null, more: 'The vehicle’s navigation trust as the bridge reads it now, not from the order.', words: true })
    }
    if (i.kind === 'land_now') rows.push({ who: 'Below it', val: 'not known', against: '', tone: 'info', bar: null, map: true, code: null, more: 'What is under the vehicle (people, a road, water) is not in the order or the policy’s facts.', words: true })
  }
  // a confirm order: the look it rests on
  if (i.kind === 'confirm_drop_zone') {
    const zone = String((i.params as P).drop_zone ?? '')
    const said = lookInRationale(i.rationale)
    const now = world.look?.(zone) ?? null
    const ev = evidenceOf((i.params as P).evidence as string[] | undefined)
    if (now) rows.push({ who: 'Last look', val: now.state === 'occupied' ? `${now.count} seen` : now.state, against: `${span(now.ageS)} ago`, tone: now.state === 'clear' ? 'ok' : now.state === 'occupied' ? 'near' : 'stale', bar: null, map: false, code: null, more: 'The zone’s latest look now, from the bridge.', words: true })
    else if (said) rows.push({ who: 'Last look', val: said.state, against: said.at.slice(11, 16) + 'Z', tone: said.state === 'clear' ? 'ok' : 'near', bar: null, map: false, code: null, more: 'The look the dispatcher named in its reasons.', words: true })
    else if (!ev.length) rows.push({ who: 'Last look', val: 'none attached', against: '', tone: 'stale', bar: null, map: false, code: null, more: 'No look at the zone came with the order.', words: true })
  }
  const extra = Math.max(0, rows.length - MAX_ROWS)
  return { rows: rows.slice(0, MAX_ROWS), extra }
}

// ---- options -----------------------------------------------------------------------------------

/** The two options, named by their outcomes, with a risk on the side that carries it and a lasting
 *  effect on the button that makes it. */
export function cardOptions(i: Pick<Intent, 'kind' | 'checks' | 'params' | 'rationale' | 'uids'>, name: (uid: string) => string): [CardOption, CardOption] {
  const who = i.uids.length ? i.uids.map(name).join(', ') : 'the vehicle'
  const codes = new Set((i.checks as Check[]).flatMap((c) => c.codes ?? []))
  const zone = String((i.params as P).drop_zone ?? 'the zone')
  switch (i.kind) {
    case 'land_now':
      return [
        { act: 'reject', label: 'Don’t land', sub: 'it keeps flying', tone: 'risk' },
        { act: 'approve', label: 'Land now' },
      ]
    case 'abort':
      return [
        { act: 'reject', label: 'Let it carry on', sub: 'its order goes on', tone: 'risk' },
        { act: 'approve', label: 'Stop it' },
      ]
    case 'return_to_hub':
      return [
        { act: 'reject', label: 'Don’t send', sub: `${who} stays out`, tone: 'risk' },
        { act: 'approve', label: 'Send home' },
      ]
    case 'hold':
      return [
        { act: 'reject', label: 'Don’t hold', sub: `${who} carries on`, tone: 'risk' },
        { act: 'approve', label: 'Hold' },
      ]
    case 'confirm_drop_zone':
      return [
        { act: 'reject', label: 'Not fit' },
        /new delivery point/.test(i.rationale ?? '')
          ? { act: 'approve', label: 'Fit', sub: 'from now on, deliveries there go unasked', tone: 'lasting' }
          : { act: 'approve', label: 'Fit', sub: 'deliveries there go for an hour', tone: 'lasting' },
      ]
    default:
      return [
        { act: 'reject', label: 'Don’t send' },
        codes.has('DZ_NOT_APPROVED')
          ? { act: 'approve', label: 'Send', sub: `${zone} becomes an approved delivery point`, tone: 'lasting' }
          : { act: 'approve', label: 'Send' },
      ]
  }
}

// ---- the card ----------------------------------------------------------------------------------

const SAFETY = new Set(['return_to_hub', 'land_now', 'abort', 'hold'])

/** What a held order's waiting did before it reached the person (delivery_rt.rs `WAIT_OUT`). */
export const AUTOMATION_DID = 'Automation waited out what it could before asking; nothing has been sent, and the vehicle stays as it is until you decide or the clock runs out.'

/** The whole card. */
export function cardModel(i: Intent, world: CardWorld): CardModel {
  const name = (u: string) => world.name(u) ?? `vehicle ${u}`
  const safety = SAFETY.has(i.kind)
  const { rows, extra } = cardRows(i, world)
  const checks = i.checks as Check[]
  const passing = checks.filter((c) => c.outcome === 'pass')
  const held = heldChecks(checks)
  const options = cardOptions(i, name)
  const reject = options[0]
  const more = [passing.length ? `${passing.length} check${passing.length === 1 ? '' : 's'} pass` : '', extra ? `${extra} more reason${extra === 1 ? '' : 's'} in the details` : ''].filter(Boolean).join(' · ')
  const details: string[] = []
  if (world.doing) for (const u of i.uids.slice(0, 3)) details.push(`Now: ${name(u)} is ${world.doing(u)}.`)
  for (const c of held) details.push(`${c.codes.length ? c.codes.map((k) => reasonOf(k).title).join(', ') : c.rule.replace(/_/g, ' ')}${c.uid != null ? ` (${name(c.uid)})` : ''}, the engine’s words: ${c.detail}.`)
  if (passing.length) details.push(`Passing: ${passing.map((c) => c.rule.replace(/_/g, ' ')).filter((r, k, a) => a.indexOf(r) === k).join(', ')}.`)
  if (i.rationale) details.push(`${proposerWords(i.source)}, word for word: “${i.rationale}”`)
  if (i.triage?.stage === 'escalated' && i.triage.recommendation) details.push(`The AI officer, word for word: “${i.triage.recommendation.replace(/\n+/g, ' ')}”${i.triage.note ? ` Its note: ${i.triage.note}` : ''}`)
  if (i.policy?.reason) details.push(`Why a person: ${i.policy.reason}.`)
  if (held.some((c) => c.outcome === 'hold')) details.push(AUTOMATION_DID)
  details.push(`At zero: ${safety ? `${reject.label.toLowerCase()}${reject.sub ? `, ${reject.sub}` : ''}` : 'not sent'}.`)
  return {
    tag: i.kind === 'confirm_drop_zone' ? 'DROP ZONE' : safety ? 'SAFETY ORDER' : 'HELD ORDER',
    tagTone: safety ? 'warn' : 'plain',
    who: `${proposerWords(i.source)} · i${i.id}`,
    ask: askLine(i, name),
    clockSub: safety ? `then: ${reject.label}` : null,
    clockRisk: safety,
    ai: aiLine(i.triage, world.officer === true),
    stake: i.stake?.line ?? null,
    rows,
    more,
    details,
    options,
  }
}

/** A withdrawn or expired card, kept in place where the person had it open: what happened, in a
 *  line (the list does not move under the pointer). Null while it still waits. */
export function tombLine(i: Pick<Intent, 'state' | 'history' | 'source'>, nowMs: number): string | null {
  if (i.state === 'pending_approval') return null
  const last = i.history[i.history.length - 1]
  const ago = last ? span((nowMs - last.t) / 1000) : ''
  const sent = i.state === 'approved' || i.state === 'dispatched' || i.state === 'done' || i.state === 'queued'
  const what =
    i.state === 'expired'
      ? 'Ran out of time'
      : i.state === 'voided'
        ? `Withdrawn${i.source.kind === 'agent' ? ` by the ${proposerWords(i.source).replace(/^AI /, '')}` : ''}`
        : i.state === 'rejected'
          ? 'Not sent'
          : sent
            ? 'Sent'
            : `Now ${String(i.state).replace(/_/g, ' ')}`
  const why = last?.reason ? `: ${last.reason.replace(/\.$/, '')}` : ''
  return `${what} ${ago ? `${ago} ago` : 'just now'}${why}. ${sent ? 'Someone decided it.' : 'Nothing was sent.'}`
}
