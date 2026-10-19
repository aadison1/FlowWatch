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

// A reporting gauge whose estimated flood ladder is narrower than any NWS
// ladder in Texas (the API's threshold_confidence "unrated"): forecast, but
// given no flood colour. Distinct from NO_DATA (no reading at all) and never
// a severity hue.
export const UNRATED_COLOR = '#8A94A3';

// Alert-level chrome. UI-only — unlike SEVERITY_COLORS above, nothing in the
// API or interpolateSeverity.js depends on these, so they're free to follow
// the app's palette. Kept as low-saturation washes over the marine ground so
// the severity dots stay the most saturated thing on screen.
export const ALERT_STYLES = {
  NORMAL:    { bg: 'rgba(34,197,94,0.09)',  border: '#1B5E32', text: '#4ADE80', icon: '✓' },
  WATCH:     { bg: 'rgba(245,158,11,0.10)', border: '#7A4E0B', text: '#FBBF24', icon: '⚠' },
  WARNING:   { bg: 'rgba(239,68,68,0.11)',  border: '#8C2020', text: '#F87171', icon: '⚠' },
  EMERGENCY: { bg: 'rgba(124,58,237,0.14)', border: '#6D28D9', text: '#C4A6FF', icon: '⬤' },
  // estimated stages too narrow to rate (API threshold_confidence "unrated")
  NOT_RATED: { bg: 'rgba(138,148,163,0.08)', border: '#4B5563', text: '#AEB6C2', icon: '–' },
};

export function severityColor(severity) {
  return SEVERITY_COLORS[severity] || NO_DATA_COLOR;
}

// What each class means in NWS's words. FlowWatch's names are one step off
// NWS's: MODERATE here is NWS *minor* flooding and HIGH is NWS *moderate*, so
// "MODERATE · 30% chance of moderate flooding" used two different stages in
// one row (dashboard review 2026-10-18). Shown beside every class name.
export const NWS_CATEGORY = {
  NONE:     'below action stage',
  LOW:      'action stage',
  MODERATE: 'minor flooding',
  HIGH:     'moderate flooding',
  CRITICAL: 'major flooding',
};

/**
 * How a class is shown, everywhere: the one place an unrated gauge loses its
 * flood colour and class name (it used to keep them in the hour rows, the
 * stage plate and the county list while the header said NOT RATED).
 */
export function displaySeverity(severity, thresholdConfidence) {
  if (thresholdConfidence === 'unrated') {
    return { label: 'NOT RATED', color: UNRATED_COLOR, nws: 'no flood rating at this gauge', rated: false };
  }
  return { label: severity || '—', color: severityColor(severity),
           nws: NWS_CATEGORY[severity] || '', rated: true };
}
