import { useState, useEffect } from 'react';

export function useForecast(apiBase, station) {
  const [forecast, setForecast] = useState(null);
  const [loading,  setLoading]  = useState(false);
  const [error,    setError]    = useState(null);

  useEffect(() => {
    if (!station) { setForecast(null); return; }

    const ctrl = new AbortController();
    setLoading(true);
    setError(null);

    const url = station.live
      ? `${apiBase}/live/${station.station_id}`
      : `${apiBase}/forecast`;

    const opts = station.live
      ? { signal: ctrl.signal }
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            station_id:        station.station_id,
            current_height_ft: station.current_height_ft || 10.0,
            rate_1h:           station.rate_1h || 0,
            latitude:          station.latitude,
            longitude:         station.longitude,
          }),
          signal: ctrl.signal,
        };

    fetch(url, opts)
      .then(async (r) => {
        if (!r.ok) {
          // The API answers some refusals with an explanation worth reading —
          // a 422 for a gauge outside the model's trained range says exactly
          // which gauges those are and why no forecast follows. Throwing away
          // the body turned that into "API error: 422".
          let detail = null;
          try {
            const body = await r.json();
            detail = body?.detail || null;
          } catch { /* not JSON; fall through to the status line */ }
          const err = new Error(detail || `API error: ${r.status}`);
          err.status = r.status;
          err.explained = Boolean(detail);
          throw err;
        }
        return r.json();
      })
      .then(data => { setForecast(data); setLoading(false); })
      .catch(err => {
        if (err.name !== 'AbortError') {
          setError({ message: err.message, status: err.status || null,
                     explained: Boolean(err.explained) });
          setLoading(false);
        }
      });

    return () => ctrl.abort();
  }, [apiBase, station?.station_id]);

  return { forecast, loading, error };
}
