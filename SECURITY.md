# Security policy

## Reporting a vulnerability

Open a [private security advisory](https://github.com/AkshatGo/muster/security/advisories/new).
Please do not open a public issue for anything that could let someone bypass a gate.

Include the version or commit, what you were able to do, and the smallest reproduction
you have. A failing test against `tests/` is the most useful form a report can take.

We will acknowledge within three working days and tell you what we think the severity is
and why.

## What counts as a vulnerability here

This product's job is to stop an agent doing something nobody approved. So the bugs that
matter most are the ones that let an action run without authority:

- an action executing without matching an unused line or an approved amendment;
- an approval being usable for an action other than the one it was bound to;
- a second effect from a single line (a double payment) at any crash point;
- a drill reaching a non-sandbox tool;
- any cross-workspace read or write;
- a journal entry changed or removed without the chain detecting it;
- a reviewer's private catch rate appearing in a report or an export;
- free text from an untrusted source reaching a tool argument.

Denial of service against the decision path is lower severity by design: Muster fails
closed, so an outage stops work rather than permitting it. We still want to know.

## Out of scope

- The development conveniences, when they are enabled: `MUSTER_DEV_AUTH_ENABLED`, the
  console's password-less sign-in, and the echo model provider. All three are refused in
  production by `muster doctor` and the Helm chart; a report that they are insecure in
  development is expected behaviour.
- Missing network policy in a deployment you control. The chart ships the policies that
  make the trust boundary real; if you disable them, an agent can reach tools directly
  and no amount of gate logic helps. `NOTES.txt` says so at install time.
- Findings that require a database superuser, since that role can already rewrite the
  journal. The hash chain and signed exports make tampering *detectable*, not impossible.

## Supported versions

Pre-1.0. Fixes land on `main`; there is no backport branch yet.

## Our own checks

`.github/workflows/security.yml` runs a dependency audit, a secret scan and an image
scan on every change and weekly. The test suite carries the controls themselves:
`tests/tenancy` (both isolation layers, including real Postgres row-level security),
`tests/drill_safety` (fails the build if a drill could reach a live tool), and
`tests/property/test_exactly_once.py` (no double payment at any crash point).
