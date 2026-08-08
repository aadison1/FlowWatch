import { useState, useEffect } from 'react';

// A pan/zoom, weather-app-style map is exactly the kind of tool people
// reach for on a phone mid-storm — this is the one boolean the whole
// responsive pass hangs off of, rather than scattering raw window.innerWidth
// checks (or CSS media queries, which don't fit this codebase's
// everything-is-inline-styles convention) across every component.
const BREAKPOINT_PX = 640;

export function useIsMobile() {
  const [isMobile, setIsMobile] = useState(
    typeof window !== 'undefined' ? window.innerWidth <= BREAKPOINT_PX : false
  );

  useEffect(() => {
    function onResize() {
      setIsMobile(window.innerWidth <= BREAKPOINT_PX);
    }
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  return isMobile;
}
