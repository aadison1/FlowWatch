import React from 'react';
import { AreaChart, Area, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, ReferenceLine } from 'recharts';

const SEVERITY_COLORS = {
  NONE:     '#2E7D32',
  LOW:      '#F9A825',
  MODERATE: '#EF6C00',
  HIGH:     '#D32F2F',
  CRITICAL: '#4A148C',
};

const ALERT_STYLES = {
  NORMAL:    { bg: '#0d3320', border: '#166534', text: '#4ade80', icon: '✓' },
  WATCH:     { bg: '#312107', border: '#854d0e', text: '#facc15', icon: '⚠' },
  WARNING:   { bg: '#3b0d0d', border: '#991b1b', text: '#f87171', icon: '⚠' },
  EMERGENCY: { bg: '#2d0a3f', border: '#7c3aed', text: '#c084fc', icon: '🚨' },
};

export default function ForecastPanel({ forecast, loading, error, selected }) {
  if (!selected) {
    return (
      <div style={{
        flex: 1, display: 'flex', flexDirection: 'column',
        alignItems: 'center', justifyContent: 'center',
        padding: 24, color: '#6b7280', textAlign: 'center',
      }}>
        <div style={{ fontSize: 40, marginBottom: 12 }}>📍</div>
        <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 6, color: '#9ca3af' }}>
          Select a gauge station
        </div>
        <div style={{ fontSize: 12, lineHeight: 1.6 }}>
          Click any gauge on the map or search by name to see the 6-hour flood forecast.
        </div>
      </div>
    );
  }

  if (loading) {
    return (
      <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Spinner />
      </div>
    );
  }

  if (error) {
    return (
      <div style={{ flex: 1, padding: 20 }}>
        <ErrorCard error={error} station={selected?.station_id} />
      </div>
    );
  }

  if (!forecast) return null;

  const alertStyle = ALERT_STYLES[forecast.alert_level] || ALERT_STYLES.NORMAL;

  return (
    <div style={{ flex: 1, overflowY: 'auto', padding: '0 0 16px' }}>
      {/* Station header */}
      <StationHeader forecast={forecast} />

      {/* Alert level */}
      <div style={{
        margin: '0 14px 12px',
        padding: '10px 14px',
        background: alertStyle.bg,
        border: `1px solid ${alertStyle.border}`,
        borderRadius: 8,
        display: 'flex',
        alignItems: 'center',
        gap: 10,
      }}>
        <span style={{ fontSize: 16 }}>{alertStyle.icon}</span>
        <div>
          <div style={{ fontSize: 12, fontWeight: 700, color: alertStyle.text, letterSpacing: '0.5px' }}>
            {forecast.alert_level}
          </div>
          <div style={{ fontSize: 11, color: '#9ca3af', marginTop: 2 }}>
            Peak: {forecast.peak_severity} at T+{forecast.peak_hour}h
            ({forecast.peak_height_ft}ft)
          </div>
        </div>
      </div>

      {/* Forecast chart */}
      <div style={{ padding: '0 14px', marginBottom: 12 }}>
        <div style={{ fontSize: 11, color: '#6b7280', fontWeight: 600, letterSpacing: '0.5px', marginBottom: 8 }}>
          PREDICTED GAGE HEIGHT (FEET)
        </div>
        <ForecastChart forecast={forecast} />
      </div>

      {/* Hourly cards */}
      <div style={{ padding: '0 14px' }}>
        <div style={{ fontSize: 11, color: '#6b7280', fontWeight: 600, letterSpacing: '0.5px', marginBottom: 8 }}>
          HOURLY FORECAST
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          {forecast.hourly_forecast?.map(h => (
            <HourlyCard key={h.horizon_hours} hour={h} />
          ))}
        </div>
      </div>

      {/* SHAP features */}
      {forecast.shap_top_features?.length > 0 && (
        <div style={{ padding: '12px 14px 0' }}>
          <div style={{ fontSize: 11, color: '#6b7280', fontWeight: 600, letterSpacing: '0.5px', marginBottom: 8 }}>
            MODEL EXPLANATION
          </div>
          <SHAPPanel features={forecast.shap_top_features} />
        </div>
      )}

      {/* Stage thresholds */}
      <StageThresholds forecast={forecast} />
    </div>
  );
}

function StationHeader({ forecast }) {
  const sevColor = SEVERITY_COLORS[forecast.current_severity] || '#9ca3af';
  return (
    <div style={{
      padding: '14px 14px 12px',
      borderBottom: '1px solid #1f2937',
      marginBottom: 12,
    }}>
      <div style={{ fontSize: 18, fontWeight: 700, color: '#e0e6f0', marginBottom: 2 }}>
        {forecast.station_id}
      </div>
      <div style={{ fontSize: 11, color: '#6b7280', marginBottom: 10 }}>
        {forecast.station_name || 'Texas Stream Gauge'} · {forecast.latitude?.toFixed(3)}°N {Math.abs(forecast.longitude || 0).toFixed(3)}°W
      </div>
      <div style={{ display: 'flex', gap: 10 }}>
        <StatChip
          label="Current"
          value={`${forecast.current_height_ft}ft`}
          color={sevColor}
        />
        <StatChip
          label="Severity"
          value={forecast.current_severity}
          color={sevColor}
        />
        <StatChip
          label="Issued"
          value={forecast.forecast_issued_utc?.slice(11, 16) + ' UTC'}
          color="#6b7280"
        />
      </div>
    </div>
  );
}

function StatChip({ label, value, color }) {
  return (
    <div style={{
      flex: 1,
      background: '#1f2937',
      borderRadius: 6,
      padding: '6px 8px',
      textAlign: 'center',
    }}>
      <div style={{ fontSize: 10, color: '#6b7280', marginBottom: 2, letterSpacing: '0.3px' }}>{label}</div>
      <div style={{ fontSize: 13, fontWeight: 700, color }}>{value}</div>
    </div>
  );
}

function ForecastChart({ forecast }) {
  const data = [
    {
      name: 'Now',
      height: forecast.current_height_ft,
      ci_low: forecast.current_height_ft,
      ci_high: forecast.current_height_ft,
    },
    ...(forecast.hourly_forecast || []).map(h => ({
      name: `+${h.horizon_hours}h`,
      height: h.predicted_height_ft,
      ci_low:  h.confidence_interval_ft?.low,
      ci_high: h.confidence_interval_ft?.high,
    })),
  ];

  const minH    = Math.min(...data.map(d => d.ci_low  || d.height)) * 0.92;
  const maxH    = Math.max(...data.map(d => d.ci_high || d.height)) * 1.08;
  const actionY = forecast.action_stage_ft;
  const minorY  = forecast.minor_stage_ft;
  const majorY  = forecast.major_stage_ft;

  return (
    <ResponsiveContainer width="100%" height={140}>
      <AreaChart data={data} margin={{ top: 6, right: 4, bottom: 0, left: -16 }}>
        <defs>
          <linearGradient id="heightGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="5%"  stopColor="#1565C0" stopOpacity={0.5} />
            <stop offset="95%" stopColor="#1565C0" stopOpacity={0.05} />
          </linearGradient>
          <linearGradient id="ciGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%"  stopColor="#1565C0" stopOpacity={0.15} />
            <stop offset="100%" stopColor="#1565C0" stopOpacity={0.0} />
          </linearGradient>
        </defs>
        <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" />
        <XAxis dataKey="name" tick={{ fontSize: 10, fill: '#6b7280' }} axisLine={false} tickLine={false} />
        <YAxis domain={[minH, maxH]} tick={{ fontSize: 10, fill: '#6b7280' }} axisLine={false} tickLine={false}
               tickFormatter={v => `${v.toFixed(0)}ft`} />
        <Tooltip
          contentStyle={{ background: '#111827', border: '1px solid #374151', borderRadius: 6, fontSize: 11 }}
          labelStyle={{ color: '#e0e6f0' }}
          itemStyle={{ color: '#90CAF9' }}
          formatter={v => [`${v?.toFixed(2)}ft`]}
        />
        {/* CI band */}
        <Area type="monotone" dataKey="ci_high" stroke="none" fill="url(#ciGrad)" activeDot={false} />
        <Area type="monotone" dataKey="ci_low"  stroke="none" fill="transparent" activeDot={false} />
        {/* Main forecast line */}
        <Area type="monotone" dataKey="height" stroke="#1565C0" strokeWidth={2}
              fill="url(#heightGrad)" dot={{ fill: '#1565C0', r: 3 }} activeDot={{ r: 5 }} />
        {/* Stage lines */}
        {actionY && <ReferenceLine y={actionY} stroke="#F9A825" strokeDasharray="4 3" strokeWidth={1}
          label={{ value: 'Action', position: 'right', fontSize: 9, fill: '#F9A825' }} />}
        {minorY && <ReferenceLine y={minorY} stroke="#EF6C00" strokeDasharray="4 3" strokeWidth={1}
          label={{ value: 'Minor', position: 'right', fontSize: 9, fill: '#EF6C00' }} />}
        {majorY && <ReferenceLine y={majorY} stroke="#880E4F" strokeDasharray="4 3" strokeWidth={1}
          label={{ value: 'Major', position: 'right', fontSize: 9, fill: '#880E4F' }} />}
      </AreaChart>
    </ResponsiveContainer>
  );
}

function HourlyCard({ hour }) {
  const color = SEVERITY_COLORS[hour.severity] || '#9ca3af';
  const depth = hour.depth_above_action_ft;
  const depthStr = depth >= 0
    ? `+${depth.toFixed(1)}ft above action`
    : `${Math.abs(depth).toFixed(1)}ft below action`;
  const depthColor = depth >= 0 ? '#f87171' : '#4ade80';

  return (
    <div style={{
      background: '#1a2035',
      border: `1px solid ${depth >= 2 ? color + '44' : '#1f2937'}`,
      borderLeft: `3px solid ${color}`,
      borderRadius: 7,
      padding: '9px 12px',
      display: 'flex',
      alignItems: 'center',
      gap: 12,
    }}>
      {/* Hour label */}
      <div style={{ width: 36, flexShrink: 0 }}>
        <div style={{ fontSize: 13, fontWeight: 700, color: '#e0e6f0' }}>+{hour.horizon_hours}h</div>
        <div style={{ fontSize: 10, color: '#6b7280' }}>{hour.valid_time?.slice(11, 16)}</div>
      </div>

      {/* Severity badge */}
      <div style={{
        background: color + '22',
        border: `1px solid ${color}55`,
        borderRadius: 5,
        padding: '2px 8px',
        fontSize: 11,
        fontWeight: 700,
        color,
        flexShrink: 0,
        minWidth: 72,
        textAlign: 'center',
      }}>
        {hour.severity}
      </div>

      {/* Height + depth */}
      <div style={{ flex: 1 }}>
        <div style={{ fontSize: 14, fontWeight: 700, color: '#e0e6f0' }}>
          {hour.predicted_height_ft}ft
        </div>
        <div style={{ fontSize: 10, color: depthColor }}>{depthStr}</div>
      </div>

      {/* Metrics column */}
      <div style={{ textAlign: 'right', flexShrink: 0 }}>
        <RiskBar value={hour.risk_pct} color={color} />
        <div style={{ fontSize: 10, color: '#6b7280', marginTop: 3 }}>
          {hour.confidence_pct?.toFixed(0)}% conf
        </div>
      </div>
    </div>
  );
}

function RiskBar({ value, color }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
      <div style={{ width: 50, height: 5, background: '#374151', borderRadius: 3, overflow: 'hidden' }}>
        <div style={{
          width: `${value}%`,
          height: '100%',
          background: color,
          borderRadius: 3,
          transition: 'width 0.4s ease',
        }} />
      </div>
      <span style={{ fontSize: 10, color: '#9ca3af', minWidth: 28 }}>{value?.toFixed(0)}%</span>
    </div>
  );
}

function SHAPPanel({ features }) {
  // SHAP values are signed relative to the *predicted* class, not to flood
  // risk in general (e.g. a positive value for a NONE prediction means "this
  // supports no flooding," not "this raises risk") — bar color follows
  // supports_prediction, magnitude follows |shap_value|.
  const max = Math.max(...features.map(f => Math.abs(f.shap_value || 0)), 1e-6);
  return (
    <div style={{
      background: '#1a1f2e',
      border: '1px solid #1f2937',
      borderRadius: 8,
      padding: '10px 12px',
    }}>
      <div style={{ fontSize: 11, color: '#9ca3af', marginBottom: 8 }}>
        Features driving this prediction (SHAP):
      </div>
      {features.map((f) => (
        <div key={f.feature} style={{ marginBottom: 10 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 3 }}>
            <span style={{ fontSize: 11, color: '#e0e6f0' }}>
              {f.description || f.feature}
            </span>
            <span style={{ fontSize: 11, color: '#6b7280' }}>
              {f.value !== null && f.value !== undefined ? Number(f.value).toFixed(2) : '—'}
            </span>
          </div>
          <div style={{ height: 4, background: '#374151', borderRadius: 2 }}>
            <div style={{
              width: `${(Math.abs(f.shap_value || 0) / max) * 100}%`,
              height: '100%',
              background: f.supports_prediction ? '#2E7D32' : '#D32F2F',
              borderRadius: 2,
            }} />
          </div>
          <div style={{ fontSize: 10, color: f.supports_prediction ? '#66bb6a' : '#ef5350', marginTop: 2 }}>
            {f.interpretation}
          </div>
        </div>
      ))}
    </div>
  );
}

function StageThresholds({ forecast }) {
  const stages = [
    { label: 'Action',   value: forecast.action_stage_ft,   color: '#F9A825' },
    { label: 'Minor',    value: forecast.minor_stage_ft,    color: '#EF6C00' },
    { label: 'Moderate', value: forecast.moderate_stage_ft, color: '#D32F2F' },
    { label: 'Major',    value: forecast.major_stage_ft,    color: '#880E4F' },
  ].filter(s => s.value != null);

  if (!stages.length) return null;

  return (
    <div style={{ padding: '12px 14px 0' }}>
      <div style={{ fontSize: 11, color: '#6b7280', fontWeight: 600, letterSpacing: '0.5px', marginBottom: 8 }}>
        FLOOD STAGE THRESHOLDS
      </div>
      <div style={{
        background: '#1a1f2e',
        border: '1px solid #1f2937',
        borderRadius: 8,
        overflow: 'hidden',
      }}>
        {stages.map((s, i) => (
          <div key={s.label} style={{
            display: 'flex',
            alignItems: 'center',
            padding: '7px 12px',
            borderBottom: i < stages.length - 1 ? '1px solid #1f2937' : 'none',
          }}>
            <div style={{
              width: 8, height: 8, borderRadius: '50%',
              background: s.color, marginRight: 10, flexShrink: 0,
            }} />
            <span style={{ fontSize: 12, color: '#9ca3af', flex: 1 }}>{s.label} flood</span>
            <span style={{ fontSize: 13, fontWeight: 600, color: s.color }}>{s.value}ft</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function Spinner() {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12 }}>
      <div style={{
        width: 28, height: 28,
        border: '2px solid #1f2937',
        borderTop: '2px solid #1565C0',
        borderRadius: '50%',
        animation: 'spin 0.8s linear infinite',
      }} />
      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
      <div style={{ fontSize: 12, color: '#6b7280' }}>Fetching live data...</div>
    </div>
  );
}

function ErrorCard({ error, station }) {
  return (
    <div style={{
      background: '#3b0d0d',
      border: '1px solid #991b1b',
      borderRadius: 8,
      padding: '12px 14px',
    }}>
      <div style={{ fontSize: 13, fontWeight: 600, color: '#f87171', marginBottom: 4 }}>
        Could not load forecast
      </div>
      <div style={{ fontSize: 11, color: '#9ca3af', marginBottom: 8 }}>{error}</div>
      <div style={{ fontSize: 11, color: '#6b7280' }}>
        Make sure the API is running:
        <code style={{ background: '#1a1f2e', padding: '1px 5px', borderRadius: 3, marginLeft: 4 }}>
          python3 scripts/14_forecast_api.py
        </code>
      </div>
    </div>
  );
}
