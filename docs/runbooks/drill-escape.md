# Runbook: a drill may have reached a live tool

**Symptom.** `MusterDrillReachedLiveTool`, or a `DrillSafetyError` in the logs, or a
drill-tagged journal entry with a `COMMIT`.

**Treat this as a product defect, not an incident to be cleared.** Three independent
safeguards must all have failed for a drill to move money, and
`tests/drill_safety` exists specifically to make that impossible. If it happened, the
suite has a hole.

## Confirm, quickly

```bash
# Did any drill-tagged intent reach a COMMIT?
psql "$URL" -c "
  SELECT task_id, seq, type, tool, target, idempotency_key, created_at
  FROM journal
  WHERE is_drill AND type IN ('COMMIT', 'CHECKPOINT')
  ORDER BY created_at DESC LIMIT 20;"
```

Empty means no drill executed; the alert correlated two unrelated things, and the alert
rule is what needs fixing.

Non-empty: note the `tool` and `target`. A target starting `sandbox:` on a sandbox tool
is harmless by construction — the sandbox ledger moved nothing. Anything else means real
money.

## If real money moved

1. **Stop planting drills immediately**: set `MUSTER_DRILLS_ENABLED=false` and restart.
   This is the one switch worth flipping fast; it costs measurement, not safety.
2. Reverse the effect through the downstream's normal process, using the
   `idempotency_key` from the journal as the reference.
3. Preserve evidence before anything is tidied: the journal rows, the drill record, the
   tool registry in effect, and which adapter was registered under that tool name.
4. Tell the affected customer. A planted case that moved their money is not an internal
   matter.

## Find the hole

The three safeguards, in the order they should have fired:

| Safeguard | Where | Why it might have failed |
|---|---|---|
| Tagged at creation | `DrillService.plant` journals `DRILL_PLANTED` and validates the plan | a drill artefact built outside the service |
| Stopped at the chokepoint | `assert_drill_safe` in `muster.core.drills` | a path to a tool that does not go through `ActionPlug.execute` |
| Sandbox-only targets | the registry's `sandbox` flag | a live adapter registered under a `sandbox_*` name, or the reverse |

Then add the case to `tests/drill_safety` so the build fails on it in future. The suite
already forges the intent a mistake would produce; extend it to forge *this* mistake.
