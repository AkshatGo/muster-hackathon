import type { ReactNode } from "react";

import { Verdict } from "@/components/Verdict";
import type { ApiError, Decision, Lang } from "@/lib/api";

export function Problem({ error }: { error: ApiError | null }) {
  if (!error) return null;
  return (
    <p className="problem" role="alert">
      {error.status === 401 ? "Sign in to run the demo here." : error.message}{" "}
      {error.status === 401 && <a href="/sign-in/?next=/demo/">Sign in</a>}
    </p>
  );
}

export function Stamp({ children, lang }: { children: ReactNode; lang?: Lang }) {
  return (
    <span className="stamp" lang={lang}>
      <Verdict verdict="BLOCK">{children}</Verdict>
    </span>
  );
}

/** The written reason, exactly as Muster stored it. */
export function Reason({ decision, lang }: { decision: Decision; lang: Lang }) {
  return (
    <div className="reason" lang={lang}>
      <p>{decision.rule.text}</p>
      {decision.because.length > 0 && (
        <details>
          <summary>{lang === "hi" ? "पूरा कारण देखें" : "See the evidence"}</summary>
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

export function Speed({ ms, slowed }: { ms: number | null; slowed: boolean }) {
  if (ms === null) return null;
  const took = ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
  return (
    <p className="speed">
      Ran live in {took}
      {slowed ? ", shown slowly so you can read it." : "."}
    </p>
  );
}
