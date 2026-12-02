// Checks for cardModel.ts: node web/src/cardModel.check.ts (prints "cardModel: ok").
// The claims, from the decision-card design (bd fleetmesh-n15): a held order reads as its ask, the AI
// officer's bottom line above its facts, a row per fact (who, value, limit) and two options named by
// their outcomes; every card says why it is there, a policy-only hold included; a risk sits on the
// option that carries it and a lasting effect on the one that makes it; the AI line is never silently
// absent while an officer is on the run; a withdrawn card says what happened and that nothing was sent.
import assert from 'node:assert/strict'
import type { Check, Intent } from './decisions.ts'
import { aiLine, askLine, cardModel, cardRows, clockText, factRow, span, tombLine } from './cardModel.ts'

const NAMES: Record<string, string> = { '37': 'DRONE 37', '36': 'DRONE 36', '25': 'DRONE 25', '35': 'DRONE 35' }
const world = { name: (u: string) => NAMES[u] ?? null, officer: true }

function intent(over: Partial<Intent>): Intent {
  return {
    id: 47,
    created_t: 0,
    source: { kind: 'agent', id: 'dispatcher' },
    kind: 'deliver',
    params: { parcel: 'p-0016', drop_zone: 'dz-wind-19' } as Intent['params'],
    uids: ['37'],
    constraints: {},
    rationale: 'p-0016 is aboard 37: take it to dz-wind-19',
    state: 'pending_approval',
    checks: [],
    policy: { tier: 'human', rule: 'everything-else', reason: 'default: a person approves', facts: { kind: 'deliver', source: 'agent', leaves_approved_area: false, area_detail: '', unverified: [] } },
    approval: null,
    expires_t: null,
    history: [],
    ...over,
  }
}

const pass = (rule: string): Check => ({ rule, uid: '37', outcome: 'pass', detail: 'ok' })

// ---- i47, as the design has it: payload near its limit, a thin margin to DRONE 36, DRONE 25 stale, DRONE 35 at the hub
const i47 = intent({
  checks: [
    pass('capability'),
    pass('energy'),
    { rule: 'payload', uid: '37', outcome: 'hold', detail: 'parcel 2.20 kg, platform maximum 2.50 kg, effective maximum 2.44 kg', codes: ['PAYLOAD_NEAR_MAX'], facts: [{ code: 'PAYLOAD_NEAR_MAX', what: 'parcel', value: 2.2, unit: 'kg', soft: 2.2, hard: 2.44 }] },
    {
      rule: 'separation',
      uid: '37',
      outcome: 'hold',
      detail: '36: closest approach 1.06 of the 50 m minimum at +30 s; ...',
      codes: ['SEP_MARGINAL', 'SEP_TRAFFIC_UNKNOWN', 'SEP_HUB_ZONE'],
      facts: [
        { code: 'SEP_MARGINAL', what: 'approach', about: '36', value: 53.2, unit: 'm', soft: 75, hard: 50, floor: true, in_s: 30 },
        { code: 'SEP_TRAFFIC_UNKNOWN', what: 'report_age', about: '25', value: 14, unit: 's', hard: 10 },
        { code: 'SEP_HUB_ZONE', what: 'approach', about: '35', value: 12, unit: 'm', hard: 50, floor: true, in_s: 0 },
      ],
    },
  ],
  triage: { stage: 'escalated', recommendation: "Don't send: thin margin to DRONE 36, stale traffic picture.\n- payload 2.20 of 2.44 kg\n- DRONE 25 heard 14 s ago" },
})
const m = cardModel(i47, world)
assert.equal(m.tag, 'HELD ORDER')
assert.equal(m.who, 'AI dispatcher · i47')
assert.equal(m.ask, 'Deliver p-0016 · DRONE 37 → dz-wind-19')
assert.deepEqual(m.ai, { state: 'rec', text: "Don't send: thin margin to DRONE 36, stale traffic picture." }, 'the officer’s bottom line, its bullets left for the details')
assert.equal(m.clockSub, null, 'at zero a held delivery is not sent, as Don’t send: nothing to say')
assert.deepEqual(
  m.rows.map((r) => [r.who, r.val, r.against, r.tone]),
  [
    ['Payload', '2.20 of 2.44 kg', '', 'near'],
    ['DRONE 36', '53 m in 30 s', 'min 50 m', 'near'],
    ['DRONE 25', 'heard 14 s ago', '', 'stale'],
    ['DRONE 35', 'at the hub too', '', 'info'],
  ],
)
assert.deepEqual(m.rows[0].bar, { pos: 2.2 / 2.44, soft: 2.2 / 2.44 }, 'the payload sits in its band')
assert.ok(m.rows[1].map && m.rows[2].map && !m.rows[0].map, 'the other vehicles are on the map')
assert.equal(m.more, '2 checks pass')
assert.deepEqual(m.options.map((o) => o.label), ['Don’t send', 'Send'])
assert.ok(m.options.every((o) => !o.sub), 'no risk or lasting effect on a plain delivery')
assert.ok(m.details.some((d) => d.startsWith('AI dispatcher, word for word: “p-0016 is aboard 37')), 'the proposer’s words in the details')
assert.ok(m.details.some((d) => d.includes('payload 2.20 of 2.44 kg')), 'and the officer’s, whole')

// a hold is the policy's `(hold)` mark: the rows already say why, no "Why you"
const heldPickup = cardRows(
  intent({
    kind: 'pickup',
    checks: [{ rule: 'weather', uid: '37', outcome: 'hold', detail: 'gust 12.2 m/s is above the soft limit 11.0', codes: ['WX_GUST_LIMIT_MARGINAL'], facts: [{ code: 'WX_GUST_LIMIT_MARGINAL', what: 'gust', about: 'hub-crissy', value: 12.22, unit: 'm/s', soft: 11, hard: 14 }] }],
    policy: { tier: 'human', rule: '(hold)', reason: 'tier routine-delivery is auto, but a check found something marginal; a person must judge it', facts: { kind: 'pickup', source: 'agent', leaves_approved_area: false, area_detail: '', unverified: [] } },
  }),
  world,
)
assert.deepEqual(heldPickup.rows.map((r) => [r.who, r.val, r.against]), [['Gust at hub', '12.2 m/s', 'soft 11 · hard 14']])

// ---- a gust at the zone: a band with its descent limit
const gust = factRow({ code: 'DZ_GUST_AT_ZONE', what: 'gust', about: 'dz-wind-11', value: 9.7, unit: 'm/s', soft: 8, hard: 10 }, 'hold', world.name)
assert.deepEqual([gust.who, gust.val, gust.against], ['Gust at zone', '9.7 m/s', 'descent 8 · hard 10'])
assert.ok(gust.bar && Math.abs(gust.bar.pos - 0.97) < 1e-9 && gust.bar.soft === 0.8)
const hubGust = factRow({ code: 'WX_GUST_LIMIT_MARGINAL', what: 'gust', about: 'hub-crissy', value: 13.6, unit: 'm/s', soft: 11, hard: 14 }, 'hold', world.name)
assert.deepEqual([hubGust.who, hubGust.against], ['Gust at hub', 'soft 11 · hard 14'])
// a refusal is over; ages are stale; a floor reads as a minimum
assert.equal(factRow({ code: 'ENERGY_INSUFFICIENT', what: 'battery', value: 31, unit: '%', hard: 36, floor: true }, 'fail', world.name).tone, 'over')
assert.deepEqual(
  (({ val, against }) => [val, against])(factRow({ code: 'ENERGY_MARGIN_THIN', what: 'battery', value: 41, unit: '%', soft: 46, hard: 36, floor: true }, 'hold', world.name)),
  ['41%', 'needs 36%'],
)
const look = factRow({ code: 'DZ_OBSERVATION_STALE', what: 'look_age', about: 'dz-city-02', value: 1200, unit: 's', hard: 300 }, 'hold', world.name)
assert.deepEqual([look.who, look.val, look.against, look.tone], ['Last look', '20 min ago', 'max 5 min', 'stale'])
const ship = factRow({ code: 'SEP_SHIP_CPA', what: 'approach', about: 'trk-000123', label: 'ROCK RUNNER', value: 310, unit: 'm', hard: 463, floor: true, in_s: 240 }, 'hold', world.name)
assert.deepEqual([ship.who, ship.val, ship.against], ['ROCK RUNNER', '310 m in 4 min', 'min 463 m'], 'a track by its own name')

// ---- an older log: codes with no facts still give a row each
const old = cardRows(intent({ checks: [{ rule: 'separation', uid: '37', outcome: 'hold', detail: 'x', codes: ['SEP_PICTURE_DEGRADED'] }] }), world)
assert.deepEqual(old.rows.map((r) => [r.who, r.val]), [['Traffic', 'Traffic picture degraded here']])

// ---- every card says why it is there: a landing held only by policy
const land = cardModel(
  intent({
    id: 145,
    kind: 'land_now',
    source: { kind: 'agent', id: 'nav-monitor' },
    params: {} as Intent['params'],
    checks: [pass('readiness'), pass('geofence')],
    policy: { tier: 'human', rule: 'land-elsewhere', reason: 'landing outside a hub is an unplanned place', facts: { kind: 'land_now', source: 'agent', leaves_approved_area: false, area_detail: '', unverified: [] } },
    triage: { stage: 'bypassed', why: 'expires in 30 s' },
  }),
  { ...world, nav: () => 'untrusted' },
)
assert.equal(land.tag, 'SAFETY ORDER')
assert.equal(land.ask, 'Land DRONE 37 where it is')
assert.deepEqual(land.ai, { state: 'notasked', text: '' }, 'not asked, said')
assert.deepEqual(land.rows.map((r) => [r.who, r.val]), [['Why you', 'away from a hub'], ['Navigation', 'untrusted now'], ['Below it', 'not known']])
assert.equal(land.clockSub, 'then: Don’t land', 'zero is a landing not made')
assert.deepEqual(land.options[0], { act: 'reject', label: 'Don’t land', sub: 'it keeps flying', tone: 'risk' }, 'the risk on the side that carries it')

// ---- a drop zone: Fit is lasting, and a missing look is said
const confirm = cardModel(
  intent({ id: 20, kind: 'confirm_drop_zone', params: { drop_zone: 'dz-city-02', parcel: 'p-0001' } as Intent['params'], rationale: 'a new delivery point for p-0001', policy: { tier: 'human', rule: 'confirm-is-human', reason: 'a person approves a new delivery point', facts: { kind: 'confirm_drop_zone', source: 'agent', leaves_approved_area: false, area_detail: '', unverified: [] } } }),
  world,
)
assert.equal(confirm.ask, 'Is dz-city-02 fit for p-0001?')
assert.deepEqual(confirm.rows.map((r) => [r.who, r.val]), [['Why you', 'a new delivery point'], ['Last look', 'none attached']])
assert.deepEqual(confirm.options[1], { act: 'approve', label: 'Fit', sub: 'from now on, deliveries there go unasked', tone: 'lasting' })
// a delivery to an unapproved point makes it approved: lasting, on Send
const unapproved = cardModel(intent({ checks: [{ rule: 'dropzone', uid: '37', outcome: 'hold', detail: 'x', codes: ['DZ_NOT_APPROVED'], facts: [{ code: 'DZ_NOT_APPROVED', what: 'approval', about: 'dz-wind-19', state: 'not listed' }] }] }), world)
assert.equal(unapproved.options[1].tone, 'lasting')
assert.deepEqual(unapproved.rows.map((r) => [r.who, r.val]), [['Approval', 'not listed']])

// ---- the AI line is never silently absent while an officer is on the run
assert.equal(aiLine(undefined, false), null, 'no officer on the run: no line')
assert.deepEqual(aiLine(undefined, true), { state: 'notasked', text: '' })
assert.equal(aiLine({ stage: 'escalated', recommendation: 'Reject: gust over the limit. I did not read the detail of this order.' }, true)?.state, 'unread')
assert.equal(aiLine({ stage: 'untriaged', why: 'deadline' }, true)?.state, 'late')
assert.deepEqual(aiLine({ stage: 'escalated', recommendation: 'Not read: Don’t send, gust over the descent limit.\n- gust easing' }, true), { state: 'unread', text: 'Don’t send, gust over the descent limit.' })

// ---- at most five rows, the rest counted
const many = cardRows(
  intent({ checks: [{ rule: 'separation', uid: '37', outcome: 'hold', detail: 'x', codes: ['A_1', 'A_2', 'A_3', 'A_4', 'A_5', 'A_6', 'A_7'] }] }),
  world,
)
assert.equal(many.rows.length, 5)
assert.equal(many.extra, 2)

// ---- a card withdrawn while open says so
assert.equal(tombLine(intent({}), 0), null)
assert.equal(
  tombLine(intent({ state: 'voided', history: [{ state: 'voided', t: 8_000, reason: 'held in the Inbox too long; the parcel goes to another vehicle' }] }), 10_000),
  'Withdrawn by the dispatcher 2 s ago: held in the Inbox too long; the parcel goes to another vehicle. Nothing was sent.',
)

// ---- words
assert.equal(span(14), '14 s')
assert.equal(span(1200), '20 min')
assert.equal(clockText(252), '4:12')
assert.equal(clockText(3.2), '0:04')
assert.equal(askLine({ kind: 'return_to_hub', params: { hub: { id: 'hub-crissy' } } as unknown as Intent['params'], uids: ['37'] }, (u) => NAMES[u]), 'Bring DRONE 37 home to hub-crissy')

console.log('cardModel: ok')
