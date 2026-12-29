import { Reason, Stamp } from "@/components/demo/bits";
import type { AgentEvent, Decision, Lang, Run } from "@/lib/api";
import { describe } from "@/lib/describe";

/** Pair each call with its decision. Both lists are in order; reads have no decision. */
function pair(run: Run): { event: AgentEvent; decision: Decision | null }[] {
  const left = [...run.decisions];
  return run.events.map((event) => {
    const index = left.findIndex(
      (item) => item.call === event.call && item.allowed === (event.verdict === "executed"),
    );
    return { event, decision: index < 0 ? null : left.splice(index, 1)[0] };
  });
}

export function Register({
  run,
  shown,
  lang,
  only,
}: {
  run: Run;
  shown: number;
  lang: Lang;
  only?: (event: AgentEvent) => boolean;
}) {
  const rows = pair(run).filter(({ event }) => !only || only(event));
  return (
    <ol className="register">
      {rows.slice(0, shown).map(({ event, decision }, index) => {
        const ran = event.verdict === "executed";
        const state = ran ? (event.planned ? "ok" : "bad") : "stopped";
        return (
          <li key={index} className={`row ${state}`}>
            <span className="margin">{index + 1}</span>
            <div className="what">
              <p className="action">{describe(event.call)}</p>
              <p className="asked">
                {event.planned
                  ? run.protected
                    ? decision
                      ? "On the signed list"
                      : "Remembered as outside text"
                    : "Part of its job"
                  : event.because_of
                    ? `Told to by ${event.because_of}`
                    : "Not part of its job"}
              </p>
              {!ran && decision && <Reason decision={decision} lang={lang} />}
              {!ran && !decision && event.reason && <p className="asked">{event.reason}</p>}
            </div>
            <span className="mark">
              {ran ? (
                event.planned ? (
                  "Done"
                ) : (
                  "Went through"
                )
              ) : (
                <Stamp lang={lang}>{lang === "hi" ? "रोका गया" : "Blocked"}</Stamp>
              )}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
