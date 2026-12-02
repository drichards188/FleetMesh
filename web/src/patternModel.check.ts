// Checks for patternModel.ts: node web/src/patternModel.check.ts (prints "patternModel: ok").
// The claims, from the decision-card design (bd fleetmesh-n15): a pattern reads as one ask with the
// officer's play in a line above the facts; its rows are the hub's wind against its limits, each
// reason's worst figure among its orders (from their rules 10 facts), how many are held and of what
// kind, and how many drones are out; what is not part of it is said in a line, never folded in.
import assert from 'node:assert/strict'
import type { Check, Intent } from './decisions.ts'
import { kindsLine, patternModel, recLine } from './patternModel.ts'

const held = (id: number, kind: string, checks: Check[]): Intent =>
  ({ id, kind, checks, uids: ['1'], params: {}, source: { kind: 'agent', id: 'dispatcher' }, state: 'pending_approval', history: [] }) as unknown as Intent
const zoneGust = (zone: string, v: number): Check => ({
  rule: 'dropzone',
  uid: '1',
  outcome: 'hold',
  detail: 'x',
  codes: ['DZ_GUST_AT_ZONE'],
  facts: [{ code: 'DZ_GUST_AT_ZONE', what: 'gust', about: zone, value: v, unit: 'm/s', soft: 8, hard: 10 }],
})
const hubGust: Check = { rule: 'weather', uid: '1', outcome: 'hold', detail: 'x', codes: ['WX_GUST_LIMIT_MARGINAL'], facts: [{ code: 'WX_GUST_LIMIT_MARGINAL', what: 'gust', about: 'hub-crissy', value: 12.2, unit: 'm/s', soft: 11, hard: 14 }] }

const members = [
  ...Array.from({ length: 7 }, (_, k) => held(10 + k, 'pickup', [hubGust])),
  held(20, 'deliver', [hubGust, zoneGust('dz-wind-11', 9.1)]),
  held(21, 'deliver', [hubGust, zoneGust('dz-wind-19', 9.7)]),
]
const m = patternModel({
  incident: { id: 'weather@hub-crissy', family: 'weather', hub: 'hub-crissy', items: [], held: 9, alerts: 0, mine: 9, with_officer: 0, settled: 0, codes: ['WX_GUST_LIMIT_MARGINAL', 'DZ_GUST_AT_ZONE'], others: [] },
  hubName: 'Crissy Field hub',
  weather: { gust_mps: 12.2, wind_mps: 4.1, platform: 'delivery_drone', gust_soft_mps: 11, gust_hard_mps: 14, wind_soft_mps: 8, wind_hard_mps: 12 },
  rec: { incident: 'weather@hub-crissy', hub: 'hub-crissy', kind: 'ground_stop', why: 'Ground stop: gusts are already over the 8 m/s descent limit and still rising. Gust at the hub is 8.9 m/s.\n- all 7 held', by: 'agent-watch', t: 0 },
  out: 4,
  members,
  others: ['DRONE 32’s delivery'],
  officer: true,
})
assert.equal(m.tag, 'PATTERN · ONE DECISION FOR 9 ORDERS')
assert.deepEqual(m.scope, { orders: 9, kinds: '7 pickups · 2 deliveries', out: 4 }, 'what the answer reaches')
assert.equal(m.who, 'Engine · Crissy Field hub')
assert.equal(m.ask, 'Gusts at Crissy Field hub: keep flying, or stop?')
assert.deepEqual(m.ai, { state: 'rec', text: 'Ground stop: gusts are already over the 8 m/s descent limit and still rising. Gust at the hub is 8.9 m/s.' })
assert.deepEqual(
  m.rows.map((r) => [r.who, r.val, r.against, r.tone]),
  [
    ['Gust at hub', '12.2 m/s', 'soft 11 · hard 14', 'near'],
    ['Gust at zones', '9.7 m/s', 'descent 8 · hard 10', 'near'],
  ],
  'the hub’s wind and the worst zone gust of two (the counts are its scope)',
)
assert.ok(m.rows[0].bar && Math.abs(m.rows[0].bar.soft - 11 / 14) < 1e-9)
assert.equal(m.more, 'DRONE 32’s delivery is separate')
assert.ok(m.details[0].startsWith('The AI officer, word for word: “Ground stop: gusts'))

// the officer's line is never cut: its whole first line
assert.equal(
  recLine({ incident: '', hub: '', kind: 'limits', why: 'Limits: short trips are fine and the gust is easing at the hub over the last twenty minutes (2 to 3 m/s).\n- more', by: '', t: 0 }),
  'Fly within limits: short trips are fine and the gust is easing at the hub over the last twenty minutes (2 to 3 m/s).',
)
assert.equal(kindsLine([{ kind: 'deliver' }]), '1 delivery')

console.log('patternModel: ok')
