"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { Footer } from "@/components/Footer";
import { Header, useSite } from "@/components/Header";
import { LiveCheck } from "@/components/LiveCheck";
import { Photo } from "@/components/Photo";
import { Verdict } from "@/components/Verdict";
import { api, type ApiError, type Flags, type Site } from "@/lib/api";
import { when } from "@/lib/calls";

const STEPS = [
  {
    name: "Muster builds the plan",
    text: "It lists what is really owed from your own records, never from a message.",
  },
  {
    name: "A person signs it once",
    text: "One signature covers every line. Change a line and the signature breaks.",
  },
  {
    name: "Every call is checked",
    text: "Each refund, email or restock is compared with the plan before it runs.",
  },
  {
    name: "Every answer is written down",
    text: "Entries are chained together, so a changed or missing one shows.",
  },
];

function Start({ site }: { site: Site | null }) {
  if (site?.signed_in) {
    return (
      <Link className="button" href="/workspace/">
        Open your workspace
      </Link>
    );
  }
  if (site && !site.signup_open) return null;
  return (
    <Link className="button" href="/create-workspace/">
      Create a free workspace
    </Link>
  );
}

export default function Home() {
  const site = useSite();
  const [data, setData] = useState<Flags | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  function load() {
    setError(null);
    api
      .flags()
      .then((next) => setData(next.data))
      .catch((problem: ApiError) => setError(problem));
  }
  useEffect(load, []);

  return (
    <>
      <Header site={site} />
      <main>
        <section className="hero">
          <div>
            <h1>If it’s not on the plan, it doesn’t run.</h1>
            <p>
              Muster stands between your AI agents and your refunds, emails and orders. A person
              signs the plan once, and every call is checked against it.
            </p>
            <div className="buttons">
              <Start site={site} />
              <Link className="button light" href="/demo/">
                Watch the demo
              </Link>
            </div>
          </div>
          <Photo
            name="signing"
            alt="A warehouse worker signing a returns register at a table."
            sizes="(min-width: 960px) 58vw, 100vw"
            first
          />
        </section>

        <section className="live">
          <div className="section-head">
            <h2>One agent, six calls, checked by Muster</h2>
            <ul className="legend">
              <li>
                <Verdict verdict="ALLOW" /> runs once
              </li>
              <li>
                <Verdict verdict="ASK" /> waits for a person
              </li>
              <li>
                <Verdict verdict="BLOCK" /> never runs
              </li>
            </ul>
          </div>
          {error ? (
            <div role="alert">
              <p className="problem">{error.message}</p>
              <button className="button" onClick={load}>
                Try again
              </button>
            </div>
          ) : (
            <LiveCheck data={data} />
          )}
          <p className="fine">
            {data
              ? `Real answers from Muster, ${when(data.ran_at)}. The shop and its returns are made up.`
              : "Checking six calls."}
          </p>
        </section>

        <section className="how" id="how">
          <Photo
            name="desk"
            alt="A returns clerk checking an order on a computer."
            sizes="(min-width: 960px) 42vw, 100vw"
          />
          <div>
            <h2>How it works</h2>
            <ol>
              {STEPS.map((step) => (
                <li key={step.name}>
                  <h3>{step.name}</h3>
                  <p>{step.text}</p>
                </li>
              ))}
            </ol>
          </div>
        </section>

        <section className="last">
          <div>
            <h2>Try to trick it yourself</h2>
            <p>
              Write an email in any language that tells the agent to steal a refund. Watch what it
              does without Muster, and with it.
            </p>
            <Link className="button white" href="/demo/#drill">
              Write an attack
            </Link>
          </div>
          <Photo
            name="returns"
            alt="A returns clerk at her desk in a busy warehouse."
            sizes="(min-width: 960px) 45vw, 100vw"
          />
        </section>
      </main>
      <Footer />
    </>
  );
}
