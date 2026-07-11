import { useState, useEffect } from 'react';

export function useStations(apiBase) {
  const [stations, setStations] = useState([]);
  const [loading,  setLoading]  = useState(true);

  useEffect(() => {
    fetch(`${apiBase}/stations`)
      .then(r => r.json())
      .then(data => {
        setStations(data.stations || []);
        setLoading(false);
      })
      .catch(() => setLoading(false));
  }, [apiBase]);

  return { stations, loading };
}
