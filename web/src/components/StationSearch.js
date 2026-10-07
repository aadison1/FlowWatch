import React, { useState, useMemo } from 'react';

// Every word of the query must appear in the gauge's id or name, so
// "trinity dallas" finds "Trinity Rv at Dallas, TX" — people type the
// river and the town, not USGS's abbreviated station name verbatim.
export function matchStations(stations, query, limit = 20) {
  const words = query.toLowerCase().split(/[\s,]+/).filter(Boolean);
  if (!words.length) return [];
  return stations.filter(s => {
    const hay = `${s.station_id || ''} ${s.station_name || ''}`.toLowerCase();
    return words.every(w => hay.includes(w));
  }).slice(0, limit);
}

const QUICK = [
  { id: '08057000', label: 'Dallas' },
  { id: '08158000', label: 'Austin' },
  { id: '08075000', label: 'Houston' },
  { id: '08178000', label: 'San Antonio' },
  { id: '08171000', label: 'Wimberley' },
];

export default function StationSearch({ stations, onSelect, selected }) {
  const [query, setQuery] = useState('');
  const [active, setActive] = useState(0);
  const results = useMemo(() => matchStations(stations, query), [stations, query]);

  const choose = s => { onSelect({ ...s, live: true }); setQuery(''); setActive(0); };

  const onKeyDown = e => {
    if (!results.length) return;
    if (e.key === 'ArrowDown') { e.preventDefault(); setActive(a => Math.min(a + 1, results.length - 1)); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(a => Math.max(a - 1, 0)); }
    else if (e.key === 'Enter') { e.preventDefault(); choose(results[Math.min(active, results.length - 1)]); }
  };

  return (
    <div style={{ borderBottom: '1px solid var(--rule)', padding: 'var(--s3) var(--s3)', flexShrink: 0 }}>
      <div className="eyebrow" style={{ marginBottom: 'var(--s2)' }}>
        Gauge search — {stations.length} TX stations
      </div>
      <input
        type="search"
        value={query}
        onChange={e => { setQuery(e.target.value); setActive(0); }}
        onKeyDown={onKeyDown}
        // The panel only exists once "Find a gauge" is clicked, so focus
        // it: the next thing anyone does is type a gauge name.
        autoFocus
        aria-label="Search gauges by station ID, river or town"
        aria-controls="gauge-search-results"
        placeholder="River, town or station ID…"
        style={{
          width: '100%',
          background: 'var(--abyss)',
          border: '1px solid var(--rule)',
          borderRadius: 'var(--r1)',
          padding: 'var(--s2) var(--s3)',
          fontSize: 13,
          color: 'var(--datum)',
          outlineColor: 'var(--signal)',
        }}
      />

      {!query && (
        <div style={{ marginTop: 'var(--s2)', display: 'flex', gap: 'var(--s1)', flexWrap: 'wrap' }}>
          {QUICK.map(({ id, label }) => {
            const on = selected?.station_id === id;
            return (
              <button
                key={id}
                onClick={() => onSelect({ station_id: id, live: true })}
                style={{
                  background: on ? 'var(--hull-hi)' : 'transparent',
                  border: `1px solid ${on ? 'var(--signal-dim)' : 'var(--rule)'}`,
                  borderRadius: 'var(--r1)',
                  padding: '3px var(--s2)',
                  fontSize: 11,
                  color: on ? 'var(--signal)' : 'var(--silt)',
                  cursor: 'pointer',
                }}
              >
                {label}
              </button>
            );
          })}
        </div>
      )}

      {/* In normal flow, not absolutely positioned: the panel around this
          scrolls (overflow: auto), and an absolute dropdown inside it was
          clipped to nothing — search "worked" and showed no results. */}
      {query && (
        <div id="gauge-search-results" role="listbox" style={{ marginTop: 'var(--s2)' }}>
          {results.length === 0 && (
            <div style={{ fontSize: 12, color: 'var(--silt-dim)', padding: 'var(--s2) 0' }}>
              No gauge matches “{query}”.
            </div>
          )}
          {results.map((s, i) => (
            <button
              key={s.station_id}
              role="option"
              aria-selected={i === active}
              onClick={() => choose(s)}
              onMouseEnter={() => setActive(i)}
              style={{
                display: 'block',
                width: '100%',
                background: i === active ? 'var(--hull-hi)' : 'transparent',
                border: 'none',
                borderBottom: '1px solid var(--rule)',
                padding: 'var(--s2) var(--s2)',
                textAlign: 'left',
                cursor: 'pointer',
                color: 'var(--datum)',
              }}
            >
              <div style={{ fontSize: 12 }}>{s.station_name || 'TX stream gauge'}</div>
              <div style={{ fontSize: 11, color: 'var(--silt-dim)', fontFamily: 'var(--font-data)' }}>
                {s.station_id}{s.source && !String(s.source).startsWith('nws') ? ' · est. stages' : ''}
              </div>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
