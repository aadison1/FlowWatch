import { maxFloodChance, isOnWatch } from './floodWatch';

const official = (extra) => ({ threshold_confidence: 'official', ...extra });

test('an official gauge is on watch when an hour reaches the paging threshold', () => {
  const st = official({ hourly: [{ h: 1, p_mod: 0.02 }, { h: 3, p_mod: 0.25 }, { h: 6, p_mod: 0.1 }] });
  expect(maxFloodChance(st)).toBe(0.25);
  expect(isOnWatch(st)).toBe(true);
  expect(isOnWatch(st, 0.3)).toBe(false);
});

test('no probability (no moderate stage, older snapshot) is not a watch, and not an error', () => {
  expect(maxFloodChance({ hourly: [{ h: 1, p_mod: null }] })).toBe(null);
  expect(isOnWatch(official({ hourly: [{ h: 1 }] }))).toBe(false);
  expect(isOnWatch(undefined)).toBe(false);
});

test('the ring follows the dispatcher: official gauges, reliable horizon, upstream wave', () => {
  const hourly = [{ h: 1, p_mod: 0.05 }, { h: 5, p_mod: 0.6 }];
  // estimated stages never page
  expect(isOnWatch({ threshold_confidence: 'estimated', hourly })).toBe(false);
  // T+5 is past a 3 h reliable horizon: the dispatcher would not page on it
  expect(isOnWatch(official({ hourly, max_reliable_horizon_h: 3 }))).toBe(false);
  expect(maxFloodChance(official({ hourly, max_reliable_horizon_h: 3 }))).toBe(0.05);
  expect(isOnWatch(official({ hourly, max_reliable_horizon_h: null }))).toBe(true);
  // a wave upstream pages whatever the forecast says
  expect(isOnWatch(official({ hourly: [{ h: 1, p_mod: 0 }],
    upstream_wave: { upstream_name: 'Guadalupe Rv at Hunt', rise_3h_ft: 17.9 } }))).toBe(true);
});

test('as the dispatcher: cap 0 means all six hours, a river already flooding pages, class fallback', () => {
  const hourly = [{ h: 5, p_mod: 0.5 }];
  expect(isOnWatch(official({ hourly, max_reliable_horizon_h: 0 }))).toBe(true);
  expect(isOnWatch(official({ hourly: [{ h: 1, p_mod: 0 }], current_severity: 'HIGH' }))).toBe(true);
  expect(isOnWatch(official({ hourly: [{ h: 2, severity_code: 3 }] }))).toBe(true);
  expect(isOnWatch(official({ hourly: [{ h: 2, severity_code: 2 }] }))).toBe(false);
});
