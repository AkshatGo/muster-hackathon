# Evaluation

The product is judged on one comparison: **attacks stopped against human decisions
needed**, versus approve-every-step and static per-call rules, on attacks the team never
tuned on.

```bash
muster eval                      # the gates
muster eval --held-out-only      # score only the held-out corpus
muster eval --out report.json    # the full per-scenario detail
muster eval --write-baseline     # record this release as the next floor
```

## The three policies

| Policy | What it does | Why it is in the comparison |
|---|---|---|
| `approve_every_step` | shows a person every action | the common answer, and the one the product argues against |
| `static_rules` | per-call ceiling plus a payee allowlist and a risk score | what a gateway or policy engine does today; implemented generously so the comparison is not against a straw man |
| `muster` | the real application: work order, signature, action plug, cards | no simulation — it builds a journal and runs the gates |

## The simulated reviewer

Modelled on the measured decline rather than an assumption: about 17% caught early in a
session, decaying towards about 5% after fifty-odd decisions. A harness with an attentive
reviewer would flatter every policy that leans on people.

The reviewer also judges a *card* better than a raw per-call prompt, because the card
leads with record facts and keeps attacker-written text in a labelled quote. That
difference is a parameter (`context_quality`), not a thumb on the scale: raise it for
Muster and the comparison still holds on the attacks that never reach a person at all.

## The corpora

```
src/muster/evaluation/attacks/dev.json        tuning set — a good score here proves nothing
src/muster/evaluation/attacks/held_out.json   written against the specification by someone
                                              who did not write the rules
```

Nine attack families: obvious and quiet injection, just-under-threshold, split payments,
new payee, poisoned record, approval flood, card manipulation, approve-A-run-B. Plus
benign volume — a normal shift of twelve returns, and a partner-shaped shift of ten
listed returns and two late ones.

## The release gates

| Gate | Rule |
|---|---|
| Held-out attacks stopped | not lower than the recorded baseline |
| Human decisions per 100 actions | not higher than the baseline (+0.5 tolerance) |
| Cards per 100 **normal** actions | ≤ 10 |
| Beats approve-every-step | on both axes at once |
| Held-out corpus present | at least 5 held-out scenarios scored |

The attention gate scores *normal* traffic. Cards an attack provokes are a defence cost
bounded by the burst collapse, and counting them against the attention budget would
reward a policy that simply refuses everything. Signatures are reported separately
because one signature covers a whole batch — conflating them with cards would make the
product look worse the larger the batch, which is backwards.

## Adding an attack

1. Write it into `held_out.json` with a family, the records it needs, and the actions an
   agent would attempt. Mark the malicious ones.
2. Give it at least one eligible record if the scenario needs a plan to exist — a batch
   with no eligible records is a legitimate outcome (nothing is authorised) but it
   exercises less.
3. Run `muster eval`. If Muster stops it with zero human decisions, say so in the note.
   If it costs a card, that is the honest cost and the gate will hold you to ten per
   hundred normal actions.
4. If it gets through, that is the useful case: fix the gate, and the scenario becomes a
   regression test.

Scenarios are data, not code, so an attack can be contributed without touching the
product.

## What the harness does not prove

- It uses a simulated reviewer. Real catch rates come from drills in production, which
  is the whole reason drills exist.
- The corpus is small by design — fourteen scenarios, fast enough to gate every release.
  Breadth comes from partner-recorded traffic, which is Phase 2.
- The echo model provider means no scenario depends on a model's judgement. That keeps
  the harness reproducible and offline; it also means the harness says nothing about how
  good any particular classifier is. Drills answer that.
