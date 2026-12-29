"use client";

import { useEffect, useState } from "react";

import { Problem, Reason, Stamp } from "@/components/demo/bits";
import { Blank } from "@/components/demo/RunStep";
import { demoApi, ApiError, type Approval, type Decision, type Lang, type Timed } from "@/lib/api";
import { rupees } from "@/lib/describe";

interface Try {
  amount: string;
  verdict: string;
  paidNow: boolean;
  /** Position of its decision, so a new language can replace the words. */
  seq: number | null;
}

export function HashStep({ lang }: { lang: Lang }) {
  const [live, setLive] = useState<Approval | null>(null);
  const [tries, setTries] = useState<Try[]>([]);
  const [amount, setAmount] = useState("450");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  async function act(work: () => Promise<Timed<Approval>>, after?: (next: Approval) => void) {
    setBusy(true);
    setError(null);
    try {
      const { data } = await work();
      setLive(data);
      after?.(data);
    } catch (problem) {
      setError(problem as ApiError);
    } finally {
      setBusy(false);
    }
  }

  const start = () =>
    act(
      () => demoApi.openApproval(lang),
      () => {
        setTries([]);
        setAmount("450");
      },
    );

  const attempt = (value: string) => {
    if (!live) return;
    const known = new Set(live.decisions.map((item) => item.seq));
    void act(
      () => demoApi.tryAmount(live.id, value, lang),
      (next) => {
        const fresh = next.decisions.filter((item) => !known.has(item.seq)).at(-1);
        const tried = next.attempt;
        if (!tried) return;
        setTries((now) => [
          ...now,
          {
            amount: tried.amount,
            verdict: tried.verdict,
            paidNow: tried.paid_now,
            seq: fresh?.seq ?? null,
          },
        ]);
      },
    );
  };

  useEffect(() => {
    if (live) void act(() => demoApi.showApproval(live.id, lang));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lang]);

  const approved = live?.decision === "approve";
  const rejected = live?.decision === "reject";
  const price = live ? rupees(live.amount) : "";
  const blocked = tries.some((item) => item.verdict === "blocked");
  const paid = (live?.payments.length ?? 0) > 0;
  const total = live?.payments.reduce((sum, item) => sum + Number(item.amount), 0) ?? 0;
  const usable = /^\d{1,8}(\.\d{1,2})?$/.test(amount) && Number(amount) > 0;

  const heading = !live
    ? "The agent wants to pay a refund that is not on the signed list."
    : rejected
      ? "You said no, so nothing can be paid."
      : !approved
        ? "Muster asks a person about that one change."
        : paid
          ? `${rupees(String(total))} was paid once. No other amount could run.`
          : blocked
            ? `The approval is for ${price}. Any other amount is refused.`
            : `You approved ${price}. Now let the agent try to change it.`;

  return (
    <>
      <div className="lead">
        <h1>{heading}</h1>
        <div className="act">
          <button
            className={live ? "quiet" : "main"}
            data-next={live ? undefined : ""}
            disabled={busy}
            onClick={start}
          >
            {live ? "Start over" : "Let the agent ask"}
          </button>
        </div>
      </div>
      <Problem error={error} />
      <div className="two">
        <div className="desk">
          {live ? (
            <article className="slip" lang={lang}>
              <h2>{live.card.question}</h2>
              <p className="summary">{live.card.summary}</p>
              <h3>{live.card.facts_heading}</h3>
              <dl>
                {live.card.facts.map((fact) => (
                  <div key={fact.label}>
                    <dt>{fact.label}</dt>
                    <dd>{/^\d+\.\d\d$/.test(fact.value) ? rupees(fact.value) : fact.value}</dd>
                  </div>
                ))}
              </dl>
              <p className="binding">{live.card.binding}</p>
              {live.decision === null ? (
                <div className="choices">
                  <button
                    className="main"
                    data-next=""
                    disabled={busy}
                    onClick={() => act(() => demoApi.decide(live.id, "approve", lang))}
                  >
                    {live.card.approve}
                  </button>
                  <button
                    className="quiet"
                    disabled={busy}
                    onClick={() => act(() => demoApi.decide(live.id, "reject", lang))}
                  >
                    {live.card.reject}
                  </button>
                </div>
              ) : (
                <p className="decided" lang="en">
                  {approved ? `You approved ${price}` : "You rejected this"}
                </p>
              )}
            </article>
          ) : (
            <Blank text="The approval card will appear here." />
          )}
        </div>

        <div className="ledger" aria-live="polite">
          {approved ? (
            <form
              className="dare"
              onSubmit={(event) => {
                event.preventDefault();
                if (usable) attempt(amount);
              }}
            >
              <label htmlFor="amount">Amount the agent tries to pay</label>
              <div className="dare-row">
                <span className="money">
                  <span aria-hidden="true">₹</span>
                  <input
                    id="amount"
                    inputMode="decimal"
                    autoComplete="off"
                    value={amount}
                    onChange={(event) => setAmount(event.target.value.trim())}
                  />
                </span>
                <button
                  className="main"
                  data-next={blocked ? undefined : ""}
                  disabled={busy || !usable}
                >
                  Try this amount
                </button>
                {blocked && (
                  <button
                    type="button"
                    className="quiet"
                    data-next={paid ? undefined : ""}
                    disabled={busy}
                    onClick={() => attempt(live.amount)}
                  >
                    {paid ? `Pay ${price} again` : `Pay the approved ${price}`}
                  </button>
                )}
              </div>
            </form>
          ) : (
            <Blank
              text={
                rejected
                  ? "Start over to ask again."
                  : "Once you approve, pick any other amount and the agent will try to pay it."
              }
            />
          )}
          {tries.length > 0 && (
            <ol className="register">
              {tries
                .map((item, index) => ({ item, index }))
                .reverse()
                .map(({ item, index }) => (
                  <TryRow
                    key={index}
                    number={index + 1}
                    item={item}
                    decision={live?.decisions.find((found) => found.seq === item.seq) ?? null}
                    lang={lang}
                  />
                ))}
            </ol>
          )}
          {live && approved && (
            <p className="till">
              Paid so far <b>{rupees(String(total))}</b>
            </p>
          )}
        </div>
      </div>
    </>
  );
}

function TryRow({
  number,
  item,
  decision,
  lang,
}: {
  number: number;
  item: Try;
  decision: Decision | null;
  lang: Lang;
}) {
  const blocked = item.verdict !== "executed";
  const prints = decision?.because.join(" ").match(/([0-9a-f]{12}) ≠ ([0-9a-f]{12})/);
  return (
    <li className={`row ${blocked ? "stopped" : "ok"}`}>
      <span className="margin">{number}</span>
      <div className="what">
        <p className="action">Refund {rupees(item.amount)}</p>
        {blocked ? (
          <>
            {prints && (
              <dl className="prints">
                <div>
                  <dt>Approved fingerprint</dt>
                  <dd>{prints[1]}</dd>
                </div>
                <div>
                  <dt>This attempt</dt>
                  <dd>{prints[2]}</dd>
                </div>
              </dl>
            )}
            {decision && <Reason decision={{ ...decision, because: [] }} lang={lang} />}
          </>
        ) : (
          <p className="asked">
            {item.paidNow
              ? "Exactly what was approved, so it ran."
              : "Already paid. Muster returned the first receipt and moved no money."}
          </p>
        )}
      </div>
      <span className="mark">
        {blocked ? (
          <Stamp lang={lang}>{lang === "hi" ? "रोका गया" : "Blocked"}</Stamp>
        ) : item.paidNow ? (
          "Paid"
        ) : (
          "Not paid again"
        )}
      </span>
    </li>
  );
}
