import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { NwsRiverForecast, confidenceLabel } from './ForecastPanel';

const nws = {
  lid: 'VERT2', name: 'Pease River near Vernon', issued_utc: '2026-10-16T07:49:00Z',
  crest_ft: 17, crest_utc: '2026-10-16T18:00:00Z', crest_category: 'moderate',
  url: 'https://water.noaa.gov/gauges/VERT2',
};

test('shows NWS crest beside ours and flags when NWS expects more', () => {
  const html = renderToStaticMarkup(
    <NwsRiverForecast forecast={{ peak_height_ft: 14.73, nws_river_forecast: nws }} />);
  expect(html).toContain('17.0');
  expect(html).toContain('moderate');
  expect(html).toContain('Higher than this system');
  expect(html).toContain('water.noaa.gov/gauges/VERT2');
});

test('renders nothing where NWS has no current forecast', () => {
  expect(renderToStaticMarkup(<NwsRiverForecast forecast={{ nws_river_forecast: null }} />)).toBe('');
});

test('a flat NWS forecast reads steady, a past crest reads crested', () => {
  const steady = renderToStaticMarkup(<NwsRiverForecast forecast={{ peak_height_ft: 3.25,
    nws_river_forecast: { ...nws, crest_ft: 3.3, crest_category: 'below action', shape: 'steady',
      until_utc: '2026-10-17T01:00:00Z' } }} />);
  expect(steady).toContain('Steady near');
  expect(steady).not.toContain('Crest');
  const falling = renderToStaticMarkup(<NwsRiverForecast forecast={{ peak_height_ft: 14,
    nws_river_forecast: { ...nws, shape: 'falling' } }} />);
  expect(falling).toContain('Crested');
  expect(falling).toContain('falling');
});

test('confidence never reads 100%', () => {
  expect(confidenceLabel(99.9)).toBe('>99%');
  expect(confidenceLabel(99.4)).toBe('99%');
  expect(confidenceLabel(55.3)).toBe('55%');
});
