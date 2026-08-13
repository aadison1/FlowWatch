import { useState, useEffect } from 'react';

/**
 * Polls /health for connection state AND the model's real identity.
 *
 * The header badge used to hardcode "XGBoost + LSTM · F1 0.87". The v4
 * bundle reports lstm_trained: false — no LSTM was ever trained into it —
 * so the UI was advertising an ensemble that does not exist, to the exact
 * audience this project is meant to be pitched to. /health already returns
 * model_type and mean_severity_f1, so the badge now states what is actually
 * loaded and goes quiet when it can't confirm.
 */
export function useHealth(apiBase, intervalMs = 30000) {
  const [health, setHealth] = useState(null);
  const [connected, setConnected] = useState(false);

  useEffect(() => {
    let alive = true;

    const poll = () => {
      fetch(`${apiBase}/health`)
        .then((r) => {
          if (!r.ok) throw new Error(`status ${r.status}`);
          return r.json();
        })
        .then((data) => {
          if (!alive) return;
          setHealth(data);
          setConnected(true);
        })
        .catch(() => {
          if (!alive) return;
          setConnected(false);
        });
    };

    poll();
    const t = setInterval(poll, intervalMs);
    return () => { alive = false; clearInterval(t); };
  }, [apiBase, intervalMs]);

  return { health, connected };
}
