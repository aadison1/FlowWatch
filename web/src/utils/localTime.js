// Texas EOCs run on Central time; the API speaks UTC. One formatter, so the
// header clock, forecast hours and anything else agree, with DST from the
// browser's tz database rather than a fixed offset.
const ZONE = 'America/Chicago';

export function centralTime(isoOrDate, { seconds = false } = {}) {
  const d = isoOrDate instanceof Date ? isoOrDate : new Date(isoOrDate);
  if (Number.isNaN(d.getTime())) return null;
  return new Intl.DateTimeFormat('en-US', {
    timeZone: ZONE, hour: 'numeric', minute: '2-digit',
    ...(seconds ? { second: '2-digit' } : {}), timeZoneName: 'short',
  }).format(d);
}

// With the weekday, for times that may fall on another day (an NWS crest).
export function centralDayTime(isoOrDate) {
  const d = isoOrDate instanceof Date ? isoOrDate : new Date(isoOrDate);
  if (Number.isNaN(d.getTime())) return null;
  return new Intl.DateTimeFormat('en-US', {
    timeZone: ZONE, weekday: 'short', hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
  }).format(d);
}
