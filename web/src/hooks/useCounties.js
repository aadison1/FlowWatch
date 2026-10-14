import { useMemo } from 'react';
import { SEVERITY_ORDER } from '../constants/severity';
import { maxFloodChance } from '../utils/floodWatch';

/**
 * County rollups derived from the statewide snapshot.
 *
 * An emergency manager is responsible for a county, not for Texas. Until now
 * the dashboard only offered a statewide map to hunt through, which is the
 * wrong unit of attention for the person this system is built for.
 *
 * Derived client-side rather than from /counties/{fips}/forecast on purpose:
 * that endpoint recomputes every gauge live and takes ~12s for Dallas and
 * over a minute for Harris, which is fine for the alert dispatcher and far
 * too slow for a panel someone opens while looking at a map. The statewide
 * snapshot already carries everything needed and is already in memory.
 */
export function useCounties(statewideData) {
  return useMemo(
    () => rollupCounties(statewideData?.stations, statewideData?.county_roster),
    [statewideData]
  );
}

/**
 * Pure rollup, exported so it can be tested without rendering anything —
 * same pattern as utils/interpolateSeverity.js.
 */
export function rollupCounties(stations, roster) {
  {
    if (!stations) return { counties: [], byFips: {} };

    const byFips = {};
    for (const st of Object.values(stations)) {
      const fips = st.county_code || '';
      if (!fips) continue;
      if (!byFips[fips]) {
        byFips[fips] = {
          fips,
          name: st.county_name || fips,
          stations: [],
          // Gauges the county HAS. A station with no live reading is absent
          // from the snapshot entirely, so counting the snapshot would report
          // Dallas as a 7-gauge county when it has 18.
          total: (roster && roster[fips]) || 0,
          reporting: 0,
          worstNow: 'NONE',
          worstPeak: 'NONE',
          // The worst forecast at a gauge with real NWS flood stages. Ranking
          // uses this first: on 2026-10-05 the panel's top four counties were
          // CRITICAL only because of estimated-stage gauges at 10% confidence
          // (a 0.16 ft stage band, an irrigation canal), while the dispatcher —
          // official gauges only — would page none of them.
          worstPeakOfficial: 'NONE',
          // The number the dispatcher pages on, at the gauges it pages for:
          // the highest chance of reaching moderate flood stage within six
          // hours at an official-stage gauge, and which gauge it is.
          maxChanceOfficial: null,
          maxChanceStation: null,
          counts: {},
        };
      }
      const c = byFips[fips];
      c.stations.push(st);
      if (st.data_status === 'OK') c.reporting += 1;
      // an unrated gauge (estimated ladder narrower than any NWS one) is
      // forecast but carries no flood rating, so it cannot colour its county
      const rated = st.threshold_confidence !== 'unrated';
      if (rated) {
        c.worstNow = worse(c.worstNow, st.current_severity);
        c.worstPeak = worse(c.worstPeak, st.peak_severity);
      }
      if (st.threshold_confidence === 'official') {
        c.worstPeakOfficial = worse(c.worstPeakOfficial, st.peak_severity);
        const chance = maxFloodChance(st);
        if (chance !== null && (c.maxChanceOfficial === null || chance > c.maxChanceOfficial)) {
          c.maxChanceOfficial = chance;
          c.maxChanceStation = st.station_name || st.station_id;
        }
      }
      if (rated) c.counts[st.peak_severity] = (c.counts[st.peak_severity] || 0) + 1;
    }
    // Fall back to what the snapshot holds if no roster was sent (an older
    // snapshot, pre-schema-3), rather than claiming the county has 0 gauges.
    for (const c of Object.values(byFips)) {
      if (!c.total) c.total = c.stations.length;
    }

    // Worst first, so a county in trouble is never below the fold — worst on
    // official stages first, then worst overall, so an estimated-stage call
    // still surfaces but cannot outrank a real NWS-stage one.
    for (const c of Object.values(byFips)) {
      c.worstFromEstimatedOnly = sevIndex(c.worstPeak) > sevIndex(c.worstPeakOfficial);
    }
    const counties = Object.values(byFips).sort((a, b) => {
      const d = sevIndex(b.worstPeakOfficial) - sevIndex(a.worstPeakOfficial)
             || sevIndex(b.worstPeak) - sevIndex(a.worstPeak);
      return d !== 0 ? d : a.name.localeCompare(b.name);
    });
    return { counties, byFips };
  }
}

function sevIndex(s) {
  const i = SEVERITY_ORDER.indexOf(s);
  return i < 0 ? 0 : i;
}

function worse(a, b) {
  return sevIndex(b) > sevIndex(a) ? b : a;
}
