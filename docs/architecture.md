# Architecture

Muster sits on the agent's only path to models, records and tools, and holds every
credential. That position is what makes the rest possible: a hijacked agent cannot act
without passing a gate, because there is no other route out.

## Two planes

| Plane | Components | Runs in the customer's cloud |
|---|---|---|
| Data plane | model plug, action plug, work orders and oversight, orchestrator workers | Yes (hybrid) |
| Control plane | console, API, SSO, audit export, billing | Self-hosted only |
| Storage | Postgres, Redis, object storage | Yes |

The split exists for one reason: a regulated customer can keep credentials and payloads
in their own account while Muster still operates the console and the audit surface. One
container image serves both; `MUSTER_CONSOLE_ENABLED` and network policy decide which
surfaces a given process exposes.

```
                  ┌──────────────────────────────────────────┐
   agent ────────► │ model plug   /v1/chat/completions        │ ──► model provider
  (no keys)        │              /v1/messages                │
                   │   costs · replay cache · breaker         │
                   ├──────────────────────────────────────────┤
   agent ────────► │ action plug  /v1/actions:execute  /mcp    │ ──► tools
                   │   line match · binding recheck ·         │     (credentials
                   │   drill stop · exactly once              │      live here)
                   └───────────────┬──────────────────────────┘
                                   │
                   ┌───────────────▼──────────────────────────┐
                   │ journal (append-only, hash-chained)      │
                   │ lines · work orders · cards · drills     │
                   └───────────────┬──────────────────────────┘
                                   │
     reviewer ────► console ───────┤       orchestrator workers
     auditor  ────► audit export ──┘       expiry · webhooks · steering · reconciliation
```

## The decision path

Everything the product promises about money happens in `ActionPlug.execute`, in this
order:

1. **Breaker check.** A task that has been stopped runs nothing further.
2. **Replay check.** An intent id that already committed returns its recorded outcome —
   and an intent id reused with *different* arguments is refused, because that is the
   approve-A-run-B shape wearing a familiar name.
3. **Authority.** Either an unused line matches (same tool, same target, within limits)
   or an approved amendment covers this exact action. Nothing else is authority.
4. **Backstop.** Running totals per tool, counted from journalled INTENTs so in-flight
   calls count, must stay inside the work order's ceiling. This is a different quantity
   from line matching, so one bug cannot drain an account.
5. **INTENT, committed.** Written before anything is called, with the line reserved in
   the same transaction.
6. **Binding recheck.** The approval hash is recomputed over the work order as it stands
   now. A line edited after signing stops matching.
7. **Drill stop.** A drill-tagged intent is refused here, whatever a reviewer clicked,
   and its outcome is recorded.
8. **Call, COMMIT, CHECKPOINT.** With `Idempotency-Key: <line_id>`, status-checked
   before any retry.

Steps 3 and 4 are pure functions in `muster.core` — no I/O, no clock, no database — which
is why they can be exhaustively tested and cheaply audited.

## What is deterministic and what is not

> Deterministic gates decide; models only rank and explain.

The gate is arithmetic and string comparison over values copied from records. No model
is consulted about whether an action may run. A model may *draft* a work order (later
phases) from trusted context, and a classifier may flag an action for review — but a
classifier's opinion routes attention, it never grants permission.

## Scaling

The data plane is stateless, so API replicas scale horizontally. The only serialisation
point is **one writer per work order**, held as a Redis lease, so throughput grows with
the number of concurrent work orders rather than being capped by a global lock.

Correctness does not depend on the lease:

- a line is consumed by `UPDATE lines SET uses_left = uses_left - 1 WHERE line_id = ?
  AND uses_left > 0` — the database picks the winner;
- the journal allocates its sequence under a row lock on the task, with a unique
  constraint on `(workspace_id, task_id, seq)` as a second line of defence.

The lease exists to stop two workers doing the same wasted work and to make "stuck work
order" diagnosable. Losing Redis costs tidiness, never money. `tests/chaos` races ten
concurrent intents at one line and asserts a single effect.

## Storage shape

| Table | Why it exists |
|---|---|
| `work_orders`, `lines` | the plan and its single-use permissions; `line_id` doubles as the idempotency key |
| `journal` | every decision, append-only, hash-chained per task, partitioned by month |
| `amendments` | cards, their approvers and their expiry |
| `drills`, `check_scores`, `steering_state` | the measurement and what it changed |
| `downstream_receipts` | what a downstream said about an idempotency key — what makes the crash window recoverable |
| `replay_cache` | finished model steps, so a resumed task costs nothing to catch up |
| `reviewer_time` | seconds per card, the human half of cost per correct result |
| `webhook_endpoints`, `webhook_deliveries` | the outbox; queued is not delivered |

Every tenant-scoped table carries `workspace_id` and is protected twice: Postgres
row-level security driven by `SET LOCAL muster.workspace_id`, and an explicit filter in
every repository query. `tests/tenancy` attacks both layers.

## Technology, and why

| Layer | Choice | Reason |
|---|---|---|
| Data plane | Python 3.12, FastAPI, Pydantic v2 | the gate is I/O-bound on one journal write; move the hot path to Go only if load tests miss the 30 ms objective |
| Model access | LiteLLM (optional), passthrough, echo | the echo provider makes the whole suite and the attack corpus run offline and reproducibly |
| Tool plug | MCP JSON-RPC, implemented directly | refusal semantics — "an amendment is pending" — survive to the client verbatim rather than being flattened into a transport error |
| Database | PostgreSQL 16, RLS, partitioned journal | the journal is evidence: synchronous commit, a standby, and retention by dropping a partition |
| Coordination | Redis | leases, queues, counters — nothing that matters |
| Console | server-rendered Jinja | three screens where attention is spent; they must load fast and work without client state |

## Where the deliberate deviations are

Two places where this implementation is stricter than a first reading of the
specification, both documented at the code:

1. **An over-limit action is refused, not carded.** A card costs a person's judgement,
   so an action earns one only when it is plausibly new work: no signed line covers the
   target, *and* every field is grounded in a record Muster can see. Otherwise an
   attacker could manufacture a review queue by asking for amounts just over a limit.
2. **The line is reserved before the call, not after COMMIT.** This makes "effects never
   exceed consumed lines" true at every crash point instead of only after recovery. See
   [reliability.md](reliability.md).
