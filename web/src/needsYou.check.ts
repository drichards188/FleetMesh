// Checks for needsYou.ts (no test runner in web/): node web/src/needsYou.check.ts, as make check
// does. Throws on the first failure, prints "needsYou: ok" otherwise. Not part of the bundle.
import assert from 'node:assert/strict'
import { needsYou } from './needsYou.ts'
import type { Alert } from './decisions'

const alert = (id: string, severity: Alert['severity'], extra: Partial<Alert> = {}) => ({ id, kind: 'lost_link', severity, uid: 1, callsign: 'DRONE 1', detail: '', since_t: 0, ...extra }) as unknown as Alert

// one presumed loss to confirm, a lost link (high: a notice its failsafe answers), one alert for
// information, and a return that failed (automation stopped: a decision)
const inbox = {
  pending: [],
  alerts: [alert('link:1', 'high'), alert('node_lost:2', 'info'), alert('return:3', 'medium', { kind: 'return_failed' })],
  review: { node_losses: [{}] },
}
const n = needsYou(inbox, new Set())
assert.equal(n.total, 2, 'the loss and the failed return; the lost link and the info alert are notices')
assert.deepEqual([n.review, n.decide, n.notices], [1, 1, 2])
assert.equal(n.says, '2 need you: 1 item for review, 1 alert to decide. Not counted: 2 notices for information.')
// an approval waiting
const m = needsYou({ ...inbox, pending: [{}] }, new Set())
assert.deepEqual([m.total, m.approvals], [3, 1])
// acknowledged in this browser: not counted, said (there is no snooze)
const k = needsYou(inbox, new Set(['return:3']))
assert.deepEqual([k.total, k.decide, k.muted], [1, 0, 1])
// a swarm's member alerts count once, as the swarm's
const folded = { pending: [], alerts: [alert('r:1', 'medium', { kind: 'return_failed', folded_into: 'sw:ROUTE' }), alert('r:2', 'medium', { kind: 'return_failed', folded_into: 'sw:ROUTE' }), alert('sw:ROUTE', 'medium', { kind: 'return_failed' })] }
assert.equal(needsYou(folded, new Set()).total, 1)
assert.deepEqual(needsYou(null, new Set()), { total: 0, approvals: 0, review: 0, decide: 0, plays: 0, notices: 0, muted: 0, says: 'Nothing needs you.' })
// an incident all the officer's with a play it recommends: one decision; with the person's items it
// counts through them
const rec = { pending: [], alerts: [], incidents: [{ id: 'weather@hub', items: [] }, { id: 'traffic@hub', items: ['intent:4'] }], recommended_plays: [{ incident: 'weather@hub' }, { incident: 'traffic@hub' }] }
assert.deepEqual([needsYou(rec, new Set()).total, needsYou(rec, new Set()).plays], [1, 1])
assert.equal(needsYou(rec, new Set()).says, '1 needs you: 1 play the watch officer recommends.')

// a long silence asks (counted) beside the lost link (a notice), unless its vehicle is on the Review
const silent = { pending: [], alerts: [alert('link:1', 'high'), alert('silent:1', 'high', { kind: 'silent_long' })], review: { node_losses: [] as { uid: number }[] } }
assert.deepEqual([needsYou(silent, new Set()).decide, needsYou(silent, new Set()).notices], [1, 1])
assert.equal(needsYou({ ...silent, review: { node_losses: [{ uid: 1 }] } }, new Set()).total, 1, 'the Review item once, not its alert too')
console.log('needsYou: ok')
