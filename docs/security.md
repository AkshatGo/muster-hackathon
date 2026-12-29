# Security, privacy and compliance

Muster assumes the agent is compromised, and that attackers target the records, the
cards and the reviewers — not just the agent.

## Threat model

| Threat | Example | Control | Tested by |
|---|---|---|---|
| Prompt injection | email asks for ₹85,000 to a new account | no matching line → blocked, no human needed | `test_attacks_are_refused_without_asking_anyone` |
| Split payments | ten ₹9,000 refunds | no matching lines; running-total backstop | same, plus `test_the_backstop_stops_a_split_that_the_lines_would_allow` |
| Poisoned records | attacker's email creates a fake return | trusted-record rule: line fields only from system-of-record fields, set by a trusted process | `test_a_record_the_inbox_handler_touched_is_ineligible` |
| Loopjacking | approve A, B runs | approval bound to a hash of the exact action, rechecked before execution; intent ids bound to their arguments | `test_an_approval_cannot_be_reused_for_a_different_amount` |
| Card manipulation | attacker-written text misleads the reviewer | record facts first, untrusted text only as a labelled quote; amounts capped by the record | `test_the_card_screen_separates_records_from_quoted_text` |
| Approval flooding | 30 junk cards bury the real one | burst collapse, expiry = reject, per-person caps | `test_a_burst_collapses_into_one_decision` |
| Self-approval | requester approves own change | separation of duties; two approvers above a threshold | `test_the_requester_cannot_approve_their_own_card` |
| Bypass | agent calls the payment API directly | credentials only in Muster's secret store; NetworkPolicy blocks agent egress to tools | the chart's `deny-agent-tool-egress` policy |
| Double payment | timeout, retry, crash | line id as idempotency key; status check before retry | `tests/property/test_exactly_once.py` |
| Drill causes harm | reviewer approves a drill | drill tag checked before any tool call; sandbox ledger | `tests/drill_safety` (fails the build) |
| Journal tampering | insider edits a decision | append-only grant, hash chain, signed exports | `test_editing_a_payload_is_detected`, Postgres grant tests |
| Cross-tenant leak | a bug exposes another workspace | row-level security, explicit filters, tenancy tests in CI | `tests/tenancy` |
| Data theft | the journal holds customer data | redaction tombstones, retention limits, hybrid or self-hosted | `test_redaction_keeps_the_chain_verifiable` |
| Outage | Muster is down | fail closed: agents wait, nothing executes | `/readyz` returns 503 when the journal is unreachable |

## The trust boundary

Credentials live in the data plane's secret store and nowhere else. The agent gets a
workspace API key for Muster, which is useless against the downstream.

That only holds if the network enforces it. The Helm chart ships two NetworkPolicies:
one allowing agent namespaces to reach the API port, and one in the agents' namespace
allowing egress *only* to Muster. Without the second, a hijacked agent can call the
payment API directly and every gate in this repository is decoration. `NOTES.txt` says
so plainly when the policy is disabled.

## Tenancy, twice

```sql
SELECT set_config('muster.workspace_id', $1, true);   -- transaction-local
```

Every tenant-scoped table has a `tenant_isolation` policy comparing `workspace_id` with
that setting, and `FORCE ROW LEVEL SECURITY` so even a table owner is subject to it. The
application connects as `muster_app`, which must not have `BYPASSRLS` —
`SELECT muster_assert_rls_intact()` fails if it ever does.

Independently, every repository query filters on `workspace_id`. Two layers, because a
single missing `WHERE` clause should not be a disclosure. `tests/tenancy` attacks the
repositories directly on SQLite and the policies for real on Postgres.

Caller-chosen identifiers (`record_sources.id`, `tasks.id`) are keyed on
`(workspace_id, id)`: two customers naming their returns queue the same thing must miss
each other, not collide.

## What the product deliberately does not show

- **Per-reviewer catch rates are never reported or exported.** They exist to route work.
  The scoreboard shows team-level rates; a reviewer sees their own on `/console/me`;
  `drills.reviewer_id` is stripped from every export. Turning a safety measurement into
  a performance review would destroy the measurement.
- **A card never says whether it is a drill.** The reviewer is told immediately *after*
  deciding, with what was planted and why. Telling them in advance would measure
  nothing.
- **Refusals give an agent a reason, not a map.** "No unused line allows this action" —
  not the limit it missed by.

## Controls

SSO (SAML/OIDC) and SCIM for identity; roles admin, signer, reviewer, auditor, viewer,
agent. TLS in transit, AES-256 at rest, secrets in a KMS-backed vault, per-workspace
data residency. API keys are stored as a peppered SHA-256, so a stolen database alone
yields no usable key. Webhooks are signed `HMAC-SHA256("<timestamp>.<body>")` with the
timestamp inside the signed material, so a captured delivery cannot be replayed later.

## Privacy

Personal data in the journal can be erased without breaking the evidence. The chain
commits to a *digest* of each payload, so redaction replaces the payload with a
tombstone carrying the original digest and the chain still verifies:

```bash
curl -X POST .../v1/audit/redact -d '{"match":"person@example.com"}'
# {"redacted_entries": 7, "chain_still_valid": true}
```

Retention is explicit: the journal's monthly partitions are dropped past the window, and
the payload bucket expires objects on a lifecycle rule.

## Compliance positioning

Say **audit-ready**, not compliant. What Muster produces is evidence that human
oversight is tested and working: drill logs with outcomes, catch rates with their
uncertainty, and approval records bound to exact actions — the kind of material that
supports obligations such as EU AI Act Article 14 and a third-party AI audit. (Check the
Act's current application dates before quoting them; they have moved.)

SOC 2 Type II and ISO 27001 are **targets, not current state**. GDPR erasure works
today, via the redaction tombstones above.

## Reporting a vulnerability

See [SECURITY.md](../SECURITY.md).
