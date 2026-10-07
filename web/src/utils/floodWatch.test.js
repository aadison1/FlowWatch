import { maxFloodChance, isOnWatch } from './floodWatch';

test('a gauge is on watch when any hour reaches the paging threshold', () => {
  const st = { hourly: [{ h: 1, p_mod: 0.02 }, { h: 3, p_mod: 0.25 }, { h: 6, p_mod: 0.1 }] };
  expect(maxFloodChance(st)).toBe(0.25);
  expect(isOnWatch(st)).toBe(true);
  expect(isOnWatch(st, 0.3)).toBe(false);
});

test('no probability (no moderate stage, older snapshot) is not a watch, and not an error', () => {
  expect(maxFloodChance({ hourly: [{ h: 1, p_mod: null }] })).toBe(null);
  expect(isOnWatch({ hourly: [{ h: 1 }] })).toBe(false);
  expect(isOnWatch(undefined)).toBe(false);
});
