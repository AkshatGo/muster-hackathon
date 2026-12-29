"use client";

import { Failed, useAct, useLoad, When, type ViewProps } from "@/components/workspace/shared";
import { api, type WorkOrder } from "@/lib/api";

export const STATUS: Record<WorkOrder["status"], string> = {
  DRAFT: "Waiting for a signature",
  SIGNED: "Signed",
  CLOSED: "Closed",
  REVOKED: "Stopped",
  EXPIRED: "Expired",
};

export function Plans({ session, can }: ViewProps) {
  const plans = useLoad(api.plans, "plans", 10_000);
  const sources = useLoad(api.sources, "sources");
  const { busy, error, act } = useAct();
  const list = plans.data?.work_orders ?? [];
  const waiting = list.filter((plan) => plan.status === "DRAFT").length;
  const signed = list.filter((plan) => plan.status === "SIGNED").length;
  const ready = plans.data && sources.data;

  const heading = !ready
    ? "Plans"
    : waiting
      ? `${waiting === 1 ? "One plan needs" : `${waiting} plans need`} a signature`
      : signed
        ? "Your agents have a signed plan"
        : "No plan is signed, so nothing can run";

  return (
    <>
      <div className="view-head">
        <h1>{heading}</h1>
      </div>
      <Failed error={plans.error ?? sources.error ?? error} />
      {ready && sources.data!.sources.length === 0 && (
        <div className="slip">
          <h2>This workspace has no records yet</h2>
          <p>
            Muster builds a plan from your own system of record, never from messages. Try it with a
            made-up returns queue first.
          </p>
          {can("admin") ? (
            <button
              className="button"
              disabled={busy}
              onClick={() =>
                act(async () => {
                  await api.sampleData(session.workspace_id);
                  await sources.refresh();
                })
              }
            >
              Load sample data
            </button>
          ) : (
            <p>Ask an admin of this workspace to connect one.</p>
          )}
        </div>
      )}
      {sources.data?.sources.map((source) => (
        <div className="slip source" key={source.id}>
          <div>
            <h2>{source.id.replaceAll("_", " ")}</h2>
            <p>Records from {source.system}. A new plan lists every return that is ready now.</p>
          </div>
          {can("admin", "signer") && (
            <button
              className="button"
              disabled={busy}
              onClick={() =>
                act(async () => {
                  const { data } = await api.build(source.id);
                  window.location.hash = `plan/${data.work_order.id}`;
                })
              }
            >
              {busy ? "Building…" : "Build a plan"}
            </button>
          )}
        </div>
      ))}
      {list.length > 0 && (
        <div className="scroll">
          <table className="rows">
            <thead>
              <tr>
                <th scope="col">Built</th>
                <th scope="col">Status</th>
                <th scope="col">Lines left</th>
                <th scope="col">Signed by</th>
              </tr>
            </thead>
            <tbody>
              {list.map((plan) => (
                <tr key={plan.id}>
                  <th scope="row">
                    <a href={`#plan/${plan.id}`}>
                      <When at={plan.created_at} />
                    </a>
                  </th>
                  <td>{STATUS[plan.status]}</td>
                  <td>
                    {plan.lines.filter((line) => line.uses_left > 0).length} of {plan.lines.length}
                  </td>
                  <td>{plan.signed_by ?? "Nobody yet"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
