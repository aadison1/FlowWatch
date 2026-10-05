import React, { useState, useMemo } from 'react';

export default function StationSearch({ stations, onSelect, selected }) {
  const [query, setQuery] = useState('');

  const filtered = useMemo(() => {
    if (!query.trim()) return stations.slice(0, 30);
    const q = query.toLowerCase();
    return stations.filter(s =>
      s.station_id?.toLowerCase().includes(q) ||
      s.station_name?.toLowerCase().includes(q)
    ).slice(0, 20);
  }, [stations, query]);

  return (
    <div style={{
      borderBottom: '1px solid #1f2937',
      padding: '12px 14px',
      flexShrink: 0,
    }}>
      <div style={{ fontSize: 11, color: '#6b7280', fontWeight: 600, letterSpacing: '0.5px', marginBottom: 8 }}>
        GAUGE SEARCH — {stations.length} TX STATIONS
      </div>
      <div style={{ position: 'relative' }}>
        <input
          type="text"
          value={query}
          onChange={e => setQuery(e.target.value)}
          // The panel only exists once "Find a gauge" is clicked, so focus
          // it: the next thing anyone does is type a gauge name.
          autoFocus
          aria-label="Search gauges by station ID or name"
          placeholder="Search by station ID or name..."
          style={{
            width: '100%',
            background: '#1a1f2e',
            border: '1px solid #374151',
            borderRadius: 7,
            padding: '8px 12px 8px 34px',
            fontSize: 12,
            color: '#e0e6f0',
            outline: 'none',
          }}
          onFocus={e => e.target.style.borderColor = '#1565C0'}
          onBlur={e => e.target.style.borderColor = '#374151'}
        />
        <span style={{
          position: 'absolute',
          left: 10,
          top: '50%',
          transform: 'translateY(-50%)',
          color: '#6b7280',
          fontSize: 14,
          pointerEvents: 'none',
        }}>🔍</span>
      </div>

      {/* Quick-access key TX gauges */}
      {!query && (
        <div style={{ marginTop: 8 }}>
          <div style={{ fontSize: 10, color: '#4b5563', marginBottom: 5 }}>Quick access:</div>
          <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap' }}>
            {[
              { id: '08158000', label: 'Austin' },
              { id: '08075000', label: 'Houston' },
              { id: '08178000', label: 'San Antonio' },
              { id: '08167500', label: 'Wimberley' },
            ].map(({ id, label }) => (
              <button
                key={id}
                onClick={() => onSelect({ station_id: id, live: true })}
                style={{
                  background: selected?.station_id === id ? '#1e3a5f' : '#1a1f2e',
                  border: `1px solid ${selected?.station_id === id ? '#1565C0' : '#374151'}`,
                  borderRadius: 5,
                  padding: '3px 8px',
                  fontSize: 11,
                  color: selected?.station_id === id ? '#90CAF9' : '#9ca3af',
                  cursor: 'pointer',
                }}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Results dropdown */}
      {query && filtered.length > 0 && (
        <div style={{
          position: 'absolute',
          top: '100%',
          left: 14,
          right: 14,
          background: '#111827',
          border: '1px solid #374151',
          borderRadius: 7,
          zIndex: 1000,
          maxHeight: 220,
          overflowY: 'auto',
          boxShadow: '0 8px 24px rgba(0,0,0,0.6)',
          marginTop: 4,
        }}>
          {filtered.map(s => (
            <button
              key={s.station_id}
              onClick={() => { onSelect({ ...s, live: true }); setQuery(''); }}
              style={{
                display: 'block',
                width: '100%',
                background: 'none',
                border: 'none',
                borderBottom: '1px solid #1f2937',
                padding: '8px 12px',
                textAlign: 'left',
                cursor: 'pointer',
                color: '#e0e6f0',
              }}
              onMouseEnter={e => e.target.style.background = '#1a1f2e'}
              onMouseLeave={e => e.target.style.background = 'none'}
            >
              <div style={{ fontSize: 12, fontWeight: 600 }}>{s.station_id}</div>
              <div style={{ fontSize: 11, color: '#6b7280' }}>
                {s.station_name || 'TX Stream Gauge'}
              </div>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
