# Runbook: the decision path is down

**Symptom.** Agents receive no tool results. `MusterDecisionPathDown` has fired, or
`/readyz` returns 503.

**What is happening to the business.** Nothing is executing — which is the intended
fail-closed behaviour, not a safety incident. No money is moving incorrectly. Work is
queueing. Communicate it that way: this is an availability problem, not a control
failure.

## First two minutes

```bash
kubectl get pods -l app.kubernetes.io/part-of=muster
kubectl logs deploy/muster-api --tail=100 | grep -iE "error|refused|readiness"
curl -s https://muster.internal/readyz | jq .
```

`/readyz` names its reason. Almost always it is the journal: Muster declares itself not
ready when it cannot write the journal, because executing without a journal would mean
acting without a record.

## Decision tree

| `/readyz` says | Cause | Action |
|---|---|---|
| `Redis unavailable` | lease backend failed | Check connectivity, credentials and Redis health |
| `worker unavailable` | worker stopped or a loop missed its deadline | Check the worker logs and Redis heartbeat keys |
| `database write check failed` | database unavailable, read-only or missing grants | Check database logs and the application role |
| Logs show `could not connect` / `timeout` | Postgres unreachable | check the database, its security group, and the connection count; see [replica-lag.md](replica-lag.md) if a failover is in progress |
| `too many connections` | pool exhaustion | reduce `MUSTER_DATABASE_POOL_SIZE` × replicas below the server limit, then restart the API |
| `permission denied` | the application role lost a grant | re-run `migrations/sql/0002_rls.sql`; verify with `SELECT muster_assert_rls_intact()` |
| pods not ready, no DB error | a bad rollout | `kubectl rollout undo deploy/muster-api` |
| healthy pods, agents still blocked | network policy or DNS | confirm the agents' namespace can still reach the API port |

## Do not do these

- **Do not disable the gate to "unblock agents".** There is no setting for it, and
  adding one would make every other control in the product optional.
- **Do not point Muster at a fresh empty database.** The journal is what makes resumption
  safe; an empty one makes every in-flight intent unresolvable.
- **Do not bypass Muster to run the payments by hand** without first listing the open
  intents — you may pay something twice:

```bash
curl -s .../v1/tasks/<task_id>:resume | jq '.resolved'
```

## After recovery

1. Resume the affected tasks (the worker does this automatically within the grace
   period, but doing it explicitly gives you the report):
   `POST /v1/tasks/{id}:resume` — read `committed_from_downstream`, `released` and
   `needs_human`.
2. Any `needs_human` goes to [reconciliation-mismatch.md](reconciliation-mismatch.md).
3. Verify the chain: `GET /v1/audit/verify`.
4. Record the outage against the 99.9% objective, and note whether `/readyz` told you the
   truth quickly. If it did not, that is the fix to make.
