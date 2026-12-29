# Operations

## Service level objectives

| Objective | Target | How it is measured |
|---|---|---|
| Decision-path availability | 99.9% per month | `up{job="muster"}`, alert after 2 minutes |
| Gate latency, excluding model and tool time | p95 < 30 ms | `muster_gate_seconds` histogram, labelled by verdict |
| Card visible to a reviewer after an amendment | < 2 s | `muster_card_visible_seconds` |
| Double payments | 0 | `muster_double_payments_total`, no tolerance band |
| Journal durability | 0 acknowledged entries lost | synchronous commit plus a synchronous replica |

The gate's only I/O is one journal write, so when p95 latency drifts the first place to
look is database latency and the second is lease contention on a hot work order.

## Deploys

Blue-green, with `maxUnavailable: 0` on the API deployment: agents block when the
decision path is gone, so a rolling deploy must never take it below capacity.

Migrations run as a Helm `pre-install,pre-upgrade` hook. Partitioning (`0003`) is
deliberately *not* in that hook — converting a large journal takes a lock proportional to
the rows already present, so it is a reviewed, scheduled operation:

```bash
kubectl exec deploy/muster-api -- psql "$MUSTER_DATABASE_URL" \
  -f migrations/sql/0003_journal_partitions.sql
```

## Shadow mode

Policy and record-source changes roll out in shadow mode first:

```bash
curl -X POST .../v1/record-sources -d '{"source": {...}, "shadow_mode": true}'
```

A shadow source is evaluated and journalled but produces no lines, so you can see what a
new eligibility rule *would* have admitted before it decides anything.

## Before you run real traffic

```bash
muster doctor                       # settings that must not stay at their defaults
psql "$URL" -c "SELECT muster_assert_rls_intact()"
kubectl get networkpolicy           # agents must not reach tools directly
curl .../v1/audit/verify            # the chain verifies end to end
```

`muster doctor` exits non-zero when any of these is still a development default in
production: the three signing keys, `dev_auth_enabled`, SQLite as the journal, or a
published API schema.

## Retention and restore

- Journal partitions are dropped past the window:
  `SELECT muster_drop_journal_partitions_before('2025-01-01')`.
- Payload objects expire on a lifecycle rule (400 days by default).
- **Monthly restore drill**: restore the latest snapshot into a scratch database, run
  `muster verify --workspace <ws>`, and record the entry count. A backup that has never
  been restored is a hope, and this product's whole claim is that evidence survives.

## Runbooks

| Situation | Runbook |
|---|---|
| Agents are getting no tool results | [decision-path-down.md](runbooks/decision-path-down.md) |
| Replica lag or a failover | [replica-lag.md](runbooks/replica-lag.md) |
| A work order has stopped making progress | [stuck-work-order.md](runbooks/stuck-work-order.md) |
| A downstream disagrees with the journal | [reconciliation-mismatch.md](runbooks/reconciliation-mismatch.md) |
| A drill may have reached a live tool | [drill-escape.md](runbooks/drill-escape.md) |

## Dashboards and alerts

`deploy/grafana/` holds a dashboard (gate latency, decisions by verdict, drill outcomes
by catching check, model spend, breaker trips) and `alerts.yml`. Every alert names what
to do; a page without a runbook is noise.

Two alerts have no tolerance band on purpose: `MusterDoublePayment` and
`MusterDrillReachedLiveTool`. Both are product defects rather than incidents to be
cleared, and should be treated as such.

## Capacity

The data plane is stateless and CPU-light; the journal is the constraint. Rough shape per
1,000 actions per day: a few hundred thousand journal rows per month, a handful of
megabytes, and a p95 well inside the objective on a `db.r6g.large`. Scale the API on CPU
(the chart's HPA does) and the journal on write IOPS.

Concurrency is bounded by work orders, not by a global lock, so the honest capacity
question is "how many work orders are open at once?", not "how many agents do you have?".
