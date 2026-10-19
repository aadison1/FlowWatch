import React, { useEffect, useRef, useState } from 'react';
import { isOnWatch, maxFloodChance } from '../utils/floodWatch';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import { NO_DATA_COLOR, UNRATED_COLOR, NWS_CATEGORY } from '../constants/severity';
import { getInterpolatedStationState, gaugeDarkness } from '../utils/interpolateSeverity';

const WATCH_RING = '#F59E0B';   // amber, the dashboard's --warn

// Esri's dark canvas, which is keyless. CARTO's dark_all was the basemap
// until 2026-09-20, when it turned out every tile now arrives stamped
// "API KEY REQUIRED · carto.com/basemaps/apikey" in repeating diagonal
// watermarks — the tiles still return 200, so nothing errored and no test
// caught it; the map just silently became unusable to show anyone. Base
// and labels are separate services here, so the reference layer goes on
// top of the gauge markers' pane would hide them — it's added beneath.
const TILE_URL = 'https://services.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}';
const LABEL_URL = 'https://services.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}';
const TILE_ATTR = 'Tiles &copy; <a href="https://www.esri.com">Esri</a> — Esri, HERE, Garmin, &copy; OpenStreetMap contributors';

// Texas, a little loose: [SW, NE].
const TEXAS_BOUNDS = [[25.5, -107.0], [36.8, -93.2]];

// Restyling ~30-40k canvas features on every animation-frame tick of a
// smooth slider drag would jank badly — throttle actual Leaflet restyles
// to this interval regardless of how often activeHour itself updates
// (which can be every rAF frame during playback/drag).
const RESTYLE_THROTTLE_MS = 90;

function formatHourLabel(hour) {
  if (hour <= 0.05) return 'now';
  return `T+${hour.toFixed(1)}h`;
}

export default function TexasMap({
  stations, selectedStation, onStationSelect, severityData,
  statewideData, activeHour = 0, isMobile,
}) {
  const mapRef        = useRef(null);
  const leafletRef     = useRef(null);
  const zoomControlRef = useRef(null);
  const zonesLayerRef  = useRef(null);
  const streamsLayerRef = useRef(null);
  const markersLayerRef = useRef(null);
  const stationsByIdRef = useRef({});
  const stagesByIdRef   = useRef({});

  // A normal cold load takes ~10-15s (severity/current does a genuinely
  // fresh, uncached USGS sweep) — past that, "still loading" and "the API
  // is actually unreachable" look identical to a user with no other
  // signal. Distinguishing them needs its own timer, not just severityData
  // being null (which is also the case seconds into a normal load).
  const [longWait, setLongWait] = useState(false);
  useEffect(() => {
    if (severityData) {
      setLongWait(false);
      return;
    }
    const t = setTimeout(() => setLongWait(true), 25000);
    return () => clearTimeout(t);
  }, [severityData]);

  // Latest-value refs so the throttled restyle function (which may fire
  // from a setTimeout after activeHour has already moved on) always reads
  // the freshest inputs rather than a stale closure.
  const latestRef = useRef({ activeHour, severityData, statewideData });
  latestRef.current = { activeHour, severityData, statewideData };

  const lastRestyleAtRef = useRef(0);
  const pendingRestyleTimerRef = useRef(null);

  useEffect(() => {
    const lookup = {};
    const stages = {};
    stations.forEach((s) => {
      lookup[s.station_id] = s;
      stages[s.station_id] = {
        action_stage: s.action_stage,
        minor_stage: s.minor_stage,
        moderate_stage: s.moderate_stage,
        major_stage: s.major_stage,
      };
    });
    stationsByIdRef.current = lookup;
    stagesByIdRef.current = stages;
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
    // Esri's canvas is a light grey by default, which reads as washed out
    // against this app's near-black palette. The filter (see .tile-dark in
    // index.css) pushes it back down to roughly --abyss; the severity
    // markers are drawn in a separate canvas pane and are not affected.
    L.tileLayer(TILE_URL, {
      attribution: TILE_ATTR, maxZoom: 16, className: 'tile-dark',
    }).addTo(map);
    L.tileLayer(LABEL_URL, {
      maxZoom: 16, pane: 'tilePane', opacity: 0.7, className: 'tile-dark',
    }).addTo(map);

    // Open on Texas rather than a fixed center/zoom, which at desktop width
    // spent about half the viewport on Oklahoma, Louisiana and the Gulf.
    map.fitBounds(TEXAS_BOUNDS, { padding: [12, 12] });
    // Leaflet's control pane renders above all of this app's own absolutely-
    // positioned overlays (z-index 1000 vs. this app's 700-900), so a +/-
    // control in ANY corner ends up sitting on top of something on mobile
    // — the time slider alone now spans nearly the full width at the
    // bottom. Skipping it on mobile entirely rather than fighting for
    // corner space: touch devices already support pinch-to-zoom natively
    // (same call Google Maps' mobile app makes — no on-screen +/- there
    // either), so nothing is actually lost.
    if (!isMobile) {
      zoomControlRef.current = L.control.zoom({ position: 'bottomright' }).addTo(map);
    }
    leafletRef.current = map;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // React to isMobile changing (e.g. rotating a tablet, resizing a
  // browser window across the breakpoint) without recreating the map.
  useEffect(() => {
    const map = leafletRef.current;
    if (!map) return;
    if (isMobile && zoomControlRef.current) {
      map.removeControl(zoomControlRef.current);
      zoomControlRef.current = null;
    } else if (!isMobile && !zoomControlRef.current) {
      zoomControlRef.current = L.control.zoom({ position: 'bottomright' }).addTo(map);
    }
  }, [isMobile]);

  const handleFeatureClick = (stationId) => {
    const station = stationsByIdRef.current[stationId];
    if (station) onStationSelect({ ...station, live: true });
  };

  function resolve(stationId) {
    if (!stationId) return null;
    const { activeHour: hour, severityData: sevData, statewideData: sw } = latestRef.current;
    const dark = gaugeDarkness(stationId, sevData, sw, hour);
    if (dark) {
      // never a flood colour from a gauge that is not reporting, or that has
      // no forecast: grey, with what is known (utils/interpolateSeverity.js)
      return { dark, color: NO_DATA_COLOR, intensity: 0.15, severity: dark.reason,
               height: dark.height, isInterpolated: false,
               stationName: sevData?.stations?.[stationId]?.station_name };
    }
    const entry = getInterpolatedStationState(stationId, hour, sevData, sw, stagesByIdRef.current);
    // An estimated stage ladder narrower than any NWS ladder in Texas cannot
    // carry a flood rating (API threshold_confidence "unrated"): a resaca
    // whose whole ladder spans 0.26 ft used to paint itself orange on a
    // 0.07 ft wiggle. Its height still shows; its colour does not claim a flood.
    if (entry && sw?.stations?.[stationId]?.threshold_confidence === 'unrated') {
      return { ...entry, color: UNRATED_COLOR, intensity: 0.15, severity: 'not rated' };
    }
    return entry;
  }

  // Zone fill: color hue comes from the (interpolated) discrete severity
  // class, but fillOpacity/weight scale continuously with `intensity`
  // (depth into the action->major range) — this is what gives the map a
  // gradient, radar-like read instead of 5 flat color buckets, and gives
  // every station a visible floor presence (intensity is never below
  // 0.15) so calm areas don't visually disappear into the dark basemap.
  function styleZone(feature) {
    const entry = resolve(feature.properties.station_id);
    if (!entry) {
      return { fillColor: NO_DATA_COLOR, fillOpacity: 0.12, color: NO_DATA_COLOR, weight: 0.5, opacity: 0.3 };
    }
    return {
      fillColor: entry.color,
      fillOpacity: 0.18 + entry.intensity * 0.55,
      color: entry.color,
      weight: 0.6 + entry.intensity * 2.2,
      opacity: 0.4 + entry.intensity * 0.5,
    };
  }

  function styleStream(feature) {
    const entry = resolve(feature.properties.station_id);
    if (!entry) {
      return { color: NO_DATA_COLOR, weight: 1, opacity: 0.35 };
    }
    return {
      color: entry.color,
      weight: 1.4 + entry.intensity * 2.6,
      opacity: 0.5 + entry.intensity * 0.45,
    };
  }

  function darkLine(entry) {
    const d = entry.dark;
    const h = typeof d.height === 'number' ? ` at ${d.height.toFixed(2)} ft` : '';
    if (d.reason === 'not reporting') {
      const age = typeof d.ageMin === 'number'
        ? (d.ageMin < 90 ? `${Math.round(d.ageMin)} min` : `${(d.ageMin / 60).toFixed(1)} h`) : null;
      return `Not reporting (${d.status})${age ? ` — last reading ${age} ago${h}` : h}`;
    }
    return `Reporting${h}, but no forecast at this gauge${d.detail ? ` (${d.detail})` : ''}`;
  }

  function zoneTooltip(feature) {
    const entry = resolve(feature.properties.station_id);
    const stationId = feature.properties.station_id;
    const name = entry?.stationName || stationsByIdRef.current[stationId]?.station_name || stationId;
    if (!entry) return `<div style="font-size:12px;color:#9ca3af">${stationsByIdRef.current[stationId] ? `${name}<br/>Not currently reporting` : 'No nearby gauge'}</div>`;
    if (entry.dark) return `<div style="font-size:12px;color:#9ca3af">${name}<br/>${darkLine(entry)}</div>`;
    const hourLabel = formatHourLabel(latestRef.current.activeHour);
    const note = entry.isInterpolated ? ' <span style="color:#6b7280">(interpolated)</span>' : '';
    return `<div style="font-size:12px">${name}<br/>${hourLabel}: <b>${entry.severity}</b> · ${entry.height.toFixed(2)}ft${note}</div>`;
  }

  function streamTooltip(feature) {
    const entry = resolve(feature.properties.station_id);
    const stationId = feature.properties.station_id;
    const name = entry?.stationName || stationsByIdRef.current[stationId]?.station_name || '';
    if (!entry) return `<div style="font-size:12px;color:#9ca3af">${feature.properties.GNIS_NAME || 'Stream'} — ${stationsByIdRef.current[stationId] ? 'gauge not currently reporting' : 'no nearby gauge'}</div>`;
    if (entry.dark) return `<div style="font-size:12px;color:#9ca3af">${feature.properties.GNIS_NAME || ''}<br/>${name}<br/>${darkLine(entry)}</div>`;
    const hourLabel = formatHourLabel(latestRef.current.activeHour);
    const note = entry.isInterpolated ? ' <span style="color:#6b7280">(interpolated)</span>' : '';
    return `<div style="font-size:12px">${feature.properties.GNIS_NAME || ''}<br/>${name}<br/>${hourLabel}: <b>${entry.severity}</b> · ${entry.height.toFixed(2)}ft${note}</div>`;
  }

  // Station dot markers: the FEMA zones/streams follow river corridors, so
  // at a statewide zoom they're geographically thin no matter the opacity
  // — a fully-opaque 2px-wide polygon edge still just looks like a faint
  // line on a map of all of Texas. Circle markers don't have that problem
  // (a fixed pixel radius stays visible at any zoom), so they're what
  // actually gives the "glance at the map, see where it's bad" weather-app
  // read; the zone/stream layers still add the detailed flood-landscape
  // feel once zoomed in on a specific area.
  function markerStyle(stationId) {
    const entry = resolve(stationId);
    if (!entry) {
      return { radius: 3, fillColor: NO_DATA_COLOR, color: NO_DATA_COLOR, fillOpacity: 0.4, opacity: 0.5, weight: 1 };
    }
    // A gauge the dispatcher would page on (>= 20% chance of moderate
    // flooding within six hours) gets an amber ring whatever its colour —
    // see utils/floodWatch.js.
    const watch = isOnWatch(latestRef.current.statewideData?.stations?.[stationId]);
    return {
      radius: 5 + entry.intensity * 9 + (watch ? 2 : 0),
      fillColor: entry.color,
      color: watch ? WATCH_RING : '#0d1117',
      weight: watch ? 3 : 1.2,
      fillOpacity: 0.55 + entry.intensity * 0.4,
      opacity: 0.9,
    };
  }

  function markerTooltip(stationId) {
    const entry = resolve(stationId);
    const name = entry?.stationName || stationsByIdRef.current[stationId]?.station_name || stationId;
    if (!entry) return `<div style="font-size:12px;color:#9ca3af">${name}<br/>Not currently reporting</div>`;
    if (entry.dark) return `<div style="font-size:12px;color:#9ca3af">${name}<br/>${darkLine(entry)}</div>`;
    const hourLabel = formatHourLabel(latestRef.current.activeHour);
    const note = entry.isInterpolated ? ' <span style="color:#6b7280">(interpolated)</span>' : '';
    const snap = latestRef.current.statewideData?.stations?.[stationId];
    const chance = maxFloodChance(snap);
    const official = snap?.threshold_confidence === 'official';
    const within = typeof snap?.max_reliable_horizon_h === 'number' ? `${snap.max_reliable_horizon_h}h` : '6h';
    const wave = snap?.upstream_wave;
    const waveLine = wave && official
      ? `<br/><span style="color:${WATCH_RING}">Flood wave upstream: ${wave.upstream_name || wave.upstream_id} `
        + `rose ${Number(wave.rise_3h_ft).toFixed(1)} ft in 3 h — pages</span>`
      : '';
    const watchLine = chance !== null && chance >= 0.005
      ? `<br/><span style="color:${official && chance >= 0.2 ? WATCH_RING : '#9ca3af'}">${Math.round(chance * 100)}% chance of NWS moderate flooding within ${within}`
        + `${official ? '' : ' (estimated stages — not paged)'}</span>`
      : '';
    return `<div style="font-size:12px">${name}<br/>${hourLabel}: <b>${entry.severity}</b>${NWS_CATEGORY[entry.severity] ? ` (${NWS_CATEGORY[entry.severity]})` : ''} · ${entry.height.toFixed(2)}ft${note}${watchLine}${waveLine}</div>`;
  }

  function applyRestyle() {
    lastRestyleAtRef.current = Date.now();
    if (zonesLayerRef.current) {
      zonesLayerRef.current.setStyle(styleZone);
      zonesLayerRef.current.eachLayer((layer) => layer.setTooltipContent(zoneTooltip(layer.feature)));
    }
    if (streamsLayerRef.current) {
      streamsLayerRef.current.setStyle(styleStream);
      streamsLayerRef.current.eachLayer((layer) => layer.setTooltipContent(streamTooltip(layer.feature)));
    }
    if (markersLayerRef.current) {
      markersLayerRef.current.eachLayer((layer) => {
        layer.setStyle(markerStyle(layer._stationId));
        layer.setTooltipContent(markerTooltip(layer._stationId));
      });
    }
  }

  function requestRestyle() {
    const elapsed = Date.now() - lastRestyleAtRef.current;
    if (elapsed >= RESTYLE_THROTTLE_MS) {
      applyRestyle();
      return;
    }
    if (pendingRestyleTimerRef.current) return; // a trailing update is already scheduled
    pendingRestyleTimerRef.current = setTimeout(() => {
      pendingRestyleTimerRef.current = null;
      applyRestyle();
    }, RESTYLE_THROTTLE_MS - elapsed);
  }

  // Load the FEMA zone + stream GeoJSON once severity data is available,
  // then restyle (throttled) whenever the hour or underlying data changes.
  // Also waits for `stations` (needed to place the marker layer) — without
  // this, a severityData response arriving before /stations resolves would
  // create the marker layer from an empty array and it would stay empty
  // forever (layer creation only happens once, guarded by zonesLayerRef).
  useEffect(() => {
    if (!leafletRef.current || !severityData || stations.length === 0) return;
    const map = leafletRef.current;

    if (zonesLayerRef.current) {
      requestRestyle();
      return;
    }

    let cancelled = false;

    // PUBLIC_URL, not a root-relative path: served by the API the app lives
    // under /app/ (scripts/48), and '/geo/...' 404'd there while working
    // fine on the dev server, where PUBLIC_URL is empty.
    const base = process.env.PUBLIC_URL || '';
    Promise.all([
      fetch(`${base}/geo/tx_fema_zones.simplified.geojson`).then(r => r.json()),
      fetch(`${base}/geo/tx_streams.tagged.geojson`).then(r => r.json()),
    ]).then(([zonesGeoJson, streamsGeoJson]) => {
      if (cancelled) return;

      zonesLayerRef.current = L.geoJSON(zonesGeoJson, {
        style: styleZone,
        onEachFeature: (feature, layer) => {
          layer.bindTooltip(zoneTooltip(feature), { className: 'dark-tooltip' });
          if (feature.properties.station_id) {
            layer.on('click', () => handleFeatureClick(feature.properties.station_id));
          }
        },
      }).addTo(map);

      streamsLayerRef.current = L.geoJSON(streamsGeoJson, {
        style: styleStream,
        onEachFeature: (feature, layer) => {
          layer.bindTooltip(streamTooltip(feature), { className: 'dark-tooltip' });
          if (feature.properties.station_id) {
            layer.on('click', () => handleFeatureClick(feature.properties.station_id));
          }
        },
      }).addTo(map);

      const markerGroup = L.layerGroup();
      stations.forEach((s) => {
        if (s.latitude == null || s.longitude == null) return;
        const marker = L.circleMarker([s.latitude, s.longitude], markerStyle(s.station_id));
        marker._stationId = s.station_id;
        marker.bindTooltip(markerTooltip(s.station_id), { className: 'dark-tooltip' });
        marker.on('click', () => handleFeatureClick(s.station_id));
        marker.addTo(markerGroup);
      });
      markersLayerRef.current = markerGroup.addTo(map);
    });

    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [severityData, statewideData, activeHour, stations]);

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
      @keyframes flowwatch-spin {
        to { transform: rotate(360deg); }
      }
    `;
    document.head.appendChild(style);
    return () => document.head.removeChild(style);
  }, []);

  // /severity/current does a genuinely fresh, uncached live USGS sweep on
  // every call (~10-15s typical) — with no feedback, a first-time visitor
  // would stare at a bare basemap for that whole window with nothing on
  // screen to suggest the page is doing anything at all.
  const showLoadingOverlay = !severityData;

  return (
    <div style={{ width: '100%', height: '100%', position: 'relative' }}>
      <div
        ref={mapRef}
        style={{ width: '100%', height: '100%', background: '#1a1f2e' }}
      />
      {showLoadingOverlay && (
        <div style={{
          position: 'absolute',
          inset: 0,
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          justifyContent: 'center',
          gap: 12,
          background: 'rgba(13, 17, 23, 0.55)',
          zIndex: 650,
          pointerEvents: 'none',
        }}>
          {!longWait && (
            <div style={{
              width: 32, height: 32, borderRadius: '50%',
              border: '3px solid #1f2937', borderTopColor: '#1565C0',
              animation: 'flowwatch-spin 0.8s linear infinite',
            }} />
          )}
          <div style={{ color: '#9ca3af', fontSize: 13, textAlign: 'center', padding: '0 24px' }}>
            {longWait
              ? 'Still trying to reach USGS live data — this is taking longer than usual. The map will populate as soon as it responds.'
              : 'Fetching live conditions from USGS…'}
          </div>
        </div>
      )}
    </div>
  );
}
