# Runbook: replica lag or a database failover

**Symptom.** `MusterGateLatencyBreach`, slow decisions, or a planned or unplanned
Postgres failover.

**Why this matters more here than elsewhere.** The journal is written with
`synchronous_commit = on` against a synchronous standby, because the durability
objective is zero acknowledged entries lost. That means commit latency *is* gate latency:
if the standby is slow, every decision is slow.

## Diagnose

```sql
-- Is the standby keeping up?
SELECT client_addr, state, sync_state,
       pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS replay_bytes
FROM pg_stat_replication;

-- Is anything blocking commits?
SELECT wait_event_type, wait_event, count(*)
FROM pg_stat_activity WHERE state = 'active'
GROUP BY 1, 2 ORDER BY 3 DESC;
```

| Finding | Action |
|---|---|
| `replay_bytes` growing, standby healthy | throttle non-essential load (audit exports, long scans); they compete for the same IOPS |
| standby down, `sync_state` not `sync` | commits will block. Decide explicitly: restore the standby, or accept reduced durability for a bounded window **with a recorded decision** |
| `SyncRep` waits dominate | the standby is the bottleneck, not the primary |
| `IO:DataFileRead` dominates | the journal has outgrown memory. Check partitioning — if migration `0003` has never run, every query scans the whole history |

## Is the journal partitioned?

```sql
SELECT count(*) FROM pg_inherits
JOIN pg_class p ON p.oid = inhparent WHERE p.relname = 'journal';
```

Zero means `0003_journal_partitions.sql` has not been applied, and this will keep getting
worse. Schedule it: it rebuilds the table and takes a lock proportional to the rows
already present.

## During a failover

Muster fails closed. In-flight intents land in the "unknown outcome" state, which is
exactly what recovery is for — it asks the downstream rather than guessing. After the new
primary is accepting writes:

```bash
curl -X POST .../v1/tasks/<task_id>:resume
curl -s .../v1/audit/verify | jq '.ok, .broken'
```

A broken chain after a failover means acknowledged writes were lost — which contradicts
the durability objective and is a serious finding, not a cleanup task. Preserve the
evidence and escalate.

## Afterwards

Create next month's partition if the maintenance job missed it:

```sql
SELECT muster_ensure_journal_partition(now() + interval '1 month');
```
