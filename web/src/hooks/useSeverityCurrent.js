import { useState, useEffect } from 'react';

// Polling interval matches how often it's actually worth re-checking live
// USGS conditions for a full-state overview — not meant to be as fresh as
// a single-station /live/ lookup, which always fetches on demand.
const POLL_MS = 5 * 60 * 1000;

export function useSeverityCurrent(apiBase) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;

    function load() {
      fetch(`${apiBase}/severity/current`)
        .then(r => r.json())
        .then(json => {
          if (!cancelled) {
            setData(json);
            setLoading(false);
          }
        })
        .catch(() => {
          if (!cancelled) setLoading(false);
        });
    }

    load();
    const interval = setInterval(load, POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [apiBase]);

  return { severityData: data, loading };
}
