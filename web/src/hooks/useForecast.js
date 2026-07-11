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
      .then(r => {
        if (!r.ok) throw new Error(`API error: ${r.status}`);
        return r.json();
      })
      .then(data => { setForecast(data); setLoading(false); })
      .catch(err => {
        if (err.name !== 'AbortError') {
          setError(err.message);
          setLoading(false);
        }
      });

    return () => ctrl.abort();
  }, [apiBase, station?.station_id]);

  return { forecast, loading, error };
}
