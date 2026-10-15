import { centralTime } from './localTime';

test('UTC valid times read in Central, with daylight saving', () => {
  expect(centralTime('2026-10-14T23:15:00Z')).toBe('6:15 PM CDT');
  expect(centralTime('2026-12-01T18:00:00Z')).toBe('12:00 PM CST');
});

test('a bad timestamp gives null, not "Invalid Date"', () => {
  expect(centralTime('not a time')).toBeNull();
});
