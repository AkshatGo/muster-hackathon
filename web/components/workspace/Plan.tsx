"use client";

import { useState } from "react";

import { Practice } from "@/components/workspace/Practice";
import { STATUS } from "@/components/workspace/Plans";
import { Failed, useAct, useLoad, When, Why, type ViewProps } from "@/components/workspace/shared";
import { Verdict } from "@/components/Verdict";
import { api, type Line, type Timestamped } from "@/lib/api";
import { fieldValue, money, place, shortCall, toolName, when } from "@/lib/calls";
import { parseCall } from "@/lib/describe";

const TABS = [
  { id: "actions", name: "Allowed actions" },
  { id: "try", name: "Try it" },
  { id: "history", name: "History" },
] as const;
type Tab = (typeof TABS)[number]["id"];

/** Everything a signed line fixes, as the arguments a call would carry. */
export function lineValues(line: Line): Record<string, string> {
  const { equals, max_amount, amount_field } = line.limits;
  return max_amount === null ? { ...equals } : { [amount_field]: max_amount, ...equals };
}

export function Plan({ id, can }: ViewProps & { id: string }) {
  const plan = useLoad(() => api.plan(id), id, 5_000);
  const log = useLoad(() => api.decisions(id), id, 5_000);
  const { busy, error, act } = useAct();
  const [stopping, setStopping] = useState(false);
  const [tab, setTab] = useState<Tab>("actions");
  const refresh = () => Promise.all([plan.refresh(), log.refresh()]);

  const detail = plan.data;
  if (!detail) {
    return (
      <>
        <div className="view-head">
          <h1>Plan</h1>
        </div>
        <Failed error={plan.error} />
      </>
    );
  }
  const order = detail.work_order;
  const draft = order.status === "DRAFT";
  const signed = order.status === "SIGNED";
  const lines = [...order.lines].sort(
    (a, b) => a.target.localeCompare(b.target) || a.tool.localeCompare(b.tool),
  );
  const left = lines.filter((line) => line.uses_left > 0).length;
  const total = lines.reduce((sum, line) => sum + Number(line.limits.max_amount ?? 0), 0);
  const currency = lines[0]?.limits.currency;

  const tried = log.data?.decisions ?? [];
  const canTry = signed && can("admin", "signer", "reviewer");
  const tabs = TABS.filter((item) => item.id !== "try" || canTry);
  const shown = draft || (tab === "try" && !canTry) ? "actions" : tab;

  const leftOutRecords = detail.rejected_records.length > 0 && (
    <section className="left-out">
      <h2>Left out of this plan</h2>
      <ul>
        {detail.rejected_records.map((item) => (
          <li key={item.record_id}>
            <b>Record {item.record_id}</b> {leftOut(item.reason)}
          </li>
        ))}
      </ul>
    </section>
  );
  const stop = !stopping ? (
    <button className="plain" onClick={() => setStopping(true)}>
      Stop this plan
    </button>
  ) : (
    <form
      className="stop"
      onSubmit={(event) => {
        event.preventDefault();
        const reason = String(new FormData(event.currentTarget).get("reason")).trim();
        void act(async () => {
          await api.revoke(id, reason);
          setStopping(false);
          await refresh();
        });
      }}
    >
      <label htmlFor="reason">Why are you stopping it?</label>
      <input id="reason" name="reason" minLength={3} maxLength={500} required autoFocus />
      <button className="button danger" disabled={busy}>
        Stop this plan
      </button>
      <button type="button" className="plain" onClick={() => setStopping(false)}>
        Keep it running
      </button>
    </form>
  );

  return (
    <>
      <a className="back" href="#plans">
        All plans
      </a>
      <div className="view-head">
        <h1>
          {draft
            ? `Sign for ${lines.length} actions`
            : signed
              ? `${left} of ${lines.length} actions left to run`
              : `${STATUS[order.status]}. Nothing more can run`}
        </h1>
        <p>
          {total > 0 && `At most ${money(total, currency)} can be refunded. `}
          {order.signed_by && `Signed by ${order.signed_by}. `}
          {draft || signed ? "Valid until " : "Was valid until "}
          <When at={order.expires_at} />.
        </p>
      </div>
      <Failed error={plan.error ?? error} />

      {draft &&
        (can("signer", "admin") ? (
          <div className="slip signing-bar">
            <p>
              Check the list below. Your signature covers every line, and nothing can run without
              it.
            </p>
            <button
              className="button"
              disabled={busy}
              onClick={() =>
                act(async () => {
                  await api.sign(id, detail.hash_to_sign);
                  await refresh();
                })
              }
            >
              {busy ? "Signing…" : "Sign this plan"}
            </button>
          </div>
        ) : (
          <p>Only a signer can sign this plan.</p>
        ))}

      {!draft && (
        <div className="tabs" role="tablist" aria-label="Parts of this plan">
          {tabs.map((item) => (
            <button
              key={item.id}
              role="tab"
              id={`tab-${item.id}`}
              aria-selected={shown === item.id}
              aria-controls="plan-panel"
              onClick={() => setTab(item.id)}
            >
              {item.name}
              {item.id === "history" && tried.length > 0 && <span>{tried.length}</span>}
            </button>
          ))}
        </div>
      )}

      <div id="plan-panel" className="plan-panel">
        {shown === "try" && (
          <Practice id={id} lines={lines} onDone={refresh} onHistory={() => setTab("history")} />
        )}
        {shown === "history" && <Log entries={tried} currency={currency} />}
        {shown === "actions" && (
          <>
            <div className="scroll">
              <table className="rows">
                <thead>
                  <tr>
                    <th scope="col">Action</th>
                    <th scope="col">For</th>
                    <th scope="col">Exactly this</th>
                    {!draft && <th scope="col">Status</th>}
                  </tr>
                </thead>
                <tbody>
                  {lines.map((line) => (
                    <tr key={line.line_id} className={line.uses_left ? "" : "spent"}>
                      <th scope="row">{toolName(line.tool)}</th>
                      <td>{place(line.target)}</td>
                      <td>
                        {Object.entries(lineValues(line)).map(([field, value]) => (
                          <span className="value" key={field}>
                            {field === line.limits.amount_field && "Up to "}
                            {fieldValue(field, value, line.limits.currency)}
                          </span>
                        ))}
                      </td>
                      {!draft && <td>{line.uses_left ? "Not used yet" : "Done"}</td>}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {leftOutRecords}
            <details className="signature">
              <summary>Signature details</summary>
              <dl>
                <div>
                  <dt>{draft ? "Your signature will cover" : "Fingerprint"}</dt>
                  <dd className="print">{detail.hash_to_sign ?? order.approval_hash}</dd>
                </div>
                <div>
                  <dt>Built</dt>
                  <dd>
                    <When at={order.created_at} /> by {order.created_by}
                  </dd>
                </div>
                {signed && (
                  <div>
                    <dt>Checked just now</dt>
                    <dd>
                      {detail.signature_verifies
                        ? "The lines still match the signature"
                        : "The lines no longer match the signature"}
                    </dd>
                  </div>
                )}
              </dl>
            </details>
            {signed && can("signer", "admin") && stop}
          </>
        )}
      </div>
      <Failed error={log.error} />
    </>
  );
}

/** The gate's reason for leaving a record out, in a sentence where it has a common shape. */
function leftOut(reason: string): string {
  const setter = /^\w+='([^']+)' is not a trusted process$/.exec(reason);
  return setter
    ? `was marked as received by the ${setter[1].replaceAll("_", " ")}, which isn’t a process you trust.`
    : reason;
}

function Log({ entries, currency }: { entries: Timestamped[]; currency?: string }) {
  return (
    <section className="log" aria-live="polite">
      {entries.length === 0 ? (
        <p>
          No agent has made a call yet. Each one will appear here with the reason for its answer.
        </p>
      ) : (
        <ol>
          {[...entries].reverse().map((entry) => {
            const { tool, target, args } = parseCall(entry.call);
            return (
              <li key={entry.seq}>
                <Verdict verdict={entry.verdict} />
                <div>
                  <h3>
                    {shortCall(tool, args, currency)}, {place(target)}
                  </h3>
                  <Why decision={entry} />
                </div>
                <p className="entry">
                  Entry {entry.seq}, {when(entry.at)}
                </p>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
