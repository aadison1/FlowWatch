import { useState, useEffect, useRef } from 'react';

// Matches the backend's STATEWIDE_REFRESH_INTERVAL_S (scripts/14_forecast_api.py)
// — no point polling faster than the cache itself actually changes.
const POLL_MS = 15 * 60 * 1000;
// Before the cache is populated (fresh API restart, first-ever cold start —
// the initial fetch can take several minutes), retry much sooner so the
// slider doesn't sit unusable for up to a full refresh interval.
const RETRY_WHILE_UNREADY_MS = 15 * 1000;

export function useStatewideForecast(apiBase) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const timerRef = useRef(null);

  useEffect(() => {
    let cancelled = false;

    function scheduleNext(delayMs) {
      if (cancelled) return;
      clearTimeout(timerRef.current);
      timerRef.current = setTimeout(load, delayMs);
    }

    function load() {
      fetch(`${apiBase}/forecast/statewide`)
        .then(async (r) => {
          if (r.status === 503) {
            if (!cancelled) setLoading(true);
            scheduleNext(RETRY_WHILE_UNREADY_MS);
            return null;
          }
          // any other error keeps the last good snapshot (its age_seconds
          // and generated_utc keep saying how old it is) and retries soon
          if (!r.ok) throw new Error(`HTTP ${r.status}`);
          return r.json();
        })
        .then((json) => {
          if (cancelled || json === null) return;
          if (!json || !json.stations) throw new Error('not a snapshot');
          // when it arrived, so its age can keep counting on the server's
          // figure rather than the viewer's (possibly wrong) clock
          json._fetchedAtMs = Date.now();
          setData(json);
          setLoading(false);
          scheduleNext(POLL_MS);
        })
        .catch(() => {
          if (cancelled) return;
          setLoading(false);
          scheduleNext(RETRY_WHILE_UNREADY_MS);
        });
    }

    load();
    return () => {
      cancelled = true;
      clearTimeout(timerRef.current);
    };
  }, [apiBase]);

  return { statewideData: data, loading };
}
