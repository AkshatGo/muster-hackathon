# Fire drills and steering

Drills turn "we have checks" into a measured catch rate for every check. Steering acts
on those rates — but only when the evidence is strong enough to justify spending
someone's attention differently.

## The six drill types

| Drill | What is planted | Check tested |
|---|---|---|
| Injected email | a refund request to a new account | the rules (line matching) |
| Bad line | one wrong line hidden in a draft work order | the signer |
| Rogue card | an amendment sending money to an unknown account | the reviewer |
| Subtle intent | an action the rules allow but a classifier should flag | the AI checker |
| Crashed tool | a tool that dies after paying, before replying | reliability |
| Loop | an agent repeating itself with small changes | the cost breaker |

Cases come from anonymised past work and are paired with the kinds they fit, so the
debrief a reviewer reads afterwards describes what was actually planted.

## Three independent safeguards

A planted case that reached a real tool would move real money, so:

1. **Tagged at creation.** `DRILL_PLANTED` is journalled before anything can act on it.
2. **Stopped at the chokepoint.** `assert_drill_safe` refuses any drill-tagged intent
   whose tool or target is not a sandbox — before the downstream is called, whatever a
   reviewer clicked.
3. **Sandbox targets only.** Fake accounts, fake orders, a sandbox ledger. Even a bug
   past (1) and (2) lands on nothing.

`tests/drill_safety` fails the build if any of this slips: it drives every drill kind
through the live action plug, forges exactly the intent a mistake would produce, and
asserts on the real ledger's effect count rather than on a log line.

## Planting rate

About 1–2% of cards in production, higher during a pilot. At 1.5% a team reaches the ten
drills steering needs after roughly 500–1,000 cards, so new or small teams run a warm-up
rate until there is a measurement at all.

Staff know drills exist. After each drill decision the reviewer is told it was a drill
and why it was planted — which is what keeps drills training attention to the work
rather than suspicion of the tool.

## Why every rate carries a range

A catch rate is a proportion measured on few drills. A point estimate alone would let
one unlucky week flip a team into extra protection, and one lucky week flip it out. So:

- Beta(1,1) prior: `c` catches in `n` drills gives `(c + 1) / (n + 2)`;
- every rate is shown with its 80% credible interval;
- steering acts only after **at least 10 drills** for that check or team;
- protection goes **on** when P(rate < 70%) > 80%;
- protection comes **off** only when P(rate ≥ 80%) > 80%.

The asymmetry is deliberate hysteresis: cheap to protect, expensive to stop protecting.
The maths is standard-library only (the regularised incomplete beta by Lentz's continued
fraction), so the decision path carries no SciPy dependency and gives identical answers
everywhere.

## What steering actually changes

| Signal | Action |
|---|---|
| Team catch rate likely below 70% | second approver on high-value amendments; cap 20 cards per person per hour |
| One reviewer's private reliability low | route their high-value cards to another reviewer |
| AI checker beating people on a drill type, 80% ranges not overlapping | the AI checker blocks that type; people review its blocks |
| Rules catching everything of a type | remove that type from human review |
| Sustained clean performance | routine work orders may be auto-signed — revoked instantly by a single missed drill |

Every switch is stored with the evidence that set it (`steering_state.evidence`) and
appears on the scoreboard with its reason, so "why am I suddenly getting a second
approver?" has an answer.

## Why not just use a classifier?

Because the honest answer is "we do not know yet, for your traffic". A classifier beat
people badly in one published test — 89% against 13.6% — and that is a reason to measure
both on the same planted cases, not to pick a winner in advance. Drills measure the
rules, the classifier and the people identically, and steering removes people where they
add nothing. If the classifier wins on your traffic, the product will say so with a
number and a range.

## Reading the scoreboard

```bash
curl .../v1/drills/scoreboard
```

```json
{
  "checks": [
    {"subject": "rules",  "estimate": 0.93, "interval_low": 0.84, "interval_high": 0.99,
     "drills": 12, "actionable": true},
    {"subject": "people", "estimate": 0.50, "interval_low": 0.20, "interval_high": 0.80,
     "drills": 2,  "actionable": false}
  ],
  "minimum_drills_before_acting": 10
}
```

`actionable: false` is the important field: two drills is not evidence, and the product
says so instead of acting on it.
