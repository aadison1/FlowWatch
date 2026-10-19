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
  const max = typeof snap?.max_reliable_horizon_h === 'number' ? snap.max_reliable_horizon_h : 6;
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

export function isOnWatch(snap, tau = ALERT_TAU) {
  if (!snap || snap.threshold_confidence !== 'official') return false;
  if (snap.upstream_wave) return true;
  const p = maxFloodChance(snap);
  return p !== null && p >= tau;
}
