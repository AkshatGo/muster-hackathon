# Reliability: exactly once, or not at all

Each line can be used once and its id is the payment's idempotency key, so a crash or a
retry at any moment cannot pay twice.

## The protocol, per tool call

```
1  match the intent to an unused line (or an approved amendment)
       its line_id becomes the idempotency key
2  write INTENT to the journal, synchronously committed, and reserve the line
3  recompute the approval binding — any difference stops the call
4  if the intent is a drill, stop and record the outcome
5  call the tool with Idempotency-Key: <line_id>
       on timeout: ask the downstream about the key before retrying
       retries reuse the same key, with backoff and jitter, up to 3 attempts
6  write COMMIT, then CHECKPOINT
```

## One deliberate strengthening

The specification puts "consume the line" after COMMIT. This implementation reserves it
in the same transaction as the INTENT, before the call. The reason is the invariant you
get:

| | effects ≤ consumed lines | effects = consumed lines |
|---|---|---|
| consume after COMMIT | only after recovery runs | after recovery |
| **reserve before the call** | **at every instant** | after recovery |

With reservation, a crash can leave a line consumed with no effect — never an effect
with no consumed line. The first is recoverable by releasing the reservation once the
downstream confirms nothing ran; the second is a double payment waiting to be found.
`tests/property/test_exactly_once.py` asserts the strong form at each named crash point.

## Crash windows

| Crash point | Journal shows | On restart |
|---|---|---|
| Before INTENT | nothing | the line is unused; the agent replans |
| After INTENT, before the call | INTENT | the downstream says the key is unknown → release the reservation, record FAILED |
| After the downstream acted, before COMMIT | INTENT | the downstream says the key is done → write COMMIT from its record; **do not re-run** |
| Downstream still working | INTENT | leave it; the reconciliation loop asks again |
| Downstream cannot be asked | INTENT | flag for a person; keep the line reserved |
| After COMMIT | COMMIT | skip; the line stays consumed |

Recovery runs from `POST /v1/tasks/{id}:resume`, and the worker runs it automatically for
intents whose outcome has been unknown for longer than the grace period (two minutes by
default). It never guesses: every branch above is a question asked of the downstream.

## Reconciliation strategies

| Strategy | When | What happens on a timeout |
|---|---|---|
| Native key | the downstream knows idempotency keys (Stripe-style) | ask it; its answer decides |
| External reference | no keys, but the effect can be verified in the system of record | verify; a confirmed effect becomes a COMMIT |
| Compensating | neither | **refuse to re-run.** Compensate if possible, otherwise hand it to a person |

The third row is the honest one. Where a downstream supports neither keys nor lookups,
the window cannot be closed by asking, and Muster says so rather than retrying blind.
This is also the strongest argument for pushing customers towards downstreams with
idempotency keys.

## Retries and loops

- **Transient errors** (5xx, connection reset, rate limit): up to three attempts with
  exponential backoff and jitter, the same key throughout, and a status check before any
  retry that follows an error which might have landed.
- **Spend without progress**: a task is stopped when money is spent across four model
  cycles with no line consumed, or when spend since the last consumed line exceeds 25%
  of the task budget. Clearing it is a person's decision, never the agent's.
- **Muster down**: agents receive no tool results and wait. Fail closed.

With independent transient failures at 15% per step, three attempts raise a ten-step
task's success from about 20% to about 97%. Reasoning errors are not fixed by retries —
they become amendment cards or failed lines.

## What "correct" means

A result is correct when the system of record confirms the intended effect — refund
settled, right amount, right payee — not when the agent says "done". `verify_effect` on
each tool adapter does that check, and the answer is stored on the receipt. Cost per
correct result divides by the *verified* count, which is the only version of that metric
worth quoting.

## Durability

The journal is the source of truth, so:

- `synchronous_commit = on` with a synchronous replica (Terraform sets both);
- the journal table is partitioned by month, so retention is `DROP PARTITION` rather
  than a long `DELETE`, and a 400-day export never scans years of history;
- the application role has `INSERT` and `SELECT` on the journal and nothing else.
  Append-only is a grant, not a convention. The one exception is redaction, which runs
  as the migrator role and replaces a payload with a tombstone that keeps the digest the
  chain committed to — so the chain still verifies after personal data is removed.
