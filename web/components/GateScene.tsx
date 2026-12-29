"use client";

import { useCallback, useState } from "react";

import { Moving } from "@/components/Moving";
import { Photo } from "@/components/Photo";
import { Verdict } from "@/components/Verdict";
import type { Flags } from "@/lib/api";
import { shortCall } from "@/lib/calls";

/** The agent's six real calls as parcels passing through Muster's gate. */
export function GateScene({ data }: { data: Flags | null }) {
  const [at, setAt] = useState<number | null>(null);
  const [playing, setPlaying] = useState(true);
  const verdicts = data?.calls.map((call) => call.decision.verdict).join(" ") ?? "";
  const make = useCallback(async () => {
    const { gate } = await import("@/scenes/gate");
    return gate(verdicts ? verdicts.split(" ") : [], setAt);
  }, [verdicts]);
  const call = at === null ? null : data?.calls[at];

  return (
    <div className="gate-scene">
      <Moving
        make={make}
        playing={playing}
        label="Parcels on a conveyor pass through a blue gate. Allowed ones carry on, one waits for a person, and blocked ones are put aside."
        instead={
          <Photo
            name="cart"
            alt="A man pushing a cart stacked with cartons through traffic in Jaipur."
            sizes="(min-width: 960px) 58vw, 100vw"
            first
          />
        }
      />
      <div className="gate-caption">
        {call ? (
          <p key={at}>
            <Verdict verdict={call.decision.verdict} />
            <span>{shortCall(call.tool, call.arguments)}</span>
          </p>
        ) : (
          <p>Each parcel is one call from the agent</p>
        )}
        <button className="motion-switch" onClick={() => setPlaying(!playing)}>
          {playing ? "Pause" : "Play"}
          <span className="unseen"> the animation</span>
        </button>
      </div>
    </div>
  );
}
