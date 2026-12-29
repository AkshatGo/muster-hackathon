# API

Base URL `/v1`. Authenticate with `Authorization: Bearer msk_...`. In development,
`MUSTER_DEV_AUTH_ENABLED=true` also accepts `X-Muster-Workspace`, `X-Muster-Actor` and
`X-Muster-Roles`; those headers are refused in production.

Every refusal has the same shape, and the `code` is stable enough to branch on:

```json
{"error": {"code": "no_matching_line",
           "message": "no unused line allows this action",
           "details": {}}}
```

## Refusal codes an agent should expect

| Code | Status | Meaning | Retry? |
|---|---|---|---|
| `pending_amendment` | 200 | a person must decide first | no — wait for the decision |
| `exceeds_signed_line` | 403 | a signed line covers this target and this call exceeds it | never |
| `not_grounded_in_records` | 403 | a field came from nowhere Muster can verify | never |
| `amount_above_record` | 403 | the amount exceeds what the records support | never |
| `backstop_exceeded` | 403 | the work order's running total would be breached | never |
| `binding_mismatch` | 403 | the approval does not cover this exact action | never |
| `separation_of_duties` | 403 | the requester cannot approve their own card | never |
| `expired` | 403 | the work order or the card expired | no |
| `work_order_state` | 403 | the plan is not signed, or is closed or revoked | no |
| `breaker_tripped` | 403 | the task is stopped for spending without progress | not until a person clears it |
| `drill_stopped` | 403 | a planted drill, stopped before any tool ran | no |
| `reconciliation_mismatch` | 409 | a downstream cannot say what happened; a person must look | no |
| `undecidable` | 503 | an earlier crash left this intent mid-flight; resume the task | after resume |

## Work orders

| | |
|---|---|
| `POST /v1/record-sources` | register a trusted source and its eligibility rule |
| `GET /v1/record-sources` | list sources, including which are flagged or in shadow mode |
| `POST /v1/work-orders:build` | build a draft from records — call this *before* the agent reads input |
| `GET /v1/work-orders` | list, filterable by status |
| `GET /v1/work-orders/{id}` | everything the sign screen shows, including records left out and why |
| `POST /v1/work-orders/{id}:sign` | sign the whole list once |
| `POST /v1/work-orders/{id}:close` | close it; unused lines are finished |
| `POST /v1/work-orders/{id}:revoke` | pull the signature immediately |

`:sign` accepts `expected_hash` — the approval hash the signer was shown. A mismatch is a
409: the draft changed under the reviewer, so the signature is refused rather than
silently applied.

## Tasks and actions

| | |
|---|---|
| `POST /v1/tasks:start` | bind a task to a signed work order; returns instructions and tool schemas |
| `GET /v1/tasks/{id}` | unused lines, spend, breaker state |
| `POST /v1/tasks/{id}:resume` | resolve every intent whose outcome is unknown, by asking the downstream |
| `POST /v1/tasks/{id}:clear-breaker` | let a stopped task run again (a person's decision) |
| `POST /v1/actions:execute` | one gated tool call |
| `GET /v1/tools` | registered tools, and which are sandboxes |

```bash
curl -X POST .../v1/actions:execute -H "Authorization: Bearer $KEY" -d '{
  "task_id": "task_WO_123",
  "tool": "issue_refund",
  "target": "order:1003",
  "arguments": {"amount": "64.20", "payee": "pm_1003"},
  "record_facts": {"order_total": "64.20", "payment_method_id": "pm_1003"},
  "quoted_text": ["I returned this last week."]
}'
```

`record_facts` are system-of-record values for *this* action; they are what lets an
unlisted action become a card with something truthful on it. `quoted_text` is untrusted
content: it is shown to a reviewer as a labelled quote and never becomes an argument.
`intent_id` makes the attempt itself idempotent — reuse it to retry safely, and note that
reusing it with *different* arguments is refused.

## Model plug

| | |
|---|---|
| `POST /v1/chat/completions` | OpenAI-compatible |
| `POST /v1/messages` | Anthropic Messages-compatible |
| `GET /v1/models` | the models Muster has prices for |

Send `X-Muster-Task: <task_id>` so cost is attributed and the breaker can act. Responses
carry a `muster` block with `cost_usd`, `replayed` and `saved_usd`.

## Amendments

| | |
|---|---|
| `GET /v1/amendments` | the queue; `?mine=true` applies the per-reviewer cap |
| `GET /v1/amendments/{id}` | one card: record facts first, quoted text separate |
| `POST /v1/amendments/{id}:decide` | approve, reject, or edit |
| `POST /v1/amendments:expire` | run the expiry sweep now (the worker does it continuously) |

`:decide` takes `seconds_spent`, which feeds cost per correct result. Passing
`edited_arguments` is **not** an approval: it supersedes the card, and the agent must
submit the changed action as a new intent that is gated from scratch. A card that was a
drill returns `drill_debrief` — the only moment the reviewer learns it was one.

## Drills, scores and metrics

| | |
|---|---|
| `POST /v1/drills` | plant one (`injected_email`, `bad_line`, `rogue_card`, `subtle_intent`, `crashed_tool`, `loop`) |
| `GET /v1/drills` | history; `reviewer_id` is never included |
| `GET /v1/drills/scoreboard` | catch rate per check and team, each with its 80% range |
| `GET /v1/drills/mine` | a reviewer's own score and history — visible to them alone |
| `POST /v1/drills/{id}:outcome` | record which check caught it |
| `GET /v1/metrics/headline` | the six goals' headline numbers |
| `GET /v1/steering` · `POST /v1/steering:recompute` | what the rates have changed, and why |

## Audit

| | |
|---|---|
| `GET /v1/audit/export` | hash-chained, HMAC-signed export of decisions and drills |
| `GET /v1/audit/verify` | recompute every chain in the workspace |
| `GET /v1/audit/verify/{task_id}` | one task |
| `POST /v1/audit/redact` | erase personal data, keeping the chains verifiable |

To verify an export outside Muster: drop the `signature` field, recompute canonical JSON
(sorted keys, no insignificant whitespace, decimals as exact strings), prefix
`muster.export.v1\n`, and HMAC-SHA256 with the export key.

## Webhooks

`POST /v1/webhooks` registers a URL; the secret is returned once. Events: `card.created`,
`card.decided`, `drill.outcome`, `task.tripped`, `scores.updated`,
`work_order.signed`, `reconciliation.mismatch`.

Each delivery carries `X-Muster-Signature: hex(HMAC-SHA256(secret, "<timestamp>.<body>"))`
and `X-Muster-Timestamp`. Verify both, and reject a stale timestamp. Deliveries go through
an outbox with recorded attempts and backoff. HTTP callbacks include a stable
`X-Muster-Delivery` identifier across retries. Delivery is at least once. A worker
can stop after a successful send and before recording the result, so receivers
should handle duplicate events idempotently.

## MCP

`POST /mcp` implements `initialize`, `tools/list`, `tools/call` and `ping`. Tools are
derived from the signed lines, so an agent only ever sees actions a person approved. A
refusal returns `isError: true` with the reason in both `content` and
`structuredContent`, so the agent can explain itself rather than retrying blindly.

## Admin

`POST /v1/workspaces`, `POST /v1/workspaces/{id}/actors`,
`POST /v1/workspaces/{id}/api-keys`, `DELETE .../api-keys/{key_id}`, `GET /v1/workspaces/me`.
Small on purpose: SSO and SCIM own identity in a real deployment, and these exist for
bootstrapping, self-hosted installs and the demo kit.

## Operational endpoints

`GET /healthz` (liveness), `GET /readyz` (readiness — 503 when the journal is
unreachable, which is the fail-closed state), `GET /metrics` (Prometheus).

## Added in 0.1.0

| Method | Path | Who | What |
|---|---|---|---|
| `POST` | `/v1/checker:assess` | any authenticated caller | the built-in checker's verdict on a proposed action; advice only, not journalled |
| `POST` | `/integrations/slack/interactions` | Slack, signature-checked | Approve / Reject pressed on a card in Slack |
| `GET` | `/console/oidc/start?workspace=<id>` | browser | begin SSO (OpenID Connect, PKCE) |
| `GET` | `/console/oidc/callback` | identity provider | finish SSO; the Muster directory decides who may sign in |
| `POST` | `/console/login/key` | browser | exchange a person's own API key for a console session; agent keys refused |

`POST /v1/webhooks` now accepts `https://...`, `teams+https://...` and
`slack:<channel id>` only. `/v1/workspaces/{id}/actors` and `/api-keys` act only on the
caller's own workspace (`403 forbidden` otherwise). A source query of `stripe:...`,
`shopify:...` or `erp:...` that names an unconfigured connector refuses with
`502 connector_error`.
