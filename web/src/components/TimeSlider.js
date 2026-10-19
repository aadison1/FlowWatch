import React, { useEffect, useRef, useState } from 'react';
import { centralTime } from '../utils/localTime';

// Hour 0 = "now" (live reading), 1-6 = the model's 6 real computed
// forecast horizons. The slider itself is continuous (not stepped) —
// values in between are a smooth interpolation of the two bracketing
// real predictions (see utils/interpolateSeverity.js), the same principle
// a weather-radar app uses to tween between discrete radar frames.
const MIN_HOUR = 0;
const MAX_HOUR = 6;
const LOOP_DURATION_MS = 14000; // full 0->6->0 playback cycle

// A slider value counts as "on" a real model hour (vs. interpolated
// in-between) within this tolerance — used only for the label caption.
const REAL_HOUR_EPSILON = 0.03;

export default function TimeSlider({ hour, onHourChange, playing, onPlayToggle, stale, ageSeconds, isMobile, offline,
                                     fetchedAtMs, readingUtc }) {
  // The age used to be frozen at fetch time; count it from generated_utc
  // against a clock that ticks (dashboard review 2026-10-18).
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNowMs(Date.now()), 30 * 1000);
    return () => clearInterval(id);
  }, []);
  const rafRef = useRef(null);
  const lastTsRef = useRef(null);

  useEffect(() => {
    if (!playing) {
      if (rafRef.current) cancelAnimationFrame(rafRef.current);
      lastTsRef.current = null;
      return;
    }

    function tick(ts) {
      if (lastTsRef.current == null) lastTsRef.current = ts;
      const deltaMs = ts - lastTsRef.current;
      lastTsRef.current = ts;

      onHourChange((h) => {
        const next = h + (deltaMs / LOOP_DURATION_MS) * MAX_HOUR;
        return next > MAX_HOUR ? next - MAX_HOUR : next;
      });
      rafRef.current = requestAnimationFrame(tick);
    }
    rafRef.current = requestAnimationFrame(tick);
    return () => {
      if (rafRef.current) cancelAnimationFrame(rafRef.current);
      lastTsRef.current = null;
    };
  }, [playing, onHourChange]);

  const isNow = hour <= REAL_HOUR_EPSILON;
  const nearestInt = Math.round(hour);
  const onRealHour = Math.abs(hour - nearestInt) <= REAL_HOUR_EPSILON;

  const label = isNow ? 'Now' : `T+${hour.toFixed(1)}h`;
  // Offline, the map keeps the last data it received. Calling that a "live
  // reading" beside a red "Service offline" dot is the one wording that
  // must not happen: stale data presented as live.
  // Forecast hours count from each gauge's latest reading, not from now.
  // readingUtc is the typical one in the snapshot; say the clock time.
  const baseMs = readingUtc ? Date.parse(readingUtc) : NaN;
  const atClock = !isNow && Number.isFinite(baseMs)
    ? (centralTime(new Date(baseMs + hour * 3600 * 1000)) || '') : '';
  // the clock time goes on the big label; the caption stays one short line
  const shownLabel = atClock ? `${label} · ~${atClock.replace(/ C[DS]T$/, '')}` : label;
  const captionTitle = atClock
    ? `About ${atClock}: ${hour.toFixed(1)} h after each gauge's latest reading (readings are typically ~40 min old)`
    : undefined;
  const caption = isNow
    ? (offline ? 'Last reading · offline' : 'Live reading')
    : (onRealHour ? 'Model forecast' : 'Interpolated')
      + (offline ? ' · offline' : '');

  // The statewide snapshot is cached to disk, so on a cold start the API can
  // serve one that's days old until the first background sweep finishes.
  // "20195m ago" is technically true and completely unreadable; step the
  // units so the staleness is legible at a glance.
  // the server's age when fetched, plus time since: a viewer's clock that
  // runs slow cannot make a stale sweep read "just now"
  const ageMin = ageSeconds != null
    ? Math.max(0, Math.round((ageSeconds + (fetchedAtMs ? (nowMs - fetchedAtMs) / 1000 : 0)) / 60))
    : null;
  const ageText =
    ageMin == null ? '' :
    ageMin < 1    ? 'just now' :
    ageMin < 60   ? `${ageMin}m ago` :
    ageMin < 1440 ? `${(ageMin / 60).toFixed(ageMin < 600 ? 1 : 0)}h ago` :
                    `${Math.round(ageMin / 1440)}d ago`;

  const sliderRow = (
    <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: 4, minWidth: 0 }}>
      <input
        type="range"
        min={MIN_HOUR}
        max={MAX_HOUR}
        step={0.01}
        value={hour}
        onChange={(e) => {
          if (playing) onPlayToggle();
          onHourChange(Number(e.target.value));
        }}
        style={{ width: '100%', accentColor: 'var(--signal)', cursor: 'pointer' }}
      />
      <div style={{
        display: 'flex', justifyContent: 'space-between',
        fontSize: 10, color: 'var(--silt-dim)', fontFamily: 'monospace',
      }}>
        {['Now', 'T+1h', 'T+2h', 'T+3h', 'T+4h', 'T+5h', 'T+6h'].map((t) => (
          <span key={t}>{t}</span>
        ))}
      </div>
    </div>
  );

  const playButton = (
    <button
      onClick={onPlayToggle}
      aria-label={playing ? 'Pause' : 'Play'}
      style={{
        background: 'var(--signal)',
        border: 'none',
        borderRadius: '50%',
        width: 34,
        height: 34,
        color: '#04121C',
        fontSize: 14,
        cursor: 'pointer',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        flexShrink: 0,
      }}
    >
      {playing ? '⏸' : '▶'}
    </button>
  );

  const infoBlock = (
    <div style={{ textAlign: isMobile ? 'left' : 'right', flexShrink: 0, minWidth: isMobile ? 0 : 130 }}>
      <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--datum)' }} title={captionTitle}>{shownLabel}</div>
      <div style={{ fontSize: 10, color: 'var(--silt-dim)' }} title={captionTitle}>{caption}</div>
      {ageMin != null && (
        <div
          style={{ fontSize: 10, color: stale ? 'var(--warn)' : 'var(--silt-dim)' }}
          title={stale ? 'Forecast refresh is running behind — showing the last good snapshot' : undefined}
        >
          {stale && '⚠ '}{ageText}
        </div>
      )}
    </div>
  );

  if (isMobile) {
    // Full-width, inset by margins rather than a fixed centered box (the
    // desktop layout's minWidth:420 alone overflowed a 390px phone), and
    // stacked into two rows so the info block doesn't fight the zoom
    // control for the same horizontal space.
    return (
      <div style={{
        position: 'absolute',
        bottom: 16,
        left: 12,
        right: 12,
        background: 'rgba(15, 25, 38, 0.94)',
        border: '1px solid var(--rule)',
        borderRadius: 12,
        padding: '10px 14px',
        backdropFilter: 'blur(8px)',
        zIndex: 700,
        display: 'flex',
        flexDirection: 'column',
        gap: 8,
        boxShadow: 'var(--shadow-panel)',
      }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          {playButton}
          {sliderRow}
        </div>
        {infoBlock}
      </div>
    );
  }

  return (
    <div className="time-slider" style={{
      position: 'absolute',
      bottom: 24,
      left: '50%',
      transform: 'translateX(-50%)',
      background: 'rgba(15, 25, 38, 0.94)',
      border: '1px solid var(--rule)',
      borderRadius: 12,
      padding: '12px 20px',
      backdropFilter: 'blur(8px)',
      zIndex: 700,
      display: 'flex',
      alignItems: 'center',
      gap: 14,
      minWidth: 420,
      boxShadow: 'var(--shadow-panel)',
    }}>
      {playButton}
      {sliderRow}
      {infoBlock}
    </div>
  );
}
