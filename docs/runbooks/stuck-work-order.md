# Runbook: a work order has stopped making progress

**Symptom.** Lines remain unused, no new journal entries, the agent appears idle. Or
`MusterCardsPilingUp` has fired.

## Establish what Muster thinks

```bash
curl -s .../v1/tasks/<task_id> | jq '{status, tripped_reason, open_lines: (.open_lines|length), spend_usd}'
curl -s .../v1/work-orders/<work_order_id> | jq '.work_order.status, .signature_verifies'
curl -s .../v1/amendments | jq '[.amendments[] | {id, summary, seconds_left}]'
```

| State | Meaning | Action |
|---|---|---|
| `status: TRIPPED` | the breaker stopped it: spend without progress | read `tripped_reason`. A loop is a product problem, not an ops one. Clear deliberately: `POST /v1/tasks/{id}:clear-breaker` |
| `status: NEEDS_ATTENTION` | recovery could not resolve an intent | [reconciliation-mismatch.md](reconciliation-mismatch.md) |
| pending cards with `seconds_left` ticking down | waiting on people | they expire as rejections. If that is wrong, decide them |
| `signature_verifies: false` | the work order changed after signing | **stop.** Nothing will run against it, correctly. Find out what changed the lines |
| work order `EXPIRED`/`CLOSED` | the shift ended | build a new one; unused lines are finished by design |
| none of the above | the agent itself is stuck | Muster cannot see inside the agent and does not need to: the unused lines are exactly what remains |

## The lease

One writer per work order. A worker that died holding a lease blocks the next one until
the TTL expires (30 seconds by default), so a *brief* stall right after a crash is
expected. A persistent one is not:

```bash
redis-cli --scan --pattern 'muster:lease:wo:*'
redis-cli ttl muster:lease:wo:<workspace>:<work_order_id>
```

A key with no TTL is a bug — report it. Deleting a lease is safe for correctness (line
consumption is atomic in the database) but can cause duplicate *work*, so prefer waiting
for the TTL.

## Cards piling up

Check the rate before adding reviewers:

```bash
curl -s .../v1/metrics/headline | jq '.attention'
```

Above ten cards per 100 actions for a task type, the answer is **a record source, not
more reviewers** — the cards are telling you the plan is missing something the records
already know. That is the specification's rule and it is usually right.

If `bursts_collapsed` is climbing, a source is flooding the queue. Find it and flag it:

```bash
curl -s .../v1/amendments | jq '[.amendments[] | select(.burst_of | length > 0)]'
```
