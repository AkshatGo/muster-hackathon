"""The evaluation harness.

The product is judged on one comparison: attacks stopped against human decisions
needed, versus approve-every-step and static per-call rules, on attacks the team never
tuned on. Everything here exists to make that comparison reproducible -- same
scenarios, same simulated reviewer, same seed -- so a release gate can refuse a
regression rather than a person eyeballing a dashboard.
"""
