import { matchStations } from './StationSearch';

const stations = [
  { station_id: '08057000', station_name: 'Trinity Rv at Dallas, TX' },
  { station_id: '08057410', station_name: 'Trinity Rv bl Dallas, TX' },
  { station_id: '08171000', station_name: 'Blanco Rv at Wimberley, TX' },
];

test('the full station name matches', () => {
  expect(matchStations(stations, 'Trinity Rv at Dallas').map(s => s.station_id)).toEqual(['08057000']);
});

test('river and town in any order, any case', () => {
  expect(matchStations(stations, 'dallas TRINITY')).toHaveLength(2);
  expect(matchStations(stations, 'wimberley')[0].station_id).toBe('08171000');
});

test('station id and an empty query', () => {
  expect(matchStations(stations, '0817')[0].station_id).toBe('08171000');
  expect(matchStations(stations, '   ')).toEqual([]);
});
