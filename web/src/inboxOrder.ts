// The Inbox's two lists, "Needs you" and "For information" (ledger 2 section 2, D3, requirements
// R8 to R10, rule 4: no alarm styling without a response expected). One function says where each
// item goes and in what order, so the drawer's list, its tab and the Inbox button's badge count the
// same things. Display only: nothing here decides, resolves or hides anything in the bridge or the
// engine. Pure: inboxOrder.check.ts.

/** The order of "Needs you", most consequential first; items of one rank go by time left or, with
 *  none, by how long they have waited. */
export const RANK = {
/** one of ours presumed lost (a review item to confirm) */
  ours: 1,
  /** review items: presumed or flagged losses to confirm */
  review: 2,
  /** approvals, soonest expiry first */
  approval: 3,
  /** the alerts that ask for a decision now (`DECISION_ALERTS`) */
  alert: 4,
  /** for information, in this order */
  running: 5,
  note: 6,
  settled: 7,
  acknowledged: 8,
  lost: 9,
} as const

/** Where an item sits: in "Needs you" up to rank 4, in "For information" past it. */
export const NEEDS_UP_TO = RANK.alert

export interface Ranked {
  rank: number
  /** within a rank: smaller first (time left, or minus how long it has waited); none last */
  sort: number | null
}

export function isNeeds(r: Ranked): boolean {
  return r.rank <= NEEDS_UP_TO
}

/** Items in the order the drawer shows them: by rank, then by `sort` (none last), stable. */
export function inboxOrder<T extends Ranked>(items: readonly T[]): { needs: T[]; info: T[] } {
  const key = (x: T) => x.sort ?? Number.POSITIVE_INFINITY
  const sorted = items.map((x, k) => ({ x, k })).sort((a, b) => a.x.rank - b.x.rank || key(a.x) - key(b.x) || a.k - b.k).map((e) => e.x)
  return { needs: sorted.filter(isNeeds), info: sorted.filter((x) => !isNeeds(x)) }
}

/** The alerts that ask the person to decide now (2026-12-02: "Needs you" holds only what the
 *  person must decide then and there): automation has stopped and left a vehicle with nothing safe
 *  going (a return that failed its tries: where it goes is theirs), a vehicle may be flying an
 *  order nothing confirmed (let it run or stop it), or one of ours has been silent five minutes (is
 *  it lost?). Every other alert is a notice of what automation or the vehicle is already doing (a
 *  lost link its failsafe answers, a vehicle not moving, traffic automation keeps clear of): "For
 *  information", and the AI watch officer's to settle while it is on watch. */
export const DECISION_ALERTS: Record<string, 'high' | 'medium'> = {
  return_failed: 'medium',
  may_be_running: 'high',
  silent_long: 'high',
  spoof_suspected: 'high',
  // rules 25 (docs/design/incidents.md section 7): a vehicle down (recovery, a closure round it,
  // a stand-down of what it shares), a hub out of power (where its work goes), an area ahead of a
  // vehicle (round, wait or home), a vehicle on the ground away from a hub, the weather past a
  // hard limit at a hub (bring them home, hand parcels to couriers)
  vehicle_down: 'high',
  hub_outage: 'high',
  restriction_ahead: 'high',
  landed_away: 'high',
  hub_weather: 'high',
  // rules 26: a pack whose voltage disagrees with its gauge (pull its pack batch)
  pack_suspect: 'high',
  // rules 28: an urgent or medical parcel about to be late (raised high only when its lateness
  // is a harm: tell whoever waits, or order it another way), and a protective play that ran out
  // of time with no one lifting it (eval/measure/important.toml version 2)
  parcel_at_risk: 'high',
  play_expired: 'medium',
}

/** An alert as the Inbox weighs it: its kind and severity, and whether its vehicle is on the
 *  Review already. */
export interface Weighed {
  kind: string
  severity: string
  /** its vehicle is on the Review (presumed or flagged): the Review's card asks, not `silent_long` */
  onReview?: boolean
}

/** Whether an alert asks the person to decide now: one of [`DECISION_ALERTS`] at its severity or
 *  above. `silent_long` (the bridge's: one of ours silent five minutes) asks whether the vehicle may
 *  be lost (flag it for the Review, or keep waiting) until something has put it on the Review.
 *  Silence alone never presumes a loss in the engine (rules 30); the person decides whether it
 *  warrants one. */
export function isDecisionAlert(a: Weighed): boolean {
  if (a.kind === 'silent_long' && a.onReview) return false
  const at = DECISION_ALERTS[a.kind]
  return at != null && (a.severity === 'high' || (a.severity === 'medium' && at === 'medium'))
}

/** An alert's place: a decision with the approvals' neighbours, a notice for information. */
export function alertRank(a: Weighed): number {
  return isDecisionAlert(a) ? RANK.alert : RANK.note
}

/** An incident's place (docs/design/incidents.md): as its most pressing item of the person's; with
 *  none of theirs, a play the officer recommends is a decision for them, and otherwise it is a
 *  pattern for information. */
export function incidentRank(memberRanks: readonly number[], recommended: boolean): number {
  if (memberRanks.length) return Math.min(...memberRanks)
  return recommended ? RANK.approval : RANK.note
}

/** Secondary sort for alerts: high before medium, then the oldest first. */
export function alertSort(severity: string, sinceT: number): number {
  return (severity === 'high' ? 0 : severity === 'medium' ? 1 : 2) * 1e12 + sinceT
}
