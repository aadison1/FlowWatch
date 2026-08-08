import React, { useState, useEffect, useCallback } from 'react';
import TexasMap from './components/TexasMap';
import ForecastPanel from './components/ForecastPanel';
import AlertBanner from './components/AlertBanner';
import StationSearch from './components/StationSearch';
import TimeSlider from './components/TimeSlider';
import { useForecast } from './hooks/useForecast';
import { useStations } from './hooks/useStations';
import { useSeverityCurrent } from './hooks/useSeverityCurrent';
import { useStatewideForecast } from './hooks/useStatewideForecast';
import { useIsMobile } from './hooks/useIsMobile';
import { SEVERITY_COLORS, SEVERITY_ORDER, NO_DATA_COLOR } from './constants/severity';

const API_BASE = process.env.REACT_APP_API_URL || 'http://localhost:8001';

export default function App() {
  const [selectedStation, setSelectedStation] = useState(null);
  const [alertBanner, setAlertBanner] = useState(null);
  const [searchOpen, setSearchOpen] = useState(false);
  const [activeHour, setActiveHour] = useState(0);
  const [sliderPlaying, setSliderPlaying] = useState(false);

  const { stations, loading: stationsLoading } = useStations(API_BASE);
  const { severityData } = useSeverityCurrent(API_BASE);
  const { statewideData } = useStatewideForecast(API_BASE);
  const { forecast, loading: forecastLoading, error: forecastError } =
    useForecast(API_BASE, selectedStation);

  // Show alert when a high-severity station is selected
  useEffect(() => {
    if (!forecast) return;
    const level = forecast.alert_level;
    if (level === 'WARNING' || level === 'EMERGENCY') {
      setAlertBanner({
        level,
        station: forecast.station_id,
        severity: forecast.peak_severity,
        hour: forecast.peak_hour,
      });
    } else {
      setAlertBanner(null);
    }
  }, [forecast]);

  const handleStationSelect = useCallback((station) => {
    setSelectedStation(station);
    setSearchOpen(false);
  }, []);

  const closeDrawer = useCallback(() => setSelectedStation(null), []);
  const isMobile = useIsMobile();

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100vh' }}>
      <Header severityData={severityData} isMobile={isMobile} />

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
          isMobile={isMobile}
        />

        <SearchToggle
          open={searchOpen}
          onToggle={() => setSearchOpen(o => !o)}
          stationsLoading={stationsLoading}
        >
          <StationSearch
            stations={stations}
            onSelect={handleStationSelect}
            selected={selectedStation}
          />
        </SearchToggle>

        <ForecastDrawer open={!!selectedStation} onClose={closeDrawer}>
          <ForecastPanel
            forecast={forecast}
            loading={forecastLoading}
            error={forecastError}
            selected={selectedStation}
          />
        </ForecastDrawer>
      </div>
    </div>
  );
}

function SearchToggle({ open, onToggle, stationsLoading, children }) {
  return (
    <div style={{ position: 'absolute', top: 16, left: 16, zIndex: 900 }}>
      <button
        onClick={onToggle}
        style={{
          background: 'rgba(13, 17, 23, 0.92)',
          border: '1px solid #1f2937',
          borderRadius: 10,
          padding: '10px 14px',
          color: '#e0e6f0',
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
          background: 'rgba(13, 17, 23, 0.97)',
          border: '1px solid #1f2937',
          borderRadius: 10,
          backdropFilter: 'blur(8px)',
          boxShadow: '0 8px 24px rgba(0,0,0,0.6)',
        }}>
          {stationsLoading ? (
            <div style={{ padding: 16, fontSize: 12, color: '#6b7280' }}>Loading stations…</div>
          ) : children}
        </div>
      )}
    </div>
  );
}

function ForecastDrawer({ open, onClose, children }) {
  return (
    <div style={{
      position: 'absolute',
      top: 0,
      right: 0,
      bottom: 0,
      width: 380,
      maxWidth: '90vw',
      background: '#111827',
      borderLeft: '1px solid #1f2937',
      boxShadow: open ? '-8px 0 24px rgba(0,0,0,0.5)' : 'none',
      transform: open ? 'translateX(0)' : 'translateX(100%)',
      transition: 'transform 0.25s ease',
      display: 'flex',
      flexDirection: 'column',
      overflow: 'hidden',
      zIndex: 800,
    }}>
      <div style={{
        display: 'flex', justifyContent: 'flex-end', padding: '8px 10px',
        borderBottom: '1px solid #1f2937', flexShrink: 0,
      }}>
        <button
          onClick={onClose}
          aria-label="Close forecast panel"
          style={{
            background: 'none', border: 'none', color: '#9ca3af',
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

function Header({ severityData, isMobile }) {
  const [time, setTime] = useState(new Date());
  useEffect(() => {
    const t = setInterval(() => setTime(new Date()), 1000);
    return () => clearInterval(t);
  }, []);

  // Mobile: a single compact row. The full title/subtitle/badge/date/
  // freshness combo was built for desktop width and just wraps into an
  // ugly 4-line stack on a phone — cut to logo + name + status dot, the
  // minimum a user needs to confirm "this is FlowWatch and it's live."
  if (isMobile) {
    return (
      <div style={{
        background: '#0d1117',
        borderBottom: '1px solid #1f2937',
        padding: '10px 14px',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        flexShrink: 0,
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <div style={{
            width: 26, height: 26,
            background: 'linear-gradient(135deg, #1565C0, #0288D1)',
            borderRadius: 7,
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            fontSize: 14, flexShrink: 0,
          }}>🌊</div>
          <div style={{ fontSize: 14, fontWeight: 700, color: '#e0e6f0', letterSpacing: '-0.3px' }}>
            FlowWatch
          </div>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <MapFreshness severityData={severityData} compact />
          <StatusDot compact />
        </div>
      </div>
    );
  }

  return (
    <div style={{
      background: '#0d1117',
      borderBottom: '1px solid #1f2937',
      padding: '12px 20px',
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'space-between',
      flexShrink: 0,
    }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
        <div style={{
          width: 32, height: 32,
          background: 'linear-gradient(135deg, #1565C0, #0288D1)',
          borderRadius: 8,
          display: 'flex', alignItems: 'center', justifyContent: 'center',
          fontSize: 18,
        }}>🌊</div>
        <div>
          <div style={{ fontSize: 16, fontWeight: 700, color: '#e0e6f0', letterSpacing: '-0.3px' }}>
            FlowWatch
          </div>
          <div style={{ fontSize: 11, color: '#6b7280', marginTop: 1 }}>
            Real-time · USGS Gauge Data · 6-Hour Forecast
          </div>
        </div>
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: '20px' }}>
        <ModelBadge />
        <MapFreshness severityData={severityData} />
        <div style={{ fontSize: 12, color: '#6b7280', fontFamily: 'monospace' }}>
          {time.toUTCString().slice(0, -4)} UTC
        </div>
        <StatusDot />
      </div>
    </div>
  );
}

function MapFreshness({ severityData, compact }) {
  const [, forceTick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => forceTick(x => x + 1), 30000);
    return () => clearInterval(t);
  }, []);

  if (!severityData?.generated_utc) return null;
  const ageMs = Date.now() - new Date(severityData.generated_utc).getTime();
  const ageMin = Math.max(0, Math.round(ageMs / 60000));
  const ageText = ageMin < 1 ? 'just now' : `${ageMin}m ago`;

  return (
    <div style={{ fontSize: 11, color: '#6b7280' }} title="Map coloring reflects a periodic statewide snapshot — clicking a gauge always fetches its live, current-moment forecast.">
      {compact ? ageText : `Map updated ${ageText}`}
    </div>
  );
}

function ModelBadge() {
  return (
    <div style={{
      background: '#1e3a5f',
      border: '1px solid #1565C0',
      borderRadius: 6,
      padding: '3px 10px',
      fontSize: 11,
      color: '#90CAF9',
      fontWeight: 500,
    }}>
      XGBoost + LSTM · F1 0.87
    </div>
  );
}

function StatusDot({ compact }) {
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    fetch('/health')
      .then(r => r.ok && setConnected(true))
      .catch(() => setConnected(false));
    const t = setInterval(() => {
      fetch('/health')
        .then(r => r.ok && setConnected(true))
        .catch(() => setConnected(false));
    }, 30000);
    return () => clearInterval(t);
  }, []);

  return (
    <div
      style={{ display: 'flex', alignItems: 'center', gap: 6 }}
      title={compact ? (connected ? 'API Connected' : 'API Offline') : undefined}
    >
      <div style={{
        width: 8, height: 8, borderRadius: '50%',
        background: connected ? '#22c55e' : '#ef4444',
        boxShadow: connected ? '0 0 6px #22c55e' : 'none',
        flexShrink: 0,
      }} />
      {!compact && (
        <span style={{ fontSize: 11, color: '#6b7280' }}>
          {connected ? 'API Connected' : 'API Offline'}
        </span>
      )}
    </div>
  );
}

function MapLegend({ isMobile }) {
  const [open, setOpen] = useState(!isMobile);
  const items = SEVERITY_ORDER.map((key) => ({
    label: key.charAt(0) + key.slice(1).toLowerCase(),
    color: SEVERITY_COLORS[key],
  }));
  items.push({ label: 'No nearby gauge', color: NO_DATA_COLOR });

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
          background: 'rgba(13, 17, 23, 0.92)',
          border: '1px solid #1f2937',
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
      bottom: isMobile ? undefined : 24,
      right: isMobile ? 12 : 16,
      background: 'rgba(13, 17, 23, 0.92)',
      border: '1px solid #1f2937',
      borderRadius: 10,
      padding: '12px 16px',
      backdropFilter: 'blur(8px)',
      zIndex: 700,
    }}>
      <div style={{
        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        marginBottom: 8, gap: 16,
      }}>
        <div style={{ fontSize: 11, color: '#9ca3af', fontWeight: 600, letterSpacing: '0.5px' }}>
          FLOOD SEVERITY
        </div>
        {isMobile && (
          <button
            onClick={() => setOpen(false)}
            aria-label="Hide legend"
            style={{ background: 'none', border: 'none', color: '#6b7280', fontSize: 13, cursor: 'pointer', padding: 0 }}
          >
            ✕
          </button>
        )}
      </div>
      {items.map(({ label, color }) => (
        <div key={label} style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 5 }}>
          <div style={{ width: 10, height: 10, borderRadius: '50%', background: color, flexShrink: 0 }} />
          <span style={{ fontSize: 12, color: '#d1d5db' }}>{label}</span>
        </div>
      ))}
    </div>
  );
}
