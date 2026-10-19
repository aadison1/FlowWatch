import React, { useMemo } from 'react';
import { SEVERITY_COLORS, UNRATED_COLOR } from '../constants/severity';

/**
 * The staff plate.
 *
 * Every USGS river gauge has a physical graduated rod bolted to a bridge
 * pier or bank, and the NWS flood stages are marks on it. That instrument is
 * what this draws: current water level, the forecast, and the confidence
 * interval, read against those marks.
 *
 * It is the panel's hero because it is the product's actual argument.
 * docs/nws_baseline_comparison.md concluded this system does not beat NWS on
 * warning speed and shouldn't claim to — what it offers instead is per-gauge
 * height, severity and a confidence interval, which a Flash Flood Warning
 * does not carry. That is a mouthful to say and obvious to look at.
 *
 * Scaling is the whole difficulty. Gauge datums vary wildly (one station
 * sits at 11 ft at rest, another at 500), and most gauges most of the time
 * are far below action stage — Trinity Rv at Dallas reads 11.6 ft against a
 * 29 ft action stage. Scaling from the water to major stage therefore
 * crushes every interesting value into the bottom few percent of the plate
 * and renders the instrument useless exactly when it's calm. So the plate
 * scales to the data, and any stage mark that falls off the top is reported
 * above it as a distance instead of being drawn to scale.
 */

const VB_W = 300;
const VB_H = 300;
const PLATE_X = 14;
const PLATE_W = 58;
const TOP = 30;
const BOTTOM = VB_H - 20;
const LABEL_X = PLATE_X + PLATE_W + 14;
const MIN_LABEL_GAP = 13;   // px in viewBox units before two labels collide

const STAGES = [
  { key: 'action_stage_ft',   label: 'Action',   sev: 'LOW' },
  { key: 'minor_stage_ft',    label: 'Minor',    sev: 'MODERATE' },
  { key: 'moderate_stage_ft', label: 'Moderate', sev: 'HIGH' },
  { key: 'major_stage_ft',    label: 'Major',    sev: 'CRITICAL' },
];

export default function StageGauge({ forecast, hour }) {
  const m = useMemo(() => buildScale(forecast, hour), [forecast, hour]);
  if (!m) return null;

  const { y, current, target, inScale, offScale, ticks, curColor, ci } = m;

  return (
    <figure style={{ margin: 0 }}>
      {/* Stage marks above the top of the scale are stated, not drawn — a
          17 ft gap can't be shown to scale without making the water
          invisible, but "17.4 ft below action" is the number that matters. */}
      {offScale && (
        <div style={{
          display: 'flex', alignItems: 'baseline', justifyContent: 'space-between',
          gap: 'var(--s2)', padding: '6px 10px', marginBottom: 'var(--s2)',
          background: 'var(--hull-hi)', borderRadius: 'var(--r1)',
          borderLeft: `2px solid ${SEVERITY_COLORS[offScale.sev]}`,
        }}>
          <span style={{
            fontFamily: 'var(--font-label)', fontSize: 11, fontWeight: 600,
            letterSpacing: '0.1em', textTransform: 'uppercase',
            color: SEVERITY_COLORS[offScale.sev],
          }}>
            {offScale.label} stage {offScale.ft.toFixed(1)} ft
          </span>
          <span className="num" style={{ fontSize: 11, color: 'var(--silt)' }}>
            {offScale.above.toFixed(1)} ft above now
          </span>
        </div>
      )}

      <svg
        viewBox={`0 0 ${VB_W} ${VB_H}`}
        width="100%"
        role="img"
        aria-label={
          `Stage gauge. Current ${current.ft.toFixed(2)} feet, ${current.severity}. ` +
          `Forecast at plus ${target.hour} hours ${target.ft.toFixed(2)} feet, ${target.severity}.` +
          (offScale ? ` ${offScale.label} stage is ${offScale.above.toFixed(1)} feet above current.` : '')
        }
      >
        <defs>
          <linearGradient id="fw-water" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={curColor} stopOpacity="0.60" />
            <stop offset="100%" stopColor={curColor} stopOpacity="0.18" />
          </linearGradient>
          <clipPath id="fw-plate">
            <rect x={PLATE_X} y={TOP} width={PLATE_W} height={BOTTOM - TOP} rx="3" />
          </clipPath>
        </defs>

        <rect
          x={PLATE_X} y={TOP} width={PLATE_W} height={BOTTOM - TOP} rx="3"
          fill="#0B1520" stroke="var(--rule)" strokeWidth="1"
        />

        {/* Graduations — real scale divisions, not texture */}
        <g clipPath="url(#fw-plate)">
          {ticks.map((t) => (
            <line
              key={t.ft}
              x1={PLATE_X} x2={PLATE_X + (t.major ? 13 : 7)}
              y1={y(t.ft)} y2={y(t.ft)}
              stroke="var(--rule)" strokeWidth="1"
            />
          ))}
        </g>

        {/* Confidence interval behind the water, so the waterline stays the
            sharpest edge. The height of this band is the uncertainty. */}
        {ci && (
          <g clipPath="url(#fw-plate)">
            <rect
              x={PLATE_X} width={PLATE_W}
              y={y(ci.high)} height={Math.max(1.5, y(ci.low) - y(ci.high))}
              fill="var(--signal)" opacity="0.16"
            />
          </g>
        )}

        {/* Water column */}
        <g clipPath="url(#fw-plate)">
          <rect
            x={PLATE_X} width={PLATE_W}
            y={y(current.ft)} height={Math.max(0, BOTTOM - y(current.ft))}
            fill="url(#fw-water)"
          />
          <line
            x1={PLATE_X} x2={PLATE_X + PLATE_W}
            y1={y(current.ft)} y2={y(current.ft)}
            stroke={curColor} strokeWidth="2.5"
          />
        </g>

        {/* Stage marks that fall inside the scale */}
        {inScale.map((t) => (
          <g key={t.label}>
            <line
              x1={PLATE_X} x2={VB_W - 10} y1={y(t.ft)} y2={y(t.ft)}
              stroke={SEVERITY_COLORS[t.sev]} strokeWidth="1"
              strokeDasharray="2 3" opacity="0.8"
            />
            <text
              x={LABEL_X} y={t.labelY}
              fontSize="10.5" fontFamily="var(--font-label)"
              fontWeight="600" letterSpacing="0.09em"
              fill={SEVERITY_COLORS[t.sev]}
            >
              {t.label.toUpperCase()}
            </text>
            <text
              x={VB_W - 10} y={t.labelY} textAnchor="end"
              fontSize="10.5" fontFamily="var(--font-data)" fill="var(--silt-dim)"
            >
              {t.ft.toFixed(1)}
            </text>
          </g>
        ))}

        {/* Off-scale chevron: something exists above the top of this scale */}
        {offScale && (
          <polygon
            points={`${PLATE_X + PLATE_W / 2},${TOP - 9} ${PLATE_X + PLATE_W / 2 - 6},${TOP - 2} ${PLATE_X + PLATE_W / 2 + 6},${TOP - 2}`}
            fill={SEVERITY_COLORS[offScale.sev]} opacity="0.85"
          />
        )}

        {/* Forecast level */}
        <line
          x1={PLATE_X} x2={VB_W - 10} y1={y(target.ft)} y2={y(target.ft)}
          stroke="var(--signal)" strokeWidth="1.5"
        />
        <polygon
          points={`${PLATE_X - 6},${y(target.ft) - 5} ${PLATE_X - 6},${y(target.ft) + 5} ${PLATE_X},${y(target.ft)}`}
          fill="var(--signal)"
        />
        <text
          x={LABEL_X} y={target.labelY}
          fontSize="11" fontFamily="var(--font-data)" fill="var(--signal)"
        >
          T+{target.hour}h {target.ft.toFixed(2)} ft
        </text>

        {/* Current level */}
        <text
          x={LABEL_X} y={current.labelY}
          fontSize="11" fontFamily="var(--font-data)" fill={curColor}
        >
          now {current.ft.toFixed(2)} ft
        </text>
      </svg>

      <figcaption style={{
        display: 'flex', justifyContent: 'space-between', alignItems: 'baseline',
        gap: 'var(--s3)', marginTop: 'var(--s2)',
      }}>
        <span className="eyebrow">Gage height vs. flood stage</span>
        {ci && (
          <span
            className="num"
            style={{ fontSize: 11, color: ci.adjusted ? 'var(--warn)' : 'var(--silt-dim)' }}
            title={ci.adjusted
              ? 'The quantile models crossed, or missed this forecast by more than a tenth of their own width, so the interval was widened to contain it. Treat the range as unreliable.'
              : '80% confidence interval for the forecast height'}
          >
            {ci.adjusted ? 'range unreliable ' : '80% CI '}
            {ci.low.toFixed(1)}–{ci.high.toFixed(1)} ft
          </span>
        )}
      </figcaption>
    </figure>
  );
}

function buildScale(forecast, hour) {
  if (!forecast?.hourly_forecast?.length) return null;

  const hours = forecast.hourly_forecast;
  // Default to the peak hour — the worst point in the window is what an
  // operator is deciding against, not an arbitrary horizon.
  const target =
    hours.find((h) => h.horizon_hours === hour) ||
    hours.find((h) => h.horizon_hours === forecast.peak_hour) ||
    hours[hours.length - 1];

  const cur = forecast.current_height_ft;
  if (!Number.isFinite(cur)) return null;

  const rawCi = target.confidence_interval_ft || {};
  const ci = Number.isFinite(rawCi.low) && Number.isFinite(rawCi.high)
    ? { low: rawCi.low, high: rawCi.high, adjusted: !!rawCi.adjusted }
    : null;

  const stages = STAGES
    .map(({ key, label, sev }) => ({ ft: forecast[key], label, sev }))
    .filter((t) => Number.isFinite(t.ft));

  // Scale from what's actually happening: water, the six predictions, and
  // the confidence band. A crossed-and-repaired interval can be enormous, so
  // it's allowed to stretch the scale by at most half the base span rather
  // than dictating it outright.
  const core = [cur, ...hours.map((h) => h.predicted_height_ft)].filter(Number.isFinite);
  let lo = Math.min(...core);
  let hi = Math.max(...core);
  const baseSpan = Math.max(hi - lo, 0.5);
  if (ci) {
    lo = Math.min(lo, Math.max(ci.low, lo - baseSpan * 1.5));
    hi = Math.max(hi, Math.min(ci.high, hi + baseSpan * 1.5));
  }

  // Pull in any stage mark close enough to sit on the same scale, so a gauge
  // approaching action stage shows the mark it's approaching.
  const span = Math.max(hi - lo, 0.5);
  for (const s of stages) {
    if (s.ft > hi && s.ft - hi <= span * 1.6) hi = s.ft;
    if (s.ft < lo && lo - s.ft <= span * 1.6) lo = s.ft;
  }

  if (hi - lo < 1) { const mid = (hi + lo) / 2; lo = mid - 0.5; hi = mid + 0.5; }
  const pad = (hi - lo) * 0.12;
  lo -= pad; hi += pad;

  const y = (ft) => BOTTOM - ((ft - lo) / (hi - lo)) * (BOTTOM - TOP);

  const inScale = stages.filter((s) => s.ft >= lo && s.ft <= hi);
  // The lowest stage still above the scale: the next thing that matters.
  const above = stages.filter((s) => s.ft > hi).sort((a, b) => a.ft - b.ft)[0];
  const offScale = above ? { ...above, above: above.ft - cur } : null;

  const step = Math.max(0.5, roundStep((hi - lo) / 22));
  const ticks = [];
  for (let f = Math.ceil(lo / step) * step; f <= hi; f += step) {
    ticks.push({ ft: +f.toFixed(3), major: Math.abs(f / (step * 5) - Math.round(f / (step * 5))) < 1e-6 });
  }

  // Labels are placed by value, then pushed apart so that two marks a foot
  // apart on a 30 ft scale don't print on top of each other (Minor 30.0 and
  // Action 29.0 collided into unreadable mush before this).
  const placed = layoutLabels([
    ...inScale.map((s) => ({ ref: s, y: y(s.ft) - 4 })),
    { ref: 'target', y: y(target.predicted_height_ft) + 12 },
    { ref: 'current', y: y(cur) + 12 },
  ]);
  for (const p of placed) {
    if (typeof p.ref === 'object') p.ref.labelY = p.y;   // stage marks
  }

  return {
    y, ticks, inScale, offScale, ci,
    curColor: forecast.threshold_confidence === 'unrated' ? UNRATED_COLOR
      : (SEVERITY_COLORS[forecast.current_severity] || 'var(--signal)'),
    current: {
      ft: cur,
      severity: forecast.current_severity,
      labelY: placed.find((p) => p.ref === 'current').y,
    },
    target: {
      hour: target.horizon_hours,
      ft: target.predicted_height_ft,
      severity: target.severity,
      labelY: placed.find((p) => p.ref === 'target').y,
    },
  };
}

/** Nudge overlapping labels apart, keeping them inside the figure. */
function layoutLabels(items) {
  const sorted = [...items].sort((a, b) => a.y - b.y);
  for (let i = 1; i < sorted.length; i++) {
    const gap = sorted[i].y - sorted[i - 1].y;
    if (gap < MIN_LABEL_GAP) sorted[i].y = sorted[i - 1].y + MIN_LABEL_GAP;
  }
  const overflow = sorted.length ? sorted[sorted.length - 1].y - (VB_H - 6) : 0;
  if (overflow > 0) for (const s of sorted) s.y -= overflow;
  for (const s of sorted) s.y = Math.max(TOP - 12, s.y);
  return sorted;
}

function roundStep(raw) {
  const pow = Math.pow(10, Math.floor(Math.log10(raw)));
  const n = raw / pow;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * pow;
}
