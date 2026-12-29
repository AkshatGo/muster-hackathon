"use client";

import { useEffect, useState } from "react";

import { Brand } from "@/components/Brand";
import { Approvals } from "@/components/workspace/Approvals";
import { Plan } from "@/components/workspace/Plan";
import { Plans } from "@/components/workspace/Plans";
import { Scoreboard } from "@/components/workspace/Scoreboard";
import { Failed, useLoad } from "@/components/workspace/shared";
import { Team } from "@/components/workspace/Team";
import { api, type ApiError, type Session } from "@/lib/api";

const VIEWS = [
  { id: "plans", name: "Plans" },
  { id: "approvals", name: "Approvals" },
  { id: "scoreboard", name: "Scoreboard" },
  { id: "team", name: "Team" },
] as const;

export default function Workspace() {
  const [session, setSession] = useState<Session | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  useEffect(() => {
    api
      .session()
      .then(({ data }) => setSession(data))
      .catch((problem: ApiError) => {
        if (problem.status === 401) window.location.replace("/sign-in/");
        else setError(problem);
      });
  }, []);

  return session ? (
    <SignedIn session={session} />
  ) : (
    <div className="desk-main">
      <Failed error={error} />
    </div>
  );
}

function SignedIn({ session }: { session: Session }) {
  const [route, setRoute] = useState("plans");
  const cards = useLoad(api.cards, "cards", 10_000);
  const waiting = cards.data?.amendments.length ?? 0;

  useEffect(() => {
    const read = () => {
      setRoute(window.location.hash.slice(1) || "plans");
      window.scrollTo({ top: 0 });
    };
    read();
    window.addEventListener("hashchange", read);
    return () => window.removeEventListener("hashchange", read);
  }, []);

  const [view, id] = route.split("/");
  const can = (...roles: string[]) => roles.some((role) => session.roles.includes(role));
  const props = { session, can };

  return (
    <div className="workspace">
      <header className="desk-side">
        <Brand />
        <nav aria-label="Workspace">
          {VIEWS.map((item) => {
            const here = view === item.id || (view === "plan" && item.id === "plans");
            return (
              <a key={item.id} href={`#${item.id}`} aria-current={here ? "page" : undefined}>
                {item.name}
                {item.id === "approvals" && waiting > 0 && <b>{waiting}</b>}
              </a>
            );
          })}
        </nav>
        <div className="who">
          <p title={session.email}>{session.workspace_name}</p>
          <button
            className="plain"
            onClick={() => api.signOut().finally(() => window.location.assign("/"))}
          >
            Sign out
          </button>
        </div>
      </header>
      <main className="desk-main">
        {view === "plan" && id ? (
          <Plan key={id} id={id} {...props} />
        ) : view === "approvals" ? (
          <Approvals {...props} />
        ) : view === "scoreboard" ? (
          <Scoreboard {...props} />
        ) : view === "team" ? (
          <Team {...props} />
        ) : (
          <Plans {...props} />
        )}
      </main>
    </div>
  );
}
