// Checks for inboxOrder.ts: what goes in "Needs you", what in "For information", and in what order.
import assert from 'node:assert/strict'
import { alertRank, alertSort, incidentRank, inboxOrder, isDecisionAlert, RANK } from './inboxOrder.ts'

// the order of the Needs you list: losses to confirm, approvals by expiry, then the alerts that ask
// for a decision now; a notice (a lost link its failsafe answers, a failed task) is for information
// (2026-12-02: Needs you holds only what the person must decide then and there)
const items = [
  { id: 'notice-med', rank: alertRank('left_task', 'medium'), sort: alertSort('medium', 5) },
  { id: 'approval-late', rank: RANK.approval, sort: 300 },
  { id: 'loss', rank: RANK.review, sort: -20 },
  { id: 'approval-soon', rank: RANK.approval, sort: 40 },
  { id: 'presumed', rank: RANK.ours, sort: null },
  { id: 'lost-link', rank: alertRank('lost_link', 'high'), sort: alertSort('high', 9) },
  { id: 'notice-high', rank: alertRank('task_failed', 'high'), sort: alertSort('high', 8) },
  { id: 'return-failed', rank: alertRank('return_failed', 'medium'), sort: alertSort('medium', 7) },
  { id: 'may-run', rank: alertRank('may_be_running', 'high'), sort: alertSort('high', 6) },
  { id: 'may-run-silent', rank: alertRank('may_be_running', 'medium'), sort: alertSort('medium', 6) },
]
const { needs, info } = inboxOrder(items)
assert.deepEqual(
  needs.map((x) => x.id),
  ['presumed', 'loss', 'approval-soon', 'approval-late', 'may-run', 'return-failed'],
)
assert.deepEqual(info.map((x) => x.id).sort(), ['lost-link', 'may-run-silent', 'notice-high', 'notice-med'])
assert.ok(isDecisionAlert('return_failed', 'high') && !isDecisionAlert('lost_link', 'high') && !isDecisionAlert('return_failed', 'info'))

// an incident: as its most pressing item of the person's; with none, a recommended play asks them
assert.equal(incidentRank([RANK.note, RANK.approval], false), RANK.approval)
assert.equal(incidentRank([alertRank('lost_link', 'high')], false), RANK.note, 'notices only: for information')
assert.equal(incidentRank([], true), RANK.approval, 'the officer recommends a play: the person adopts it or not')
assert.equal(incidentRank([], false), RANK.note, "all the officer's, nothing recommended")

// for information, in its own order: running, info alerts, settled, acknowledged, confirmed losses
const quiet = inboxOrder([
  { id: 'lost', rank: RANK.lost, sort: null },
  { id: 'ack', rank: RANK.acknowledged, sort: null },
  { id: 'info-alert', rank: alertRank('node_lost', 'info'), sort: alertSort('info', 3) },
  { id: 'settled', rank: RANK.settled, sort: null },
  { id: 'running', rank: RANK.running, sort: null },
])
assert.deepEqual(quiet.needs, [])
assert.deepEqual(
  quiet.info.map((x) => x.id),
  ['running', 'info-alert', 'settled', 'ack', 'lost'],
)

// same rank and no time: the order they came in
assert.deepEqual(
  inboxOrder([
    { id: 'a', rank: RANK.review, sort: null },
    { id: 'b', rank: RANK.review, sort: null },
  ]).needs.map((x) => x.id),
  ['a', 'b'],
)

console.log('inboxOrder: ok')
