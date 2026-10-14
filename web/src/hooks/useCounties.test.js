import { rollupCounties } from './useCounties';

/**
 * County rollups. An emergency manager is responsible for a county, not for
 * Texas, so this is the unit the dashboard has to get right.
 */

const st = (fips, name, cur, peak, extra = {}) => ({
  station_id: `s${Math.random()}`,
  county_code: fips,
  county_name: name,
  current_severity: cur,
  peak_severity: peak,
  data_status: 'OK',
  ...extra,
});

function asMap(list) {
  const out = {};
  list.forEach((s, i) => { out[`id${i}`] = s; });
  return out;
}

test('gauge totals come from the roster, not from what the sweep returned', () => {
  // Dallas has 18 gauges; a sweep in which only 7 reported must not present
  // Dallas as a 7-gauge county. Absence is not an all-clear.
  const { byFips } = rollupCounties(
    asMap([st('48113', 'Dallas County', 'NONE', 'NONE')]),
    { '48113': 18 }
  );
  expect(byFips['48113'].total).toBe(18);
  expect(byFips['48113'].stations).toHaveLength(1);
});

test('without a roster the total falls back to what is present, never zero', () => {
  const { byFips } = rollupCounties(
    asMap([st('48113', 'Dallas County', 'NONE', 'NONE')]), undefined);
  expect(byFips['48113'].total).toBe(1);
});

test('no statewide data yields no counties rather than throwing', () => {
  expect(rollupCounties(undefined).counties).toEqual([]);
  expect(rollupCounties(null).counties).toEqual([]);
});

test('groups stations by county', () => {
  const { counties } = rollupCounties(asMap([
    st('48113', 'Dallas County', 'NONE', 'NONE'),
    st('48113', 'Dallas County', 'NONE', 'NONE'),
    st('48201', 'Harris County', 'NONE', 'NONE'),
  ]));
  expect(counties).toHaveLength(2);
  expect(counties.find(c => c.fips === '48113').stations).toHaveLength(2);
});

test('county severity is the worst of its gauges, not the first or the average', () => {
  const { byFips } = rollupCounties(asMap([
    st('48113', 'Dallas County', 'NONE', 'NONE'),
    st('48113', 'Dallas County', 'LOW', 'CRITICAL'),
    st('48113', 'Dallas County', 'NONE', 'MODERATE'),
  ]));
  expect(byFips['48113'].worstPeak).toBe('CRITICAL');
  expect(byFips['48113'].worstNow).toBe('LOW');
});

test('worst counties sort first so trouble is never below the fold', () => {
  const { counties } = rollupCounties(asMap([
    st('48001', 'Anderson County', 'NONE', 'NONE'),
    st('48201', 'Harris County', 'NONE', 'HIGH'),
    st('48113', 'Dallas County', 'NONE', 'MODERATE'),
  ]));
  expect(counties.map(c => c.name)).toEqual([
    'Harris County', 'Dallas County', 'Anderson County',
  ]);
});

test('counties at equal severity sort alphabetically', () => {
  const { counties } = rollupCounties(asMap([
    st('48201', 'Harris County', 'NONE', 'NONE'),
    st('48113', 'Dallas County', 'NONE', 'NONE'),
  ]));
  expect(counties.map(c => c.name)).toEqual(['Dallas County', 'Harris County']);
});

test('stations with no county are skipped, not grouped under a blank county', () => {
  const { counties } = rollupCounties(asMap([
    st('', '', 'NONE', 'CRITICAL'),
    st('48113', 'Dallas County', 'NONE', 'NONE'),
  ]));
  expect(counties).toHaveLength(1);
  expect(counties[0].fips).toBe('48113');
});

test('a dark gauge still counts as a gauge but not as reporting', () => {
  const { byFips } = rollupCounties(asMap([
    st('48113', 'Dallas County', 'NONE', 'NONE'),
    st('48113', 'Dallas County', 'NONE', 'NONE', { data_status: 'OUTAGE' }),
  ]));
  expect(byFips['48113'].stations).toHaveLength(2);
  expect(byFips['48113'].reporting).toBe(1);
});

test('an unknown severity string does not outrank a real one', () => {
  const { byFips } = rollupCounties(asMap([
    st('48113', 'Dallas County', 'NONE', 'HIGH'),
    st('48113', 'Dallas County', 'NONE', 'WAT'),
  ]));
  expect(byFips['48113'].worstPeak).toBe('HIGH');
});

test('a snapshot without county_code produces nothing rather than a fake county', () => {
  // The pre-schema-2 statewide cache had no county fields at all. Showing
  // one giant unnamed county would have been worse than showing none.
  const legacy = asMap([{ station_id: 'a', current_severity: 'NONE', peak_severity: 'NONE' }]);
  expect(rollupCounties(legacy).counties).toEqual([]);
});

describe('ranking prefers official flood stages', () => {
  const st = (id, fips, peak, conf) => ({
    station_id: id, county_code: fips, county_name: `C${fips}`,
    current_severity: 'NONE', peak_severity: peak, threshold_confidence: conf, data_status: 'OK',
  });

  it('an estimated-stage CRITICAL cannot outrank an official HIGH', () => {
    const { counties } = rollupCounties({
      a: st('a', '1', 'CRITICAL', 'estimated'),
      b: st('b', '2', 'HIGH', 'official'),
    });
    expect(counties.map((c) => c.fips)).toEqual(['2', '1']);
    expect(counties[1].worstFromEstimatedOnly).toBe(true);
    expect(counties[0].worstFromEstimatedOnly).toBe(false);
  });

  it('among counties with no official alarm, the estimated one still ranks first', () => {
    const { counties } = rollupCounties({
      a: st('a', '1', 'NONE', 'official'),
      b: st('b', '2', 'CRITICAL', 'estimated'),
    });
    expect(counties[0].fips).toBe('2');
    expect(counties[0].worstPeakOfficial).toBe('NONE');
  });
});

describe('county flood chance', () => {
  it('is the highest chance at an official gauge, and names it', () => {
    const { counties } = rollupCounties({
      a: { station_id: 'a', station_name: 'Official A', county_code: '1', county_name: 'C1',
           current_severity: 'NONE', peak_severity: 'NONE', threshold_confidence: 'official',
           data_status: 'OK', hourly: [{ h: 1, p_mod: 0.03 }, { h: 6, p_mod: 0.22 }] },
      b: { station_id: 'b', station_name: 'Estimated B', county_code: '1', county_name: 'C1',
           current_severity: 'NONE', peak_severity: 'NONE', threshold_confidence: 'estimated',
           data_status: 'OK', hourly: [{ h: 1, p_mod: 0.9 }] },
    });
    expect(counties[0].maxChanceOfficial).toBe(0.22);   // the estimated gauge's 0.9 does not count
    expect(counties[0].maxChanceStation).toBe('Official A');
  });
});

test('an unrated gauge is listed but cannot colour its county', () => {
  // Resaca del Rancho Viejo: an estimated ladder spanning 0.26 ft read
  // MODERATE on a 0.07 ft wiggle. It is forecast, not rated.
  const { byFips } = rollupCounties(
    asMap([
      st('48061', 'Cameron County', 'MODERATE', 'MODERATE', { threshold_confidence: 'unrated' }),
      st('48061', 'Cameron County', 'NONE', 'LOW', { threshold_confidence: 'estimated' }),
    ]),
    { '48061': 2 }
  );
  const c = byFips['48061'];
  expect(c.stations).toHaveLength(2);
  expect(c.worstNow).toBe('NONE');
  expect(c.worstPeak).toBe('LOW');
});
