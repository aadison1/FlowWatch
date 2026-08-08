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

  const severityCode = heightToSeverityCode(height, stages);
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
