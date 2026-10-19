/**
 * Whether a gauge "would page now": the ring on the map.
 *
 * It must be the dispatcher's own rule (scripts/33), or the map rings gauges
 * nobody is paged about and misses ones they are (dashboard review
 * 2026-10-18 — it took the best chance over all six hours at every gauge):
 *
 *   - official NWS-stage gauges only (scripts/33 --official-only);
 *   - a forecast hour within the gauge's reliable horizon
 *     (max_reliable_horizon_h; unknown = all six) at >= ALERT_TAU chance of
 *     reaching its moderate flood stage (§5p, §5t);
 *   - or a flood wave seen at an official gauge upstream (upstream_wave,
 *     paged by default since 2026-10-10 whatever the forecast says).
 *
 * The short confirmation hold is not modelled: a ring can show 15 minutes
 * before the page goes out.
 */
export const ALERT_TAU = 0.2;

function reliableHours(snap) {
  // as scripts/33 paging_horizon: a cap below 1 (or none) means all six
  const cap = snap?.max_reliable_horizon_h;
  const max = typeof cap === 'number' && cap >= 1 ? Math.min(cap, 6) : 6;
  return (snap?.hourly || []).filter((h) => typeof h.h === 'number' && h.h <= max);
}

/** Best chance of moderate flooding within the gauge's reliable horizon. */
export function maxFloodChance(snap) {
  let best = null;
  for (const h of reliableHours(snap)) {
    const p = typeof h.p_mod === 'number' ? h.p_mod : null;
    if (p !== null && (best === null || p > best)) best = p;
  }
  return best;
}

const HIGH = 3;   // severity code of NWS moderate flooding

export function isOnWatch(snap, tau = ALERT_TAU) {
  if (!snap || snap.threshold_confidence !== 'official') return false;
  if (snap.upstream_wave) return true;
  // already in NWS moderate flooding: the dispatcher pages at hour 0
  if (snap.current_severity === 'HIGH' || snap.current_severity === 'CRITICAL') return true;
  const p = maxFloodChance(snap);
  if (p !== null) return p >= tau;
  // no probabilities (an older snapshot): the dispatcher falls back to the class
  return reliableHours(snap).some((h) => typeof h.severity_code === 'number' && h.severity_code >= HIGH);
}
