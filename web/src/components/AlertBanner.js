import React from 'react';

const ALERT_CONFIG = {
  WATCH:     { bg: '#312107', border: '#854d0e', text: '#facc15', icon: '⚠️', label: 'FLOOD WATCH' },
  WARNING:   { bg: '#3b0d0d', border: '#991b1b', text: '#f87171', icon: '⚠️', label: 'FLOOD WARNING' },
  EMERGENCY: { bg: '#2d0a3f', border: '#7c3aed', text: '#c084fc', icon: '🚨', label: 'FLOOD EMERGENCY' },
};

export default function AlertBanner({ level, station, severity, hour, onDismiss }) {
  const cfg = ALERT_CONFIG[level];
  if (!cfg) return null;

  return (
    <div style={{
      background: cfg.bg,
      borderBottom: `2px solid ${cfg.border}`,
      padding: '8px 20px',
      display: 'flex',
      alignItems: 'center',
      gap: 12,
      flexShrink: 0,
      animation: 'slideDown 0.3s ease',
    }}>
      <style>{`@keyframes slideDown { from { opacity:0; transform:translateY(-8px) } to { opacity:1; transform:translateY(0) } }`}</style>
      <span style={{ fontSize: 16 }}>{cfg.icon}</span>
      <div style={{ flex: 1 }}>
        <span style={{ fontSize: 12, fontWeight: 800, color: cfg.text, letterSpacing: '1px', marginRight: 10 }}>
          {cfg.label}
        </span>
        <span style={{ fontSize: 12, color: '#9ca3af' }}>
          Station {station} — {severity} severity predicted at T+{hour}h
        </span>
      </div>
      <button
        onClick={onDismiss}
        style={{
          background: 'none', border: 'none', color: '#6b7280',
          fontSize: 16, cursor: 'pointer', padding: '2px 6px',
        }}
      >
        ✕
      </button>
    </div>
  );
}
