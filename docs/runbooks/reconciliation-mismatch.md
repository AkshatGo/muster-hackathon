# Runbook: a downstream disagrees with the journal

**Symptom.** `reconciliation.mismatch` webhook, a `RECONCILIATION_MISMATCH` journal
entry, or `needs_human > 0` in a resume report.

**This is the runbook where care matters most.** One guess in the wrong direction is a
double payment; in the other, a customer who never got their refund. Muster has already
refused to guess. Do likewise.

## What the journal is telling you

```bash
curl -s .../v1/tasks/<task_id>:resume | jq '.resolved[] | select(.outcome == "needs_human")'
```

Each entry gives you the `idempotency_key` — which is the line id — and the detail. The
state is always the same shape: **an INTENT exists, and the downstream will not say what
became of it.**

## Decide with evidence, in this order

1. **Ask the downstream by key, by hand.** Most providers have a dashboard or an endpoint
   that Muster's adapter does not use.

   ```bash
   curl -s https://payments.example/v1/refunds?idempotency_key=<line_id> | jq .
   ```

2. **Look in the system of record** for the effect itself: a settled refund of that
   amount to that payee, in that window.

3. **Only if both are silent**, treat it as not executed.

| Conclusion | What to do |
|---|---|
| The effect exists | record it so the journal matches reality: `POST /v1/actions:execute` with the **same** `intent_id` — Muster will find the committed outcome, or recovery will write COMMIT from the downstream's record. Never pay again by hand |
| The effect does not exist | release the reservation by resuming the task; the line becomes usable and the agent (or a person) can redo the work |
| You cannot tell | **leave it reserved.** A line held is a refund delayed; a line released wrongly is a refund paid twice. Escalate to whoever owns the downstream relationship |

## Afterwards

```bash
curl -s .../v1/audit/verify/<task_id> | jq .
```

Then ask the question that prevents a repeat: **does this downstream support idempotency
keys?** If not, this window will recur, and the fix is an integration change — a native
key, a lookup by external reference, or a compensating action — not a sharper runbook.
Record which of the three strategies the adapter is using today, in
`src/muster/plugs/reconcile.py` terms.

If a double payment is confirmed, stop and treat it as a product defect: it contradicts
the exactly-once invariant that `tests/property/test_exactly_once.py` asserts. Capture
the journal for the task, the downstream's record, and the adapter in use, before
anything is cleaned up.
