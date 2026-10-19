import React, { useMemo, useState } from 'react';
import { SEVERITY_ORDER, severityColor, displaySeverity, NO_DATA_COLOR } from '../constants/severity';

/**
 * The county view — the unit of attention this system is actually built for.
 *
 * An emergency manager is responsible for a county, not for Texas. The
 * dashboard previously offered only a statewide map to hunt through, which
 * meant the person being pitched had to find their own gauges among 800.
 *
 * Two things this deliberately surfaces that the map cannot:
 *
 *   - how far ahead each gauge can honestly be forecast. Dallas County's
 *     dominant flood gauge (White Rk Ck) goes from quiet to HIGH in about two
 *     hours, so its 6-hour row is a watch signal, not a forecast. See
 *     docs/nws_baseline_comparison.md 5d.
 *   - which gauges are running on estimated flood stages rather than
 *     NWS-designated ones. Only 5 of Dallas's 18 are official.
 */
export default function CountyPanel({ counties, selectedFips, onSelectCounty,
                                      onStationSelect, isMobile }) {
  const [query, setQuery] = useState('');

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return counties;
    return counties.filter((c) => c.name.toLowerCase().includes(q));
  }, [counties, query]);

  const county = selectedFips ? counties.find((c) => c.fips === selectedFips) : null;

  if (county) {
    return (
      <div style={{ width: isMobile ? '100%' : 340, maxHeight: '70vh', overflowY: 'auto' }}>
        <button onClick={() => onSelectCounty(null)} style={backBtn}>
          ← All counties
        </button>
        <CountyDetail county={county} onStationSelect={onStationSelect} />
      </div>
    );
  }

  // Distinguish "still loading" from "genuinely nothing". An empty list read
  // as a frontend bug the first time it happened — the statewide sweep had
  // simply not refreshed yet, so no station carried a county code.
  if (!counties.length) {
    return (
      <div style={{ width: isMobile ? '100%' : 340, fontSize: 12,
                    color: 'var(--silt)', lineHeight: 1.6 }}>
        <div className="eyebrow" style={{ color: 'var(--silt-dim)', marginBottom: 6 }}>
          No county data yet
        </div>
        The statewide forecast sweep hasn’t completed since this server
        started. It refreshes every 15 minutes and takes a few minutes to
        build across 800 live gauges — counties appear once it lands.
        Individual gauges are unaffected: search for one, or pick it on the
        map, and its forecast is fetched live.
      </div>
    );
  }

  return (
    <div style={{ width: isMobile ? '100%' : 340, maxHeight: '70vh', overflowY: 'auto' }}>
      <input
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="Filter counties…"
        style={input}
      />
      <div className="eyebrow" style={{ padding: '0 0 var(--s2)', color: 'var(--silt-dim)' }}>
        {filtered.length} counties · worst on NWS stages first
      </div>
      {filtered.map((c) => (
        <button key={c.fips} onClick={() => onSelectCounty(c.fips)} style={row}>
          <span style={{ ...dot, background: severityColor(c.worstPeak) }} />
          <span style={{ flex: 1, textAlign: 'left', color: 'var(--datum)', fontSize: 13 }}>
            {c.name}
            {/* the class in words too: colour alone fails a colour-blind duty officer */}
            {c.worstPeak && c.worstPeak !== 'NONE' && (
              <span className="eyebrow" style={{ marginLeft: 6, fontSize: 9, color: severityColor(c.worstPeak) }}>
                {c.worstPeak}
              </span>
            )}
            {c.worstFromEstimatedOnly && (
              <span
                title={`${c.worstPeak} comes only from gauges on estimated flood stages; `
                  + `on official NWS stages the worst is ${c.worstPeakOfficial}`}
                style={{ marginLeft: 6, fontSize: 10, color: 'var(--silt-dim)' }}
              >
                est.
              </span>
            )}
          </span>
          {c.maxChanceOfficial !== null && c.maxChanceOfficial >= 0.2 && (
            <span
              className="num"
              title={`${Math.round(c.maxChanceOfficial * 100)}% chance of NWS moderate flooding at ${c.maxChanceStation}, within the hours that gauge can be forecast — alerts are sent at 20%`}
              style={{ fontSize: 11, color: 'var(--warn)', marginRight: 8 }}
            >
              {Math.round(c.maxChanceOfficial * 100)}%
            </span>
          )}
          <span className="num" style={{ fontSize: 11, color: 'var(--silt-dim)' }}>
            {c.stations.length}/{c.total}
          </span>
        </button>
      ))}
    </div>
  );
}

function CountyDetail({ county, onStationSelect }) {
  // Worst gauges first: a CRITICAL gauge must never sit below the fold.
  const ordered = useMemo(
    () => [...county.stations].sort(
      (a, b) => SEVERITY_ORDER.indexOf(b.peak_severity) - SEVERITY_ORDER.indexOf(a.peak_severity)
    ),
    [county]
  );
  const official = county.stations.filter((s) => s.threshold_confidence === 'official').length;
  const dark = county.stations.length - county.reporting;

  return (
    <div>
      <div style={{ fontSize: 16, fontWeight: 600, color: 'var(--datum)', marginBottom: 2 }}>
        {county.name}
      </div>
      <div style={{ fontSize: 11, color: 'var(--silt-dim)', marginBottom: 'var(--s3)' }}>
        {/* "in this sweep" matters: gauges that returned no reading are absent
            from the snapshot, and an EM counting dots needs to know the
            difference between "no gauge there" and "we could not reach it". */}
        {county.stations.length} of {county.total} gauges in this sweep
        {' · '}{official} on official NWS stages
        {dark > 0 && ` · ${dark} degraded`}
      </div>
      {county.maxChanceOfficial !== null && (
        <div
          className="num"
          title="The highest chance of reaching moderate flood stage within six hours at any of this county's official-stage gauges. The alert dispatcher pages at 20%."
          style={{ fontSize: 12, marginBottom: 'var(--s3)',
                   color: county.maxChanceOfficial >= 0.2 ? 'var(--warn)' : 'var(--silt)' }}
        >
          Highest chance of moderate flooding in the next 6 h:{' '}
          <b>{Math.round(county.maxChanceOfficial * 100)}%</b>
          {county.maxChanceOfficial >= 0.005 && ` at ${county.maxChanceStation}`}
        </div>
      )}
      {county.total > county.stations.length && (
        <div style={{
          fontSize: 11, color: 'var(--warn)', marginBottom: 'var(--s3)',
          lineHeight: 1.5,
        }}>
          {county.total - county.stations.length} gauge
          {county.total - county.stations.length === 1 ? '' : 's'} returned no
          reading in the last sweep and {county.total - county.stations.length === 1
            ? 'is' : 'are'} not shown. Absence here is not an all-clear.
        </div>
      )}

      <div style={{
        display: 'flex', alignItems: 'center', gap: 8, padding: 'var(--s3)',
        background: 'var(--hull)', borderRadius: 'var(--r1)',
        borderLeft: `3px solid ${severityColor(county.worstPeak)}`,
        marginBottom: 'var(--s3)',
      }}>
        <div>
          <div className="eyebrow" style={{ color: 'var(--silt-dim)' }}>Worst in next 6h</div>
          <div style={{ color: severityColor(county.worstPeak), fontWeight: 700, fontSize: 14 }}>
            {county.worstPeak}
          </div>
        </div>
        <div style={{ marginLeft: 'auto', textAlign: 'right' }}>
          <div className="eyebrow" style={{ color: 'var(--silt-dim)' }}>Now</div>
          <div style={{ color: severityColor(county.worstNow), fontWeight: 700, fontSize: 14 }}>
            {county.worstNow}
          </div>
        </div>
      </div>

      {ordered.map((s) => (
        // live: true — without it the panel forecast this gauge from the slim
        // snapshot via POST /forecast: no rate of rise, no data quality, no
        // NWS forecast (dashboard review 2026-10-18)
        <button key={s.station_id} onClick={() => onStationSelect({ ...s, live: true })} style={row}>
          <span style={{ ...dot, background: gaugeColor(s) }} />
          <span style={{ flex: 1, textAlign: 'left', minWidth: 0 }}>
            <span style={{
              display: 'block', color: 'var(--datum)', fontSize: 12,
              overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
            }}>
              {s.station_name || s.station_id}
            </span>
            <span className="num" style={{ fontSize: 10, color: 'var(--silt-dim)' }}>
              {s.current_height_ft != null ? `${s.current_height_ft.toFixed(2)} ft` : '—'}
              {s.threshold_confidence === 'unrated' ? ' · stages not rated'
                : s.threshold_confidence !== 'official' && ' · estimated stages'}
              {/* Only meaningful when the gauge has enough flood history to
                  profile; 0 would be a real finding, so check for null. */}
              {s.max_reliable_horizon_h != null && s.max_reliable_horizon_h < 6 &&
                ` · reliable to +${s.max_reliable_horizon_h}h`}
              {/* A borrowed profile is real evidence — validated out of
                  sample, §5d — but it is not this gauge's own flood record,
                  and an operator should not mistake one for the other. */}
              {s.max_reliable_horizon_h != null && s.max_reliable_horizon_h < 6 &&
                s.horizon_profile_source === 'neighbours' && ' (nearby)'}
            </span>
          </span>
          {s.data_status && s.data_status !== 'OK' ? (
            <span title={`Gauge ${s.data_status}: its forecast is built on old readings`}
                  className="eyebrow" style={{ fontSize: 9, color: 'var(--warn)' }}>
              ◍ {s.data_status}
            </span>
          ) : (
            <span className="eyebrow" style={{ fontSize: 9, color: gaugeColor(s) }}>
              {displaySeverity(s.peak_severity, s.threshold_confidence).label}
            </span>
          )}
        </button>
      ))}
    </div>
  );
}

// what the map shows for the same gauge: grey when not reporting or unrated
function gaugeColor(s) {
  if (s.data_status === 'STALE' || s.data_status === 'OUTAGE') return NO_DATA_COLOR;
  return displaySeverity(s.peak_severity, s.threshold_confidence).color;
}

const row = {
  display: 'flex', alignItems: 'center', gap: 8, width: '100%',
  padding: 'var(--s2) var(--s2)', marginBottom: 2,
  background: 'transparent', border: '1px solid transparent',
  borderRadius: 'var(--r1)', cursor: 'pointer',
};

const dot = { width: 8, height: 8, borderRadius: '50%', flexShrink: 0 };

const input = {
  width: '100%', padding: '8px 10px', marginBottom: 'var(--s2)',
  background: 'var(--abyss)', border: '1px solid var(--rule)',
  borderRadius: 'var(--r1)', color: 'var(--datum)', fontSize: 13,
};

const backBtn = {
  background: 'transparent', border: 'none', color: 'var(--silt)',
  fontSize: 11, cursor: 'pointer', padding: '0 0 var(--s2)',
};
