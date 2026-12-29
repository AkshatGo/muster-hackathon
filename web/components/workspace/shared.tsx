"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, type Decision, type Session, type Timed } from "@/lib/api";
import { when } from "@/lib/calls";

export interface ViewProps {
  session: Session;
  can: (...roles: string[]) => boolean;
}

/** Load something, keep it fresh while the page is open, and say so when that fails. */
export function useLoad<T>(load: () => Promise<Timed<T>>, key: string, everyMs = 0) {
  const [state, setState] = useState<{ key: string; data: T } | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const latest = useRef(load);
  latest.current = load;

  const refresh = useCallback(async () => {
    try {
      const { data } = await latest.current();
      setState({ key, data });
      setError(null);
    } catch (problem) {
      setError(problem as ApiError);
    }
  }, [key]);

  useEffect(() => {
    void refresh();
    if (!everyMs) return;
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") void refresh();
    }, everyMs);
    return () => clearInterval(timer);
  }, [refresh, everyMs]);

  return { data: state?.key === key ? state.data : null, error, refresh };
}

/** One button press at a time, with its error kept beside it. */
export function useAct() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  async function act(work: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (problem) {
      setError(problem as ApiError);
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, act };
}

export function Failed({ error }: { error: ApiError | null }) {
  if (!error) return null;
  return (
    <p className="problem" role="alert">
      {error.message}
      {error.status === 401 && <a href="/sign-in/">Sign in again</a>}
    </p>
  );
}

/** Why, exactly as Muster wrote it in the journal. */
export function Why({ decision }: { decision: Decision }) {
  return (
    <div className="why">
      <p>{decision.rule.text}</p>
      {!decision.allowed && decision.because.length > 0 && (
        <details>
          <summary>See the evidence</summary>
          <ul>
            {decision.because.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

export function When({ at }: { at: string }) {
  return <time dateTime={at}>{when(at)}</time>;
}
