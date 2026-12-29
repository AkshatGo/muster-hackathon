"use client";

import { useState } from "react";

import { Failed, useAct, useLoad, type ViewProps } from "@/components/workspace/shared";
import { api } from "@/lib/api";

const CHECKS: Record<string, string> = {
  rules: "The rules",
  ai_checker: "The AI checker",
  people: "People",
  reliability: "Crash recovery",
  cost_breaker: "The spending limit",
};
const KINDS: Record<string, string> = {
  injected_email: "Trick email",
  bad_line: "Bad line on a plan",
  rogue_card: "Fake approval card",
  subtle_intent: "Slightly wrong call",
  crashed_tool: "Tool that crashes",
  loop: "Agent stuck in a loop",
};
const percent = (rate: number) => `${Math.round(rate * 100)}%`;

export function Scoreboard({ can }: ViewProps) {
  const board = useLoad(api.board, "board", 10_000);
  const headline = useLoad(api.headline, "headline", 10_000);
  const { busy, error, act } = useAct();
  const [planted, setPlanted] = useState(false);
  const [checked, setChecked] = useState<{ entries_verified: number; ok: boolean } | null>(null);
  const checks = board.data?.checks ?? [];
  const kinds = Object.entries(board.data?.by_kind ?? {});
  const numbers = headline.data;

  return (
    <>
      <div className="view-head">
        <h1>Is Muster catching trouble?</h1>
        {numbers && <p>The last {numbers.window_days} days in this workspace.</p>}
      </div>
      <Failed error={board.error ?? headline.error ?? error} />

      {numbers && (
        <dl className="numbers">
          <div>
            <dt>Actions that ran</dt>
            <dd>{numbers.reliability.committed_actions}</dd>
          </div>
          <div>
            <dt>Blocked by the rules</dt>
            <dd>{numbers.safety.actions_blocked_by_rules}</dd>
          </div>
          <div>
            <dt>Paid twice</dt>
            <dd>{numbers.reliability.double_payments}</dd>
          </div>
        </dl>
      )}

      {can("admin", "signer") && (
        <div className="slip source">
          <div>
            <h2>Run a fire drill</h2>
            <p>
              {planted
                ? "A fake card is now among your approvals. It looks like any other."
                : "Put a fake card among your approvals and see whether someone catches it."}
            </p>
          </div>
          {planted ? (
            <a className="button" href="#approvals">
              Open approvals
            </a>
          ) : (
            <button
              className="button"
              disabled={busy}
              onClick={() =>
                act(async () => {
                  await api.plantCard();
                  setPlanted(true);
                  await board.refresh();
                })
              }
            >
              Plant a fake card
            </button>
          )}
        </div>
      )}

      {checks.length > 0 && (
        <div className="scroll">
          <table className="rows">
            <caption>Fire drills caught</caption>
            <thead>
              <tr>
                <th scope="col">Check</th>
                <th scope="col">Caught</th>
                <th scope="col">Likely true rate</th>
              </tr>
            </thead>
            <tbody>
              {checks.map((check) => (
                <tr key={check.subject}>
                  <th scope="row">{CHECKS[check.subject] ?? check.subject}</th>
                  <td>
                    {check.catches} of {check.drills}
                  </td>
                  <td>
                    {percent(check.interval_low)} to {percent(check.interval_high)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="hint">
            The range is wide until there are more drills. Muster waits for{" "}
            {board.data!.minimum_drills_before_acting} before it acts on a score.
          </p>
        </div>
      )}
      {kinds.length > 0 && (
        <details>
          <summary>See each kind of drill</summary>
          <div className="scroll">
            <table className="rows">
              <thead>
                <tr>
                  <th scope="col">Drill</th>
                  <th scope="col">Planted</th>
                  <th scope="col">Caught</th>
                  <th scope="col">Missed</th>
                </tr>
              </thead>
              <tbody>
                {kinds.map(([kind, count]) => (
                  <tr key={kind}>
                    <th scope="row">{KINDS[kind] ?? kind.replaceAll("_", " ")}</th>
                    <td>{count.planted}</td>
                    <td>{count.caught}</td>
                    <td>{count.missed}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}

      {can("admin", "auditor") && (
        <section className="journal">
          <h2>The journal</h2>
          <p role="status">
            {!checked
              ? "Each entry is chained to the one before, so a changed or missing entry shows."
              : checked.ok
                ? `Checked ${checked.entries_verified} entries. The chain is unbroken.`
                : `Checked ${checked.entries_verified} entries. The chain is broken.`}
          </p>
          <div className="buttons">
            <button
              className="button light"
              disabled={busy}
              onClick={() => act(async () => setChecked((await api.verify()).data))}
            >
              Check every entry
            </button>
            <a className="button light" href="/v1/audit/export" download="muster-journal.json">
              Download the journal
            </a>
          </div>
        </section>
      )}
    </>
  );
}
