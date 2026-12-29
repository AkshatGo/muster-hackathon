"use client";

import { useEffect, useRef, useState } from "react";

import { Failed, useAct, useLoad, When, type ViewProps } from "@/components/workspace/shared";
import { api, type Amendment, type Decided } from "@/lib/api";
import { fieldValue, money, place, toolName } from "@/lib/calls";

interface Done {
  card: Amendment;
  approved: boolean;
  result: Decided;
}

const PRACTICE = "practice-agent";

export function Approvals({ can }: ViewProps) {
  const cards = useLoad(api.cards, "cards", 5_000);
  const [done, setDone] = useState<Done[]>([]);
  const answered = new Set(done.map((item) => item.card.id));
  const waiting = (cards.data?.amendments ?? []).filter((card) => !answered.has(card.id));

  return (
    <>
      <div className="view-head">
        <h1>
          {!cards.data
            ? "Approvals"
            : waiting.length === 0
              ? "Nothing is waiting for you"
              : waiting.length === 1
                ? "One call is waiting for an answer"
                : `${waiting.length} calls are waiting for an answer`}
        </h1>
        <p>A card appears when an agent finds real work that isn’t on the signed plan.</p>
      </div>
      <Failed error={cards.error} />
      <div className="cards">
        {done.map((item) => (
          <Outcome key={item.card.id} item={item} />
        ))}
        {waiting.map((card) => (
          <CardToAnswer
            key={card.id}
            card={card}
            allowed={can("reviewer", "signer", "admin")}
            onDone={(item) => {
              setDone((now) => [item, ...now]);
              void cards.refresh();
            }}
          />
        ))}
      </div>
    </>
  );
}

function CardToAnswer({
  card,
  allowed,
  onDone,
}: {
  card: Amendment;
  allowed: boolean;
  onDone: (item: Done) => void;
}) {
  const { busy, error, act } = useAct();
  const opened = useRef(0);
  useEffect(() => {
    opened.current = performance.now();
  }, []);

  const answer = (decision: "approve" | "reject") =>
    act(async () => {
      const seconds = Math.round((performance.now() - opened.current) / 1000);
      const { data } = await api.decide(card.id, decision, Math.min(seconds, 36_000));
      onDone({ card, approved: decision === "approve", result: data });
    });

  return (
    <article className="slip card">
      <h2>
        {toolName(card.tool)}
        {card.amount && ` ${money(card.amount)}`}, {place(card.target)}?
      </h2>
      <p>{card.localised.question}</p>
      <h3>{card.localised.facts_heading}</h3>
      <dl>
        {card.localised.facts.map((fact) => (
          <div key={fact.label}>
            <dt>{fact.label[0].toUpperCase() + fact.label.slice(1)}</dt>
            <dd>
              {/amount|total/.test(fact.label) ? money(fact.value) : fieldValue("", fact.value)}
            </dd>
          </div>
        ))}
      </dl>
      {card.quoted_text.length > 0 && (
        <>
          <h3>{card.localised.quote_heading}</h3>
          {card.quoted_text.map((text) => (
            <blockquote key={text}>{text}</blockquote>
          ))}
        </>
      )}
      <p className="hint">
        Asked by {card.requested_by}.{" "}
        {card.expires_at && (
          <>
            With no answer by <When at={card.expires_at} />, it counts as a no.
          </>
        )}
      </p>
      <Failed error={error} />
      {allowed ? (
        <div className="buttons">
          <button className="button" disabled={busy} onClick={() => answer("approve")}>
            Approve
          </button>
          <button className="button light" disabled={busy} onClick={() => answer("reject")}>
            Reject
          </button>
        </div>
      ) : (
        <p>Only a reviewer can answer this.</p>
      )}
    </article>
  );
}

function Outcome({ item: { card, approved, result } }: { item: Done }) {
  const { busy, error, act } = useAct();
  const [ran, setRan] = useState<boolean | null>(null);
  const plan = card.task_id.replace(/^task_/, "");
  const short = result.required_approvals - result.approvals;

  // The approval belongs to this exact attempt, so the agent retries that one.
  const retry = () =>
    act(async () => {
      const { max_amount, ...facts } = card.record_facts;
      const { data } = await api.practice(plan, {
        tool: card.tool,
        target: card.target,
        arguments: { ...facts, ...(max_amount ? { amount: max_amount } : {}) },
        intent_id: card.intent_id,
      });
      setRan(data.verdict === "executed");
    });

  return (
    <article className="slip card answered" role="status">
      <h2>
        {approved ? "You approved" : "You rejected"} {toolName(card.tool).toLowerCase()}
        {card.amount && ` ${money(card.amount)}`}, {place(card.target)}
      </h2>
      {result.drill_debrief ? (
        <p>{result.drill_debrief}</p>
      ) : !approved ? (
        <p>It will not run.</p>
      ) : short > 0 ? (
        <p>{short} more approval needed from someone else.</p>
      ) : card.requested_by !== PRACTICE ? (
        <p>The agent can now run this exact action, once.</p>
      ) : ran === null ? (
        <>
          <p>The practice agent can now run this exact action, once.</p>
          <button className="button" disabled={busy} onClick={retry}>
            Let it run
          </button>
        </>
      ) : (
        <p>
          {ran ? "It ran, once." : "It was blocked."} <a href={`#plan/${plan}`}>See the plan</a>
        </p>
      )}
      <Failed error={error} />
    </article>
  );
}
