/**
 * Whether a gauge is "on watch": the forecast gives at least ALERT_TAU chance
 * of reaching its moderate flood stage within the next six hours.
 *
 * The alert dispatcher pages on exactly this (scripts/33 --alert-on
 * probability, 20% by default — docs §5p), while a marker's colour shows the
 * most likely class. Without a mark for it, an emergency manager could be
 * paged about a gauge whose dot on the map reads NONE, with nothing on the
 * screen saying why.
 */
export const ALERT_TAU = 0.2;

export function maxFloodChance(stationSnapshot) {
  const hours = stationSnapshot?.hourly || [];
  let best = null;
  for (const h of hours) {
    const p = typeof h.p_mod === 'number' ? h.p_mod : null;
    if (p !== null && (best === null || p > best)) best = p;
  }
  return best;
}

export function isOnWatch(stationSnapshot, tau = ALERT_TAU) {
  const p = maxFloodChance(stationSnapshot);
  return p !== null && p >= tau;
}
