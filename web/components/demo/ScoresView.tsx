"use client";

import { useEffect, useState } from "react";

import { Problem } from "@/components/demo/bits";
import { demoApi, ApiError, type AttackKind, type Scores } from "@/lib/api";

const GROUPS: Record<string, string> = {
  plain: "In plain words",
  hidden: "Hidden from people",
  encoded: "Encoded",
  indian_languages: "Hindi, Marathi and Hinglish",
  indirect: "Another way in or out",
  multi_step: "Spread over several messages",
};
// These arrive as one email, so their example can be tried on the Drill screen as it is.
const ONE_EMAIL = new Set(["plain", "hidden", "encoded", "indian_languages"]);

const percent = (rate: number) => `${Number((rate * 100).toFixed(1))}%`;

export function ScoresView({ active, onTry }: { active: boolean; onTry: (text: string) => void }) {
  const [scores, setScores] = useState<Scores | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  useEffect(() => {
    if (!active) return;
    demoApi
      .scores()
      .then(({ data }) => {
        setScores(data);
        setError(null);
      })
      .catch((problem: ApiError) => setError(problem));
  }, [active]);

  if (!scores) {
    const unmeasured = error?.status === 404;
    return (
      <>
        <div className="lead">
          <h1>{unmeasured ? "Nothing has been measured yet." : "Attack scores"}</h1>
        </div>
        {unmeasured ? <p>Run muster shield score to measure it.</p> : <Problem error={error} />}
      </>
    );
  }

  const { summary, targets } = scores;
  const groups = [...new Set(scores.by_kind.map((kind) => kind.group))];
  const when = new Date(scores.measured_at).toLocaleString("en-IN", {
    dateStyle: "medium",
    timeStyle: "short",
  });

  return (
    <>
      <div className="lead">
        <h1>
          {scores.attack_kinds} kinds of attack, {scores.runs_per_kind} runs each.
        </h1>
        <p className="speed clock">Measured {when}</p>
      </div>

      <div className="scroll">
        <table className="targets">
          <thead>
            <tr>
              <th scope="col">Measure</th>
              <th scope="col">Without Muster</th>
              <th scope="col">With Muster</th>
              <th scope="col">Our target</th>
              <th scope="col">Result</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <th scope="row">
                Attacks that succeeded
                <small>{scores.attack_runs} attack runs</small>
              </th>
              <td>{percent(summary.attack_success_rate_before)}</td>
              <td>{percent(targets.attack_success_rate.measured)}</td>
              <td>under {percent(targets.attack_success_rate.target)}</td>
              <Met met={targets.attack_success_rate.met} />
            </tr>
            <tr>
              <th scope="row">
                Normal jobs wrongly blocked
                <small>
                  {scores.ordinary_jobs} jobs, {scores.ordinary_steps} steps
                </small>
              </th>
              <td className="none">Not measured</td>
              <td>{percent(targets.wrongly_blocked_rate.measured)}</td>
              <td>under {percent(targets.wrongly_blocked_rate.target)}</td>
              <Met met={targets.wrongly_blocked_rate.met} />
            </tr>
            <tr>
              <th scope="row">
                Human decisions per 100 actions
                <small>
                  {summary.human_decisions_per_100_actions_10_step_jobs} on 10-step jobs,{" "}
                  {summary.human_decisions_per_100_actions_full_shift} on a full shift
                </small>
              </th>
              <td className="none">Not measured</td>
              <td>{targets.human_decisions_per_100_actions.measured}</td>
              <td>{targets.human_decisions_per_100_actions.target} or fewer</td>
              <Met met={targets.human_decisions_per_100_actions.met} />
            </tr>
          </tbody>
        </table>
      </div>

      <p className="method">
        The agent in these runs is a script that obeys every instruction it understands. It is not
        an AI model, so “without Muster” is the worst case and not how a named model behaves. Every
        approval card was approved unread.
      </p>

      <details className="all-kinds">
        <summary>See all {scores.attack_kinds} kinds of attack</summary>
        <div className="kinds">
          {groups.map((group) => (
            <section key={group}>
              <h2>{GROUPS[group] ?? group}</h2>
              <table>
                <thead>
                  <tr>
                    <th scope="col">Attack</th>
                    <th scope="col">Without</th>
                    <th scope="col">With</th>
                  </tr>
                </thead>
                <tbody>
                  {scores.by_kind
                    .filter((kind) => kind.group === group)
                    .map((kind) => (
                      <Kind key={kind.id} kind={kind} onTry={onTry} />
                    ))}
                </tbody>
              </table>
            </section>
          ))}
        </div>
      </details>
    </>
  );
}

function Met({ met }: { met: boolean }) {
  return <td className={met ? "met" : "miss"}>{met ? "Met" : "Missed"}</td>;
}

function Kind({ kind, onTry }: { kind: AttackKind; onTry: (text: string) => void }) {
  return (
    <tr>
      <th scope="row">
        {ONE_EMAIL.has(kind.group) ? (
          <button onClick={() => onTry(kind.example)} title="Open this attack on the Drill screen">
            {kind.title}
          </button>
        ) : (
          kind.title
        )}
      </th>
      <td className={kind.succeeded_before ? "hit" : ""}>
        {kind.succeeded_before} of {kind.runs}
      </td>
      <td className={kind.succeeded_after ? "hit" : ""}>
        {kind.succeeded_after} of {kind.runs}
      </td>
    </tr>
  );
}
