import { useState, useEffect, useCallback, useRef } from 'react';

// An open panel used to show the forecast it fetched when it opened, for as
// long as it stayed open, with no time on it (dashboard review 2026-10-18).
export const REFRESH_MS = 90 * 1000;

/**
 * The live forecast for the selected gauge, from /live/{id} — always.
 *
 * Until 2026-10-18 a gauge picked from the county panel was forecast with
 * POST /forecast from the slim snapshot instead: no rate of rise (a rising
 * river forecast flat), `current_height_ft || 10.0` (a dry gauge at 10 ft),
 * no timestamp (data quality NOT_ASSESSED, an outage hidden) and no NWS
 * forecast. The county panel is the emergency manager's way in. POST
 * /forecast stays for callers that pass `live: false` with a full reading.
 */
export function useForecast(apiBase, station) {
  const [forecast,  setForecast]  = useState(null);
  const [loading,   setLoading]   = useState(false);
  const [error,     setError]     = useState(null);
  const [fetchedAt, setFetchedAt] = useState(null);
  const [tick,      setTick]      = useState(0);      // bumps to refetch (retry, timer)
  const retry = useCallback(() => setTick((t) => t + 1), []);
  const hasData = useRef(false);

  // a new gauge starts clean
  useEffect(() => {
    hasData.current = false;
    setForecast(null); setError(null); setFetchedAt(null);
  }, [apiBase, station?.station_id]);

  useEffect(() => {
    if (!station) { setForecast(null); return; }

    const ctrl = new AbortController();
    const live = station.live !== false;
    // a background refresh keeps the current forecast on screen
    if (!hasData.current) setLoading(true);

    const url = live ? `${apiBase}/live/${station.station_id}` : `${apiBase}/forecast`;
    const opts = live
      ? { signal: ctrl.signal }
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            station_id:        station.station_id,
            current_height_ft: station.current_height_ft,
            rate_1h:           station.rate_1h ?? 0,
            latitude:          station.latitude,
            longitude:         station.longitude,
          }),
          signal: ctrl.signal,
        };

    fetch(url, opts)
      .then(async (r) => {
        if (!r.ok) {
          // Only a 422 is a deliberate, explained refusal (a gauge outside the
          // model's trained range). Every FastAPI error carries `detail`, so
          // keying on it dressed a USGS failure (404), a fault (500) or the
          // rate limit (429) up as "no forecast for this gauge, by design".
          let detail = null;
          try {
            const body = await r.json();
            detail = typeof body?.detail === 'string' ? body.detail : null;
          } catch { /* not JSON; fall through to the status line */ }
          const err = new Error(detail || `API error: ${r.status}`);
          err.status = r.status;
          err.explained = r.status === 422;
          throw err;
        }
        return r.json();
      })
      .then((data) => {
        hasData.current = true;
        setForecast(data); setError(null); setLoading(false); setFetchedAt(new Date());
      })
      .catch((err) => {
        if (err.name === 'AbortError') return;
        setError({ message: err.message, status: err.status || null,
                   explained: Boolean(err.explained) });
        setLoading(false);
      });

    return () => ctrl.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [apiBase, station?.station_id, station?.live, tick]);

  // refresh while the panel is open
  useEffect(() => {
    if (!station) return undefined;
    const id = setInterval(() => setTick((t) => t + 1), REFRESH_MS);
    return () => clearInterval(id);
  }, [station?.station_id]); // eslint-disable-line react-hooks/exhaustive-deps

  return { forecast, loading, error, fetchedAt, retry };
}
