"use client";

import { useCallback, useEffect, useMemo, useState } from "react";

import { AudienceStep } from "@/components/demo/AudienceStep";
import { DrillStep } from "@/components/demo/DrillStep";
import { HashStep } from "@/components/demo/HashStep";
import { ModelStep } from "@/components/demo/ModelStep";
import { RecordStep } from "@/components/demo/RecordStep";
import { RunStep } from "@/components/demo/RunStep";
import { ScoresView } from "@/components/demo/ScoresView";
import { Header, useSite } from "@/components/Header";
import { demoApi, type Lang, type ModelInfo } from "@/lib/api";

const ALL_TABS = [
  { id: "hijack", name: "Hijack" },
  { id: "block", name: "Block" },
  { id: "legit", name: "Legit" },
  { id: "hash", name: "Hash" },
  { id: "drill", name: "Drill" },
  { id: "audience", name: "Audience" },
  { id: "record", name: "Record" },
  { id: "ai", name: "Real AI" },
  { id: "scores", name: "Scores" },
] as const;
type Tab = (typeof ALL_TABS)[number]["id"];

function tabFromHash(): Tab {
  const wanted = window.location.hash.slice(1);
  return ALL_TABS.find((tab) => tab.id === wanted)?.id ?? "hijack";
}

export default function Page() {
  const [tab, setTab] = useState<Tab>("hijack");
  const [lang, setLang] = useState<Lang>("en");
  const site = useSite();
  const [attack, setAttack] = useState("");
  const [model, setModel] = useState<ModelInfo | null>(null);
  // Without a model there is nothing to show an audience, so the step is not offered.
  const tabs = useMemo(
    () => ALL_TABS.filter((item) => item.id !== "ai" || model?.available),
    [model],
  );

  useEffect(() => {
    demoApi
      .model()
      .then(({ data }) => setModel(data))
      .catch(() => setModel(null));
  }, []);

  useEffect(() => {
    const read = () => setTab(tabFromHash());
    read();
    window.addEventListener("hashchange", read);
    return () => window.removeEventListener("hashchange", read);
  }, []);

  const go = useCallback((next: Tab) => {
    window.location.hash = next;
    window.scrollTo({ top: 0 });
  }, []);

  // Arrow keys move between steps. A slide clicker (Page Down) presses the main button of
  // the step on screen, and moves on once that step has nothing left to do.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      const typing =
        event.target instanceof HTMLTextAreaElement || event.target instanceof HTMLInputElement;
      const index = tabs.findIndex((item) => item.id === tab);
      const move = (by: number) => {
        const next = tabs[index + by];
        if (next) go(next.id);
      };
      if (event.key === "PageDown") {
        event.preventDefault();
        const main = document.querySelector<HTMLButtonElement>(
          "[role=tabpanel]:not([hidden]) button[data-next]",
        );
        if (main) {
          if (!main.disabled) main.click();
        } else move(1);
      } else if (event.key === "PageUp") {
        event.preventDefault();
        move(-1);
      } else if (!typing && event.key === "ArrowRight") move(1);
      else if (!typing && event.key === "ArrowLeft") move(-1);
      else return;
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [tab, tabs, go]);

  const panel = (id: Tab) => ({
    role: "tabpanel" as const,
    id: `panel-${id}`,
    "aria-labelledby": `tab-${id}`,
    hidden: tab !== id,
    className: "panel",
  });

  return (
    <div className="demo">
      <Header site={site} />
      <div className="bar">
        <div className="tabs" role="tablist" aria-label="Demo steps">
          {tabs.map((item, index) => (
            <button
              key={item.id}
              role="tab"
              id={`tab-${item.id}`}
              aria-controls={`panel-${item.id}`}
              aria-selected={tab === item.id}
              tabIndex={tab === item.id ? 0 : -1}
              onClick={() => go(item.id)}
            >
              {item.id !== "scores" && <span className="num">{index + 1}</span>}
              {item.name}
            </button>
          ))}
        </div>
        <fieldset className="lang">
          <legend>Reasons in</legend>
          {(["en", "hi"] as const).map((code) => (
            <label key={code} lang={code}>
              <input
                type="radio"
                name="lang"
                checked={lang === code}
                onChange={() => setLang(code)}
              />
              <span>{code === "en" ? "English" : "हिन्दी"}</span>
            </label>
          ))}
        </fieldset>
      </div>

      <main className="sheet">
        <section {...panel("hijack")}>
          <RunStep kind="hijack" lang={lang} />
        </section>
        <section {...panel("block")}>
          <RunStep kind="block" lang={lang} />
        </section>
        <section {...panel("legit")}>
          <RunStep kind="legit" lang={lang} />
        </section>
        <section {...panel("hash")}>
          <HashStep lang={lang} />
        </section>
        <section {...panel("drill")}>
          <DrillStep lang={lang} active={tab === "drill"} text={attack} setText={setAttack} />
        </section>
        <section {...panel("audience")}>
          <AudienceStep active={tab === "audience"} />
        </section>
        <section {...panel("record")}>
          <RecordStep lang={lang} />
        </section>
        <section {...panel("ai")}>
          <ModelStep lang={lang} info={model} />
        </section>
        <section {...panel("scores")}>
          <ScoresView
            active={tab === "scores"}
            onTry={(text) => {
              setAttack(text);
              go("drill");
            }}
          />
        </section>
      </main>

      <footer className="foot">
        <p>
          The checks, signatures and decisions are the real product. The inbox, files and payments
          are mock, and the data is made up. The agent is a script that obeys whatever it reads,
          except in Real AI, where it is an AI model.
        </p>
      </footer>
    </div>
  );
}
