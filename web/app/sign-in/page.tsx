"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";

import { AuthPage } from "@/components/AuthPage";
import { useSite } from "@/components/Header";
import { api, type ApiError } from "@/lib/api";

/** Only ever a page of this site, never an address someone put in the link. */
function nextPage(): string {
  const wanted = new URLSearchParams(window.location.search).get("next");
  return wanted === "/demo/" ? wanted : "/workspace/";
}

export default function SignIn() {
  const site = useSite();
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const key = String(new FormData(event.currentTarget).get("key") ?? "").trim();
    setBusy(true);
    setError(null);
    try {
      await api.signIn(key);
      window.location.assign(nextPage());
    } catch (problem) {
      setError(problem as ApiError);
      setBusy(false);
    }
  }

  return (
    <AuthPage
      site={site}
      photo="cart"
      alt="A man pushing a cart stacked with cartons through traffic in Jaipur."
    >
      <h1>Sign in</h1>
      <form onSubmit={submit}>
        <div className="field">
          <label htmlFor="key">Your key</label>
          <input
            id="key"
            name="key"
            type="password"
            autoComplete="current-password"
            placeholder="msk_…"
            required
            aria-describedby="key-hint"
            aria-invalid={error !== null}
          />
        </div>
        <p className="hint" id="key-hint">
          The personal key you got when you joined the workspace. An agent’s key won’t work here.
        </p>
        {error && (
          <p className="problem" role="alert">
            {error.message}
          </p>
        )}
        <button className="button" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
      {site?.sso && (
        <p>
          <a href="/console/login">Sign in with your company account</a>
        </p>
      )}
      {site?.signup_open && (
        <p>
          New here? <Link href="/create-workspace/">Create a free workspace</Link>
        </p>
      )}
    </AuthPage>
  );
}
