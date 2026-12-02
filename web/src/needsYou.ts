// What in the Inbox needs the person, counted once (the Inbox button and its Needs you tab show the
// same number, and their titles say what it counts). Display only: nothing here resolves or hides
// anything in the bridge or the engine. Pure: needsYou.check.ts.
import type { Alert } from './decisions'
import { isDecisionAlert, type Weighed } from './inboxOrder.ts'

interface InboxLike {
  pending: readonly unknown[]
  alerts: readonly Alert[]
  review?: {
    node_losses?: readonly { uid?: number | string }[]
  }
  /** rules 8: the incidents, and the plays the watch officer recommends for them */
  incidents?: readonly { id: string; items: readonly string[] }[]
  recommended_plays?: readonly { incident: string }[]
}

export interface NeedsYou {
  /** everything below that needs the person, each item once: what they must decide now */
  total: number
  /** approvals waiting for a signature */
  approvals: number
  /** review items: presumed losses of ours to confirm */
  review: number
  /** alerts that ask for a decision now (inboxOrder.ts `DECISION_ALERTS`) */
  decide: number
  /** plays the watch officer recommends for an incident none of whose items is the person's (with
   *  the person's items the incident counts through them) */
  plays: number
  /** not counted: notices (alerts of what automation is already doing), alerts acknowledged in
   *  this browser */
  notices: number
  muted: number
  /** what the total counts, and what it leaves out, in a sentence for a title */
  says: string
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

/** An alert as inboxOrder.ts weighs it, from the inbox it came in. */
export function weighed(a: Pick<Alert, 'kind' | 'severity' | 'uid'>, inbox: Pick<InboxLike, 'review'> | null | undefined): Weighed {
  const onReview = (inbox?.review?.node_losses ?? []).some((n) => n.uid != null && String(n.uid) === String(a.uid))
  return { kind: a.kind, severity: a.severity, onReview }
}

/** The one count of what needs the person: what they must decide now. `hidden`: alerts
 *  acknowledged here. An alert folded into a swarm's counts once, as the swarm's. */
export function needsYou(inbox: InboxLike | null | undefined, hidden: ReadonlySet<string>): NeedsYou {
  const approvals = inbox?.pending.length ?? 0
  const review = inbox?.review?.node_losses?.length ?? 0
  const all = (inbox?.alerts ?? []).filter((a) => !a.folded_into)
  const live = all.filter((a) => !hidden.has(a.id))
  const decide = live.filter((a) => isDecisionAlert(weighed(a, inbox))).length
  const notices = live.length - decide
  const muted = all.length - live.length
  const plays = (inbox?.incidents ?? []).filter((i) => i.items.length === 0 && (inbox?.recommended_plays ?? []).some((r) => r.incident === i.id)).length
  const total = approvals + review + decide + plays
  const counted = [
    approvals ? plural(approvals, 'approval') : '',
    review ? `${plural(review, 'item')} for review` : '',
    decide ? plural(decide, 'alert') + ' to decide' : '',
    plays ? `${plural(plays, 'play')} the watch officer recommends` : '',
  ].filter(Boolean)
  const left = [notices ? `${plural(notices, 'notice')} for information` : '', muted ? `${plural(muted, 'alert')} acknowledged here` : ''].filter(Boolean)
  const says = `${total ? `${total} need${total === 1 ? 's' : ''} you: ${counted.join(', ')}` : 'Nothing needs you'}${left.length ? `. Not counted: ${left.join(', ')}` : ''}.`
  return { total, approvals, review, decide, plays, notices, muted, says }
}
