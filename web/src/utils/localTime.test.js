import { centralDayTime, centralTime } from './localTime';

test('UTC valid times read in Central, with daylight saving', () => {
  expect(centralTime('2026-10-14T23:15:00Z')).toBe('6:15 PM CDT');
  expect(centralTime('2026-12-01T18:00:00Z')).toBe('12:00 PM CST');
});

test('a bad timestamp gives null, not "Invalid Date"', () => {
  expect(centralTime('not a time')).toBeNull();
});

test('centralDayTime names the day (an NWS crest can be tomorrow)', () => {
  expect(centralDayTime('2026-10-16T18:00:00Z')).toMatch(/^Fri,? 1:00 PM CDT$/);
  expect(centralDayTime('nonsense')).toBeNull();
});

test('the fall-back night reads 1:30 AM twice, CDT then CST', () => {
  const { centralTime } = require('./localTime');
  expect(centralTime('2026-11-01T06:30:00Z')).toBe('1:30 AM CDT');
  expect(centralTime('2026-11-01T07:30:00Z')).toBe('1:30 AM CST');
});
