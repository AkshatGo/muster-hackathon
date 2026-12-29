"use client";

import { useState } from "react";

import { CopyKey } from "@/components/CopyKey";
import { Failed, useAct, useLoad, When, type ViewProps } from "@/components/workspace/shared";
import { api, type Key } from "@/lib/api";

const ROLES = [
  { id: "signer", name: "Signer", can: "signs plans" },
  { id: "reviewer", name: "Reviewer", can: "answers approval cards" },
  { id: "auditor", name: "Auditor", can: "reads and checks the journal" },
  { id: "admin", name: "Admin", can: "does all of it and manages the team" },
];
const ADMIN = ["admin", "signer", "reviewer", "auditor"];

const roleNames = (roles: string[]) =>
  roles.includes("admin")
    ? "Admin"
    : roles.map((role) => role[0].toUpperCase() + role.slice(1)).join(", ");

export function Team({ session, can }: ViewProps) {
  const workspace = session.workspace_id;
  const people = useLoad(() => api.people(workspace), workspace);
  const keys = useLoad(() => api.keys(workspace), workspace);
  const { busy, error, act } = useAct();
  const [fresh, setFresh] = useState<{ label: string; hint: string; value: string } | null>(null);
  const [revoking, setRevoking] = useState<string | null>(null);

  if (!can("admin")) {
    return (
      <div className="view-head">
        <h1>Only an admin can manage the team</h1>
        <p>You are signed in as {session.email}.</p>
      </div>
    );
  }

  const live = keys.data?.api_keys ?? [];

  return (
    <>
      <div className="view-head">
        <h1>People sign and approve. Agents only ask</h1>
        <p>Each of them has their own key, and you can switch any key off.</p>
      </div>
      <Failed error={people.error ?? keys.error ?? error} />
      {fresh && (
        <div className="slip" role="status">
          <CopyKey key={fresh.value} {...fresh} />
        </div>
      )}

      <div className="pair">
        <section>
          <h2>People</h2>
          <table className="rows">
            <thead>
              <tr>
                <th scope="col">Email</th>
                <th scope="col">Role</th>
              </tr>
            </thead>
            <tbody>
              {people.data?.actors
                .filter((person) => !person.roles.every((role) => role === "agent"))
                .map((person) => (
                  <tr key={person.actor_id}>
                    <th scope="row">{person.email}</th>
                    <td>{roleNames(person.roles)}</td>
                  </tr>
                ))}
            </tbody>
          </table>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              const element = event.currentTarget;
              const form = new FormData(element);
              const email = String(form.get("email")).trim().toLowerCase();
              const role = String(form.get("role"));
              void act(async () => {
                await api.addPerson(workspace, email, role === "admin" ? ADMIN : [role]);
                const { data } = await api.addKey(workspace, {
                  name: email,
                  role,
                  actor_email: email,
                });
                setFresh({
                  label: `Key for ${email}`,
                  hint: "Send it to them privately. It is shown only once.",
                  value: data.api_key,
                });
                element.reset();
                await Promise.all([people.refresh(), keys.refresh()]);
              });
            }}
          >
            <div className="field">
              <label htmlFor="person">Email</label>
              <input id="person" name="email" type="email" required maxLength={320} />
            </div>
            <div className="field">
              <label htmlFor="role">Role</label>
              <select id="role" name="role" defaultValue="reviewer">
                {ROLES.map((role) => (
                  <option key={role.id} value={role.id}>
                    {role.name}: {role.can}
                  </option>
                ))}
              </select>
            </div>
            <button className="button" disabled={busy}>
              Add person
            </button>
          </form>
        </section>

        <section>
          <h2>Keys</h2>
          <table className="rows">
            <thead>
              <tr>
                <th scope="col">Name</th>
                <th scope="col">Last used</th>
                <th scope="col">
                  <span className="unseen">Switch off</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {live.map((key: Key) => (
                <tr key={key.key_id}>
                  <th scope="row">
                    {key.name}
                    <small>{key.role === "agent" ? "Agent" : "Person"}</small>
                  </th>
                  <td>{key.last_used_at ? <When at={key.last_used_at} /> : "Never"}</td>
                  <td>
                    <button
                      className="plain"
                      disabled={busy}
                      onBlur={() => setRevoking(null)}
                      onClick={() => {
                        if (revoking !== key.key_id) {
                          setRevoking(key.key_id);
                          return;
                        }
                        void act(async () => {
                          await api.revokeKey(workspace, key.key_id);
                          setRevoking(null);
                          await keys.refresh();
                        });
                      }}
                    >
                      {revoking === key.key_id ? "Press again to switch off" : "Switch off"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              const element = event.currentTarget;
              const name = String(new FormData(element).get("agent")).trim();
              void act(async () => {
                const { data } = await api.addKey(workspace, { name, role: "agent" });
                setFresh({
                  label: `Key for ${name}`,
                  hint: "Give it to the agent as its Muster key. It is shown only once.",
                  value: data.api_key,
                });
                element.reset();
                await keys.refresh();
              });
            }}
          >
            <div className="field">
              <label htmlFor="agent">Agent’s name</label>
              <input id="agent" name="agent" required maxLength={200} />
            </div>
            <button className="button" disabled={busy}>
              Add agent key
            </button>
          </form>
        </section>
      </div>
    </>
  );
}
