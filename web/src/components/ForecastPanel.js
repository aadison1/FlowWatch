import React from 'react';
import StageGauge from './StageGauge';
import { SEVERITY_COLORS, ALERT_STYLES, UNRATED_COLOR, NWS_CATEGORY, displaySeverity } from '../constants/severity';
import { centralDayTime, centralTime } from '../utils/localTime';

/**
 * Detail for one gauge.
 *
 * Ordered the way a duty officer reads it: what is the alert, can I trust
 * the sensor, where is the water against flood stage, what happens hour by
 * hour, and why does the model think so.
 *
 * The staff plate (StageGauge) replaced both the old area chart and the old
 * standalone "stage thresholds" list — it carries the same information in
 * one instrument instead of three stacked cards saying overlapping things.
 */
export default function ForecastPanel({ forecast, loading, error, selected, hour, fetchedAt, onRetry }) {
  if (!selected) return <Empty />;
  if (loading && !forecast) return <Centered><Spinner /></Centered>;
  if (error && !forecast) return <ErrorCard error={error} station={selected?.station_id} onRetry={onRetry} />;
  if (!forecast) return null;

  const alert = ALERT_STYLES[forecast.alert_level] || ALERT_STYLES.NORMAL;

  return (
    <div style={{ padding: '0 0 var(--s5)' }}>
      <StationHeader forecast={forecast} fetchedAt={fetchedAt} />
      {error && (
        // a refresh failed: keep the last forecast, but say how old it is
        <Section>
          <div role="status" style={{ fontSize: 12, color: 'var(--warn)', lineHeight: 1.5 }}>
            Could not refresh this forecast ({error.message}) — showing the one from{' '}
            {fetchedAt ? centralTime(fetchedAt) : 'earlier'}.{' '}
            {onRetry && <button onClick={onRetry} style={retryBtn}>Retry</button>}
          </div>
        </Section>
      )}

      <Section>
        <div style={{
          display: 'flex', alignItems: 'center', gap: 'var(--s3)',
          padding: 'var(--s3) var(--s4)',
          background: alert.bg,
          border: `1px solid ${alert.border}`,
          borderRadius: 'var(--r2)',
        }}>
          <span style={{ fontSize: 17 }} aria-hidden="true">{alert.icon}</span>
          <div>
            <div style={{
              fontFamily: 'var(--font-label)', fontSize: 13, fontWeight: 700,
              letterSpacing: '0.1em', color: alert.text,
            }}>
              {forecast.alert_level}
            </div>
            <div style={{ fontSize: 12, color: 'var(--silt)', marginTop: 2 }}>
              Peaks at <span className="num">{forecast.peak_height_ft}</span> ft
              {' '}<span className="num">{forecast.peak_hour}</span> h after the latest reading
              {forecast.alert_level === 'NOT_RATED' ? ' · no flood rating at this gauge'
                : <>{' · '}{forecast.peak_severity}{NWS_CATEGORY[forecast.peak_severity]
                    ? ` (${NWS_CATEGORY[forecast.peak_severity]})` : ''}</>}
            </div>
          </div>
        </div>
      </Section>

      <ReadingCheck check={forecast.reading_check} />
      <DataQualityNotice dq={forecast.data_quality} />
      <UpstreamWave forecast={forecast} />
      <NwsRiverForecast forecast={forecast} />

      <Section label="Stage gauge">
        <StageGauge forecast={forecast} hour={hour} />
      </Section>

      <Section label="Next six hours">
        <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--s1)' }}>
          {forecast.hourly_forecast?.map((h) => (
            <HourRow key={h.horizon_hours} hour={h}
                     thresholdConfidence={forecast.threshold_confidence}
                     hasAction={forecast.action_stage_ft != null}
                     withDay={(forecast.data_quality || {}).status !== 'OK'} />
          ))}
        </div>
      </Section>

      {forecast.shap_top_features?.length > 0 && (
        <Section label="Why the model says this">
          <SHAPPanel features={forecast.shap_top_features} />
        </Section>
      )}

      <HorizonReach forecast={forecast} />
      <ThresholdProvenance forecast={forecast} />
    </div>
  );
}

/* ─── Structure ──────────────────────────────────────────────────────── */

function Section({ label, children }) {
  return (
    <section style={{ padding: '0 var(--s4)', marginBottom: 'var(--s5)' }}>
      {label && (
        <h3 className="eyebrow" style={{ marginBottom: 'var(--s2)', fontWeight: 600 }}>
          {label}
        </h3>
      )}
      {children}
    </section>
  );
}

function StationHeader({ forecast, fetchedAt }) {
  const unrated = forecast.threshold_confidence === 'unrated';
  const color = unrated ? UNRATED_COLOR : (SEVERITY_COLORS[forecast.current_severity] || 'var(--silt)');
  return (
    <header style={{
      padding: 'var(--s4)',
      borderBottom: '1px solid var(--rule)',
      marginBottom: 'var(--s4)',
    }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 'var(--s2)' }}>
        <span className="num" style={{ fontSize: 17, fontWeight: 600, color: 'var(--datum)' }}>
          {forecast.station_id}
        </span>
        <span style={{
          width: 7, height: 7, borderRadius: '50%', background: color, flexShrink: 0,
        }} />
        <span style={{
          fontFamily: 'var(--font-label)', fontSize: 12, fontWeight: 600,
          letterSpacing: '0.08em', color,
        }}>
          {unrated ? 'NOT RATED' : forecast.current_severity}
        </span>
        {/* Said at the top, not only in the footnote under the SHAP list:
            an estimated stage is approximate, and the severity beside it is
            the first thing anyone reads. */}
        {forecast.threshold_confidence && forecast.threshold_confidence !== 'official' && (
          <span
            title={forecast.threshold_confidence === 'unrated'
              ? "No NWS flood stage exists here, and the stages estimated from this gauge's history span less than any NWS ladder in Texas, so no flood rating is given. The height forecast still stands."
              : "No NWS flood stage exists here; thresholds are estimated from this gauge's own history. Treat severity as approximate. Alerts page only on official-stage gauges by default."}
            style={{
              fontFamily: 'var(--font-label)', fontSize: 10, letterSpacing: '0.06em',
              color: 'var(--silt-dim)', border: '1px solid var(--rule)',
              borderRadius: 'var(--r1)', padding: '0 5px', marginLeft: 'auto',
            }}
          >
            {forecast.threshold_confidence === 'unrated' ? 'STAGES NOT RATED' : 'ESTIMATED STAGES'}
          </span>
        )}
      </div>
      <div style={{ fontSize: 13, color: 'var(--silt)', marginTop: 3 }}>
        {forecast.station_name || 'Texas stream gauge'}
      </div>
      {/* As of when: the reading the forecast starts from, and when this
          panel fetched it (it refreshes every 90 s while open). */}
      <div className="num" style={{ fontSize: 11, color: 'var(--silt-dim)', marginTop: 3 }}>
        {forecast.data_quality?.last_reading_utc && (
          <>Reading {centralDayTime(forecast.data_quality.last_reading_utc)}</>
        )}
        {fetchedAt && <> · updated {centralTime(fetchedAt)}</>}
      </div>
    </header>
  );
}

/* ─── NWS beside us ──────────────────────────────────────────────────── */

/**
 * NWS's own river forecast, where this gauge is an NWS forecast point and
 * one is current (scripts/81, API nws_river_forecast). FlowWatch sits beside
 * NWS, not in place of it: on 16 Oct 2026 NWS forecast the Pease River near
 * Vernon to crest at its moderate stage while this model, which has no
 * upstream gauge there, forecast a flat river. An EM should see both.
 */
export function NwsRiverForecast({ forecast }) {
  const n = forecast.nws_river_forecast;
  if (!n) return null;
  const higher = typeof forecast.peak_height_ft === 'number' && n.crest_ft > forecast.peak_height_ft + 0.5;
  return (
    <Section label="NWS river forecast">
      <div style={{
        padding: 'var(--s3) var(--s4)', border: '1px solid var(--rule)',
        borderLeft: `3px solid ${higher ? 'var(--warn)' : 'var(--rule)'}`, borderRadius: 'var(--r2)',
      }}>
        <div style={{ fontSize: 13 }}>
          {n.shape === 'steady'
            ? <>Steady near <span className="num">{n.crest_ft.toFixed(1)}</span> ft
                {n.until_utc ? <> through {centralDayTime(n.until_utc) || n.until_utc}</> : null}</>
            : <>{n.shape === 'falling' ? 'Crested' : 'Crest'} <span className="num">{n.crest_ft.toFixed(1)}</span> ft
                {' '}at {centralDayTime(n.crest_utc) || n.crest_utc}{n.shape === 'falling' ? ', falling' : null}</>}
          {n.crest_category ? <> · {n.crest_category}</> : null}
        </div>
        <p style={{ fontSize: 12, color: 'var(--silt)', marginTop: 5, lineHeight: 1.5 }}>
          Issued by NWS {centralDayTime(n.issued_utc) || n.issued_utc}.
          {higher
            ? <> Higher than this system's 6-hour peak ({forecast.peak_height_ft} ft): NWS routes water
                from upstream and uses forecast rainfall; NWS forecasts take precedence.</>
            : <> NWS forecasts take precedence.</>}
          {' '}<a href={n.url} target="_blank" rel="noreferrer" style={{ color: 'var(--silt)' }}>water.noaa.gov</a>
        </p>
      </div>
    </Section>
  );
}

/* ─── The reading against NWS ────────────────────────────────────────── */

/**
 * The gauge's reading against NWS's own forecast for the same time (API
 * reading_check). Rio Grande at Rio Grande Village, Oct 2026: a failed
 * sensor read 12.6 ft where NWS had 3 ft, and the system paged on it.
 */
export function ReadingCheck({ check }) {
  if (!check || check.status !== 'DISAGREES_WITH_NWS') return null;
  return (
    <Section>
      <div role="alert" style={{
        padding: 'var(--s3) var(--s4)', background: 'rgba(245,158,11,0.10)',
        border: '1px solid var(--warn)', borderLeft: '3px solid var(--warn)', borderRadius: 'var(--r2)',
      }}>
        <div style={{ fontFamily: 'var(--font-label)', fontSize: 12, fontWeight: 700,
                      letterSpacing: '0.1em', color: 'var(--warn)' }}>
          Check the gauge
        </div>
        <p style={{ fontSize: 12, color: 'var(--silt)', marginTop: 5, lineHeight: 1.5 }}>
          NWS's river forecast puts this river at <span className="num">{Number(check.nws_ft).toFixed(1)}</span> ft;
          the gauge reads <span className="num">{Number(check.reading_ft).toFixed(1)}</span> ft. A gap this
          size usually means a faulty sensor — and everything below is built on that reading.
          NWS forecasts take precedence.
        </p>
      </div>
    </Section>
  );
}

/* ─── Flood wave upstream ────────────────────────────────────────────── */

/**
 * The dispatcher pages on a flood wave upstream (scripts/33, on by default)
 * whatever this gauge's own forecast says — Kerr County 2025. Without this
 * an EM paged about Kerrville opened a panel reading NONE with nothing on
 * the screen saying why (dashboard review 2026-10-18).
 */
function UpstreamWave({ forecast }) {
  const w = forecast.upstream_wave;
  if (!w) return null;
  return (
    <Section>
      <div role="alert" style={{
        padding: 'var(--s3) var(--s4)', background: 'rgba(239,68,68,0.10)',
        border: '1px solid var(--bad)', borderLeft: '3px solid var(--bad)', borderRadius: 'var(--r2)',
      }}>
        <div style={{ fontFamily: 'var(--font-label)', fontSize: 12, fontWeight: 700,
                      letterSpacing: '0.1em', color: 'var(--bad)' }}>
          Flood wave upstream
        </div>
        <p style={{ fontSize: 12, color: 'var(--silt)', marginTop: 5, lineHeight: 1.5 }}>
          {w.upstream_name || w.upstream_id} is in moderate flooding
          ({Number(w.height_ft).toFixed(1)} ft, moderate stage {Number(w.moderate_stage_ft).toFixed(1)} ft)
          and rose {Number(w.rise_3h_ft).toFixed(1)} ft in 3 h
          {typeof w.est_travel_h === 'number' ? <>; water reaches here in roughly {w.est_travel_h.toFixed(1)} h (estimated)</> : null}.
          Alerts are sent on this even when the forecast below reads calm — the
          model has not seen floods this fast.
        </p>
      </div>
    </Section>
  );
}

/* ─── Gauge health ───────────────────────────────────────────────────── */

/**
 * Surfaces the API's data_quality block.
 *
 * A forecast computed from a gauge that stopped reporting hours ago looks
 * exactly like a healthy one unless something says otherwise — that is the
 * Hurricane Harvey failure, where the sensor died 13 hours before the peak.
 * OK and NOT_ASSESSED render nothing; anything else is worth the space.
 */
function DataQualityNotice({ dq }) {
  if (!dq || dq.status === 'OK' || dq.status === 'NOT_ASSESSED') return null;

  const critical = dq.gauge_dark_while_rising || dq.status === 'OUTAGE';
  const tone = critical ? 'var(--bad)' : 'var(--warn)';

  return (
    <Section>
      <div style={{
        padding: 'var(--s3) var(--s4)',
        background: critical ? 'rgba(239,68,68,0.10)' : 'rgba(245,158,11,0.10)',
        border: `1px solid ${tone}`,
        borderLeft: `3px solid ${tone}`,
        borderRadius: 'var(--r2)',
      }}>
        <div style={{
          fontFamily: 'var(--font-label)', fontSize: 12, fontWeight: 700,
          letterSpacing: '0.1em', color: tone,
        }}>
          {dq.gauge_dark_while_rising ? 'Gauge offline while water rising' : `Gauge ${dq.status}`}
        </div>
        <p style={{ fontSize: 12, color: 'var(--silt)', marginTop: 5, lineHeight: 1.5 }}>
          {dq.summary}
        </p>
        {dq.reading_age_minutes != null && (
          <p className="num" style={{ fontSize: 11, color: 'var(--silt-dim)', marginTop: 5 }}>
            Last reading {formatAge(dq.reading_age_minutes)} ago
          </p>
        )}
      </div>
    </Section>
  );
}

/** Rounded, but never "100%": the API caps at 99.9 and a forecast is never certain. */
export function confidenceLabel(pct) {
  return pct >= 99.5 ? '>99%' : `${Math.round(pct)}%`;
}

function formatAge(min) {
  if (min < 90) return `${Math.round(min)} min`;
  return `${(min / 60).toFixed(1)} h`;
}

/* ─── Hourly ─────────────────────────────────────────────────────────── */

function HourRow({ hour, thresholdConfidence, hasAction = true, withDay = false }) {
  const shown = displaySeverity(hour.severity, thresholdConfidence);
  const color = shown.rated ? (SEVERITY_COLORS[hour.severity] || 'var(--silt)') : UNRATED_COLOR;
  // depth is measured from the action stage; with none, the API's figure is
  // the height itself ("+1.9 ft vs action" for a river at 1.9 ft)
  const depth = hasAction ? hour.depth_above_action_ft : null;
  const above = typeof depth === 'number' && depth >= 0;
  const escalated = hour.severity_source === 'threshold-escalated';
  const pMod = hour.flood_probability ? hour.flood_probability.moderate : null;
  // Hybrid rule: the severity classifier called a flood above the height
  // forecast's class, and its call stands — mark it, it is a different kind
  // of evidence from the height.
  const clfEscalated = hour.severity_source === 'classifier-escalated';
  // Under the default rule severity is the flood class of the forecast
  // height. The severity classifier still runs; when it reads the hour
  // differently, say so rather than hide the disagreement.
  const disagrees = hour.severity_source === 'height-forecast'
    && hour.classifier_severity && hour.classifier_severity !== hour.severity;
  // Whether this gauge's own flood history supports a call this far ahead.
  // A creek that goes from quiet to HIGH in two hours cannot be forecast six
  // hours out from its level alone, however good the model — see docs 5d.
  const reach = hour.horizon_reliability || {};
  const limited = reach.status === 'LIMITED';

  return (
    <div style={{
      display: 'grid',
      gridTemplateColumns: '64px 1fr auto',
      alignItems: 'center',
      gap: 'var(--s3)',
      padding: 'var(--s2) var(--s3)',
      background: 'var(--hull)',
      borderLeft: `2px solid ${color}`,
      borderRadius: 'var(--r1)',
    }}>
      {/* +h counts from the newest reading (usually ~40 min old), so say
          which clock time that is — not a time after "now". */}
      <span className="num" style={{ fontSize: 12, color: 'var(--silt)', lineHeight: 1.25 }}>
        +{hour.horizon_hours}h
        {hour.valid_time && (
          <span style={{ display: 'block', fontSize: 10, color: 'var(--silt-dim)' }}>
            {withDay
              ? (centralDayTime(hour.valid_time) || '').replace(/ C[DS]T$/, '')
              : (centralTime(hour.valid_time) || '').replace(/ C[DS]T$/, '')}
          </span>
        )}
      </span>

      <div style={{ minWidth: 0 }}>
        <span className="num" style={{ fontSize: 14, fontWeight: 600, color: 'var(--datum)' }}>
          {hour.predicted_height_ft.toFixed(2)} ft
        </span>
        <span style={{ fontSize: 11, color: above ? 'var(--warn)' : 'var(--silt-dim)', marginLeft: 8,
                       whiteSpace: 'nowrap', display: 'inline-block' }}>
          {typeof depth === 'number'
            ? <><span className="num">{above ? '+' : ''}{depth.toFixed(1)}</span> ft vs action</>
            : 'no action stage'}
        </span>
        {/* The chance of reaching moderate flood stage this hour. Alerts are
            sent on this (at 20% by default), not on the most-likely class
            shown on the right — so a gauge can page while reading NONE, and
            this is why. Hidden when NWS defines no moderate stage. */}
        {typeof pMod === 'number' && pMod >= 0.005 && (
          <div
            className="num"
            title="Chance of reaching this gauge's moderate flood stage at this hour, from the calibrated height forecast. Alerts are sent when it reaches 20%."
            style={{ fontSize: 10, marginTop: 2,
                     color: pMod >= 0.2 ? 'var(--warn)' : 'var(--silt-dim)' }}
          >
            {Math.round(pMod * 100)}% chance of NWS moderate flooding
          </div>
        )}
      </div>

      <div style={{ textAlign: 'right' }}>
        <div style={{
          fontFamily: 'var(--font-label)', fontSize: 11, fontWeight: 700,
          letterSpacing: '0.08em', color,
          display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 5,
        }}>
          {/* An escalated call came from this station's flood stages, not
              from the classifier, which read it milder. Worth marking: it's
              a threshold decision, and on gauges without NWS stages the
              thresholds are estimates. */}
          {escalated && (
            <span
              title="Called from this gauge's flood stages — the model's classifier read it milder, and the more severe reading wins."
              style={{ color: 'var(--warn)', fontSize: 10, cursor: 'help' }}
            >
              ▲
            </span>
          )}
          {clfEscalated && (
            <span
              title="The severity classifier calls a flood here that the forecast height alone does not reach; the more severe call is shown."
              style={{ color: 'var(--warn)', fontSize: 10, cursor: 'help' }}
            >
              ▲
            </span>
          )}
          {disagrees && (
            <span
              title={`From the forecast height against this gauge's flood stages. The `
                + `severity classifier reads this hour as ${hour.classifier_severity}.`}
              style={{ color: 'var(--silt-dim)', fontSize: 10, cursor: 'help' }}
            >
              ◆
            </span>
          )}
          {shown.label}
        </div>
        {shown.rated && shown.nws && (
          <div style={{ fontSize: 9, color: 'var(--silt-dim)', letterSpacing: '0.04em', whiteSpace: 'nowrap' }}>{shown.nws}</div>
        )}
        <div
          className="num"
          title={limited ? reach.note : undefined}
          style={{
            fontSize: 10,
            color: limited ? 'var(--warn)' : 'var(--silt-dim)',
            cursor: limited ? 'help' : undefined,
          }}
        >
          {limited && <span style={{ marginRight: 3 }}>◔</span>}
          {confidenceLabel(hour.confidence_pct)} conf
        </div>
      </div>
    </div>
  );
}

/* ─── Explainability ─────────────────────────────────────────────────── */

function SHAPPanel({ features }) {
  // SHAP values are signed relative to the *predicted* class, not to flood
  // risk in general (a positive value on a NONE prediction means "this
  // supports no flooding," not "this raises risk") — bar color follows
  // supports_prediction, length follows |shap_value|.
  const max = Math.max(...features.map((f) => Math.abs(f.shap_value || 0)), 1e-6);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--s3)' }}>
      {features.map((f) => (
        <div key={f.feature}>
          <div style={{
            display: 'flex', justifyContent: 'space-between',
            alignItems: 'baseline', gap: 'var(--s2)', marginBottom: 4,
          }}>
            <span style={{ fontSize: 12, color: 'var(--datum)' }}>
              {f.description || f.feature}
            </span>
            <span className="num" style={{ fontSize: 11, color: 'var(--silt-dim)', flexShrink: 0 }}>
              {f.value != null ? Number(f.value).toFixed(2) : '—'}
            </span>
          </div>
          <div style={{ height: 3, background: 'var(--rule)', borderRadius: 2 }}>
            <div style={{
              width: `${(Math.abs(f.shap_value || 0) / max) * 100}%`,
              height: '100%',
              background: f.supports_prediction ? 'var(--good)' : 'var(--bad)',
              borderRadius: 2,
            }} />
          </div>
          <div style={{ fontSize: 11, color: 'var(--silt-dim)', marginTop: 4, lineHeight: 1.5 }}>
            {f.interpretation}
          </div>
        </div>
      ))}
    </div>
  );
}

/**
 * How far ahead this particular gauge can be forecast at all.
 *
 * Detection collapses with horizon at gauges whose rivers rise fast, and that
 * is physics rather than a model defect: statewide, gauges whose floods
 * arrive inside six hours fall from 0.99 detection at T+1h to 0.52 at T+6h,
 * while slower gauges hold 0.95 (scripts/31-32, docs 5d). White Rk Ck in
 * Dallas — the gauge behind 8 of the county's 9 real flood episodes — is one
 * of the fast ones. Rendering its 6-hour badge exactly like a slow Brazos
 * gauge's was the most misleading thing this dashboard did.
 */
function HorizonReach({ forecast }) {
  const max = forecast.max_reliable_horizon_h;
  if (max == null) return null;          // not enough flood history to judge
  const limited = (forecast.hourly_forecast || [])
    .filter((h) => (h.horizon_reliability || {}).status === 'LIMITED')
    .map((h) => h.horizon_hours);
  if (!limited.length) return null;      // every horizon supported, say nothing

  return (
    <Section>
      <div style={{
        fontSize: 11, color: 'var(--silt-dim)', lineHeight: 1.6,
        paddingTop: 'var(--s3)', borderTop: '1px solid var(--rule)',
      }}>
        <span style={{ color: 'var(--warn)' }}>
          Reliable to +{max}h at this gauge
        </span>
        {' · '}
        This river typically rises faster than a {Math.min(...limited)}-hour
        forecast can see. Past floods here mostly arrived with less warning
        than that, so the {limited.map((h) => `+${h}h`).join(' and ')} rows are
        shown at reduced confidence — treat them as a watch signal, not a
        forecast.
      </div>
    </Section>
  );
}

/**
 * Where this station's flood stages came from. About 430 of 800 stations
 * have no NWS-designated stage and use thresholds estimated from their own
 * history (scripts/11). Scored against real stages at NWS gauges, those
 * estimates catch roughly 6 in 10 real HIGH+ hours and about 1 in 4 of
 * their HIGH+ calls is right (scripts/26) — errors run both ways. Saying so
 * is the difference between an estimate and an NWS-grade alert.
 */
function ThresholdProvenance({ forecast }) {
  const official = forecast.threshold_confidence === 'official';
  return (
    <Section>
      <div style={{
        fontSize: 11, color: 'var(--silt-dim)', lineHeight: 1.6,
        paddingTop: 'var(--s3)', borderTop: '1px solid var(--rule)',
      }}>
        <span style={{ color: official ? 'var(--good)' : 'var(--warn)' }}>
          {official ? 'Official NWS flood stages'
            : forecast.threshold_confidence === 'unrated' ? 'Flood stages not rated' : 'Estimated flood stages'}
        </span>
        {' · '}
        {official
          ? 'Thresholds are NWS-designated for this gauge.'
          : forecast.threshold_confidence === 'unrated'
            ? 'No NWS stage exists here, and the stages estimated from this gauge’s history span less than any NWS flood ladder in Texas (1.5 ft) — too narrow to mean flooding. The height forecast stands; the severity does not.'
            : 'No NWS stage exists here. Thresholds are estimated from this gauge’s own history, calibrated against NWS gauges, and can sit too high or too low — treat severity here as approximate.'}
      </div>
    </Section>
  );
}

/* ─── States ─────────────────────────────────────────────────────────── */

function Centered({ children }) {
  return (
    <div style={{
      flex: 1, display: 'flex', alignItems: 'center',
      justifyContent: 'center', padding: 'var(--s7)',
    }}>
      {children}
    </div>
  );
}

function Empty() {
  return (
    <div style={{ padding: 'var(--s7) var(--s5)', textAlign: 'center' }}>
      <div className="eyebrow" style={{ marginBottom: 'var(--s2)' }}>No gauge selected</div>
      <p style={{ fontSize: 13, color: 'var(--silt)', lineHeight: 1.6 }}>
        Pick a gauge on the map to see its height against flood stage and the
        next six hours.
      </p>
    </div>
  );
}

function ErrorCard({ error, station, onRetry }) {
  // A refusal the API explained is not a fault — 41 Texas gauges report
  // water-surface elevation rather than stage above a local datum, are
  // excluded from the model's training set, and get a 422 saying so. Painting
  // that in alarm red under "Forecast unavailable" reads as a broken service
  // rather than a deliberate, correct decision not to guess.
  const detail = typeof error === 'string' ? error : error?.message;
  const explained = typeof error === 'object' && error?.explained;
  const tone = explained
    ? { bg: 'rgba(245,158,11,0.10)', border: 'var(--warn)', text: 'var(--warn)',
        title: 'No forecast for this gauge' }
    : { bg: 'rgba(239,68,68,0.10)', border: 'var(--bad)', text: 'var(--bad)',
        title: 'Forecast unavailable' };

  return (
    <div style={{ padding: 'var(--s4)' }}>
      <div style={{
        padding: 'var(--s4)',
        background: tone.bg,
        border: `1px solid ${tone.border}`,
        borderRadius: 'var(--r2)',
      }}>
        <div style={{
          fontFamily: 'var(--font-label)', fontSize: 12, fontWeight: 700,
          letterSpacing: '0.1em', color: tone.text,
        }}>
          {tone.title}
        </div>
        <p style={{ fontSize: 12, color: 'var(--silt)', marginTop: 6, lineHeight: 1.5 }}>
          {!explained && station ? `Gauge ${station} did not return a forecast. ` : ''}
          {detail}
        </p>
        <p style={{ fontSize: 12, color: 'var(--silt-dim)', marginTop: 6 }}>
          {explained
            ? 'Its current reading is still shown on the map; only the model forecast is withheld.'
            : error?.status === 429
              ? 'Too many requests from this address — wait a minute.'
              : 'The gauge or the forecast service did not answer.'}
          {!explained && onRetry && <> <button onClick={onRetry} style={retryBtn}>Retry</button></>}
        </p>
      </div>
    </div>
  );
}

const retryBtn = {
  background: 'transparent', border: '1px solid var(--rule)', borderRadius: 'var(--r1)',
  color: 'var(--datum)', fontSize: 11, padding: '1px 8px', cursor: 'pointer',
};

function Spinner() {
  return (
    <>
      <style>{`@keyframes fw-spin { to { transform: rotate(360deg) } }`}</style>
      <div
        role="status"
        aria-label="Loading forecast"
        style={{
          width: 22, height: 22, borderRadius: '50%',
          border: '2px solid var(--rule)',
          borderTopColor: 'var(--signal)',
          animation: 'fw-spin 0.8s linear infinite',
        }}
      />
    </>
  );
}
