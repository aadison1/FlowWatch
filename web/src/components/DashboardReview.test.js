// Pins the dashboard review fixes of 2026-10-18 (docs/model_scorecard.md).
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createRoot } from 'react-dom/client';
import { act } from 'react';
import CountyPanel from './CountyPanel';
import ForecastPanel from './ForecastPanel';

global.IS_REACT_ACT_ENVIRONMENT = true;

const hour = (h, extra = {}) => ({
  horizon_hours: h, predicted_height_ft: 1.9, depth_above_action_ft: 1.9, severity: 'MODERATE',
  severity_code: 2, confidence_pct: 70, valid_time: '2026-10-19T02:30:00Z',
  flood_probability: { moderate: 0.3 }, horizon_reliability: { status: 'OK' }, ...extra,
});
const fc = (extra = {}) => ({
  station_id: '08158930', station_name: 'Williamson Ck', alert_level: 'WATCH',
  current_severity: 'LOW', peak_severity: 'MODERATE', peak_hour: 2, peak_height_ft: 1.9,
  current_height_ft: 1.9, threshold_confidence: 'official', action_stage_ft: 1.0,
  data_quality: { status: 'OK', last_reading_utc: '2026-10-19T00:30:00Z' },
  hourly_forecast: [1, 2, 3, 4, 5, 6].map((h) => hour(h)), ...extra,
});

test('a gauge picked from the county panel is fetched live', () => {
  const picked = [];
  const county = { fips: '48113', name: 'Dallas County', total: 1, reporting: 1, worstNow: 'NONE',
    worstPeak: 'NONE', counts: {}, maxChanceOfficial: null,
    stations: [{ station_id: '08057000', station_name: 'Trinity Rv at Dallas', peak_severity: 'NONE',
                 threshold_confidence: 'official', data_status: 'OK', current_height_ft: 11.9 }] };
  const el = document.createElement('div');
  document.body.appendChild(el);
  const root = createRoot(el);
  act(() => root.render(<CountyPanel counties={[county]} selectedFips="48113"
                                     onSelectCounty={() => {}} onStationSelect={(s) => picked.push(s)} />));
  const row = [...el.querySelectorAll('button')].find((b) => b.textContent.includes('Trinity'));
  act(() => row.click());
  expect(picked[0].live).toBe(true);
  act(() => root.unmount());
});

test('NWS words beside our class, and no fake depth without an action stage', () => {
  const html = renderToStaticMarkup(
    <ForecastPanel selected={{ station_id: 'x' }} forecast={fc({ action_stage_ft: null })} hour={0} />);
  expect(html).toContain('minor flooding');           // MODERATE is NWS minor
  expect(html).toContain('no action stage');
  expect(html).not.toContain('vs action');
  expect(html).toContain('NWS moderate flooding');    // the chance line names NWS's stage
});

test('an unrated gauge shows no flood class in its hour rows', () => {
  const html = renderToStaticMarkup(
    <ForecastPanel selected={{ station_id: 'x' }} hour={0}
                   forecast={fc({ threshold_confidence: 'unrated', alert_level: 'NOT_RATED' })} />);
  expect(html).toContain('NOT RATED');
  expect(html).not.toContain('>MODERATE<');
});

test('a flood wave upstream is on the panel, a failed refresh keeps the forecast', () => {
  const wave = { upstream_id: '08165500', upstream_name: 'Guadalupe Rv at Hunt', height_ft: 25.9,
                 moderate_stage_ft: 15, rise_3h_ft: 17.9, est_travel_h: 2.2 };
  const html = renderToStaticMarkup(
    <ForecastPanel selected={{ station_id: 'x' }} hour={0} forecast={fc({ upstream_wave: wave })}
                   error={{ message: 'API error: 500' }} fetchedAt={new Date('2026-10-19T00:40:00Z')}
                   onRetry={() => {}} />);
  expect(html).toContain('Flood wave upstream');
  expect(html).toContain('Guadalupe Rv at Hunt');
  expect(html).toContain('Could not refresh');
  expect(html).toContain('Williamson Ck');             // the last forecast is still there
  expect(html).toContain('Reading ');
});

test('a 404 is not dressed up as a deliberate refusal, and can be retried', () => {
  const html = renderToStaticMarkup(
    <ForecastPanel selected={{ station_id: 'x' }} hour={0} forecast={null}
                   error={{ message: 'Could not fetch live data', status: 404, explained: false }}
                   onRetry={() => {}} />);
  expect(html).toContain('Forecast unavailable');
  expect(html).toContain('Retry');
});

test('a reading NWS contradicts is flagged on the panel', () => {
  const html = renderToStaticMarkup(
    <ForecastPanel selected={{ station_id: 'x' }} hour={0} forecast={fc({
      reading_check: { status: 'DISAGREES_WITH_NWS', nws_ft: 3.0, reading_ft: 12.58, gap_ft: 9.58 } })} />);
  expect(html).toContain('Check the gauge');
  expect(html).toContain('3.0');
  expect(html).toContain('12.6');
  const ok = renderToStaticMarkup(
    <ForecastPanel selected={{ station_id: 'x' }} hour={0} forecast={fc({
      reading_check: { status: 'AGREES', nws_ft: 1.9, reading_ft: 1.9 } })} />);
  expect(ok).not.toContain('Check the gauge');
});
