"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";

import { AuthPage } from "@/components/AuthPage";
import { CopyKey } from "@/components/CopyKey";
import { useSite } from "@/components/Header";
import { api, type ApiError, type NewWorkspace } from "@/lib/api";

const FIELDS = [
  { name: "name", label: "Your name", type: "text", autoComplete: "name" },
  { name: "email", label: "Work email", type: "email", autoComplete: "email" },
  { name: "workspace_name", label: "Workspace name", type: "text", autoComplete: "organization" },
] as const;

export default function CreateWorkspace() {
  const site = useSite();
  const [made, setMade] = useState<NewWorkspace | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      const { data } = await api.signUp({
        name: String(form.get("name")),
        email: String(form.get("email")),
        workspace_name: String(form.get("workspace_name")),
        sample_data: form.has("sample_data"),
      });
      setMade(data);
      window.scrollTo({ top: 0 });
    } catch (problem) {
      setError(problem as ApiError);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthPage
      site={site}
      photo="fabric"
      alt="A shopper looking closely at a printed cloth on a market rail."
    >
      {made ? (
        <>
          <h1>{made.workspace_name} is ready</h1>
          <p>
            Save both keys now. Muster keeps only a scrambled copy, so it can’t show them again.
          </p>
          <CopyKey label="Your key" hint="You sign in with this one." value={made.admin_key} />
          <CopyKey
            label="Your first agent’s key"
            hint="Give this one to an agent. It can ask to run things, but it can’t sign or approve."
            value={made.agent_key}
          />
          <Link className="button" href="/workspace/">
            Open the workspace
          </Link>
        </>
      ) : site && !site.signup_open ? (
        <>
          <h1>Sign-up is closed here</h1>
          <p>
            Ask the person who runs this Muster for a key, then{" "}
            <Link href="/sign-in/">sign in</Link>.
          </p>
        </>
      ) : (
        <>
          <h1>Create a free workspace</h1>
          <form onSubmit={submit}>
            {FIELDS.map((field) => {
              const wrong = error?.field === field.name;
              return (
                <div key={field.name} className="field">
                  <label htmlFor={field.name}>{field.label}</label>
                  <input
                    id={field.name}
                    name={field.name}
                    type={field.type}
                    autoComplete={field.autoComplete}
                    maxLength={field.name === "workspace_name" ? 80 : 120}
                    required
                    aria-invalid={wrong}
                    aria-describedby={wrong ? `${field.name}-error` : undefined}
                  />
                  {wrong && (
                    <p className="problem" role="alert" id={`${field.name}-error`}>
                      {error.message}
                    </p>
                  )}
                </div>
              );
            })}
            <label className="check">
              <input type="checkbox" name="sample_data" defaultChecked />
              <span>
                Load sample data (a returns queue and a test team) so you can try it right away
              </span>
            </label>
            {error && !error.field && (
              <p className="problem" role="alert">
                {error.message}
              </p>
            )}
            <button className="button" disabled={busy}>
              {busy ? "Creating…" : "Create workspace"}
            </button>
          </form>
          <p>
            Already have a key? <Link href="/sign-in/">Sign in</Link>
          </p>
        </>
      )}
    </AuthPage>
  );
}
