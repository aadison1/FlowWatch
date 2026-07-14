import React, { useEffect, useRef } from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import { SEVERITY_COLORS, NO_DATA_COLOR } from '../constants/severity';

const TILE_URL = 'https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png';
const TILE_ATTR = '&copy; <a href="https://carto.com">CARTO</a>';

const ZONE_WEIGHT_BY_SEVERITY = {
  NONE: 0, LOW: 1, MODERATE: 1.5, HIGH: 2, CRITICAL: 2.5,
};
const STREAM_WEIGHT_BY_SEVERITY = {
  NONE: 1.5, LOW: 2, MODERATE: 2.5, HIGH: 3, CRITICAL: 3.5,
};

/**
 * Look up a feature's tagged station in severityData. Untagged features
 * (station_id is null — beyond the tagging distance threshold in
 * scripts/19_prepare_map_geometry.py) or stations not currently reporting
 * live data both resolve to "no data" — visually distinct from NONE, since
 * absence of data must never read as "confirmed safe."
 */
function resolveSeverity(stationId, severityData) {
  if (!stationId || !severityData) return null;
  const entry = severityData.stations?.[stationId];
  if (!entry || !entry.reporting) return null;
  return entry;
}

export default function TexasMap({ stations, selectedStation, onStationSelect, severityData }) {
  const mapRef        = useRef(null);
  const leafletRef     = useRef(null);
  const zonesLayerRef  = useRef(null);
  const streamsLayerRef = useRef(null);
  const stationsByIdRef = useRef({});

  useEffect(() => {
    const lookup = {};
    stations.forEach(s => { lookup[s.station_id] = s; });
    stationsByIdRef.current = lookup;
  }, [stations]);

  // Init map once. preferCanvas routes all vector layers (zones + streams,
  // tens of thousands of features combined) through canvas instead of
  // Leaflet's default SVG, which would put one DOM node per feature and
  // guarantee jank at this scale.
  useEffect(() => {
    if (leafletRef.current) return;
    const map = L.map(mapRef.current, {
      center: [31.0, -99.5],
      zoom:   6,
      zoomControl: false,
      preferCanvas: true,
    });
    L.tileLayer(TILE_URL, { attribution: TILE_ATTR, subdomains: 'abcd', maxZoom: 19 }).addTo(map);
    L.control.zoom({ position: 'bottomright' }).addTo(map);
    leafletRef.current = map;
  }, []);

  const handleFeatureClick = (stationId) => {
    const station = stationsByIdRef.current[stationId];
    if (station) onStationSelect({ ...station, live: true });
  };

  // Load + render the FEMA zone fill layer once severity data is available
  // (styling depends on it, and re-fetching/re-parsing a 20MB+47MB pair of
  // GeoJSON files on every severity poll would be wasteful — only the
  // per-feature style needs to change on refresh, not the geometry).
  useEffect(() => {
    if (!leafletRef.current || !severityData) return;
    const map = leafletRef.current;

    function styleZone(feature) {
      const entry = resolveSeverity(feature.properties.station_id, severityData);
      const sev = entry?.severity;
      return {
        fillColor: sev ? SEVERITY_COLORS[sev] : NO_DATA_COLOR,
        fillOpacity: sev ? 0.35 : 0.12,
        color: sev ? SEVERITY_COLORS[sev] : NO_DATA_COLOR,
        weight: sev ? ZONE_WEIGHT_BY_SEVERITY[sev] : 0.5,
        opacity: sev ? 0.6 : 0.3,
      };
    }

    function styleStream(feature) {
      const entry = resolveSeverity(feature.properties.station_id, severityData);
      const sev = entry?.severity;
      return {
        color: sev ? SEVERITY_COLORS[sev] : NO_DATA_COLOR,
        weight: sev ? STREAM_WEIGHT_BY_SEVERITY[sev] : 1,
        opacity: sev ? 0.85 : 0.35,
      };
    }

    if (zonesLayerRef.current) {
      zonesLayerRef.current.setStyle(styleZone);
      streamsLayerRef.current.setStyle(styleStream);
      return;
    }

    let cancelled = false;

    Promise.all([
      fetch('/geo/tx_fema_zones.simplified.geojson').then(r => r.json()),
      fetch('/geo/tx_streams.tagged.geojson').then(r => r.json()),
    ]).then(([zonesGeoJson, streamsGeoJson]) => {
      if (cancelled) return;

      zonesLayerRef.current = L.geoJSON(zonesGeoJson, {
        style: styleZone,
        onEachFeature: (feature, layer) => {
          const entry = resolveSeverity(feature.properties.station_id, severityData);
          layer.bindTooltip(
            entry
              ? `<div style="font-size:12px">${entry.station_name || feature.properties.station_id}<br/>Severity: <b>${entry.severity}</b></div>`
              : `<div style="font-size:12px;color:#9ca3af">No nearby gauge</div>`,
            { className: 'dark-tooltip' }
          );
          if (feature.properties.station_id) {
            layer.on('click', () => handleFeatureClick(feature.properties.station_id));
          }
        },
      }).addTo(map);

      streamsLayerRef.current = L.geoJSON(streamsGeoJson, {
        style: styleStream,
        onEachFeature: (feature, layer) => {
          const entry = resolveSeverity(feature.properties.station_id, severityData);
          layer.bindTooltip(
            entry
              ? `<div style="font-size:12px">${feature.properties.GNIS_NAME || ''}<br/>${entry.station_name || ''}<br/>Severity: <b>${entry.severity}</b></div>`
              : `<div style="font-size:12px;color:#9ca3af">${feature.properties.GNIS_NAME || 'Stream'} — no nearby gauge</div>`,
            { className: 'dark-tooltip' }
          );
          if (feature.properties.station_id) {
            layer.on('click', () => handleFeatureClick(feature.properties.station_id));
          }
        },
      }).addTo(map);
    });

    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [severityData]);

  // Pan to selected station
  useEffect(() => {
    if (!leafletRef.current || !selectedStation?.latitude) return;
    leafletRef.current.setView(
      [selectedStation.latitude, selectedStation.longitude],
      Math.max(leafletRef.current.getZoom(), 9),
      { animate: true, duration: 0.8 }
    );
  }, [selectedStation?.station_id]);

  // Dark tooltip styling (same convention as before)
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

  return (
    <div
      ref={mapRef}
      style={{ width: '100%', height: '100%', background: '#1a1f2e' }}
    />
  );
}
