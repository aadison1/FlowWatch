import { SEVERITY_ORDER, SEVERITY_COLORS } from '../constants/severity';

/**
 * Exact port of scripts/14_forecast_api.py's height_to_severity_code() —
 * must stay byte-for-byte equivalent to that thresholding logic, or the
 * map's interpolated colors would disagree with what the model/backend
 * would classify the same height as.
 */
export function heightToSeverityCode(height, stages) {
  const { major_stage, moderate_stage, minor_stage, action_stage } = stages || {};
  if (major_stage != null && height >= major_stage) return 4;
  if (moderate_stage != null && height >= moderate_stage) return 3;
  if (minor_stage != null && height >= minor_stage) return 2;
  if (action_stage != null && height >= action_stage) return 1;
  return 0;
}

/**
 * The model only ever predicts real values at integer hours (0 = current
 * live reading, 1-6 = the 6 real computed forecast horizons) — there is
 * no "true" sub-hourly model output. For a smoothly scrubbable slider
 * (rather than the earlier discrete 1-hour jump-cuts), this linearly
 * interpolates the predicted HEIGHT between the two bracketing real
 * hours, then re-derives severity from that interpolated height against
 * the station's actual stage thresholds — never interpolates/blends
 * hex colors directly, which would produce visually meaningless
 * in-between hues (e.g. green + purple = mud) untethered from any real
 * threshold crossing. This keeps every point on the scrub timeline
 * physically meaningful, just like a radar app tweening between real
 * radar frames rather than inventing weather.
 *
 * Returns null if the station has no data at all for the relevant hours.
 */
export function getInterpolatedStationState(stationId, hourFloat, severityData, statewideData, stagesById) {
  const stages = stagesById?.[stationId];
  if (!stages) return null;

  const nowEntry = severityData?.stations?.[stationId];
  const stationForecast = statewideData?.stations?.[stationId];
  const hourly = stationForecast?.hourly;

  const heightAt = (h) => {
    if (h <= 0) return nowEntry?.reporting ? nowEntry.current_height_ft : null;
    const entry = hourly?.find((e) => e.h === h);
    return entry ? entry.height_ft : null;
  };

  // The API's own severity for a real hour, which need not be thresholds
  // applied to the rounded height shown: the rule is server-side
  // (SEVERITY_RULE — height class by default since v8, max(classifier,
  // threshold) from 2026-08-13 to 2026-10-07; see choose_severity). Recomputing it
  // here from height alone made the map disagree with the forecast panel on
  // the same screen — 238 hour-rows across a live statewide snapshot, e.g.
  // station 07311800 reading CRITICAL in the panel and MODERATE on the map.
  // The server's value wins at every real hour.
  const severityAt = (h) => {
    if (h <= 0) {
      return nowEntry?.reporting && typeof nowEntry.severity_code === 'number'
        ? nowEntry.severity_code : null;
    }
    const entry = hourly?.find((e) => e.h === h);
    return entry && typeof entry.severity_code === 'number' ? entry.severity_code : null;
  };

  const clamped = Math.max(0, Math.min(6, hourFloat));
  const lo = Math.floor(clamped);
  const hi = Math.ceil(clamped);
  const frac = clamped - lo;

  const hLo = heightAt(lo);
  const hHi = lo === hi ? hLo : heightAt(hi);

  let height;
  if (hLo == null && hHi == null) return null;
  if (hLo == null) height = hHi;
  else if (hHi == null) height = hLo;
  else height = hLo + (hHi - hLo) * frac;

  // Between two real hours there is no server severity to defer to, so the
  // interpolated height is thresholded as before — but floored at the
  // milder of the two bracketing server values. Without that floor, two
  // hours the server both calls CRITICAL could dip to a calmer colour in
  // between purely because the classifier's escalation isn't visible in the
  // height, which would read as the flood briefly receding. Failing toward
  // the more severe here matches what the API does for the same reason.
  const sevLo = severityAt(lo);
  const sevHi = lo === hi ? sevLo : severityAt(hi);

  let severityCode;
  if (frac <= 0.001 && sevLo != null) {
    severityCode = sevLo;
  } else if (frac >= 0.999 && sevHi != null) {
    severityCode = sevHi;
  } else {
    const derived = heightToSeverityCode(height, stages);
    const floor = sevLo != null && sevHi != null ? Math.min(sevLo, sevHi)
                : sevLo != null ? sevLo
                : sevHi != null ? sevHi
                : null;
    severityCode = floor == null ? derived : Math.max(derived, floor);
  }

  const severity = SEVERITY_ORDER[severityCode];

  // Continuous "how deep into this severity band" intensity (0-1), driven
  // by depth above action stage relative to the full action->major range —
  // this is what lets the map show gradient-like intensity (matching a
  // rain-radar feel) instead of 5 flat color buckets with nothing in between.
  const { action_stage, major_stage } = stages;
  let intensity = 0.15; // visible floor even for calm/NONE areas (see map-visibility fix)
  if (action_stage != null && major_stage != null && major_stage > action_stage) {
    const raw = (height - action_stage) / (major_stage - action_stage);
    intensity = Math.max(0.15, Math.min(1, raw <= 0 ? 0.15 + Math.max(raw, -1) * 0.1 : 0.15 + raw * 0.85));
  }

  return {
    height,
    severityCode,
    severity,
    color: SEVERITY_COLORS[severity],
    intensity,
    isInterpolated: frac > 0.001 && frac < 0.999,
    stationName: nowEntry?.station_name,
  };
}

/**
 * Whether a gauge's dot must not show a flood class at all.
 *
 * The map used to check only `reporting`, so a gauge whose last reading was
 * 29 hours old was painted green "now: NONE", and an elevation gauge dark for
 * 43 h at 982 ft (against a 12 ft major stage) was the biggest purple dot in
 * Texas (dashboard review 2026-10-18). A STALE / OUTAGE gauge is shown as not
 * reporting, with its last reading's age; a gauge the forecast sweep holds no
 * forecast for (refused, or failed: snapshot `not_forecast`) is shown as no
 * forecast at forecast hours. Returns null for a healthy gauge.
 */
export function gaugeDarkness(stationId, severityData, statewideData, hour = 1) {
  const now = severityData?.stations?.[stationId];
  const snap = statewideData?.stations?.[stationId];
  const status = now?.data_status || snap?.data_status;
  if (status === 'STALE' || status === 'OUTAGE') {
    return { reason: 'not reporting', status, ageMin: now?.reading_age_minutes ?? null,
             height: now?.current_height_ft ?? snap?.current_height_ft ?? null };
  }
  // no forecast greys the forecast hours only: "now" is an observation, and a
  // gauge in observed flood must keep its colour (the dispatcher's FORECAST
  // UNAVAILABLE notice names that level)
  if (hour > 0.001 && statewideData?.stations && now?.reporting && !snap) {
    const nf = (statewideData.not_forecast || []).find((e) => e.station_id === stationId);
    return { reason: 'no forecast', status: 'NOT_FORECAST', ageMin: null,
             height: now.current_height_ft ?? null, detail: nf?.reason || null };
  }
  return null;
}
