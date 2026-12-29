import type { ReactNode } from "react";

import { ANSWER } from "@/lib/calls";

const SHAPE: Record<string, string> = {
  ALLOW: "m4.5 8.4 2.4 2.4 4.7-5.3",
  ASK: "M8 4.4v4.4M8 11.3v.1",
  BLOCK: "m5.2 5.2 5.6 5.6m0-5.6-5.6 5.6",
};

/** The answer Muster gave: a colour, a shape and a word, so no one has to rely on colour. */
export function Verdict({ verdict, children }: { verdict: string; children?: ReactNode }) {
  return (
    <span className={`verdict ${verdict.toLowerCase()}`}>
      <svg viewBox="0 0 16 16" aria-hidden="true">
        <circle cx="8" cy="8" r="8" />
        <path d={SHAPE[verdict] ?? SHAPE.BLOCK} />
      </svg>
      {children ?? ANSWER[verdict] ?? verdict}
    </span>
  );
}
