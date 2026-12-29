# Deploying

## Render

Use `render.production.yaml` for a paid, always-on deployment. It runs the worker
inside the web service, disables sample seeding and uses the passthrough provider.
At creation, supply `MUSTER_MODEL_UPSTREAM_BASE_URL` (without the /v1 suffix) and
`MUSTER_MODEL_UPSTREAM_API_KEY`. Check existing services in the dashboard because
Render only prompts for unsynced variables on initial creation. Verify a model call
against the upstream usage log before accepting traffic.

To enable failover, configure `MUSTER_MODEL_FALLBACK_BASE_URL` and its own
`MUSTER_MODEL_FALLBACK_API_KEY`. Only use a destination approved to receive the
same prompts and supporting the same model names and protocol.

The private Prometheus service scrapes the web service and evaluates the bundled
rules. Its storage is ephemeral. Configure persistent storage and Alertmanager
routing separately if you need retention or paging.

Readiness checks write access with a zero-row update and rollback, pings configured
Redis and checks successful embedded worker iterations. For separate workers, set
`MUSTER_REQUIRE_WORKER_HEARTBEAT=true` on both processes with a dedicated Redis
database per deployment. Compose enables this by default.

### Demo stack

`render.yaml` describes the whole stack: a Docker web service, Postgres and Key Value.
Either use **New → Blueprint** on this repository, or create the three resources by hand
with the same settings.

The image's default command is `muster start`, which:

1. applies pending migrations (idempotent, checksummed; a failure stops the boot);
2. runs the first-boot bootstrap, if configured;
3. serves on `$PORT`, trusting forwarded headers from the load balancer.

### First boot

Render's free plan has no shell, so the first admin comes from secrets:

| Variable | |
|---|---|
| `MUSTER_BOOTSTRAP_WORKSPACE` | the workspace id, e.g. `acme` |
| `MUSTER_BOOTSTRAP_ADMIN_EMAIL` | the first admin (admin, signer, reviewer, auditor) |
| `MUSTER_BOOTSTRAP_ADMIN_KEY` | `msk_` plus 32+ random characters you generate; sign in to `/console` with it |
| `MUSTER_BOOTSTRAP_AGENT_KEY` | optional: the key your agent authenticates with |
| `MUSTER_SEED_DEMO` | optional: the demo returns queue and its people |

Generate a key with `python -c "import secrets; print('msk_' + secrets.token_urlsafe(32))"`.
Keys are stored only as peppered hashes, and nothing prints them. Bootstrap runs on every
boot and only adds what is missing. Issue further keys with
`POST /v1/workspaces/{id}/api-keys` and add people with `POST /v1/workspaces/{id}/actors`.

### Free plans

Fine for a demo, not for production: the service sleeps when idle (the first request
takes ~30 s), `MUSTER_EMBEDDED_WORKER=true` runs the worker loops in the same process
and they sleep too, and free Postgres expires after 30 days. For production, move to paid
plans, set `MUSTER_EMBEDDED_WORKER=false` and add a background worker running `worker`.

## Hosted Postgres without CREATEROLE

Managed Postgres usually gives the database owner no right to create roles. The
migrations detect this and skip the `muster_app` / `muster_readonly` / `muster_migrator`
roles and their grants. The guarantees still hold for the owner:

- **Tenant isolation**: every tenant table has `FORCE ROW LEVEL SECURITY`, which binds
  the table owner too. Every application session sets its workspace; the single
  cross-tenant lookup (an API key by its hash) goes through a read-only policy on
  `api_keys` alone (0006).
- **Append-only journal**: a trigger (0005) refuses `DELETE`, `TRUNCATE` and any
  `UPDATE` other than a one-time GDPR redaction, whoever is connected.

Where roles can be created, both layers apply, as before.

Never connect the application as a superuser or a role with `BYPASSRLS`: row-level
security does not apply to them.


## Self-serve sign-up

Set `MUSTER_SIGNUP_ENABLED=true` to run Muster as a hosted product. The home page then
invites visitors to create a workspace; each sign-up gets a private workspace (isolated by
row-level security), becomes its admin, and receives a sign-in key and an agent key, shown
once. Admins manage people and agent keys at `/console/team`. Sign-ups are limited per
client address (`MUSTER_SIGNUP_LIMIT_PER_HOUR`, default 5). Email addresses are not yet
verified, so do not grant anything outside a workspace on the strength of its owner's email.
