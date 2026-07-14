// Single source of truth for severity styling — previously duplicated
// across TexasMap.js, ForecastPanel.js, and App.js's MapLegend.

export const SEVERITY_COLORS = {
  NONE:     '#2E7D32',
  LOW:      '#F9A825',
  MODERATE: '#EF6C00',
  HIGH:     '#D32F2F',
  CRITICAL: '#4A148C',
};

export const SEVERITY_ORDER = ['NONE', 'LOW', 'MODERATE', 'HIGH', 'CRITICAL'];

// Color for a zone/stream segment with no station mapped within the
// tagging distance threshold — must never look like a real severity
// (especially never NONE's green, which would read as "confirmed safe").
export const NO_DATA_COLOR = '#3a3f4a';

export const ALERT_STYLES = {
  NORMAL:    { bg: '#0d3320', border: '#166534', text: '#4ade80', icon: '✓' },
  WATCH:     { bg: '#312107', border: '#854d0e', text: '#facc15', icon: '⚠' },
  WARNING:   { bg: '#3b0d0d', border: '#991b1b', text: '#f87171', icon: '⚠' },
  EMERGENCY: { bg: '#2d0a3f', border: '#7c3aed', text: '#c084fc', icon: '🚨' },
};

export function severityColor(severity) {
  return SEVERITY_COLORS[severity] || NO_DATA_COLOR;
}
