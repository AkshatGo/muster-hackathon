# Changelog

## Unreleased

- **Real AI step**: with a key, a real language model does the shop job and reads the attack
  email, once with its own keys and once behind Muster. Off by default.
- **Record check**: rewrite a past decision in the sandbox database, with or without redoing
  its fingerprints, and see the hash chain or the signed copy name the record that changed.
- **Audience room**: a QR code lets everyone watching attack the agent from their own phone,
  without an account, and one screen shows every attack with and without Muster.
- **Risky-input tracking**: Muster remembers what the agent read (`INPUT_READ` in the
  journal) and refuses a recipient, payee, amount, file or link that only outside text
  supplied. Private file contents are journalled as keyed fingerprints, never as text.
- **Written reasons** for every allow, block and ask, in English and Hindi
  (`GET /v1/tasks/{id}/decisions`), and approval cards in both languages.
- **Ed25519 signatures** on work orders and audit exports. The gate now refuses a plan
  whose signature is missing, so lists signed before this upgrade must be signed again.
- **`muster shield`**: the hijack demo, live attacks, and 36 attack kinds scored with and
  without Muster. See [docs/shield.md](docs/shield.md).
- **The website** (`web/`): a home page whose six calls are real answers from the gate, sign
  up, sign in, and a workspace to sign plans, answer cards, plant drills and manage keys.
- **3D scenes on the home page** (`web/scenes`, drawn with three.js): the gate's six real
  answers as parcels on a conveyor, and a model that acts out each step of "How it works".
  They pause off screen, show a still picture when motion is turned off, and fall back to a
  photo without WebGL.
- JSON calls behind it: `/v1/site`, `/v1/signup`, `/v1/session`, `/v1/shield/flags`, a list
  of live keys, sample data for an empty workspace, and `hash_to_sign` on a draft plan, so a
  signature covers exactly what was on screen.
- **A practice agent** (`/v1/work-orders/{id}:practice`) that makes a call you choose against
  a signed plan. It works on sample data only and never reaches a real system.
- **Demo screens** at `/demo` (`muster shield serve`, or one Docker container): the five
  steps, attacks typed live, and the measured scores, all run on the real gateway.
- A live approval (`/v1/shield/approvals`): a person decides the card, then picks the
  amount the agent tries.
- An attempt to reuse an approval for a different action is now kept in the journal.
- Self-serve sign-up (`MUSTER_SIGNUP_ENABLED`): a home page, private workspaces on
  demand, and a Team & keys page for inviting people, issuing agent keys and revoking keys.
- **Rupees by default**: a line without a currency is now in INR, amounts are written the
  Indian way (₹1,25,000), and two approvers are needed from ₹25,000 instead of 500. Set
  `currency` on a line template and `MUSTER_TWO_APPROVER_THRESHOLD` for anything else.
- `muster start` opens the port before migrations and bootstrap, so on-demand hosts
  never time out waking it; the bare address leads to the console.

## 0.1.0 — 2026-12-18

The open core from Phase 1 of the specification, plus the drills and scoreboard that
Phase 2 depends on.

### The product

- **Signed work orders** built only from trusted records, with per-field provenance and
  a running-total backstop derived from the plan itself.
- **Single-use lines**, where the line id is the downstream idempotency key.
- **Amendment cards** showing only the difference, record facts first and untrusted text
  as a labelled quote, with separation of duties, two approvers above a threshold,
  expiry as rejection, and burst collapse.
- **Fire drills** across all six types, with three independent safeguards and a suite
  that fails the build if a drill could reach a live tool.
- **Steering** on Beta catch rates with 80% ranges, a ten-drill evidence gate and
  hysteresis in both directions.
- **Exactly once**: the protocol, every crash window, three reconciliation strategies,
  and recovery that asks the downstream rather than guessing.
- **Model plug** (OpenAI- and Anthropic-compatible) with cost accounting, a replay cache
  and the spend-without-progress breaker.
- **Action plug** as an HTTP surface and an MCP server.
- **Console**: the sign screen, the cards, the scoreboard, and a reviewer's own drill
  history.
- **Audit**: hash-chained journal, signed exports, and GDPR erasure that keeps the chain
  verifiable.
- **Evaluation harness** with dev and held-out corpora, a fatiguing simulated reviewer,
  and release gates wired into CI.

### Two deliberate deviations from the specification

Both are documented at the code and in `docs/`:

1. An action that exceeds a line already covering its target is **refused rather than
   turned into a card**, and a card is opened only when every field is grounded in a
   record Muster can see. Otherwise an attacker can manufacture a review queue.
2. The line is **reserved in the same transaction as the INTENT**, rather than after
   COMMIT, which makes "effects never exceed consumed lines" true at every crash point.

### Integrations

- **Record-source connectors** for Stripe, Shopify (Admin REST) and any JSON-over-HTTP
  ERP, chosen by a source's query (`stripe:charges?status=succeeded`). Amounts arrive in
  major units, timestamps timezone-aware, and anything a person typed is filed under
  `free_text`, which a field mapping is now refused outright from reading.
- **Slack approvals**: cards posted with Approve and Reject buttons, decided in place
  through the same service call as the console. Requests are signature-checked, pinned
  to one Slack workspace, and the decider is the Slack user's verified email looked up
  in the Muster directory -- being in the channel is not authority.
- **Teams cards** as Adaptive Cards through a Workflows webhook, with a link to decide
  in the console.
- **A built-in AI checker** on every card and at `POST /v1/checker:assess`: hidden
  instructions in quoted text, changed payees, amounts above the record, uncovered
  actions, look-alike targets, bursts. An optional model second opinion can only raise
  the risk.
- **Console sign-in for production**: OpenID Connect with PKCE (the SSO button pointed
  at a route that did not exist), and sign-in with a person's own API key. Sessions now
  carry a signed expiry. A browser without a session is sent to sign in.
- **Render deployment**: `render.yaml`, `muster start` (migrate, bootstrap, serve), a
  first-boot bootstrap from secrets, `$PORT` and forwarded headers, and plain
  `postgres://` URLs accepted.

### Fixed

- **Drill cards were distinguishable by webhook.** A real card's `card.created`
  carried `is_drill: false` and an `expires_at` that a drill card's did not, so any
  receiver could tell drills from real work by the payload's shape. Both now carry
  exactly the same keys.
- **Separation of duties could be sidestepped across channels.** An API key acted as
  its actor id while the console acted as the email, so one person could request with a
  key and approve in the console. A person is now their email everywhere.
- **An admin of one workspace could manage another's people and keys** through the
  `/v1/workspaces/{id}/...` routes. They are now limited to the caller's own workspace.
- **Row-level security was only ever exercised by a superuser**, which bypasses it.
  Under a real non-bypassing role, API-key authentication found nothing and seeding
  failed. Every session now carries its workspace, and key lookup has a narrow,
  read-only policy (0006).
- **Hosted Postgres could not be migrated.** 0002 created roles, which managed tiers
  forbid. Role-dependent grants are now skipped where roles cannot be made, FORCE RLS
  still binds the owner, and 0005 makes the journal append-only with a trigger that
  holds for any role. Existing installs: `muster migrate --rerun 0002_rls.sql --rerun
  0003_journal_partitions.sql`.
- **Two events at the same instant to the same endpoint collided** on their delivery
  id, rolling back the decision they reported. The payload is now part of the id.
- **An ERP whose next-page link repeated** would be paged until the page limit.
- **Webhook destinations** are restricted to `https://`, `teams+https://` and
  `slack:<channel>`, closing requests to internal addresses.
