import { heightToSeverityCode, getInterpolatedStationState } from './interpolateSeverity';

/**
 * The map used to recompute severity from height alone. Since 2026-08-13 the
 * API reports max(classifier, threshold-derived), so recomputing client-side
 * made the map contradict the forecast panel on the same screen — 238
 * hour-rows disagreed across one live statewide snapshot, with station
 * 07311800 reading CRITICAL in the panel and MODERATE on the map.
 *
 * These pin the rule: the server's severity wins at every real hour, and
 * interpolated points in between never dip below the milder of the two
 * hours they sit between.
 */

const STAGES = { action_stage: 5, minor_stage: 10, moderate_stage: 15, major_stage: 20 };
const stagesById = { S1: STAGES };

function fixture({ nowHeight = 6, nowSeverity = 1, hourly }) {
  return {
    severityData: {
      stations: { S1: { reporting: true, current_height_ft: nowHeight, severity_code: nowSeverity } },
    },
    statewideData: { stations: { S1: { hourly } } },
  };
}

// Heights well below moderate stage, but the server calls them CRITICAL —
// exactly the escalation case the map was getting wrong.
const ESCALATED = [
  { h: 1, height_ft: 6, severity_code: 4 },
  { h: 2, height_ft: 6, severity_code: 4 },
];

describe('heightToSeverityCode', () => {
  it('matches the API thresholding, boundaries inclusive', () => {
    expect(heightToSeverityCode(4.99, STAGES)).toBe(0);
    expect(heightToSeverityCode(5, STAGES)).toBe(1);
    expect(heightToSeverityCode(10, STAGES)).toBe(2);
    expect(heightToSeverityCode(15, STAGES)).toBe(3);
    expect(heightToSeverityCode(20, STAGES)).toBe(4);
    expect(heightToSeverityCode(999, STAGES)).toBe(4);
  });

  it('ignores thresholds the station does not have', () => {
    expect(heightToSeverityCode(50, { action_stage: 5 })).toBe(1);
    expect(heightToSeverityCode(50, {})).toBe(0);
  });
});

describe('getInterpolatedStationState', () => {
  const { severityData, statewideData } = fixture({ hourly: ESCALATED });

  it('uses the server severity at a real hour, not the height', () => {
    const s = getInterpolatedStationState('S1', 1, severityData, statewideData, stagesById);
    // Height 6 would threshold to LOW(1); the server said CRITICAL(4).
    expect(s.severityCode).toBe(4);
    expect(s.isInterpolated).toBe(false);
  });

  it('does not dip below the bracketing hours when interpolating', () => {
    const s = getInterpolatedStationState('S1', 1.5, severityData, statewideData, stagesById);
    expect(s.severityCode).toBe(4);
    expect(s.isInterpolated).toBe(true);
  });

  it('uses the live reading severity at hour 0', () => {
    const s = getInterpolatedStationState('S1', 0, severityData, statewideData, stagesById);
    expect(s.severityCode).toBe(1);
  });

  it('still escalates on height when the server is milder', () => {
    // Server says LOW at both ends but the interpolated height crosses
    // major stage — thresholds must still be able to raise it.
    const f = fixture({
      nowHeight: 6, nowSeverity: 1,
      hourly: [
        { h: 1, height_ft: 6, severity_code: 1 },
        { h: 2, height_ft: 30, severity_code: 1 },
      ],
    });
    const s = getInterpolatedStationState('S1', 1.9, f.severityData, f.statewideData, stagesById);
    expect(s.severityCode).toBe(4);
  });

  it('falls back to thresholds when the server has no severity', () => {
    const f = fixture({ hourly: [{ h: 1, height_ft: 16 }, { h: 2, height_ft: 16 }] });
    const s = getInterpolatedStationState('S1', 1, f.severityData, f.statewideData, stagesById);
    expect(s.severityCode).toBe(3);
  });

  it('returns null for a station with no thresholds', () => {
    expect(getInterpolatedStationState('NOPE', 1, severityData, statewideData, stagesById)).toBeNull();
  });

  it('interpolates height linearly between real hours', () => {
    const f = fixture({
      hourly: [{ h: 1, height_ft: 10, severity_code: 2 }, { h: 2, height_ft: 20, severity_code: 2 }],
    });
    const s = getInterpolatedStationState('S1', 1.5, f.severityData, f.statewideData, stagesById);
    expect(s.height).toBeCloseTo(15, 5);
  });
});

describe('gaugeDarkness', () => {
  const { gaugeDarkness } = require('./interpolateSeverity');
  it('a 29-hour-old reading is not reporting, not a calm river', () => {
    const sev = { stations: { A: { reporting: true, data_status: 'OUTAGE', reading_age_minutes: 1740,
                                   current_height_ft: 2.0, severity_code: 0 } } };
    const d = gaugeDarkness('A', sev, { stations: { A: { data_status: 'OUTAGE' } } });
    expect(d.reason).toBe('not reporting');
    expect(d.ageMin).toBe(1740);
  });
  it('a reporting gauge the sweep did not forecast says so', () => {
    const sev = { stations: { B: { reporting: true, data_status: 'OK', current_height_ft: 982.6 } } };
    const d = gaugeDarkness('B', sev, { stations: {}, not_forecast: [] }, 2);
    expect(d.reason).toBe('no forecast');
    expect(gaugeDarkness('B', sev, { stations: {}, not_forecast: [] }, 0)).toBe(null);   // "now" is observed
  });
  it('a healthy gauge is not dark', () => {
    const sev = { stations: { C: { reporting: true, data_status: 'OK' } } };
    expect(gaugeDarkness('C', sev, { stations: { C: { data_status: 'OK' } } })).toBe(null);
    expect(gaugeDarkness('C', sev, null)).toBe(null);          // no sweep yet: nothing to compare
  });
});
