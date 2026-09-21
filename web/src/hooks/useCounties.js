import { useMemo } from 'react';
import { SEVERITY_ORDER } from '../constants/severity';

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
  return useMemo(() => rollupCounties(statewideData?.stations), [statewideData]);
}

/**
 * Pure rollup, exported so it can be tested without rendering anything —
 * same pattern as utils/interpolateSeverity.js.
 */
export function rollupCounties(stations) {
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
          reporting: 0,
          worstNow: 'NONE',
          worstPeak: 'NONE',
          counts: {},
        };
      }
      const c = byFips[fips];
      c.stations.push(st);
      if (st.data_status === 'OK') c.reporting += 1;
      c.worstNow = worse(c.worstNow, st.current_severity);
      c.worstPeak = worse(c.worstPeak, st.peak_severity);
      c.counts[st.peak_severity] = (c.counts[st.peak_severity] || 0) + 1;
    }

    // Worst first, so a county in trouble is never below the fold.
    const counties = Object.values(byFips).sort((a, b) => {
      const d = sevIndex(b.worstPeak) - sevIndex(a.worstPeak);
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
