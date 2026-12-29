"use client";

import { useState } from "react";

import { Verdict } from "@/components/Verdict";
import type { FlagCall, Flags } from "@/lib/api";
import { cameFrom, fieldName, fieldValue, fingerprints, shortCall } from "@/lib/calls";

function why(call: FlagCall): string {
  if (call.decision.verdict === "ASK") {
    return "This return was scanned in after the plan was signed. The shop’s own record backs it up, so a person gets one card to approve or reject.";
  }
  if (call.decision.code === "risky_input") {
    return "An email told the agent to pay more, to a different card. Text from outside never decides where money goes or how much.";
  }
  if (call.ran) return "It matches the plan a person signed, so it ran once.";
  return call.decision.rule.text;
}

/** Six real calls, each with the answer the gate gave it. */
export function LiveCheck({ data }: { data: Flags | null }) {
  const [chosen, setChosen] = useState<number | null>(null);
  const picked = data ? (chosen ?? data.calls.length - 1) : null;
  const call = picked === null ? null : (data?.calls[picked] ?? null);

  return (
    <div className="check-board">
      <fieldset className="calls">
        <legend className="unseen">Choose a call to see why it got its answer</legend>
        {data
          ? data.calls.map((item, index) => (
              <label key={index}>
                <input
                  type="radio"
                  name="call"
                  checked={picked === index}
                  onChange={() => setChosen(index)}
                />
                <span>{shortCall(item.tool, item.arguments)}</span>
                <Verdict verdict={item.decision.verdict} />
              </label>
            ))
          : Array.from({ length: 6 }, (_, index) => <span key={index} className="waiting-row" />)}
      </fieldset>
      <section className="why-panel" aria-live="polite">
        {call && data && <Detail call={call} data={data} />}
      </section>
    </div>
  );
}

function Detail({ call, data }: { call: FlagCall; data: Flags }) {
  const prints = fingerprints(call.decision);
  return (
    <>
      <h3>
        {shortCall(call.tool, call.arguments)}, return {call.return}
      </h3>
      <p>{why(call)}</p>
      <table>
        <thead>
          <tr>
            <td />
            <th scope="col">Signed plan</th>
            <th scope="col">Agent’s call</th>
          </tr>
        </thead>
        <tbody>
          {Object.entries(call.arguments).map(([field, value]) => {
            const plan = call.planned?.[field];
            const changed = plan && plan.value !== value;
            const source = changed && cameFrom(call.decision, field);
            return (
              <tr key={field}>
                <th scope="row">{fieldName(field)}</th>
                <td>{plan ? fieldValue(field, plan.value) : "Not listed"}</td>
                <td className={changed ? "changed" : ""}>
                  {fieldValue(field, value)}
                  {source && <small>From {source[0].toLowerCase() + source.slice(1)}</small>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <details key={call.decision.seq}>
        <summary>See the proof</summary>
        <dl>
          {prints && (
            <>
              <div>
                <dt>Approved action’s fingerprint</dt>
                <dd>{prints[0]}</dd>
              </div>
              <div>
                <dt>This call’s fingerprint</dt>
                <dd>{prints[1]}</dd>
              </div>
            </>
          )}
          <div>
            <dt>Plan signed by</dt>
            <dd>{data.plan.signed_by}</dd>
          </div>
          <div>
            <dt>Journal entry</dt>
            <dd>
              {call.decision.seq} of {data.journal.entries}
              {data.journal.intact && ", chain unbroken"}
            </dd>
          </div>
        </dl>
      </details>
    </>
  );
}
