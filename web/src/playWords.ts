// Incidents and plays at the console (docs/design/incidents.md): the Inbox's items of one cause at
// one hub (an incident, the bridge's view), the plays a person adopted (rules 8) and the watch
// officer's recommendation for an incident, in words. Pure (no browser): plays.check.ts. Adopting
// and lifting a play are the person's acts (plays.ts).
import type { AlertControl } from './decisions'

export interface Incident {
  /** `<family>@<hub>` */
  id: string
  /** one family, or the whole set of an item whose codes span several ("traffic and weather") */
  family: string
  hub: string
  /** its items in the person's Inbox now (`intent:<id>`, `alert:<id>`): their cards fold into its card */
  items: string[]
  /** over the last ten minutes: its held orders and alerts */
  held: number
  alerts: number
  /** of them: in the person's Inbox now, with the watch officer now, settled since */
  mine: number
  with_officer: number
  settled: number
  codes: string[]
  /** the other items at its hub, of another cause: never folded in */
  others: string[]
  /** rules 25: what its latest alert offers (a pattern of vehicles down: a closure, a stand-down) */
  controls?: AlertControl[]
}

export interface PlayLimits {
  max_trip_m?: number
  max_mass_kg?: number
  min_battery_pct?: number
  /** rules 38: the most gust near the ground at the order's drop zone */
  max_zone_gust_mps?: number
}

export interface Play {
  id: number
  /** rules 25: a closure (a keep-out round a place), a stand-down (vehicles of one release or
   *  batch take no trips until inspected), a divert (a hub's work to another hub or couriers) */
  kind: 'ground_stop' | 'limits' | 'closure' | 'stand_down' | 'divert'
  hub: string
  codes?: string[]
  limits?: PlayLimits
  except_priority?: number | null
  /** ms, the bridge's clock */
  until_t: number
  lifts?: string | null
  /** rules 9: a ground stop that brings the hub's drones in the air home as well */
  recall?: boolean
  /** rules 9: what its recall has done (the bridge's book): brought home, still on the way */
  recalled?: { total: number; under_way: number }
  by: string
  /** how its end condition stands (the bridge watches it): the gust, or (rules 25) the weather
   *  back within the hub's limits */
  lift?: { below_mps?: number; conditions?: boolean; clear_s: number; needs_s: number }
  /** rules 25: a closure's circle, a stand-down's scope in words and its vehicles, a divert's
   *  destination */
  area?: { lat: number; lon: number; radius_m: number; name?: string | null } | null
  scope?: string | null
  uids?: string[]
  to?: string | null
  left_s?: number
}

/** The watch officer's recommendation for an incident (the person adopts a play or not). */
export interface PlayRec {
  incident: string
  hub: string
  kind: Play['kind']
  limits?: PlayLimits
  why: string
  by: string
  t: number
}

/** The codes a limits play may answer (the shipped policy's `[plays] codes`; the bridge refuses
 *  any other). */
export const PLAY_CODES = ['WX_GUST_LIMIT_MARGINAL', 'WX_WIND_LIMIT_MARGINAL', 'DZ_GUST_AT_ZONE']

/** The first limits a person is offered: a short, light trip on a well-charged vehicle. */
export const DEFAULT_LIMITS: Required<Pick<PlayLimits, 'max_trip_m' | 'max_mass_kg' | 'min_battery_pct'>> = { max_trip_m: 1500, max_mass_kg: 1, min_battery_pct: 60 }

const FAMILY: Record<string, string> = {
  traffic: 'Traffic',
  separation: 'Separation',
  navigation: 'Navigation',
  link: 'Link',
  energy: 'Energy',
  airspace: 'Airspace',
  'drop zone': 'Drop zones',
}

/** "Wind at Crissy Field hub": its cause, at its hub; a cause of several families as the bridge
 *  names it ("Traffic and weather at Pier 39 dock", 2026-12-05). */
export function incidentTitle(i: Pick<Incident, 'family' | 'codes'>, hubName: string): string {
  const windy = i.codes.some((c) => c.startsWith('WX_GUST') || c.startsWith('WX_WIND') || c === 'DZ_GUST_AT_ZONE')
  const what = i.family === 'weather' ? (windy ? 'Wind' : 'Weather') : (FAMILY[i.family] ?? i.family.charAt(0).toUpperCase() + i.family.slice(1))
  return `${what} at ${hubName}`
}

/** "4 held orders and 2 alerts" */
export function incidentCount(i: Pick<Incident, 'held' | 'alerts'>): string {
  const parts = [i.held ? `${i.held} held order${i.held === 1 ? '' : 's'}` : '', i.alerts ? `${i.alerts} alert${i.alerts === 1 ? '' : 's'}` : ''].filter(Boolean)
  return parts.join(' and ')
}

/** Where the pattern's items stand: "in 10 min: 2 for you, 3 with the AI watch officer, 9 settled". */
export function incidentStand(i: Pick<Incident, 'mine' | 'with_officer' | 'settled'>): string {
  const parts = [i.mine ? `${i.mine} for you` : '', i.with_officer ? `${i.with_officer} with the AI watch officer` : '', i.settled ? `${i.settled} settled` : ''].filter(Boolean)
  return parts.length ? `in 10 min: ${parts.join(', ')}` : ''
}

/** What a play does, in a line: "Ground stop: no departure without you" or "Within limits: trips
 *  up to 1.5 km, parcels up to 1 kg, battery 60% or more". */
export function playWords(p: Pick<Play, 'kind' | 'limits'> & { recall?: boolean } & Partial<Pick<Play, 'area' | 'scope' | 'to'>>): string {
  if (p.kind === 'ground_stop') return p.recall ? 'Ground stop: drones in the air come home, nothing leaves without you' : 'Ground stop: nothing leaves without you'
  if (p.kind === 'closure') return `Closed: ${p.area ? `${Math.round(p.area.radius_m)} m round ${p.area.name ?? 'a place'}` : 'an area'}; routes go round it`
  if (p.kind === 'stand_down') return `Stood down until inspected: ${p.scope ?? 'vehicles'}`
  if (p.kind === 'divert') return p.to === 'courier' ? 'Diverted: its parcels go by ground courier' : `Diverted: its parcels and drones work from ${p.to ?? 'another hub'}`
  const l = p.limits ?? {}
  const parts = [
    l.max_trip_m != null ? `trips up to ${l.max_trip_m >= 1000 ? `${(l.max_trip_m / 1000).toFixed(1)} km` : `${Math.round(l.max_trip_m)} m`}` : '',
    l.max_mass_kg != null ? `parcels up to ${l.max_mass_kg} kg` : '',
    l.min_battery_pct != null ? `battery ${l.min_battery_pct}% or more` : '',
    l.max_zone_gust_mps != null ? `zones with gusts up to ${l.max_zone_gust_mps} m/s` : '',
  ].filter(Boolean)
  return `Within limits: ${parts.join(', ')}`
}

/** How a play's end stands: "lifts when gusts stay under 11.0 m/s for 5 min (2 of 5 min so far)". */
export function liftWords(p: Pick<Play, 'lift' | 'lifts' | 'left_s'>): string {
  if (p.lift) {
    const done = Math.floor(p.lift.clear_s / 60)
    const need = Math.round(p.lift.needs_s / 60)
    const so = p.lift.clear_s > 0 ? ` (${done} of ${need} min so far)` : ''
    if (p.lift.conditions || p.lift.below_mps == null) return `lifts when the weather at the hub stays within its limits for ${need} min${so}`
    return `lifts when gusts stay under ${p.lift.below_mps.toFixed(1)} m/s for ${need} min${so}`
  }
  if (p.left_s != null) return `ends in ${Math.ceil(p.left_s / 60)} min unless you lift it`
  return p.lifts ?? ''
}

/** What a recalling ground stop has done: "3 of 7 recalled drones still on their way home", "all
 *  7 recalled drones are home", or nothing when it recalled none. */
export function recallWords(p: Pick<Play, 'recall' | 'recalled'>): string {
  const r = p.recalled
  if (!p.recall || !r || r.total === 0) return ''
  const drones = (k: number) => `${k} recalled drone${k === 1 ? '' : 's'}`
  if (r.under_way === 0) return r.total === 1 ? 'the recalled drone is home' : `all ${drones(r.total)} are home`
  return `${r.under_way} of ${drones(r.total)} still on ${r.under_way === 1 ? 'its' : 'their'} way home`
}

/** An Inbox card's key for an incident's item (InboxPanel.tsx keys an order `i<id>`, an alert by
 *  its id). */
export function cardKey(item: string): string {
  if (item.startsWith('intent:')) return `i${item.slice('intent:'.length)}`
  if (item.startsWith('alert:')) return item.slice('alert:'.length)
  return item
}

/** A person's request for a play at a hub. */
export interface PlayAsk {
  kind: Play['kind']
  hub: string
  codes?: string[]
  limits?: PlayLimits
  except_priority?: number
  /** `wind`: lifts once the gust stays under the soft limit; (rules 25) `conditions`: once the
   *  weather at the hub is back within its hard limits */
  lift?: 'wind' | 'conditions'
  /** rules 9: a ground stop that brings the hub's drones in the air home as well */
  recall?: boolean
}
