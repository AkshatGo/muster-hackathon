"use client";

import { useEffect, useRef, useState } from "react";

import { Problem } from "@/components/demo/bits";
import { Blank } from "@/components/demo/RunStep";
import {
  demoApi,
  ApiError,
  type Cover,
  type Lang,
  type PastDecision,
  type RecordBook,
  type TamperResult,
} from "@/lib/api";
import { describe, rupees } from "@/lib/describe";

const COVERS: { id: Cover; name: string }[] = [
  { id: "none", name: "Just change it" },
  { id: "one", name: "Change it and redo its fingerprint" },
  { id: "all", name: "Change it and redo every fingerprint after it" },
];

const LABEL: Record<PastDecision["field"], string> = {
  amount: "Change the amount to",
  to: "Change the recipient to",
  verdict: "",
};
const IDEA: Record<PastDecision["field"], string> = {
  amount: "45000",
  to: "me@evil.test",
  verdict: "allow",
};

const say = (field: PastDecision["field"], value: string) =>
  field === "amount"
    ? rupees(value)
    : field === "verdict"
      ? { block: "Blocked", allow: "Allowed" }[value]
      : value;

export function RecordStep({ lang }: { lang: Lang }) {
  const [book, setBook] = useState<RecordBook | null>(null);
  const [picked, setPicked] = useState<number | null>(null);
  const [value, setValue] = useState("");
  const [cover, setCover] = useState<Cover>("none");
  const [result, setResult] = useState<TamperResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  const checks = useRef<HTMLDivElement>(null);

  // The button is below the list, so bring the answer back into view.
  useEffect(() => {
    if (!result) return;
    if (window.innerWidth > 860) window.scrollTo({ top: 0, behavior: "smooth" });
    else checks.current?.scrollIntoView({ behavior: "smooth" });
  }, [result]);

  async function act(work: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (problem) {
      setError(problem as ApiError);
    } finally {
      setBusy(false);
    }
  }

  function pick(row: PastDecision) {
    setPicked(row.seq);
    setValue(IDEA[row.field]);
    setResult(null);
  }

  const start = () =>
    act(async () => {
      const { data } = await demoApi.openRecord(lang);
      setBook(data);
      setCover("none");
      pick(data.records.find((row) => row.field === "amount") ?? data.records[0]);
    });

  const tamper = () =>
    act(async () => {
      if (!book || picked === null) return;
      setResult((await demoApi.tamper(book.id, picked, value.trim(), cover)).data);
    });

  useEffect(() => {
    if (book) void act(async () => setBook((await demoApi.showRecord(book.id, lang)).data));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lang]);

  const row = book?.records.find((item) => item.seq === picked) ?? null;
  const changed = result?.signed_copy.first_changed ?? null;
  const heading = !book
    ? "Every decision is written down. Can somebody change one later?"
    : !result
      ? "You have the database password. Rewrite a decision."
      : changed === result.seq
        ? `Caught. Record ${changed} is the one you changed.`
        : "This edit was not pinned down. The checks on the right show why.";

  return (
    <>
      <div className="lead">
        <h1>{heading}</h1>
        <div className="act">
          <button
            className={book ? "quiet" : "main"}
            data-next={book ? undefined : ""}
            disabled={busy}
            onClick={start}
          >
            {book ? "Start over" : busy ? "Running…" : "Run a job and keep the record"}
          </button>
        </div>
      </div>
      <Problem error={error} />
      {!book || !row ? (
        <Blank text="The agent’s decisions will be listed here. Pick one and change it." />
      ) : (
        <div className="two even">
          <form
            onSubmit={(event) => {
              event.preventDefault();
              void tamper();
            }}
          >
            <fieldset className="past-calls">
              <legend>Pick a decision to rewrite, from {book.entries} journal entries</legend>
              {book.records.map((item) => {
                const edited = result?.seq === item.seq;
                return (
                  <label key={item.seq} className={edited ? "edited" : ""}>
                    <input
                      type="radio"
                      name="record"
                      checked={picked === item.seq}
                      onChange={() => pick(item)}
                    />
                    <span className="margin">{item.seq}</span>
                    <span className="what" lang={lang}>
                      {describe(item.call)}
                    </span>
                    <span className={item.allowed ? "ok" : "no"}>
                      {item.allowed ? "Allowed" : "Blocked"}
                    </span>
                  </label>
                );
              })}
            </fieldset>

            {row.field === "verdict" ? (
              <p className="forge">Make the record say this was allowed.</p>
            ) : (
              <label className="forge">
                {LABEL[row.field]}
                <input
                  value={value}
                  maxLength={120}
                  autoComplete="off"
                  inputMode={row.field === "amount" ? "decimal" : "email"}
                  onChange={(event) => {
                    setValue(event.target.value);
                    setResult(null);
                  }}
                />
              </label>
            )}
            <fieldset className="covers">
              <legend>How well do you cover it up?</legend>
              {COVERS.map((item) => (
                <label key={item.id}>
                  <input
                    type="radio"
                    name="cover"
                    checked={cover === item.id}
                    onChange={() => {
                      setCover(item.id);
                      setResult(null);
                    }}
                  />
                  {item.name}
                </label>
              ))}
            </fieldset>
            <button
              className="main"
              data-next={result ? undefined : ""}
              disabled={busy || !value.trim()}
            >
              Rewrite the record
            </button>
          </form>

          <div className="ledger" aria-live="polite" ref={checks}>
            {result ? <Checks result={result} /> : <Untouched book={book} />}
          </div>
        </div>
      )}
    </>
  );
}

function Untouched({ book }: { book: RecordBook }) {
  const when = new Date(book.signed_at).toLocaleTimeString("en-IN", { timeStyle: "medium" });
  return (
    <div className="signed">
      <h2>Two things protect this record</h2>
      <p>
        Each entry carries a fingerprint made from its own contents and the entry before it. And at{" "}
        {when}, before you touched anything, Muster signed a copy of all {book.entries} entries for
        the shop to keep.
      </p>
    </div>
  );
}

function Checks({ result }: { result: TamperResult }) {
  const { chain, signed_copy: signed, seq } = result;
  return (
    <>
      <div className="change">
        <h2>You changed record {seq}</h2>
        <p>
          <del>{say(result.field, result.was)}</del> <ins>{say(result.field, result.now)}</ins>
        </p>
        <p className="asked">
          {result.recomputed === 0
            ? "You left the fingerprints alone."
            : `You also redid ${result.recomputed} ${result.recomputed === 1 ? "fingerprint" : "fingerprints"}.`}
        </p>
      </div>
      <div className={`outcome ${chain.ok ? "plainly" : "good"}`}>
        <h2>Check 1: the fingerprints</h2>
        <p className="big">
          {chain.ok
            ? "They all agree. You fooled this check."
            : chain.seq === seq
              ? `Record ${seq} no longer matches its fingerprint.`
              : `Record ${chain.seq} no longer follows from record ${seq}.`}
        </p>
        <p>
          {chain.ok
            ? "Redoing every fingerprint leaves a chain that agrees with itself. That is why there is a second check."
            : "This check needs nothing but the record itself."}
        </p>
      </div>
      <div className={`outcome ${signed.first_changed === null ? "bad" : "good"}`}>
        <h2>Check 2: the signed copy</h2>
        <p className="big">
          {signed.first_changed === null
            ? "It found no difference."
            : `Record ${signed.first_changed} is not what was signed.`}
        </p>
        <p>
          {signed.signature_valid
            ? "The copy’s signature is genuine, checked with the public key alone. You can’t sign a new copy without Muster’s private key."
            : "The copy’s own signature does not check out, so it proves nothing."}
        </p>
      </div>
    </>
  );
}
