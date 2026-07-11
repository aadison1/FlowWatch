import React, { useEffect, useRef } from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';

const SEVERITY_COLORS = {
  NONE:     '#2E7D32',
  LOW:      '#F9A825',
  MODERATE: '#EF6C00',
  HIGH:     '#D32F2F',
  CRITICAL: '#4A148C',
};

const TILE_URL = 'https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png';
const TILE_ATTR = '&copy; <a href="https://carto.com">CARTO</a>';

export default function TexasMap({ stations, selectedStation, onStationSelect, forecast }) {
  const mapRef    = useRef(null);
  const leafletRef = useRef(null);
  const markersRef = useRef({});
  const markerLayerRef = useRef(null);

  // Init map once
  useEffect(() => {
    if (leafletRef.current) return;
    const map = L.map(mapRef.current, {
      center: [31.0, -99.5],
      zoom:   6,
      zoomControl: false,
    });
    L.tileLayer(TILE_URL, { attribution: TILE_ATTR, subdomains: 'abcd', maxZoom: 19 }).addTo(map);
    L.control.zoom({ position: 'bottomright' }).addTo(map);
    markerLayerRef.current = L.layerGroup().addTo(map);
    leafletRef.current = map;
  }, []);

  // Render station markers
  useEffect(() => {
    if (!leafletRef.current || !stations.length) return;
    const layer = markerLayerRef.current;
    layer.clearLayers();
    markersRef.current = {};

    stations.forEach(s => {
      if (!s.latitude || !s.longitude) return;
      const severity = s.current_severity || 'NONE';
      const color    = SEVERITY_COLORS[severity] || SEVERITY_COLORS.NONE;
      const isSelected = selectedStation?.station_id === s.station_id;

      const icon = L.divIcon({
        className: '',
        html: `<div style="
          width:${isSelected ? 18 : 10}px;
          height:${isSelected ? 18 : 10}px;
          border-radius:50%;
          background:${color};
          border:${isSelected ? '3px solid #fff' : '1.5px solid rgba(0,0,0,0.4)'};
          box-shadow:${isSelected ? '0 0 12px ' + color : '0 0 5px ' + color + '88'};
          transition:all 0.2s ease;
          cursor:pointer;
        "></div>`,
        iconSize:   [isSelected ? 18 : 10, isSelected ? 18 : 10],
        iconAnchor: [isSelected ? 9 : 5, isSelected ? 9 : 5],
      });

      const marker = L.marker([s.latitude, s.longitude], { icon });

      marker.bindTooltip(`
        <div style="font-size:12px;line-height:1.5">
          <b>${s.station_id}</b><br>
          ${s.station_name || ''}<br>
          Severity: <b style="color:${color}">${severity}</b>
        </div>
      `, { className: 'dark-tooltip' });

      marker.on('click', () => onStationSelect({ ...s, live: true }));
      marker.addTo(layer);
      markersRef.current[s.station_id] = marker;
    });
  }, [stations, selectedStation, onStationSelect]);

  // Pan to selected station
  useEffect(() => {
    if (!leafletRef.current || !selectedStation?.latitude) return;
    leafletRef.current.setView(
      [selectedStation.latitude, selectedStation.longitude],
      Math.max(leafletRef.current.getZoom(), 9),
      { animate: true, duration: 0.8 }
    );
  }, [selectedStation?.station_id]);

  // Add Leaflet dark tooltip style
  useEffect(() => {
    const style = document.createElement('style');
    style.textContent = `
      .dark-tooltip .leaflet-tooltip {
        background: rgba(13,17,23,0.95) !important;
        border: 1px solid #1f2937 !important;
        color: #e0e6f0 !important;
        border-radius: 6px !important;
        padding: 6px 10px !important;
        font-size: 12px !important;
        box-shadow: 0 4px 16px rgba(0,0,0,0.5) !important;
      }
    `;
    document.head.appendChild(style);
    return () => document.head.removeChild(style);
  }, []);

  // Draw forecast radius ring on selected station
  useEffect(() => {
    if (!leafletRef.current) return;
    const map = leafletRef.current;

    // Remove any existing forecast ring
    if (map._forecastRing) {
      map.removeLayer(map._forecastRing);
    }
    if (!selectedStation?.latitude || !forecast) return;

    const peakSev   = forecast.peak_severity || 'NONE';
    const peakColor = SEVERITY_COLORS[peakSev] || SEVERITY_COLORS.NONE;

    map._forecastRing = L.circle(
      [selectedStation.latitude, selectedStation.longitude],
      {
        radius:      forecast.peak_height_ft ? forecast.peak_height_ft * 300 : 5000,
        color:       peakColor,
        fillColor:   peakColor,
        fillOpacity: 0.08,
        weight:      1.5,
        dashArray:   '6 4',
        opacity:     0.6,
      }
    ).addTo(map);

    return () => {
      if (map._forecastRing) map.removeLayer(map._forecastRing);
    };
  }, [selectedStation, forecast]);

  return (
    <div
      ref={mapRef}
      style={{ width: '100%', height: '100%', background: '#1a1f2e' }}
    />
  );
}
