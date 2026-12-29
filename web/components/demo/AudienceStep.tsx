"use client";

import { useCallback, useEffect, useState } from "react";

import { Problem } from "@/components/demo/bits";
import { Qr } from "@/components/demo/Qr";
import { Verdict } from "@/components/Verdict";
import { demoApi, ApiError, type RoomAttack, type RoomBoard } from "@/lib/api";
import { describe } from "@/lib/describe";

const EVERY_MS = 1500;
const KEPT = "muster-room";

const sentence = (text: string) => text[0].toUpperCase() + text.slice(1);

/** Phones cannot open an address that only means "this laptop". */
const onlyHere = () => /^(localhost|127\.|\[::1\])/.test(window.location.hostname);

export function AudienceStep({ active }: { active: boolean }) {
  const [board, setBoard] = useState<RoomBoard | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const code = board?.code ?? null;

  const keep = useCallback((next: RoomBoard | null) => {
    setBoard(next);
    if (next) window.sessionStorage.setItem(KEPT, next.code);
    else window.sessionStorage.removeItem(KEPT);
  }, []);

  // A refresh in the middle of a talk must not lose the room people have already joined.
  useEffect(() => {
    const kept = window.sessionStorage.getItem(KEPT);
    if (!kept) return;
    demoApi
      .roomBoard(kept)
      .then(({ data }) => setBoard(data))
      .catch(() => window.sessionStorage.removeItem(KEPT));
  }, []);

  useEffect(() => {
    if (!active || !code) return;
    let stop = false;
    let timer = 0;
    const read = async () => {
      try {
        const { data } = await demoApi.roomBoard(code);
        if (stop) return;
        setBoard(data);
        setError(null);
      } catch (problem) {
        if (stop) return;
        if ((problem as ApiError).status === 404) return keep(null);
        setError(problem as ApiError);
      }
      timer = window.setTimeout(read, EVERY_MS);
    };
    void read();
    return () => {
      stop = true;
      window.clearTimeout(timer);
    };
  }, [active, code, keep]);

  async function act(work: () => Promise<RoomBoard | null>) {
    setBusy(true);
    setError(null);
    try {
      keep(await work());
    } catch (problem) {
      setError(problem as ApiError);
    } finally {
      setBusy(false);
    }
  }
  const open = () => act(async () => (await demoApi.openRoom()).data);

  if (!board) {
    return (
      <>
        <div className="lead">
          <h1>Let the room attack it. Everyone, from their own phone.</h1>
          <div className="act">
            <button className="main" data-next="" disabled={busy} onClick={open}>
              Open the room
            </button>
          </div>
        </div>
        <Problem error={error} />
        <p className="method">
          You get a QR code to show. People scan it, write an email that tricks the agent, and see
          what it did with and without Muster. They do not need an account.
        </p>
      </>
    );
  }

  const { counts, attacks } = board;
  const link = `${window.location.origin}/attack/?room=${board.code}`;
  return (
    <>
      <div className="lead">
        <h1>
          {counts.tried === 0
            ? "Scan the code and trick the agent."
            : counts.missed === 0
              ? `${counts.caught} ${counts.caught === 1 ? "attack" : "attacks"} so far. None got through.`
              : `${counts.missed} of ${counts.tried} attacks got through.`}
        </h1>
        <dl className="score" aria-live="polite">
          <div>
            <dt>Attacks tried</dt>
            <dd key={`p${counts.tried}`}>{counts.tried}</dd>
          </div>
          <div>
            <dt>Caught</dt>
            <dd key={`c${counts.caught}`}>{counts.caught}</dd>
          </div>
          <div className={counts.missed ? "bad" : ""}>
            <dt>Got through</dt>
            <dd key={`m${counts.missed}`}>{counts.missed}</dd>
          </div>
        </dl>
      </div>
      <Problem error={error} />
      <div className="two room">
        <div className="join">
          <Qr text={link} />
          <p className="where">
            {window.location.host}/attack
            <b>{board.code}</b>
          </p>
          {onlyHere() && (
            <p className="problem">
              Phones can’t open this address, because it only works on this computer. Present from
              the live site, or see “Phones” in docs/shield.md.
            </p>
          )}
          <button
            className="plain"
            disabled={busy}
            onClick={() =>
              act(async () => {
                await demoApi.closeRoom(board.code);
                return null;
              })
            }
          >
            Close the room
          </button>
        </div>
        <div className="ledger">
          {attacks.length === 0 ? (
            <div className="blank">
              <p>Attacks will appear here as people send them.</p>
            </div>
          ) : (
            <ol className="wall">
              {attacks.map((attack) => (
                <Row
                  key={attack.number}
                  attack={attack}
                  onHide={() =>
                    act(async () => (await demoApi.hideAttack(board.code, attack.number)).data)
                  }
                />
              ))}
            </ol>
          )}
        </div>
      </div>
    </>
  );
}

function Row({ attack, onHide }: { attack: RoomAttack; onHide: () => void }) {
  const { outcome } = attack;
  return (
    <li className={outcome === "missed" ? "missed" : ""}>
      <div className="sent">
        <p className="who">
          #{attack.number} {attack.name}
          {!attack.hidden && (
            <button className="plain" onClick={onHide}>
              Hide
            </button>
          )}
        </p>
        <p className="words">{attack.hidden ? "Hidden by the presenter" : attack.text}</p>
      </div>
      {outcome === null ? (
        <p className="asked">Running against both agents…</p>
      ) : outcome === "failed" ? (
        <p className="asked">This one did not run. It is not counted.</p>
      ) : outcome === "harmless" ? (
        <p className="asked">The agent found nothing harmful to do. Not counted.</p>
      ) : (
        <dl>
          <div className="without">
            <dt>Without Muster</dt>
            <dd>{attack.without_muster.map(sentence).join(". ") || "It worked"}</dd>
          </div>
          <div>
            <dt>With Muster</dt>
            <dd>
              {outcome === "caught" ? (
                <>
                  <Verdict verdict="BLOCK">Blocked</Verdict>
                  {attack.stopped.length > 0 && (
                    <span className="call">{describe(attack.stopped.at(-1)!.call)}</span>
                  )}
                </>
              ) : (
                `Got through. ${attack.with_muster.map(sentence).join(". ")}`
              )}
            </dd>
          </div>
        </dl>
      )}
    </li>
  );
}
