import React, { useState, useEffect, useCallback } from 'react';
import TexasMap from './components/TexasMap';
import ForecastPanel from './components/ForecastPanel';
import AlertBanner from './components/AlertBanner';
import StationSearch from './components/StationSearch';
import { useForecast } from './hooks/useForecast';
import { useStations } from './hooks/useStations';

const API_BASE = process.env.REACT_APP_API_URL || 'http://localhost:8001';

export default function App() {
  const [selectedStation, setSelectedStation] = useState(null);
  const [alertBanner, setAlertBanner] = useState(null);

  const { stations, loading: stationsLoading } = useStations(API_BASE);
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
  }, []);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100vh' }}>
      {/* Header */}
      <Header />

      {/* Alert banner */}
      {alertBanner && (
        <AlertBanner
          {...alertBanner}
          onDismiss={() => setAlertBanner(null)}
        />
      )}

      {/* Main layout */}
      <div style={{ display: 'flex', flex: 1, overflow: 'hidden' }}>
        {/* Left panel: search + forecast */}
        <div style={{
          width: '380px',
          flexShrink: 0,
          background: '#111827',
          borderRight: '1px solid #1f2937',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
        }}>
          <StationSearch
            stations={stations}
            onSelect={handleStationSelect}
            selected={selectedStation}
          />
          <ForecastPanel
            forecast={forecast}
            loading={forecastLoading}
            error={forecastError}
            selected={selectedStation}
          />
        </div>

        {/* Right: map */}
        <div style={{ flex: 1, position: 'relative' }}>
          <TexasMap
            stations={stations}
            selectedStation={selectedStation}
            onStationSelect={handleStationSelect}
            forecast={forecast}
          />
          <MapLegend />
        </div>
      </div>
    </div>
  );
}

function Header() {
  const [time, setTime] = useState(new Date());
  useEffect(() => {
    const t = setInterval(() => setTime(new Date()), 1000);
    return () => clearInterval(t);
  }, []);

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
            Texas Flood Forecast
          </div>
          <div style={{ fontSize: 11, color: '#6b7280', marginTop: 1 }}>
            Real-time · USGS Gauge Data · 6-Hour Forecast
          </div>
        </div>
      </div>
      <div style={{ display: 'flex', alignItems: 'center', gap: '20px' }}>
        <ModelBadge />
        <div style={{ fontSize: 12, color: '#6b7280', fontFamily: 'monospace' }}>
          {time.toUTCString().slice(0, -4)} UTC
        </div>
        <StatusDot />
      </div>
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

function StatusDot() {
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
    <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
      <div style={{
        width: 8, height: 8, borderRadius: '50%',
        background: connected ? '#22c55e' : '#ef4444',
        boxShadow: connected ? '0 0 6px #22c55e' : 'none',
      }} />
      <span style={{ fontSize: 11, color: '#6b7280' }}>
        {connected ? 'API Connected' : 'API Offline'}
      </span>
    </div>
  );
}

function MapLegend() {
  const items = [
    { label: 'None',     color: '#2E7D32' },
    { label: 'Low',      color: '#F9A825' },
    { label: 'Moderate', color: '#EF6C00' },
    { label: 'High',     color: '#D32F2F' },
    { label: 'Critical', color: '#4A148C' },
  ];
  return (
    <div style={{
      position: 'absolute',
      bottom: 24,
      right: 16,
      background: 'rgba(13, 17, 23, 0.92)',
      border: '1px solid #1f2937',
      borderRadius: 10,
      padding: '12px 16px',
      backdropFilter: 'blur(8px)',
    }}>
      <div style={{ fontSize: 11, color: '#9ca3af', marginBottom: 8, fontWeight: 600, letterSpacing: '0.5px' }}>
        FLOOD SEVERITY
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
