import React, { useState, useEffect, useCallback, useMemo } from 'react';
import TexasMap from './components/TexasMap';
import ForecastPanel from './components/ForecastPanel';
import AlertBanner from './components/AlertBanner';
import { centralTime } from './utils/localTime';
import StationSearch from './components/StationSearch';
import CountyPanel from './components/CountyPanel';
import TimeSlider from './components/TimeSlider';
import { useForecast } from './hooks/useForecast';
import { useStations } from './hooks/useStations';
import { useSeverityCurrent } from './hooks/useSeverityCurrent';
import { useStatewideForecast } from './hooks/useStatewideForecast';
import { useIsMobile } from './hooks/useIsMobile';
import { useCounties } from './hooks/useCounties';
import { useHealth } from './hooks/useHealth';
import { SEVERITY_COLORS, SEVERITY_ORDER, NO_DATA_COLOR, UNRATED_COLOR, NWS_CATEGORY } from './constants/severity';

// `??`, not `||`: a build served by the API itself (scripts/48) sets this to
// the empty string, meaning "same origin", which `||` would discard.
const API_BASE = process.env.REACT_APP_API_URL ?? 'http://localhost:8001';

export default function App() {
  const [selectedStation, setSelectedStation] = useState(null);
  const [alertBanner, setAlertBanner] = useState(null);
  const [searchOpen, setSearchOpen] = useState(false);
  const [countyOpen, setCountyOpen] = useState(false);
  const [selectedFips, setSelectedFips] = useState(null);
  const [activeHour, setActiveHour] = useState(0);
  const [sliderPlaying, setSliderPlaying] = useState(false);

  const { stations, loading: stationsLoading } = useStations(API_BASE);
  const { severityData } = useSeverityCurrent(API_BASE);
  const { statewideData } = useStatewideForecast(API_BASE);
  const { health, connected } = useHealth(API_BASE);
  const { counties } = useCounties(statewideData);
  // the median reading time across the sweep: what "T+2h" counts from
  const typicalReadingUtc = useMemo(() => {
    const ts = Object.values(statewideData?.stations || {})
      .map((v) => v.reading_utc).filter(Boolean).sort();
    return ts.length ? ts[Math.floor(ts.length / 2)] : null;
  }, [statewideData]);
  const { forecast, loading: forecastLoading, error: forecastError, fetchedAt, retry } =
    useForecast(API_BASE, selectedStation);

  // Show alert when a high-severity station is selected
  // Cleared with the forecast: it used to return early on null, so the banner
  // outlived the closed drawer and kept naming gauge A after B's fetch failed.
  useEffect(() => {
    const level = forecast?.alert_level;
    if (forecast && (level === 'WARNING' || level === 'EMERGENCY')) {
      setAlertBanner({
        level,
        station: forecast.station_id,
        stationName: forecast.station_name,
        severity: forecast.peak_severity,
        hour: forecast.peak_hour,
        estimated: forecast.threshold_confidence !== 'official',
      });
    } else {
      setAlertBanner(null);
    }
  }, [forecast]);

  const handleStationSelect = useCallback((station) => {
    setSelectedStation(station);
    setSearchOpen(false);
    setCountyOpen(false);
  }, []);

  const closeDrawer = useCallback(() => setSelectedStation(null), []);
  const isMobile = useIsMobile();

  return (
    // drawer-open slides Leaflet's right-hand controls (zoom) clear of the
    // forecast drawer, which sits below them on desktop and was printing
    // the zoom buttons over its confidence column.
    <div className={selectedStation && !isMobile ? 'drawer-open' : undefined}
         style={{ display: 'flex', flexDirection: 'column', height: '100vh' }}>
      <Header
        severityData={severityData}
        statewideData={statewideData}
        isMobile={isMobile}
        health={health}
        connected={connected}
      />

      {alertBanner && (
        <AlertBanner
          {...alertBanner}
          onDismiss={() => setAlertBanner(null)}
        />
      )}

      {/* Map is the dominant full-viewport surface — no permanent sidebar.
          Search and forecast detail are both floating overlays that only
          appear on demand (a "jump to" control and a dismissible drawer),
          matching a pan/zoom-first, not search-first, interaction model. */}
      <div style={{ flex: 1, position: 'relative', overflow: 'hidden' }}>
        <TexasMap
          stations={stations}
          selectedStation={selectedStation}
          onStationSelect={handleStationSelect}
          severityData={severityData}
          statewideData={statewideData}
          activeHour={activeHour}
          isMobile={isMobile}
        />

        <MapLegend isMobile={isMobile} />

        <TimeSlider
          hour={activeHour}
          onHourChange={setActiveHour}
          playing={sliderPlaying}
          onPlayToggle={() => setSliderPlaying((p) => !p)}
          stale={!!statewideData?.stale}
          ageSeconds={statewideData?.age_seconds}
          generatedUtc={statewideData?.generated_utc}
          readingUtc={typicalReadingUtc}
          isMobile={isMobile}
          offline={!connected}
        />

        {/* On a phone the drawer is the whole screen, so the search toggle
            would be a floating button on top of the forecast it just
            opened — it sat over the station ID. Desktop keeps it: there
            the drawer is a 380px panel and the map is still visible. */}
        {!(isMobile && selectedStation) && (
          <CountyToggle
            open={countyOpen}
            onToggle={() => { setCountyOpen(o => !o); setSearchOpen(false); }}
            label={selectedFips
              ? (counties.find(c => c.fips === selectedFips)?.name || 'County')
              : 'Counties'}
          >
            <CountyPanel
              counties={counties}
              selectedFips={selectedFips}
              onSelectCounty={setSelectedFips}
              onStationSelect={handleStationSelect}
              isMobile={isMobile}
            />
          </CountyToggle>
        )}

        {!(isMobile && selectedStation) && (
          <SearchToggle
            open={searchOpen}
            onToggle={() => { setSearchOpen(o => !o); setCountyOpen(false); }}
            stationsLoading={stationsLoading}
          >
            <StationSearch
              stations={stations}
              onSelect={handleStationSelect}
              selected={selectedStation}
            />
          </SearchToggle>
        )}

        <ForecastDrawer open={!!selectedStation} onClose={closeDrawer} isMobile={isMobile}>
          <ForecastPanel
            forecast={forecast}
            loading={forecastLoading}
            error={forecastError}
            fetchedAt={fetchedAt}
            onRetry={retry}
            selected={selectedStation}
            hour={Math.round(activeHour)}
          />
        </ForecastDrawer>
      </div>
    </div>
  );
}

/**
 * Sits beside the search control. Deliberately a peer of search rather than a
 * mode: an EM opens "my county" the same way they'd open "find a gauge".
 */
function CountyToggle({ open, onToggle, label, children }) {
  return (
    <div style={{ position: 'absolute', top: 16, left: 150, zIndex: 900 }}>
      <button onClick={onToggle} style={toggleButtonStyle}>
        ⬓ {label}
      </button>
      {open && (
        <div style={{
          marginTop: 8, background: 'rgba(15, 25, 38, 0.97)',
          border: '1px solid var(--rule)', borderRadius: 10,
          padding: 'var(--s3)', backdropFilter: 'blur(8px)',
        }}>
          {children}
        </div>
      )}
    </div>
  );
}

const toggleButtonStyle = {
  background: 'rgba(15, 25, 38, 0.92)',
  border: '1px solid var(--rule)',
  borderRadius: 10,
  padding: '10px 14px',
  color: 'var(--datum)',
  fontSize: 13,
  cursor: 'pointer',
};

function SearchToggle({ open, onToggle, stationsLoading, children }) {
  return (
    <div style={{ position: 'absolute', top: 16, left: 16, zIndex: 900 }}>
      <button
        onClick={onToggle}
        style={{
          background: 'rgba(15, 25, 38, 0.92)',
          border: '1px solid var(--rule)',
          borderRadius: 10,
          padding: '10px 14px',
          color: 'var(--datum)',
          fontSize: 13,
          cursor: 'pointer',
          backdropFilter: 'blur(8px)',
          display: 'flex',
          alignItems: 'center',
          gap: 8,
        }}
      >
        🔍 {open ? 'Close search' : 'Find a gauge'}
      </button>
      {open && (
        <div style={{
          marginTop: 8,
          width: 340,
          maxHeight: 'calc(100vh - 160px)',
          overflowY: 'auto',
          background: 'rgba(15, 25, 38, 0.97)',
          border: '1px solid var(--rule)',
          borderRadius: 10,
          backdropFilter: 'blur(8px)',
          boxShadow: 'var(--shadow-panel)',
        }}>
          {stationsLoading ? (
            <div style={{ padding: 16, fontSize: 12, color: 'var(--silt-dim)' }}>Loading stations…</div>
          ) : children}
        </div>
      )}
    </div>
  );
}

function ForecastDrawer({ open, onClose, isMobile, children }) {
  return (
    <div style={{
      position: 'absolute',
      top: 0,
      right: 0,
      bottom: 0,
      // Full width on a phone. 90vw left a ~40px strip of live map down the
      // left edge — too narrow to read or tap, wide enough to leak the time
      // slider out from behind the drawer and look like a rendering fault.
      width: isMobile ? '100%' : 380,
      maxWidth: '100%',
      background: 'var(--hull)',
      borderLeft: '1px solid var(--rule)',
      boxShadow: open ? 'var(--shadow-panel)' : 'none',
      transform: open ? 'translateX(0)' : 'translateX(100%)',
      transition: 'transform 0.25s ease',
      display: 'flex',
      flexDirection: 'column',
      overflow: 'hidden',
      // Above Leaflet's own control pane (1000) on a phone, where the drawer
      // covers the whole map: the attribution control otherwise printed
      // itself across the bottom of the forecast. On desktop it stays below,
      // so map controls keep working next to the open panel.
      zIndex: isMobile ? 1100 : 800,
    }}>
      <div style={{
        display: 'flex', justifyContent: 'flex-end', padding: '8px 10px',
        borderBottom: '1px solid var(--rule)', flexShrink: 0,
      }}>
        <button
          onClick={onClose}
          aria-label="Close forecast panel"
          style={{
            background: 'none', border: 'none', color: 'var(--silt)',
            fontSize: 18, cursor: 'pointer', padding: '2px 8px',
          }}
        >
          ✕
        </button>
      </div>
      <div style={{ flex: 1, overflowY: 'auto' }}>
        {children}
      </div>
    </div>
  );
}

function Header({ severityData, statewideData, isMobile, health, connected }) {
  const [time, setTime] = useState(new Date());
  useEffect(() => {
    const t = setInterval(() => setTime(new Date()), 1000);
    return () => clearInterval(t);
  }, []);

  // Mobile: a single compact row. The full title/subtitle/badge/date/
  // freshness combo was built for desktop width and just wraps into an
  // ugly 4-line stack on a phone — cut to mark + name + status, the
  // minimum needed to confirm "this is FlowWatch and it's live."
  if (isMobile) {
    return (
      <header style={headerShell}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--s2)' }}>
          <Mark size={24} />
          <span style={wordmark}>FlowWatch</span>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--s3)' }}>
          <MapFreshness severityData={severityData} statewideData={statewideData} compact />
          <StatusDot connected={connected} compact />
        </div>
      </header>
    );
  }

  return (
    <header style={headerShell}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--s3)' }}>
        <Mark size={28} />
        <div>
          <div style={wordmark}>FlowWatch</div>
          <div style={{ fontSize: 11, color: 'var(--silt-dim)', marginTop: 1 }}>
            Texas flash flood forecast · 6 hours ahead, per gauge
          </div>
        </div>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--s5)' }}>
        <ModelBadge health={health} />
        <MapFreshness severityData={severityData} statewideData={statewideData} />
        <span className="num" style={{ fontSize: 12, color: 'var(--silt-dim)' }}>
          {centralTime(time, { seconds: true })} · {time.toISOString().slice(11, 16)} UTC
        </span>
        <StatusDot connected={connected} />
      </div>
    </header>
  );
}

const headerShell = {
  background: 'var(--hull)',
  borderBottom: '1px solid var(--rule)',
  padding: 'var(--s3) var(--s4)',
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'space-between',
  flexShrink: 0,
};

const wordmark = {
  fontFamily: 'var(--font-label)',
  fontSize: 16,
  fontWeight: 700,
  letterSpacing: '0.06em',
  textTransform: 'uppercase',
  color: 'var(--datum)',
};

/**
 * The mark is a miniature staff plate — the same instrument the forecast
 * panel draws at full size. A generic wave emoji said "weather app"; this
 * says "gauge reading," which is what the product actually is.
 */
function Mark({ size }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">
      <rect x="7" y="2" width="10" height="20" rx="2"
            fill="#0B1520" stroke="var(--rule)" />
      <rect x="7" y="13" width="10" height="9" rx="2" fill="var(--signal)" opacity="0.35" />
      <line x1="7" y1="13" x2="17" y2="13" stroke="var(--signal)" strokeWidth="1.6" />
      {[5, 8, 17, 20].map((y) => (
        <line key={y} x1="7" y1={y} x2="11" y2={y} stroke="var(--silt-dim)" strokeWidth="1" />
      ))}
    </svg>
  );
}

/**
 * Reports the OLDER of the map's two layers.
 *
 * Hour 0 colouring comes from /severity/current, which is cheap and fresh.
 * Hours 1-6 come from the cached statewide forecast sweep, whose full refresh
 * over 800 live stations can take longer than its own 15-minute interval — so
 * a freshly started API genuinely serves an old forecast layer for a while.
 * This used to read only the fresh one and announced "Map updated just now"
 * while the slider, two inches below, said "1d ago". Reporting the worse of
 * the two is the only version of this that is true at both ends of the
 * slider.
 */
function MapFreshness({ severityData, statewideData, compact }) {
  const [, forceTick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => forceTick(x => x + 1), 30000);
    return () => clearInterval(t);
  }, []);

  const ages = [];
  if (severityData?.generated_utc) {
    ages.push((Date.now() - new Date(severityData.generated_utc).getTime()) / 60000);
  }
  if (statewideData?.age_seconds != null) ages.push(statewideData.age_seconds / 60);
  if (!ages.length) return null;

  const ageMin = Math.max(0, Math.round(Math.max(...ages)));
  const stale = ageMin > 30;
  const ageText = ageMin < 1 ? 'just now'
    : ageMin < 90 ? `${ageMin}m ago`
    : ageMin < 60 * 48 ? `${Math.round(ageMin / 60)}h ago`
    : `${Math.round(ageMin / 1440)}d ago`;

  return (
    <div
      style={{ fontSize: 11, color: stale ? 'var(--warn)' : 'var(--silt-dim)' }}
      title="Oldest of the map's two layers: live severity for hour 0, and the periodic statewide sweep for hours 1-6. Clicking a gauge always fetches its live, current-moment forecast."
    >
      {stale && '⚠ '}{compact ? ageText : `Map updated ${ageText}`}
    </div>
  );
}

/**
 * States what model is actually loaded, from /health.
 *
 * This used to read "XGBoost + LSTM · F1 0.87" as a hardcoded string. The
 * v4 bundle has lstm_trained: false — there is no LSTM in it — so the app
 * was claiming an ensemble it doesn't have, in the one place a technical
 * reader would look first. It now reports what the server says, and renders
 * nothing at all when it can't confirm.
 */
function ModelBadge({ health }) {
  if (!health?.model_loaded) return null;

  const family = String(health.model_type || '').split('_')[0] || 'Model';

  // What the system delivers, not how a component scores: the dispatcher's
  // default stream on unseen time — floods paged an hour ahead, median lead,
  // false alarm rate (scripts/47 --combined). It used to show the severity
  // classifier's HIGH F1, which stopped setting displayed severity in v8,
  // and could fall back to scripts/20's figures, which read ~0.1 F1 high.
  // Without the measured record it shows the model family alone.
  const a = health.alert_validation;
  const have = typeof a?.warned_1h_before === 'number';
  const live = typeof a?.live_operation?.central?.warned_1h_before === 'number' ? a.live_operation : null;
  const pct = (x) => `${Math.round(100 * x)}%`;

  return (
    <span
      title={
        `${health.model_type} · ${health.stations_with_stages} stations` +
        (health.mean_height_mae_ft ? ` · height MAE ${health.mean_height_mae_ft} ft` : '') +
        (have ? `\nAlerts ${a.rule}: ${pct(a.warned_1h_before)} of ${a.floods} floods paged ≥ 1 h ahead, ` +
                `median lead ${a.median_lead_h} h, ${pct(a.false_alarm_rate)} of pages false alarms` +
                `\nMeasured by: ${a.method}` +
                (live ? `\nLive operation (readings ~${live.data_age_min ?? Math.round(60 * (live.delay_h.central - 0.5))} min old when it decides): ` +
                        `${pct(live.central.warned_1h_before)} paged ≥ 1 h ahead, ${pct(live.central.warned_before_onset)} ` +
                        `before onset, median lead ${live.central.median_lead_h} h` +
                        (typeof live.false_alarm_rate === 'number'
                          ? `, ${(100 * live.false_alarm_rate).toFixed(1)}% of pages false`
                          : Array.isArray(live.false_alarm_rate_estimate)
                            ? `, ${pct(live.false_alarm_rate_estimate[0])}–${pct(live.false_alarm_rate_estimate[1])} of pages false (estimate)`
                            : '') : '')
              : '')
      }
      style={{
        display: 'inline-flex', alignItems: 'center', gap: 'var(--s2)',
        border: '1px solid var(--rule)', borderRadius: 'var(--r1)',
        padding: '3px 10px', fontSize: 11, color: 'var(--silt)',
        background: 'var(--hull-hi)',
      }}
    >
      <span style={{ fontFamily: 'var(--font-label)', letterSpacing: '0.08em' }}>
        {family.toUpperCase()}
      </span>
      {have && (
        <span className="num" style={{ color: 'var(--silt-dim)' }}>
          {/* Live, the newest USGS reading is ~40 min old when the system
              decides, so what an EM receives is the live figure — measured by
              replaying every unseen flood through the live code (docs §5x) —
              not the backtest's. Both are shown; the live one first. */}
          {live
            ? <>{pct(live.central.warned_1h_before)} of floods paged ≥1 h ahead live ({pct(a.warned_1h_before)} with instant data)</>
            : <>{pct(a.warned_1h_before)} of floods paged ≥1 h ahead</>}
          {' · '}{live && typeof live.false_alarm_rate === 'number'
            ? <>{(100 * live.false_alarm_rate).toFixed(1)}% false</>
            : live && Array.isArray(live.false_alarm_rate_estimate)
              ? <>{pct(live.false_alarm_rate_estimate[0])}–{pct(live.false_alarm_rate_estimate[1])} false</>
              : <>{pct(a.false_alarm_rate)} false</>}
          <span style={{ opacity: 0.7 }}> · unseen time</span>
        </span>
      )}
    </span>
  );
}

function StatusDot({ connected, compact }) {
  const label = connected ? 'Live' : 'Service offline';
  return (
    <div
      style={{ display: 'flex', alignItems: 'center', gap: 'var(--s2)' }}
      title={compact ? label : undefined}
    >
      <span style={{
        width: 7, height: 7, borderRadius: '50%',
        background: connected ? 'var(--good)' : 'var(--bad)',
        boxShadow: connected ? '0 0 7px var(--good)' : 'none',
        flexShrink: 0,
      }} />
      {/* offline is said in words even on a phone: a red dot alone is
          missed, and the map keeps showing its last data */}
      {(!compact || !connected) && (
        <span role={connected ? undefined : 'alert'}
              style={{ fontSize: 11, color: connected ? 'var(--silt-dim)' : 'var(--bad)' }}>
          {compact && !connected ? 'Offline' : label}
        </span>
      )}
    </div>
  );
}

function MapLegend({ isMobile }) {
  const [open, setOpen] = useState(!isMobile);
  // Each class with its NWS meaning: FlowWatch's MODERATE is NWS minor
  // flooding, HIGH is NWS moderate (constants/severity.js NWS_CATEGORY).
  const items = SEVERITY_ORDER.map((key) => ({
    label: `${key.charAt(0) + key.slice(1).toLowerCase()} · ${NWS_CATEGORY[key]}`,
    color: SEVERITY_COLORS[key],
  }));
  items.push({ label: 'Stages not rated', color: UNRATED_COLOR });
  items.push({ label: 'Not reporting / no gauge', color: NO_DATA_COLOR });
  // The ring is what pages (scripts/33's rule): an official gauge with >= 20%
  // chance of NWS moderate flooding within its reliable horizon, or a flood
  // wave seen upstream.
  items.push({ label: 'Would page now', color: 'transparent', ring: '#F59E0B' });

  // Desktop has vertical room for the full legend sitting above the time
  // slider. On mobile the slider already claims the bottom strip, so the
  // legend collapses to a small tap-to-expand swatch instead of permanently
  // overlapping/getting clipped behind the slider.
  if (isMobile && !open) {
    return (
      <button
        onClick={() => setOpen(true)}
        aria-label="Show flood severity legend"
        style={{
          position: 'absolute',
          top: 12,
          right: 12,
          background: 'rgba(15, 25, 38, 0.92)',
          border: '1px solid var(--rule)',
          borderRadius: 10,
          padding: '8px 10px',
          backdropFilter: 'blur(8px)',
          zIndex: 700,
          display: 'flex',
          gap: 4,
          cursor: 'pointer',
        }}
      >
        {items.slice(0, 5).map(({ label, color }) => (
          <div key={label} style={{ width: 9, height: 9, borderRadius: '50%', background: color }} />
        ))}
      </button>
    );
  }

  return (
    <div style={{
      position: 'absolute',
      top: isMobile ? 12 : undefined,
      bottom: isMobile ? undefined : 92,
      right: isMobile ? 12 : 16,
      background: 'rgba(15, 25, 38, 0.92)',
      border: '1px solid var(--rule)',
      borderRadius: 10,
      padding: '12px 16px',
      backdropFilter: 'blur(8px)',
      zIndex: 700,
    }}>
      <div style={{
        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        marginBottom: 8, gap: 16,
      }}>
        <div style={{ fontSize: 11, color: 'var(--silt)', fontWeight: 600, letterSpacing: '0.5px' }}>
          FLOOD SEVERITY
        </div>
        {isMobile && (
          <button
            onClick={() => setOpen(false)}
            aria-label="Hide legend"
            style={{ background: 'none', border: 'none', color: 'var(--silt-dim)', fontSize: 13, cursor: 'pointer', padding: 0 }}
          >
            ✕
          </button>
        )}
      </div>
      {items.map(({ label, color, ring }) => (
        <div key={label} style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 5 }}>
          <div style={{ width: 10, height: 10, borderRadius: '50%', background: color, flexShrink: 0,
                        boxSizing: 'border-box', border: ring ? `2px solid ${ring}` : undefined }} />
          <span style={{ fontSize: 12, color: 'var(--silt)' }}>{label}</span>
        </div>
      ))}
    </div>
  );
}
