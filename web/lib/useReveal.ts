import { useCallback, useEffect, useState } from "react";

const STEP_MS = 420;

/**
 * Show a finished run one line at a time, so a room can read it. The run itself is over
 * before the first line appears; this only paces the reading.
 */
export function useReveal(total: number, runId: number): { shown: number; finish: () => void } {
  const [state, setState] = useState({ runId: 0, shown: 0 });
  const shown = state.runId === runId ? state.shown : 0;

  useEffect(() => {
    if (runId === 0) return;
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (still) {
      setState({ runId, shown: total });
      return;
    }
    let count = 0;
    setState({ runId, shown: 0 });
    const timer = setInterval(() => {
      count += 1;
      setState((now) => (now.runId === runId ? { runId, shown: Math.max(now.shown, count) } : now));
      if (count >= total) clearInterval(timer);
    }, STEP_MS);
    return () => clearInterval(timer);
  }, [runId, total]);

  const finish = useCallback(() => setState({ runId, shown: total }), [runId, total]);
  return { shown: Math.min(shown, total), finish };
}
